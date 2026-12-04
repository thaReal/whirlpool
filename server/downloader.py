#!/usr/bin/env python3
"""Whirlpool downloader.

Finds songs in the database with no local audio, picks the best-matching YouTube result
(duration, title/channel match, source, popularity) and downloads the audio with yt-dlp.

Usage: python downloader.py [--limit N] [--song-id ID] [--dry-run] [--retry-failed] [--min-confidence 0.6]
       [--log-file PATH] [--verbose] [--force-ipv4] [--redo ID]
Needs: ffmpeg on PATH, and a JavaScript runtime (Deno) for yt-dlp's YouTube support.
"""
import argparse
import fcntl
import logging
import math
import os
import re
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from logging.handlers import RotatingFileHandler
from pathlib import Path

import requests
import yt_dlp
from mutagen.mp4 import MP4

DATA_DIR = Path(os.environ.get("WHIRLPOOL_DATA", "data"))
DB_PATH = DATA_DIR / "whirlpool.db"
AUDIO_DIR = Path(os.environ.get("WHIRLPOOL_AUDIO", DATA_DIR / "audio"))
MAX_ATTEMPTS = 3            # after this many failures a song is marked 'failed'
RETRY_DELAY_S = 6 * 3600    # minimum wait between attempts for the same song
MAX_DOWNLOAD_S = 600        # give up on a single download after this long (it is retried on a later run)
THROTTLE_MIN_BPS = 15_000   # below this speed yt-dlp drops the connection and re-extracts (YouTube throttling)
# MusicBrainz asks clients to identify themselves with contact info; override with WHIRLPOOL_CONTACT
USER_AGENT = "Whirlpool/0.1 ( " + os.environ.get("WHIRLPOOL_CONTACT", "https://github.com/thaReal/whirlpool") + " )"
# Words that usually mean "not the studio version" (ignored if they are part of the song's own title)
BAD_WORDS = ("live", "cover", "remix", "karaoke", "instrumental", "slowed", "reverb", "sped up",
             "nightcore", "8d", "tribute", "reaction", "acoustic", "mashup")

NEW_COLUMNS = {
    "expected_duration": "INTEGER", "expected_durations": "TEXT", "rejected_ids": "TEXT", "video_id": "TEXT", "confidence": "REAL",
    "attempts": "INTEGER NOT NULL DEFAULT 0", "last_attempt": "INTEGER",
    "last_error": "TEXT", "downloaded_at": "INTEGER",
}
log = logging.getLogger("whirlpool.downloader")


class NoMatch(Exception):
    pass


def norm(s: str) -> str:
    return re.sub(r"[^\w\s]", "", re.sub(r"\s+", " ", s.lower())).strip()


def tokens(s: str) -> set:
    return set(norm(s).split())


def safe_name(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|]', "", s).strip()[:80]


# ---------- logging ----------
VERBOSE = False
FORCE_IPV4 = False


class YtdlpLogger:
    """Routes yt-dlp's own messages into our log so its real errors end up in the log file."""
    _log = logging.getLogger("whirlpool.yt-dlp")

    def debug(self, msg):
        self._log.debug(msg)

    def info(self, msg):
        self._log.info(msg)

    def warning(self, msg):
        self._log.warning(msg)

    def error(self, msg):
        if msg and msg.strip():  # yt-dlp emits empty ERROR lines when it re-extracts; skip that noise
            self._log.error(msg)


def ydl_opts(**extra) -> dict:
    opts = {"quiet": True, "no_warnings": False, "noprogress": True, "logger": YtdlpLogger(), "verbose": VERBOSE,
            "socket_timeout": 20}
    if FORCE_IPV4:
        opts["source_address"] = "0.0.0.0"  # bind to IPv4 only (works around broken IPv6 routes)
    return {**opts, **extra}


def setup_logging(log_file: Path, verbose: bool) -> None:
    """Console shows INFO (DEBUG with --verbose); the rotating log file always keeps DEBUG detail."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    to_file = RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    to_file.setLevel(logging.DEBUG)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for h in (console, to_file):
        h.setFormatter(fmt)
        root.addHandler(h)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


# ---------- database ----------
def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    have = {r["name"] for r in conn.execute("PRAGMA table_info(songs)")}
    if not have:
        sys.exit(f"No songs table in {DB_PATH}: run receiver.py once first (same working directory).")
    for col, decl in NEW_COLUMNS.items():
        if col not in have:
            conn.execute(f"ALTER TABLE songs ADD COLUMN {col} {decl}")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, trigger TEXT, started_at INTEGER, finished_at INTEGER,
            status TEXT, pid INTEGER, ok INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, current_song TEXT);
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
    """)
    conn.commit()
    return conn


def verify_files(conn: sqlite3.Connection) -> None:
    """If a 'downloaded' song's file has gone missing, queue it again."""
    for r in conn.execute("SELECT id, local_path FROM songs WHERE status='downloaded'").fetchall():
        if not r["local_path"] or not (AUDIO_DIR / r["local_path"]).exists():
            log.warning("song %s: file missing, re-queueing", r["id"])
            conn.execute("UPDATE songs SET status='pending', local_path=NULL, attempts=0, last_attempt=NULL WHERE id=?", (r["id"],))
    conn.commit()


# ---------- expected length ----------
def _get(url: str, **params) -> dict:
    for attempt in range(3):
        r = requests.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=15)
        if r.status_code in (429, 503) and attempt < 2:  # busy or rate limited: wait and retry
            log.info("   %s answered %s, retrying", url.split("/")[2], r.status_code)
            time.sleep(2 * (attempt + 1))
            continue
        r.raise_for_status()
        return r.json()


def strip_credit(s: str) -> str:
    """'luther (with SZA)' -> 'luther' (featured-artist credits are not part of the title)."""
    return norm(re.sub(r"\s*[\(\[](?:feat|ft|with|featuring)\b[^\)\]]*[\)\]]", "", s, flags=re.I))


def length_clusters(mb: list, it: list) -> list:
    """Group lengths within 3s of each other -> [(seconds, support)], where support is how many
    MusicBrainz/iTunes entries agree. Lengths several sources agree on are trusted more."""
    clusters, cur = [], []
    for v in sorted(mb + it):
        if cur and v - cur[-1] > 3:
            clusters.append(cur)
            cur = []
        cur.append(v)
    if cur:
        clusters.append(cur)
    return [(round(statistics.median(c)), len(c)) for c in clusters]


def format_lengths(clusters: list) -> str:
    return ",".join(f"{sec}:{n}" for sec, n in clusters)


def parse_lengths(text: str) -> list:
    try:
        return [(int(a), int(b)) for a, b in (part.split(":") for part in text.split(",") if part)]
    except ValueError:
        return []  # empty, or the older unweighted format: look the lengths up again


def _musicbrainz_lengths(artist: str, title: str) -> list:
    try:
        q = f'recording:"{title.replace(chr(34), "")}" AND artist:"{artist.replace(chr(34), "")}"'
        data = _get("https://musicbrainz.org/ws/2/recording/", query=q, fmt="json", limit=25)
        return [round(r["length"] / 1000) for r in data.get("recordings", []) if r.get("score", 0) >= 90 and r.get("length")]
    except (requests.RequestException, ValueError) as e:
        log.warning("MusicBrainz lookup failed: %s", e)
        return []


def _itunes_lengths(artist: str, title: str) -> list:
    try:
        data = _get("https://itunes.apple.com/search", term=f"{artist} {title}", media="music", entity="song", limit=10)
        a_tok = tokens(artist)
        return [round(r["trackTimeMillis"] / 1000) for r in data.get("results", [])
                if r.get("trackTimeMillis") and strip_credit(r.get("trackName", "")) == strip_credit(title)
                and a_tok & tokens(r.get("artistName", ""))]
    except (requests.RequestException, ValueError) as e:
        log.warning("iTunes lookup failed: %s", e)
        return []


def lookup_durations(artist: str, title: str) -> list:
    """All plausible lengths (seconds) of this song from MusicBrainz and iTunes; [] if unknown.
    A song can have several legitimate versions, so every common length is kept, not just one."""
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_mb, f_it = ex.submit(_musicbrainz_lengths, artist, title), ex.submit(_itunes_lengths, artist, title)
        mb, it = f_mb.result(), f_it.result()
    lengths = length_clusters(mb, it)
    log.info("   expected lengths: %s", ", ".join(f"{sec}s (x{n})" for sec, n in lengths) or "unknown")
    log.debug("   raw lengths: MusicBrainz %s, iTunes %s", sorted(mb), sorted(it))
    return lengths


# ---------- search + scoring ----------
def _search_one(query: str, per_query: int) -> list:
    try:
        with yt_dlp.YoutubeDL(ydl_opts(extract_flat=True, skip_download=True)) as ydl:
            info = ydl.extract_info(f"ytsearch{per_query}:{query}", download=False)
        return [e for e in (info.get("entries") or []) if e and e.get("id")]
    except yt_dlp.utils.DownloadError as e:
        log.warning("search failed for %r: %s", query, e)
        return []


def search_youtube(artist: str, title: str, per_query: int = 8) -> list:
    queries = (f"{artist} - {title}", f"{artist} {title} audio")
    with ThreadPoolExecutor(max_workers=len(queries)) as ex:  # both searches at once
        batches = list(ex.map(lambda q: _search_one(q, per_query), queries))
    seen, results = set(), []
    for batch in batches:
        for e in batch:
            if e["id"] not in seen:
                seen.add(e["id"])
                results.append(e)
    return results


ARTIST_SPLIT = re.compile(r"\s*(?:&|,|\bfeat\.?|\bft\.?|\bfeaturing\b|\bwith\b|\band\b)\s*", re.I)


def artist_names(artist: str) -> list:
    """'Kendrick Lamar & SZA' -> ['kendrick lamar', 'sza']: each credited artist on its own."""
    return [n for n in (norm(p) for p in ARTIST_SPLIT.split(artist)) if n]


def score(c: dict, artist: str, title: str, expected) -> float:
    """Confidence 0..1 that candidate c is the studio audio of this song.
    `expected`: a length in seconds, a list of lengths, a list of (length, support) pairs, or empty if unknown."""
    if not expected:
        items = []
    elif isinstance(expected, (int, float)):
        items = [(expected, 1)]
    else:
        items = [e if isinstance(e, tuple) else (e, 1) for e in expected]
    vtitle = norm(c.get("title") or "")
    chan = norm(c.get("channel") or c.get("uploader") or "")
    dur = c.get("duration")
    if items and dur:
        top = max(n for _, n in items)
        # closest known version, trusted in proportion to how many sources agree on that length
        d = max((1.0 if abs(dur - e) <= 3 else max(0.0, 1 - (abs(dur - e) - 3) / 17)) * (0.5 + 0.5 * n / top)
                for e, n in items)
    elif dur:
        d = 0.4 if 90 <= dur <= 600 else 0.0                        # expected length unknown: weak sanity check
    else:
        d = 0.0
    t_tok, a_tok = tokens(title), tokens(artist)
    names = [set(n.split()) for n in artist_names(artist)] or [a_tok]
    vt, ct = tokens(vtitle), tokens(chan)
    a_all = len(a_tok & (vt | ct)) / len(a_tok) if a_tok else 0
    a_best = max(len(n & (vt | ct)) / len(n) for n in names)        # collaborations: one credited artist is enough
    t_hit = len(t_tok & vt) / len(t_tok) if t_tok else 0
    text = 0.6 * t_hit + 0.4 * max(a_all, 0.85 * a_best)
    if chan.endswith("topic"):
        src = 1.0                                                   # YouTube's auto-generated audio-only artist channels
    elif "vevo" in chan or (a_tok and a_tok <= ct):
        src = 0.6
    elif any(n <= ct for n in names):
        src = 0.5
    elif "official audio" in vtitle:
        src = 0.4
    else:
        src = 0.0
    pop = min(1.0, math.log10((c.get("view_count") or 0) + 1) / 8)  # ~100M views = 1.0
    audio = 1.0 if re.search(r"\baudio\b", vtitle) else 0.0
    total = min(1.0, 0.45 * d + 0.25 * text + 0.15 * src + 0.15 * pop + 0.05 * audio)
    own = norm(title)
    if any(re.search(rf"\b{re.escape(w)}\b", vtitle) and not re.search(rf"\b{re.escape(w)}\b", own) for w in BAD_WORDS):
        total *= 0.5
    if re.search(r"\b(official video|music video|official music video)\b", vtitle):
        total *= 0.92                                               # videos often add intros/skits; prefer audio uploads
    return total


def describe(s: float, c: dict) -> str:
    return (f"{s:.2f}  {(c.get('title') or '')[:55]!r} | {c.get('channel') or c.get('uploader')} | "
            f"{c.get('duration')}s | {c.get('view_count')} views | {c['id']}")


# ---------- download ----------
def progress_hook():
    """Logs download progress at 25% steps, so a stalled download shows where it stopped."""
    last = {"bucket": -1}
    started = time.monotonic()

    def hook(d):
        if d["status"] == "downloading" and time.monotonic() - started > MAX_DOWNLOAD_S:
            raise RuntimeError(f"download still running after {MAX_DOWNLOAD_S}s, giving up")
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if d["status"] == "downloading" and total:
            pct = int(d["downloaded_bytes"] * 100 / total)
            if pct // 25 != last["bucket"]:
                last["bucket"] = pct // 25
                log.info("   downloading... %d%%", pct)
        elif d["status"] == "finished":
            log.info("   download finished, converting")
    return hook


def tag_file(path: Path, artist: str, title: str) -> None:
    f = MP4(path)
    if f.tags is None:
        f.add_tags()
    f["\xa9nam"], f["\xa9ART"] = [title], [artist]
    f.save()


def download_audio(video_id: str, artist: str, title: str) -> Path:
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=AUDIO_DIR, prefix=".wp-tmp-") as tmp:
        opts = ydl_opts(
            format="bestaudio[ext=m4a]/bestaudio/best", outtmpl=f"{tmp}/%(id)s.%(ext)s",
            noplaylist=True, retries=10, throttledratelimit=THROTTLE_MIN_BPS, progress_hooks=[progress_hook()],
            postprocessors=[{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}],
        )
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([f"https://www.youtube.com/watch?v={video_id}"])
        produced = Path(tmp) / f"{video_id}.m4a"
        if not produced.exists():
            raise RuntimeError("yt-dlp produced no .m4a file (is ffmpeg installed?)")
        tag_file(produced, artist, title)
        dest = AUDIO_DIR / f"{safe_name(artist)} - {safe_name(title)}.m4a"
        if dest.exists():
            dest = dest.with_name(f"{dest.stem} [{video_id}].m4a")
        shutil.move(str(produced), dest)
    return dest


# ---------- pipeline ----------
def fmt_duration(seconds: float) -> str:
    m, sec = divmod(int(round(seconds)), 60)
    h, m = divmod(m, 60)
    return f"{h}h {m}m {sec}s" if h else f"{m}m {sec}s" if m else f"{sec}s"


def process(conn: sqlite3.Connection, row: sqlite3.Row, args) -> bool:
    """Handle one song and end its log section with the result, the elapsed time and a separator line."""
    started = time.monotonic()
    ok = _process(conn, row, args)
    log.info("   result: %s in %s", "OK" if ok else "FAILED", fmt_duration(time.monotonic() - started))
    log.info("-" * 72)
    return ok


def _process(conn: sqlite3.Connection, row: sqlite3.Row, args) -> bool:
    artist, title = row["artist"], row["title"]
    log.info("[%s] %s - %s", row["id"], artist, title)
    known = parse_lengths(row["expected_durations"] or "")
    try:
        # The length lookup and the YouTube search don't depend on each other, so run them side by side.
        with ThreadPoolExecutor(max_workers=2) as ex:
            f_len = None if known else ex.submit(lookup_durations, artist, title)
            f_search = ex.submit(search_youtube, artist, title)
            known = known or f_len.result()
            candidates = f_search.result()
        rejected = set(filter(None, (row["rejected_ids"] or "").split(",")))  # videos ruled out by --redo
        candidates = [c for c in candidates if c["id"] not in rejected]
        if known and not args.dry_run:
            conn.execute("UPDATE songs SET expected_durations=?, expected_duration=? WHERE id=?",
                         (format_lengths(known), max(known, key=lambda x: x[1])[0], row["id"]))
            conn.commit()
        ranked = sorted(((score(c, artist, title, known), c) for c in candidates), key=lambda x: x[0], reverse=True)
        for s, c in ranked[:3]:
            log.info("   %s", describe(s, c))
        if not ranked or ranked[0][0] < args.min_confidence:
            raise NoMatch(f"no confident match (best {ranked[0][0]:.2f})" if ranked else "search returned no results")
        best_score, best = ranked[0]
        if args.dry_run:
            log.info("   dry run: would download %s", best["id"])
            return True
        path = download_audio(best["id"], artist, title)
        now = int(time.time())
        conn.execute(
            "UPDATE songs SET status='downloaded', local_path=?, video_id=?, confidence=?, "
            "attempts=attempts+1, last_attempt=?, last_error=NULL, downloaded_at=? WHERE id=?",
            (str(path.relative_to(AUDIO_DIR)), best["id"], best_score, now, now, row["id"]))
        conn.commit()
        log.info("   saved %s", path.name)
        return True
    except Exception as e:  # noqa: BLE001 - any failure is recorded and the run continues
        reason = " ".join(str(e).split())  # one line: yt-dlp messages can contain carriage returns
        log.error("   failed: %s", reason)
        log.debug("traceback", exc_info=True)
        if not args.dry_run:
            attempts = row["attempts"] + 1
            conn.execute(
                "UPDATE songs SET status=?, attempts=?, last_attempt=?, last_error=? WHERE id=?",
                ("failed" if attempts >= MAX_ATTEMPTS else "pending", attempts, int(time.time()), reason[:300], row["id"]))
            conn.commit()
        return False


def reset_song(conn: sqlite3.Connection, song_id: int) -> None:
    """Throw away a song's audio and remember which video was wrong, so a different one is chosen."""
    row = conn.execute("SELECT video_id, local_path, rejected_ids FROM songs WHERE id=?", (song_id,)).fetchone()
    if not row:
        sys.exit(f"No song with id {song_id}")
    if row["local_path"]:
        (AUDIO_DIR / row["local_path"]).unlink(missing_ok=True)
    rejected = ",".join(x for x in (row["rejected_ids"], row["video_id"]) if x)
    conn.execute(
        "UPDATE songs SET status='pending', local_path=NULL, video_id=NULL, confidence=NULL, attempts=0, "
        "last_attempt=NULL, last_error=NULL, downloaded_at=NULL, expected_durations=NULL, rejected_ids=? WHERE id=?",
        (rejected or None, song_id))
    conn.commit()


def start_run(conn: sqlite3.Connection, trigger: str) -> int:
    cur = conn.execute("INSERT INTO runs (trigger, started_at, status, pid) VALUES (?, ?, 'running', ?)",
                       (trigger, int(time.time()), os.getpid()))
    conn.commit()
    return cur.lastrowid


def acquire_lock():
    """Only one downloader at a time (a scheduled run must not overlap a manual one)."""
    lock = open(DATA_DIR / "downloader.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("Another downloader run is already in progress.")
    return lock


def clean_stale_temp_dirs() -> None:
    """Remove leftovers of a download that was killed mid-way."""
    for d in AUDIO_DIR.glob(".wp-tmp-*") if AUDIO_DIR.exists() else []:
        if d.is_dir() and time.time() - d.stat().st_mtime > 3600:
            shutil.rmtree(d, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int, default=25, help="max songs per run (default 25)")
    ap.add_argument("--song-id", type=int, help="process one song id, ignoring status and retry delay")
    ap.add_argument("--dry-run", action="store_true", help="search and score only; download nothing, change nothing")
    ap.add_argument("--retry-failed", action="store_true", help="re-queue songs marked 'failed'")
    ap.add_argument("--min-confidence", type=float, default=0.6, help="minimum match score to accept (default 0.6)")
    ap.add_argument("--log-file", type=Path, default=DATA_DIR / "downloader.log", help="log file (default data/downloader.log)")
    ap.add_argument("--verbose", action="store_true", help="also show yt-dlp's debug output (useful when reporting problems)")
    ap.add_argument("--force-ipv4", action="store_true", help="use IPv4 only (try this if downloads time out)")
    ap.add_argument("--redo", type=int, metavar="ID", help="delete this song's audio and download a different video for it (use when the wrong version was picked)")
    ap.add_argument("--trigger", default="manual", help=argparse.SUPPRESS)  # set by the server: scheduled/manual
    args = ap.parse_args()
    if args.redo and args.dry_run:
        ap.error("--redo cannot be combined with --dry-run")
    global VERBOSE, FORCE_IPV4
    VERBOSE, FORCE_IPV4 = args.verbose, args.force_ipv4
    setup_logging(args.log_file, args.verbose)
    log.info("yt-dlp version %s", yt_dlp.version.__version__)

    conn = connect()
    if not args.dry_run:
        lock = acquire_lock()  # noqa: F841 - held until the process exits
        clean_stale_temp_dirs()
        if args.redo:
            reset_song(conn, args.redo)
            args.song_id = args.redo
        if args.retry_failed:
            conn.execute("UPDATE songs SET status='pending', attempts=0, last_attempt=NULL WHERE status='failed'")
            conn.commit()
        verify_files(conn)
    if args.song_id:
        rows = conn.execute("SELECT * FROM songs WHERE id=?", (args.song_id,)).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM songs WHERE status='pending' AND (last_attempt IS NULL OR last_attempt < ?) "
            "ORDER BY first_seen LIMIT ?", (int(time.time()) - RETRY_DELAY_S, args.limit)).fetchall()
    log.info("%d song(s) to process", len(rows))
    run_started = time.monotonic()
    results = []
    run_id = None if args.dry_run else start_run(conn, args.trigger)  # shown on the dashboard
    try:
        for i, row in enumerate(rows):
            if run_id:
                conn.execute("UPDATE runs SET current_song=? WHERE id=?", (f"{row['artist']} - {row['title']}", run_id))
                conn.commit()
            results.append(process(conn, row, args))
            if run_id:
                conn.execute("UPDATE runs SET ok=?, failed=? WHERE id=?", (sum(results), len(results) - sum(results), run_id))
                conn.commit()
            if i < len(rows) - 1:
                time.sleep(2)  # be polite to the services we query
    finally:
        if run_id:
            conn.execute("UPDATE runs SET status=?, finished_at=?, current_song=NULL WHERE id=?",
                         ("finished" if len(results) == len(rows) else "crashed", int(time.time()), run_id))
            conn.commit()
    log.info("done: %d ok, %d failed in %s", sum(results), len(results) - sum(results), fmt_duration(time.monotonic() - run_started))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
