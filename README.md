# Whirlpool (work in progress)

Offline music library built from the songs your Pixel identifies with Now Playing.

**Pipeline:** Android app captures songs -> the server stores them in SQLite -> `downloader.py` (run on a schedule) finds the audio on YouTube and saves it locally.
Still to come: cloud sync.

## Layout
    server/     Python: server.py (scheduler + dashboard), receiver.py (phone API), downloader.py, tests
    android/    Kotlin capture app source (see below)
    server/data/   created at runtime (database, API token, audio); git-ignored

## Prerequisites (Ubuntu)
    sudo apt install python3-venv ffmpeg curl
    curl -fsSL https://deno.land/install.sh | sh      # JavaScript runtime that yt-dlp needs for YouTube

yt-dlp needs an external JavaScript runtime (Deno is the default it looks for) for reliable YouTube support, and ffmpeg to extract audio.
Keep yt-dlp current, since YouTube changes often: `pip install -U "yt-dlp[default]"`.

## Server (Python 3.10+)
    cd server
    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    python server.py

First run creates `data/whirlpool.db` and `data/token.txt` (the API token) in the directory you start it from.
Listens on `0.0.0.0:8787` (override with `WHIRLPOOL_HOST`, `WHIRLPOOL_PORT`, `WHIRLPOOL_DATA`).
Restrict port 8787 to your LAN with your firewall. Check songs: `sqlite3 data/whirlpool.db 'select * from songs'`.
Quick test (run from the same directory as the server):

    curl -X POST localhost:8787/api/songs -H "Authorization: Bearer $(cat data/token.txt)" \
      -H 'Content-Type: application/json' -d '{"songs":[{"title":"Test","artist":"Tester"}]}'

This adds a fake song to the database. Delete it afterwards, otherwise the downloader will try (and fail) to find it:

    sqlite3 data/whirlpool.db "DELETE FROM songs WHERE artist='Tester' AND title='Test';"

### Dashboard and scheduler
`python server.py` also runs the scheduler and the web dashboard at `http://<server-ip>:8787/` (same port as the phone API).
On first run a random dashboard password is printed once; change it on the Admin page or with `python server.py --set-password`.
Pages: **Status** (uptime, schedule, last run, song counts, error alerts), **Songs** (search/filter, retry or redo a song),
**Runs & log**, **Admin** (schedule, run now, re-queue failed songs, password). The schedule (default: every 60 minutes, 25 songs per run) is saved in the database.
Scheduled and manual runs start `downloader.py` as a separate process, so a crashed download cannot take the dashboard down.
The dashboard is plain HTTP; use it on a trusted network only. The built-in Flask server is fine for home use.

## Downloader
Run from the same directory as the receiver, with the virtual environment active:

    python downloader.py --dry-run          # search and score only; shows the top matches, changes nothing
    python downloader.py                    # download pending songs (up to 25 per run)

Options: `--limit N`, `--song-id ID`, `--retry-failed`, `--min-confidence 0.6`, `--log-file PATH`, `--verbose`, `--force-ipv4` (try it if downloads time out),
`--redo ID` (deletes that song's audio and downloads a *different* video for it; use it when the wrong version was picked).

**Logs and troubleshooting:** every run is also written to `data/downloader.log` (rotated automatically), including yt-dlp's own warnings and errors. Each song ends with a result line showing how long it took, followed by a separator line.
`--verbose` adds yt-dlp's full debug output; use it, and share the log file, when reporting a problem. A song's most recent failure reason is
stored in the database: `sqlite3 data/whirlpool.db "select id, artist, title, status, attempts, last_error from songs"`.
A failed song waits 6 hours before its next attempt; retry one immediately with `--song-id ID`.
Slow or throttled downloads (under about 15 KB/s) are dropped and restarted on a fresh connection, and a single download is abandoned after 10 minutes and retried on a later run.
Only one downloader runs at a time (`data/downloader.lock`).

**Sharing a log:** verbose logs contain YouTube media URLs that include your public IP address. Make a redacted copy before sharing it:

    sed -E 's/(ip=|ipbits=)[^& "]+/\1REDACTED/g' data/downloader.log > downloader-shared.log

then share `downloader-shared.log`. The log has no API token and no other personal data besides the song titles.
Audio goes to `data/audio/` (override with `WHIRLPOOL_AUDIO`) as tagged `.m4a` files.
For each pending song it looks up the expected length (MusicBrainz and iTunes together, keeping every common length so alternate versions still match) while searching YouTube, and scores results on
length match, title/channel match, source (YouTube "Topic" audio channels are preferred) and views. A song is accepted only above the
confidence threshold; otherwise it stays pending and is retried (after 6 hours, up to 3 attempts), then marked `failed` with the reason in `last_error`.
Tests: `pip install pytest && python -m pytest server`.

## Android app (Kotlin)
1. Android Studio -> New Project -> Empty Views Activity, package `com.whirlpool.capture`, min SDK 26.
2. Replace the manifest and add the four `.kt` files from `android/app/src/main/...`.
3. In `app/build.gradle(.kts)` add: `implementation("androidx.work:work-runtime-ktx:2.9.1")` and `implementation("androidx.core:core-ktx:1.13.1")`.
4. Install on the Pixel. If notification access is greyed out: Settings > Apps > Whirlpool Capture > menu (three dots) > **Allow restricted settings**, then grant access from the app.
5. On Android 17, allow **Local network access** (Nearby devices) when prompted, otherwise the app cannot reach a server on your home network.
6. Enter `http://<server-lan-ip>:8787` and the token, tap Save. Uploads only happen on Wi-Fi; songs queue until the server is reachable.
   The main screen shows the last capture, last upload result and any other notification sources seen.
