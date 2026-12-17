import pytest

import downloader
import server

PW = "correct horse battery"


@pytest.fixture(scope="module")
def client():
    app = server.create_app()
    server.set_password(PW)
    return app.test_client()


def login(client, pw=PW):
    with client.session_transaction() as s:
        s["csrf"] = "tok"
    return client.post("/login", data={"password": pw, "csrf": "tok"})


def post(client, url, **data):
    with client.session_transaction() as s:
        s["csrf"] = "tok"
    return client.post(url, data={"csrf": "tok", **data})


def test_dashboard_requires_login(client):
    r = client.get("/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_wrong_password_rejected_right_one_accepted(client):
    assert login(client, "nope").status_code == 200  # login page shown again
    assert login(client).status_code == 302
    assert client.get("/").status_code == 200


def test_post_without_csrf_token_is_rejected(client):
    login(client)
    assert client.post("/admin/run-now").status_code == 400


def test_schedule_validation_and_save(client):
    login(client)
    post(client, "/admin/schedule", interval_min="2", limit="10")  # below the 5 minute minimum
    assert server.get_settings()["interval_min"] != "2"
    post(client, "/admin/schedule", interval_min="30", limit="10", enabled="1")
    s = server.get_settings()
    assert (s["interval_min"], s["limit"], s["enabled"]) == ("30", "10", "1")
    assert server.scheduler.get_job(server.JOB_ID) is not None


def test_phone_api_songs_show_in_dashboard_and_retry_failed_works(client):
    token = (downloader.DATA_DIR / "token.txt").read_text().strip()
    r = client.post("/api/songs", json={"songs": [{"title": "Dreams", "artist": "Fleetwood Mac"}]},
                    headers={"Authorization": f"Bearer {token}"})
    assert r.get_json()["added"] == 1
    login(client)
    assert b"Dreams" in client.get("/songs").data
    c = server.conn()
    c.execute("UPDATE songs SET status='failed', attempts=3")
    c.commit()
    post(client, "/admin/retry-failed")
    assert c.execute("SELECT status FROM songs").fetchone()[0] == "pending"
    c.close()


def test_human_size():
    assert server.human_size(512) == "512 B"
    assert server.human_size(1536) == "1.5 KB"
    assert server.human_size(3 * 1024**3) == "3.0 GB"


def test_status_page_shows_library_size_and_path(client):
    downloader.AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    (downloader.AUDIO_DIR / "a.m4a").write_bytes(b"x" * 2048)
    login(client)
    html = client.get("/").data.decode()
    assert "2.0 KB" in html and str(downloader.AUDIO_DIR.resolve()) in html
