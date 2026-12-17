# Whirlpool TODO

Items we agreed to revisit later, plus ideas not yet decided. Move things between sections as we decide.

## Agreed to revisit
- **Download speed:** all speed testing so far was inside the VirtualBox VM. Re-test and tune on the real server once the initial app is complete.
- **Parallel downloads:** a pool of downloader subprocesses, each fetching its own song. Needs a way to claim a song so two workers never take the same one, a shared MusicBrainz rate limit, and per-worker locks instead of the single-run lock. Revisit at the end of the project.
- **Remote access for the phone:** currently home Wi-Fi only (songs queue on the phone until it is home). Revisit Tailscale once the rest of the app is complete.
- **Tests:** move test files out of the server folder into their own folder and increase coverage. Include an end-to-end entry that is verified to fail (no results, attempts counted, marked failed with the reason).
- **Dashboard first-run password:** the random password printed once in the terminal is clunky. Find a cleaner way to set the initial password.

## Not started (core requirement)
- **Cloud sync:** sync the audio library to a cloud service for streaming on the phone and, ideally, other devices. Needs a sync status on the dashboard.

## Ideas, not yet decided
- Commit the full Android Studio project (Gradle files) so a fresh clone builds.
- Email or push notifications for download errors.
- Keep partly downloaded files so a retry can resume instead of restarting at 0%.
- Delete songs from the dashboard.
- HTTPS and a production web server (the built-in Flask server is fine on a home network).
- Matching watch items: live TV performances scoring close to the right version, "(Remastered)" uploads beating the original, fan re-uploads that may disappear. `--redo ID` is the fix when a wrong version is picked.
- Phone app: a periodic safety-net upload retry for songs queued while the server was down.

## Settled (not revisiting)
- Audio format is .m4a only; no mp3 option.
- Python everywhere, asking first before any other language (Kotlin approved for the Android app; the dashboard uses HTML/CSS only, no JavaScript).
- yt-dlp for downloading, SQLite for the database.
- Dashboard, scheduler and phone API run in one process; downloads run as separate subprocesses.
