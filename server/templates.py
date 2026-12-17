"""HTML templates for the dashboard (plain HTML and CSS, no JavaScript)."""
TEMPLATES = {
"base.html": """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
{% if refresh %}<meta http-equiv="refresh" content="{{ refresh }}">{% endif %}<title>Whirlpool</title>
<style>body{font:15px system-ui,sans-serif;margin:0;background:#f4f4f6;color:#1d1d1f}nav{background:#1d1d1f;padding:10px 16px;display:flex;gap:16px;align-items:center}
nav a{color:#fff;text-decoration:none}nav form{margin:0 0 0 auto}main{max-width:1100px;margin:16px auto;padding:0 16px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}.card,.alert{background:#fff;border-radius:8px;padding:12px 16px;margin-bottom:12px}
.alert{background:#fff0f0;border:1px solid #e5a0a0}.msg{background:#e8f3ff;padding:8px 12px;border-radius:6px}
table{width:100%;border-collapse:collapse;background:#fff}td,th{padding:6px 8px;border-bottom:1px solid #eee;text-align:left;vertical-align:top;font-size:14px}
form.inline{display:inline;margin:0}button,input,select{font:inherit;padding:5px 9px}pre{background:#111;color:#ddd;padding:10px;overflow:auto;max-height:420px;font-size:12px}
.bad{color:#b00020}.ok{color:#1a7f37}.muted{color:#6e6e73;font-size:13px;word-break:break-all}.big{font-size:2em;font-weight:600;margin:.1em 0}</style></head><body>
<nav><b style="color:#fff">Whirlpool</b>{% if session.user %}<a href="/">Status</a><a href="/songs">Songs</a><a href="/runs">Runs &amp; log</a><a href="/admin">Admin</a>
<form method="post" action="/logout"><input type="hidden" name="csrf" value="{{ csrf }}"><button>Log out</button></form>{% endif %}</nav>
<main>{% for m in get_flashed_messages() %}<p class="msg">{{ m }}</p>{% endfor %}{% block body %}{% endblock %}</main></body></html>""",

"login.html": """{% extends "base.html" %}{% block body %}<div class="card" style="max-width:340px;margin:40px auto"><h3>Log in</h3>
<form method="post"><input type="hidden" name="csrf" value="{{ csrf }}"><p><input type="password" name="password" placeholder="Password" autofocus required style="width:100%;box-sizing:border-box"></p><button>Log in</button></form></div>{% endblock %}""",

"status.html": """{% extends "base.html" %}{% block body %}
{% if stats.failed or problems or (last and last.status == 'crashed') %}<div class="alert"><b>Needs attention:</b>
{% if stats.failed %} {{ stats.failed }} song(s) failed for good.{% endif %}{% if last and last.status == 'crashed' %} The last run crashed.{% endif %}
{% if problems %}<table>{% for p in problems %}<tr><td>#{{ p.id }} {{ p.artist }} - {{ p.title }}</td><td>{{ p.status }}, {{ p.attempts }} attempt(s)</td><td class="bad">{{ p.last_error }}</td></tr>{% endfor %}</table>{% endif %}</div>{% endif %}
<div class="grid">
<div class="card"><h3>Audio library size</h3><p class="big">{{ lib.bytes|size }}</p><p>{{ lib.files }} files</p><p class="muted">{{ lib.path }}</p></div>
<div class="card"><h3>Library</h3><p><b>{{ stats.total }}</b> songs: {{ stats.downloaded }} downloaded, {{ stats.pending }} pending, {{ stats.failed }} failed</p><p>Added: {{ stats.day }} in 24 h, {{ stats.week }} in 7 days</p></div>
<div class="card"><h3>Server</h3><p>Uptime: {{ uptime|dur }}</p></div>
<div class="card"><h3>Schedule</h3>{% if settings.enabled == '1' %}<p class="ok">On: every {{ settings.interval_min }} min, up to {{ settings.limit }} songs</p>
<p>Next run: {{ next_run.strftime('%Y-%m-%d %H:%M') if next_run else 'soon' }}</p>{% else %}<p class="bad">Paused</p>{% endif %}</div>
<div class="card"><h3>Downloads</h3>{% if active %}<p class="ok">Running ({{ active.trigger }}): {{ active.current_song or 'starting' }}</p><p>{{ active.ok }} ok, {{ active.failed }} failed so far</p>
{% elif last %}<p>Last run {{ last.started_at|ts }} ({{ last.trigger }}): <b class="{{ 'ok' if last.status == 'finished' else 'bad' }}">{{ last.status }}</b>, {{ last.ok }} ok, {{ last.failed }} failed</p>
{% else %}<p>No runs yet.</p>{% endif %}</div></div>{% endblock %}""",

"songs.html": """{% extends "base.html" %}{% block body %}
<form method="get" class="card"><input name="q" value="{{ q }}" placeholder="Search artist or title"> <select name="status">
{% for s in ['all','pending','downloaded','failed'] %}<option {{ 'selected' if s == status }}>{{ s }}</option>{% endfor %}</select> <button>Filter</button> <span>{{ total }} songs</span></form>
<table><tr><th>#</th><th>Artist</th><th>Title</th><th>Status</th><th>Plays</th><th>First seen</th><th>Match</th><th>Last error</th><th></th></tr>
{% for r in rows %}<tr><td>{{ r.id }}</td><td>{{ r.artist }}</td><td>{{ r.title }}</td><td class="{{ 'ok' if r.status == 'downloaded' else 'bad' if r.status == 'failed' }}">{{ r.status }}</td><td>{{ r.play_count }}</td><td>{{ r.first_seen|ts }}</td>
<td>{% if r.video_id %}<a href="https://www.youtube.com/watch?v={{ r.video_id }}" target="_blank" rel="noopener noreferrer">{{ '%.2f' % r.confidence }}</a>{% endif %}</td><td class="bad">{{ (r.last_error or '')[:90] }}</td>
<td>{% if r.status != 'downloaded' %}<form class="inline" method="post" action="/songs/{{ r.id }}/retry"><input type="hidden" name="csrf" value="{{ csrf }}"><button>Retry</button></form>
{% else %}<form class="inline" method="post" action="/songs/{{ r.id }}/redo"><input type="hidden" name="csrf" value="{{ csrf }}"><button title="Delete the audio and pick a different video">Redo</button></form>{% endif %}</td></tr>{% endfor %}</table>
<p>{% if page > 1 %}<a href="?q={{ q|urlencode }}&status={{ status }}&page={{ page - 1 }}">&larr; Newer</a>{% endif %} Page {{ page }} of {{ pages }}
{% if page < pages %}<a href="?q={{ q|urlencode }}&status={{ status }}&page={{ page + 1 }}">Older &rarr;</a>{% endif %}</p>{% endblock %}""",

"runs.html": """{% extends "base.html" %}{% block body %}<h3>Recent runs</h3>
<table><tr><th>#</th><th>Started</th><th>Trigger</th><th>Status</th><th>OK</th><th>Failed</th><th>Took</th></tr>
{% for r in rows %}<tr><td>{{ r.id }}</td><td>{{ r.started_at|ts }}</td><td>{{ r.trigger }}</td><td class="{{ 'ok' if r.status == 'finished' else 'bad' if r.status == 'crashed' }}">{{ r.status }}</td><td>{{ r.ok }}</td><td>{{ r.failed }}</td>
<td>{{ (r.finished_at - r.started_at)|dur if r.finished_at else '' }}</td></tr>{% endfor %}</table>
<h3>Downloader log (last 200 lines)</h3><pre>{{ log }}</pre>{% endblock %}""",

"admin.html": """{% extends "base.html" %}{% block body %}<div class="grid">
<div class="card"><h3>Schedule</h3><form method="post" action="/admin/schedule"><input type="hidden" name="csrf" value="{{ csrf }}">
<p><label><input type="checkbox" name="enabled" {{ 'checked' if s.enabled == '1' }}> Run automatically</label></p>
<p>Every <input name="interval_min" value="{{ s.interval_min }}" size="4"> minutes (5-1440)</p><p>Up to <input name="limit" value="{{ s.limit }}" size="4"> songs per run (1-200)</p><button>Save</button></form></div>
<div class="card"><h3>Actions</h3>{% if running %}<p>A download run is in progress.</p>{% endif %}
<form method="post" action="/admin/run-now"><input type="hidden" name="csrf" value="{{ csrf }}"><button>Run downloads now</button></form><p></p>
<form method="post" action="/admin/retry-failed"><input type="hidden" name="csrf" value="{{ csrf }}"><button>Re-queue all failed songs</button></form></div>
<div class="card"><h3>Change password</h3><form method="post" action="/admin/password"><input type="hidden" name="csrf" value="{{ csrf }}">
<p><input type="password" name="current" placeholder="Current password" required></p><p><input type="password" name="new" placeholder="New password (10+ characters)" required></p><button>Change</button></form></div></div>{% endblock %}""",
}
