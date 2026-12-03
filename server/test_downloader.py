import pytest

import downloader
from downloader import safe_name, score


def cand(title, channel, duration, views=1_000_000):
    return {"title": title, "channel": channel, "duration": duration, "view_count": views, "id": "x"}


def test_topic_channel_with_exact_length_scores_high():
    assert score(cand("Dreams", "Fleetwood Mac - Topic", 257), "Fleetwood Mac", "Dreams", 257) >= 0.9


def test_live_version_is_rejected():
    assert score(cand("Dreams (Live 1980)", "Fleetwood Mac", 257), "Fleetwood Mac", "Dreams", 257) < 0.6


def test_wrong_length_music_video_is_rejected():
    assert score(cand("Fleetwood Mac - Dreams (Official Video)", "Fleetwood Mac", 300), "Fleetwood Mac", "Dreams", 257) < 0.6


def test_song_with_live_in_its_own_title_is_not_penalized():
    assert score(cand("Live Forever", "Oasis - Topic", 276), "Oasis", "Live Forever", 276) >= 0.9


def test_unknown_length_weak_match_is_rejected():
    assert score(cand("Dreams full album", "someuser", 3000, 500), "Fleetwood Mac", "Dreams", None) < 0.6


def test_safe_name():
    assert safe_name('AC/DC: "Back In Black"?') == "ACDC Back In Black"


def test_download_watchdog_gives_up(monkeypatch):
    monkeypatch.setattr(downloader, "MAX_DOWNLOAD_S", -1)
    hook = downloader.progress_hook()
    with pytest.raises(RuntimeError):
        hook({"status": "downloading", "downloaded_bytes": 1, "total_bytes": 100})


def test_collaboration_and_alternate_length_still_match():
    c = cand("Kendrick Lamar - luther (Official Audio)", "Kendrick Lamar", 178, 187_693_153)
    assert score(c, "Kendrick Lamar & SZA", "luther", [147, 177]) >= 0.8


def test_length_clusters_weight_agreement():
    assert downloader.length_clusters([82, 132, 147, 178, 311], [178, 178]) == [(82, 1), (132, 1), (147, 1), (178, 3), (311, 1)]


def test_lengths_roundtrip_and_old_format_is_ignored():
    clusters = [(178, 3), (311, 1)]
    assert downloader.parse_lengths(downloader.format_lengths(clusters)) == clusters
    assert downloader.parse_lengths("82,132,178") == []


def test_music_video_length_loses_to_audio_when_sources_agree():
    lengths = [(82, 1), (132, 1), (147, 1), (178, 3), (311, 1)]
    video = cand("Kendrick Lamar, SZA - luther", "Kendrick Lamar", 312, 70_745_408)
    audio = cand("Kendrick Lamar - luther (Official Audio)", "Kendrick Lamar", 178, 187_788_332)
    assert score(audio, "Kendrick Lamar & SZA", "luther", lengths) > score(video, "Kendrick Lamar & SZA", "luther", lengths) + 0.05


def test_second_downloader_run_is_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(downloader, "DATA_DIR", tmp_path)
    first = downloader.acquire_lock()
    with pytest.raises(SystemExit):
        downloader.acquire_lock()
    first.close()


def test_artist_names_and_credit_stripping():
    assert downloader.artist_names("Kendrick Lamar & SZA") == ["kendrick lamar", "sza"]
    assert downloader.strip_credit("luther (with SZA)") == "luther"
    assert downloader.strip_credit("Heads Will Roll (A-Trak Remix)") != "heads will roll"


def test_fmt_duration():
    assert downloader.fmt_duration(45) == "45s"
    assert downloader.fmt_duration(332) == "5m 32s"
    assert downloader.fmt_duration(3725) == "1h 2m 5s"
