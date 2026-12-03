"""전 앱 공용 로그 저장소(`/api/apps/<app_id>/logs`) 테스트."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import app_logs, cctv, config, db
from app.main import app


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "MEDIA_DIR", tmp_path / "media")
    monkeypatch.setattr(config, "APK_DIR", tmp_path / "apks")
    monkeypatch.setattr(config, "MACRO_BACKUP_DIR", tmp_path / "macro_backups")
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(config, "API_KEY", "")
    monkeypatch.setattr(config, "CCTV_CONFIG_PATH", tmp_path / "cctv_config.json")
    monkeypatch.setattr(config, "APP_LOG_DIR", tmp_path / "app_logs")
    monkeypatch.setattr(config, "CCTV_SETTINGS_BACKUP_DIR", tmp_path / "cctv_settings_backups")
    cctv.reset_state()
    app_logs.reset_state()
    db.init_db()
    yield
    cctv.reset_state()
    app_logs.reset_state()


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def _viewer_headers(client: TestClient) -> None:
    cctv.load_config()
    cctv.set_viewer_password("test-pass-1234")
    response = client.post("/cctv/login", json={"username": "admin", "password": "test-pass-1234"})
    assert response.status_code == 200, response.text


def test_post_saves_per_device_file(client):
    response = client.post("/api/apps/cctv/logs", json={
        "device_id": "abc123",
        "device_name": "LENOVO TB371FC",
        "app_version": "1.0.15",
        "logs": ["첫 줄", "두 번째 줄"],
        "source": "camera-open",
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["app_id"] == "cctv"
    assert body["device"] == "abc123"
    assert body["received"] == 2
    assert body["stored"] == 2

    path = config.APP_LOG_DIR / "cctv" / "abc123.log"
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert "첫 줄" in text and "두 번째 줄" in text
    assert "1.0.15" in text


def test_accepts_plain_text_and_list_body(client):
    response = client.post("/api/apps/auto-touch/logs", json=["한 줄\n두 줄"])
    assert response.status_code == 200
    assert response.json()["received"] == 1
    response = client.post("/api/apps/coupon/logs", json={
        "device_name": "갤럭시 S23+",
        "logs": "가\n나\n다",
    })
    body = response.json()
    assert body["received"] == 3
    assert body["device"] == "갤럭시-s23"


def test_bad_app_id_and_body_are_rejected(client):
    assert client.post("/api/apps/..%2F..%2Fetc/logs", json={"logs": ["x"]}).status_code in (400, 404)
    assert client.post("/api/apps/Bad Id/logs", json={"logs": ["x"]}).status_code == 400
    assert client.post("/api/apps/cctv/logs", json={"logs": 3}).status_code == 400
    assert client.post("/api/apps/cctv/logs", content=b"not json",
                       headers={"Content-Type": "application/json"}).status_code == 400


def test_keeps_only_recent_entries_and_bytes(client):
    lines = ["줄 {}".format(i) for i in range(700)]
    first = client.post("/api/apps/cctv/logs", json={"device_id": "pad", "logs": lines})
    assert first.status_code == 200
    assert first.json()["stored"] <= app_logs.LOG_MAX_ENTRIES
    assert first.json()["received"] == app_logs.LOG_MAX_LINES_PER_POST
    # 여러 번에 나눠 보내도(각 100줄) 최근 것만 남는다
    for start in range(0, len(lines), 100):
        client.post("/api/apps/cctv/logs", json={"device_id": "pad", "logs": lines[start:start + 100]})
    stored = app_logs.read("cctv", "pad", 500)
    assert 1 <= stored["count"] <= app_logs.LOG_MAX_ENTRIES
    assert stored["logs"][-1]["line"] == lines[-1]
    assert "줄 0" not in [item["line"] for item in stored["logs"]]
    text = (config.APP_LOG_DIR / "cctv" / "pad.log").read_text(encoding="utf-8")
    assert len(text.encode("utf-8")) <= app_logs.LOG_MAX_BYTES + 60 * app_logs.LOG_MAX_ENTRIES


def test_get_needs_viewer_login_and_lists_devices(client):
    client.post("/api/apps/cctv/logs", json={"device_id": "a", "device_name": "폰", "logs": ["x"]})
    assert client.get("/api/apps/cctv/logs").status_code == 401
    _viewer_headers(client)
    body = client.get("/api/apps/cctv/logs").json()
    assert body["ok"] is True
    assert body["devices"][0]["device"] == "a"
    assert body["devices"][0]["entries"] == 1
    detail = client.get("/api/apps/cctv/logs?device=a").json()
    assert detail["count"] == 1
    assert detail["logs"][0]["line"] == "x"
    text = client.get("/api/apps/cctv/logs?device=a&format=text").text
    assert "x" in text and "[20" in text


def test_get_api_key_when_configured(client, monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "secret-key")
    client.post("/api/apps/coupon/logs", json={"device_id": "a", "logs": ["x"]})
    assert client.get("/api/apps/coupon/logs").status_code == 401
    body = client.get("/api/apps/coupon/logs", headers={"X-API-Key": "secret-key"}).json()
    assert body["devices"][0]["device"] == "a"


def test_missing_device_is_404(client):
    _viewer_headers(client)
    assert client.get("/api/apps/cctv/logs?device=nope").status_code == 404


def test_logs_survive_restart_by_reading_files(client):
    client.post("/api/apps/cctv/logs", json={
        "device_id": "pad", "device_name": "TB371FC", "app_version": "1.0.15",
        "logs": ["서버 다시 켜도 남는 줄"],
    })
    app_logs.reset_state()   # 서버를 다시 켠 것과 같은 상태(파일은 그대로)
    _viewer_headers(client)
    detail = client.get("/api/apps/cctv/logs?device=pad").json()
    assert detail["count"] == 1
    assert detail["logs"][0]["line"] == "서버 다시 켜도 남는 줄"
    assert detail["device_name"] == "" or detail["device_name"] is None


def test_camera_token_endpoints_store_into_common_logs(client):
    cctv.load_config()
    token = json.loads(config.CCTV_CONFIG_PATH.read_text(encoding="utf-8"))["camera_token"]
    headers = {"X-CCTV-Token": token}
    for path in ("/api/cctv/logs", "/api/cctv/camera/logs"):
        response = client.post(path, json={
            "device_id": "pad",
            "device_name": "TB371FC",
            "app_version": "1.0.14",
            "logs": ["old 경로 {}".format(path)],
        }, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["received"] == 1
    stored = app_logs.read("cctv", "pad", 10)
    assert stored["count"] == 2
    # 뷰어 로그(/api/cctv/logs)도 같은 줄을 메모리에서 보여 준다
    _viewer_headers(client)
    body = client.get("/api/cctv/logs").json()
    assert body["count"] == 2
    assert body["stored_devices"][0]["device"] == "pad"


def test_device_count_is_capped(client, monkeypatch):
    monkeypatch.setattr(app_logs, "LOG_MAX_DEVICES_PER_APP", 3)
    for i in range(5):
        client.post("/api/apps/cctv/logs", json={"device_id": "d{}".format(i), "logs": ["x"]})
    assert len(app_logs.list_devices("cctv")) == 3
    remaining = sorted(p.name for p in (config.APP_LOG_DIR / "cctv").glob("*.log"))
    assert remaining == ["d2.log", "d3.log", "d4.log"]


def test_render_and_summary_are_readable():
    entries = [
        {"at": "2026-12-04 07:00:00", "app_version": "1.0.15", "line": "첫 줄\n\tat x"},
        {"at": "2026-12-04 07:00:01", "app_version": "", "line": "둘째"},
    ]
    text = app_logs.render_text(entries)
    assert "[2026-12-04 07:00:00] (1.0.15) 첫 줄" in text
    assert "둘째" in text
    raw = app_logs.render(entries)
    assert raw.count(app_logs.RECORD_SEP) == 3
