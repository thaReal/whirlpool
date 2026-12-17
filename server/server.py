#!/usr/bin/env python3
"""Whirlpool server: phone API, download scheduler and web dashboard in one process.

Run:  python server.py        (change the dashboard password from the terminal: python server.py --set-password)
"""
import argparse
import collections
import getpass
import os
import secrets
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from flask import abort, flash, redirect, render_template, request, session, url_for
from jinja2 import DictLoader
from werkzeug.security import check_password_hash, generate_password_hash

import receiver
from downloader import AUDIO_DIR, DATA_DIR, DB_PATH, connect as init_db, fmt_duration
from templates import TEMPLATES

HERE = Path(__file__).resolve().parent
STARTED = time.time()
SETTING_DEFAULTS = {"enabled": "1", "interval_min": "60", "limit": "25"}
JOB_ID = "download"
PAGE_SIZE = 50
scheduler = BackgroundScheduler()
failed_logins = collections.defaultdict(list)


# ---------- database, settings ----------
def conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def get_settings() -> dict:
    c = conn()
    saved = {r[0]: r[1] for r in c.execute("SELECT key, value FROM settings")}
    c.close()
    return {**SETTING_DEFAULTS, **{k: v for k, v in saved.items() if k in SETTING_DEFAULTS}}


def put_setting(key: str, value) -> None:
    c = conn()
    c.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))
    c.commit()
    c.close()


def set_password(pw: str) -> None:
    put_setting("admin_password_hash", generate_password_hash(pw))


def ensure_password() -> None:
    c = conn()
    row = c.execute("SELECT 1 FROM settings WHERE key='admin_password_hash'").fetchone()
    c.close()
    if not row:
        pw = secrets.token_urlsafe(12)
        set_password(pw)
        print(f"\nDashboard password (shown once; change it with --set-password):\n  {pw}\n")


# ---------- running and scheduling downloads ----------
def pid_alive(pid) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except (PermissionError, TypeError):
        return True


def active_run():
    """The run in progress, if any. A 'running' row whose process died is marked crashed."""
    c = conn()
    row = c.execute("SELECT * FROM runs WHERE status='running' ORDER BY id DESC LIMIT 1").fetchone()
    if row and not pid_alive(row["pid"]):
        c.execute("UPDATE runs SET status='crashed', finished_at=?, current_song=NULL WHERE id=?", (int(time.time()), row["id"]))
        c.commit()
        row = None
    c.close()
    return row


def launch(trigger: str, extra=()) -> bool:
    """Start downloader.py in its own process. Returns False if a run is already in progress."""
    if active_run():
        return False
    cmd = [sys.executable, str(HERE / "downloader.py"), "--limit", get_settings()["limit"], "--trigger", trigger, *map(str, extra)]
    subprocess.Popen(cmd, cwd=HERE, env={**os.environ, "WHIRLPOOL_DATA": str(DATA_DIR.resolve())},
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return True


def apply_schedule() -> None:
    if scheduler.get_job(JOB_ID):
        scheduler.remove_job(JOB_ID)
    s = get_settings()
    if s["enabled"] == "1":
        scheduler.add_job(launch, "interval", args=["scheduled"], minutes=int(s["interval_min"]), id=JOB_ID,
                          next_run_time=datetime.now() + timedelta(minutes=1))


# ---------- library size ----------
def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def library_size() -> dict:
    """Total size of the downloaded audio. Only finished files directly in the audio folder count
    (in-progress downloads live in hidden temp folders)."""
    total = files = 0
    if AUDIO_DIR.exists():
        for f in AUDIO_DIR.iterdir():
            if f.is_file() and f.suffix == ".m4a":
                total += f.stat().st_size
                files += 1
    return {"bytes": total, "files": files, "path": str(AUDIO_DIR.resolve())}


# ---------- the web app ----------
def create_app():
    app = receiver.create_app()  # the phone API (/api/...), token protected
    init_db().close()            # adds the runs/settings tables and newer song columns
    ensure_password()
    key_file = DATA_DIR / "secret_key"
    if not key_file.exists():
        key_file.write_text(secrets.token_hex(32))
        key_file.chmod(0o600)
    app.secret_key = key_file.read_text().strip()
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")
    app.jinja_env.loader = DictLoader(TEMPLATES)
    app.jinja_env.filters["ts"] = lambda t: time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else "-"
    app.jinja_env.filters["dur"] = fmt_duration
    app.jinja_env.filters["size"] = human_size

    def render(name, **ctx):
        session.setdefault("csrf", secrets.token_hex(16))
        return render_template(name, csrf=session["csrf"], **ctx)

    def login_required(f):
        @wraps(f)
        def wrapper(*a, **k):
            return f(*a, **k) if session.get("user") else redirect(url_for("login"))
        return wrapper

    @app.before_request
    def csrf_protect():
        if request.method == "POST" and not request.path.startswith("/api/"):
            token = session.get("csrf")
            if not token or not secrets.compare_digest(request.form.get("csrf", ""), token):
                abort(400)

    @app.after_request
    def headers(resp):
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            ip, now = request.remote_addr, time.time()
            failed_logins[ip] = [t for t in failed_logins[ip] if now - t < 600]
            if len(failed_logins[ip]) >= 5:
                return "Too many failed attempts. Try again in a few minutes.", 429
            c = conn()
            row = c.execute("SELECT value FROM settings WHERE key='admin_password_hash'").fetchone()
            c.close()
            if row and check_password_hash(row["value"], request.form.get("password", "")):
                session.clear()
                session["user"] = True
                return redirect(url_for("status"))
            failed_logins[ip].append(now)
            flash("Wrong password.")
        return render("login.html")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    @login_required
    def status():
        c, now = conn(), int(time.time())
        counts = {r[0]: r[1] for r in c.execute("SELECT status, COUNT(*) FROM songs GROUP BY status")}
        added = lambda secs: c.execute("SELECT COUNT(*) FROM songs WHERE first_seen > ?", (now - secs,)).fetchone()[0]  # noqa: E731
        stats = dict(total=sum(counts.values()), downloaded=counts.get("downloaded", 0), pending=counts.get("pending", 0),
                     failed=counts.get("failed", 0), day=added(86400), week=added(7 * 86400))
        active = active_run()
        last = c.execute("SELECT * FROM runs WHERE status != 'running' ORDER BY id DESC LIMIT 1").fetchone()
        problems = c.execute("SELECT id, artist, title, status, attempts, last_error FROM songs "
                             "WHERE last_error IS NOT NULL AND status != 'downloaded' ORDER BY last_attempt DESC LIMIT 10").fetchall()
        c.close()
        job = scheduler.get_job(JOB_ID)
        return render("status.html", refresh=30, lib=library_size(), stats=stats, active=active, last=last, problems=problems,
                      uptime=time.time() - STARTED, settings=get_settings(), next_run=getattr(job, "next_run_time", None))

    @app.get("/songs")
    @login_required
    def songs():
        status_f, q = request.args.get("status", "all"), request.args.get("q", "").strip()
        page = max(1, request.args.get("page", 1, type=int))
        where, args = [], []
        if status_f in ("pending", "downloaded", "failed"):
            where.append("status=?")
            args.append(status_f)
        if q:
            where.append("(artist LIKE ? OR title LIKE ?)")
            args += [f"%{q}%"] * 2
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        c = conn()
        total = c.execute(f"SELECT COUNT(*) FROM songs {clause}", args).fetchone()[0]
        rows = c.execute(f"SELECT * FROM songs {clause} ORDER BY first_seen DESC, id DESC LIMIT ? OFFSET ?",
                         [*args, PAGE_SIZE, (page - 1) * PAGE_SIZE]).fetchall()
        c.close()
        return render("songs.html", rows=rows, total=total, page=page, pages=max(1, -(-total // PAGE_SIZE)), status=status_f, q=q)

    @app.post("/songs/<int:song_id>/retry")
    @login_required
    def song_retry(song_id):
        c = conn()
        c.execute("UPDATE songs SET status='pending', attempts=0, last_attempt=NULL WHERE id=? AND status!='downloaded'", (song_id,))
        c.commit()
        c.close()
        flash(f"Song {song_id} queued for the next run.")
        return redirect(url_for("songs"))

    @app.post("/songs/<int:song_id>/redo")
    @login_required
    def song_redo(song_id):
        started = launch("manual", ["--redo", song_id])
        flash(f"Redoing song {song_id}." if started else "A run is already in progress; try again when it finishes.")
        return redirect(url_for("songs"))

    @app.get("/runs")
    @login_required
    def runs():
        active_run()  # also marks runs whose process died as crashed
        c = conn()
        rows = c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 30").fetchall()
        c.close()
        log_file = DATA_DIR / "downloader.log"
        lines = collections.deque(open(log_file, encoding="utf-8", errors="replace"), maxlen=200) if log_file.exists() else []
        return render("runs.html", rows=rows, log="".join(lines))

    @app.get("/admin")
    @login_required
    def admin():
        return render("admin.html", s=get_settings(), running=bool(active_run()))

    @app.post("/admin/schedule")
    @login_required
    def admin_schedule():
        try:
            interval, limit = int(request.form["interval_min"]), int(request.form["limit"])
            if not (5 <= interval <= 1440 and 1 <= limit <= 200):
                raise ValueError
        except (KeyError, ValueError):
            flash("Interval must be 5-1440 minutes and songs per run 1-200.")
            return redirect(url_for("admin"))
        put_setting("enabled", "1" if request.form.get("enabled") else "0")
        put_setting("interval_min", interval)
        put_setting("limit", limit)
        apply_schedule()
        flash("Schedule saved.")
        return redirect(url_for("admin"))

    @app.post("/admin/run-now")
    @login_required
    def admin_run_now():
        flash("Download run started." if launch("manual") else "A run is already in progress.")
        return redirect(url_for("admin"))

    @app.post("/admin/retry-failed")
    @login_required
    def admin_retry_failed():
        c = conn()
        n = c.execute("UPDATE songs SET status='pending', attempts=0, last_attempt=NULL WHERE status='failed'").rowcount
        c.commit()
        c.close()
        flash(f"{n} failed song(s) re-queued.")
        return redirect(url_for("admin"))

    @app.post("/admin/password")
    @login_required
    def admin_password():
        c = conn()
        row = c.execute("SELECT value FROM settings WHERE key='admin_password_hash'").fetchone()
        c.close()
        new = request.form.get("new", "")
        if not check_password_hash(row["value"], request.form.get("current", "")):
            flash("Current password is wrong.")
        elif len(new) < 10:
            flash("New password must be at least 10 characters.")
        else:
            set_password(new)
            flash("Password changed.")
        return redirect(url_for("admin"))

    return app


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--set-password", action="store_true", help="set a new dashboard password and exit")
    args = ap.parse_args()
    application = create_app()
    if args.set_password:
        pw = getpass.getpass("New dashboard password (10+ characters): ")
        if len(pw) < 10 or pw != getpass.getpass("Repeat it: "):
            sys.exit("Passwords differ or are shorter than 10 characters; nothing changed.")
        set_password(pw)
        sys.exit("Password changed.")
    scheduler.start()
    apply_schedule()
    port = int(os.environ.get("WHIRLPOOL_PORT", "8787"))
    print(f"Dashboard: http://localhost:{port}/")
    application.run(host=os.environ.get("WHIRLPOOL_HOST", "0.0.0.0"), port=port, threaded=True, use_reloader=False)
