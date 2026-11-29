"""'쿠폰 관리' 앱 서버 API 테스트 — APK 목록 등록 + 설정 백업(전 앱 공통 표준 7번)."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import config, db
from app.main import app


@pytest.fixture(autouse=True)
def isolate_coupon(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "MEDIA_DIR", tmp_path / "media")
    monkeypatch.setattr(config, "APK_DIR", tmp_path / "apks")
    monkeypatch.setattr(config, "MACRO_BACKUP_DIR", tmp_path / "macro_backups")
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(config, "API_KEY", "")
    monkeypatch.setattr(config, "CCTV_SETTINGS_BACKUP_DIR", tmp_path / "cctv_settings_backups")
    monkeypatch.setattr(config, "COUPON_SETTINGS_BACKUP_DIR", tmp_path / "coupon_settings_backups")
    db.init_db()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


APK_BYTES = b"PK\x03\x04" + b"0" * 64


def _upload(client: TestClient, version_code: int = 1, version_name: str = "1.0.0"):
    return client.post(
        "/api/apps/coupon/upload",
        files={"file": ("coupon.apk", APK_BYTES, "application/vnd.android.package-archive")},
        data={"version_code": version_code, "version_name": version_name, "release_notes": "첫 배포"},
    )


def test_coupon_is_listed_with_display_name(client: TestClient):
    assert _upload(client).status_code == 200
    listing = client.get("/api/apps").json()
    coupon = next(item for item in listing["apps"] if item["app_id"] == "coupon")
    assert coupon["display_name"] == "쿠폰 관리"
    assert coupon["description"]
    assert coupon["version_name"] == "1.0.0"

    latest = client.get("/api/apps/coupon/latest").json()
    assert latest["version_code"] == 1
    assert latest["download_url"].endswith("/api/apps/coupon/download")

    download = client.get("/api/apps/coupon/download")
    assert download.status_code == 200
    assert download.content == APK_BYTES
    assert download.headers["X-APK-SHA256"] == latest["sha256"]


def test_settings_backup_saves_separate_files_with_same_name(client: TestClient):
    empty = client.get("/api/apps/coupon/settings-backups").json()
    assert empty["ok"] is True
    assert empty["count"] == 0
    assert empty["app_id"] == "coupon"

    payload = {
        "name": "쿠폰 관리 2026-11-30 07:00:00",
        "device_name": "SM-S916N",
        "settings": {
            "server_url": "https://168.110.24.43.sslip.io",
            "reminder_enabled": True,
            "reminder_hour": 9,
            "reminder_minute": 0,
            "detect_enabled": False,
        },
    }
    first = client.post("/api/apps/coupon/settings-backups", json=payload)
    assert first.status_code == 200
    first_id = first.json()["backup"]["id"]
    assert first.json()["created"] is True

    # 같은 이름으로 또 저장해도 덮어쓰지 않고 새 ID 의 새 파일이 된다
    second = client.post("/api/apps/coupon/settings-backups", json=payload)
    assert second.status_code == 200
    second_id = second.json()["backup"]["id"]
    assert second_id != first_id

    listing = client.get("/api/apps/coupon/settings-backups").json()
    assert listing["count"] == 2

    detail = client.get(f"/api/apps/coupon/settings-backups/{first_id}").json()
    assert detail["backup"]["settings"]["reminder_hour"] == 9
    assert detail["backup"]["device_name"] == "SM-S916N"

    # 앱별 폴더가 따로 생긴다(다른 앱·기존 데이터와 분리)
    folder = config.COUPON_SETTINGS_BACKUP_DIR / "coupon"
    assert folder.is_dir()
    assert len(list(folder.glob("*.json"))) == 2

    deleted = client.delete(f"/api/apps/coupon/settings-backups/{first_id}")
    assert deleted.status_code == 200
    assert client.get(f"/api/apps/coupon/settings-backups/{first_id}").status_code == 404
    assert client.get("/api/apps/coupon/settings-backups").json()["count"] == 1


def test_settings_backup_rejects_bad_payload(client: TestClient):
    bad = client.post("/api/apps/coupon/settings-backups", json={"name": "x", "settings": "not-a-dict"})
    assert bad.status_code == 400
    missing = client.get("/api/apps/coupon/settings-backups/abcdef123456")
    assert missing.status_code == 404


def test_coupon_backup_dir_does_not_touch_cctv_dir(client: TestClient):
    client.post(
        "/api/apps/coupon/settings-backups",
        json={"name": "쿠폰", "device_name": "", "settings": {"a": 1}},
    )
    assert (config.COUPON_SETTINGS_BACKUP_DIR / "coupon").is_dir()
    assert not (config.CCTV_SETTINGS_BACKUP_DIR / "coupon").exists()
