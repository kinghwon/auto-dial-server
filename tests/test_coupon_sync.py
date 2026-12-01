"""'쿠폰 관리' 쿠폰·이미지 동기화 API 테스트(여러 기기 공동 관리, v1.0.1).

실행:  cd projects/auto-dial-server-repo && .venv/bin/python -m pytest tests/test_coupon_sync.py -v
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import config, db, sync
from app.main import app


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "DB_PATH", data_dir / "autodialer.db")
    monkeypatch.setattr(config, "MEDIA_DIR", data_dir / "media")
    monkeypatch.setattr(config, "APK_DIR", data_dir / "apks")
    monkeypatch.setattr(config, "MACRO_BACKUP_DIR", data_dir / "macro_backups")
    monkeypatch.setattr(config, "CCTV_CONFIG_PATH", data_dir / "cctv_config.json")
    monkeypatch.setattr(config, "CCTV_SETTINGS_BACKUP_DIR", data_dir / "cctv_settings_backups")
    monkeypatch.setattr(config, "COUPON_SETTINGS_BACKUP_DIR", data_dir / "coupon_settings_backups")
    monkeypatch.setattr(config, "COUPON_SYNC_DIR", data_dir / "coupon_sync")
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(config, "API_KEY", "")
    monkeypatch.setattr(config, "SYNC_API_KEY", "test-key")
    monkeypatch.setattr(config, "SYNC_SOURCE_URL", "")
    db.init_db()
    yield data_dir


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def coupon(coupon_id: str = "9f3c1a77b210aaaa", **overrides) -> dict:
    payload = {
        "id": coupon_id,
        "name": "스타벅스 아메리카노 T",
        "memo": "",
        "expiry": "2026-12-31",
        "status": "unused",
        "created_at": 1_790_000_000_000,
        "used_at": 0,
        "used_place": "",
        "used_memo": "",
        "barcode": "1234 5678 9012 3456",
        "source": "gallery",
        "updated_at": 1_790_000_000_000,
        "deleted": False,
        "device_name": "SM-S916N",
    }
    payload.update(overrides)
    return payload


def test_status_and_empty_list(client: TestClient):
    status = client.get("/api/coupon-sync/status").json()
    assert status["ok"] is True
    assert status["count"] == 0
    assert status["images"] == 0
    assert client.get("/api/coupon-sync/coupons").json()["count"] == 0


def test_sync_pushes_and_returns_changes(client: TestClient):
    response = client.post(
        "/api/coupon-sync/sync",
        json={"since": 0, "device_name": "SM-S916N", "push": [coupon()], "deletes": []},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["pushed"] == 1
    assert body["count"] == 1
    saved = body["coupons"][0]
    assert saved["id"] == "9f3c1a77b210aaaa"
    assert saved["name"] == "스타벅스 아메리카노 T"
    assert saved["expiry"] == "2026-12-31"
    # 바코드 번호는 숫자만 남겨 저장한다
    assert saved["barcode"] == "1234567890123456"
    assert body["server_time"] > 0

    # 다른 기기(빈 폰)가 받아 간다
    other = client.post("/api/coupon-sync/sync", json={"since": 0, "device_name": "TB371FC", "push": []}).json()
    assert other["count"] == 1
    assert other["coupons"][0]["barcode"] == "1234567890123456"


def test_since_returns_only_newer_changes(client: TestClient):
    first = client.post(
        "/api/coupon-sync/sync", json={"since": 0, "push": [coupon()], "deletes": []}
    ).json()
    baseline = first["server_time"]

    # 기준 시각보다 뒤에 바뀐 쿠폰만 내려온다
    later = coupon("aaaabbbbccccdddd", name="배스킨라빈스 파인트", updated_at=baseline + 5_000)
    client.post("/api/coupon-sync/sync", json={"since": 0, "push": [later], "deletes": []})

    changes = client.post("/api/coupon-sync/sync", json={"since": baseline, "push": []}).json()
    assert [item["id"] for item in changes["coupons"]] == ["aaaabbbbccccdddd"]


def test_newer_update_wins_and_older_is_ignored(client: TestClient):
    client.post("/api/coupon-sync/sync", json={"since": 0, "push": [coupon(updated_at=2000)], "deletes": []})
    newer = coupon(name="새 이름", updated_at=3000)
    body = client.post("/api/coupon-sync/sync", json={"since": 0, "push": [newer], "deletes": []}).json()
    assert body["count"] == 1
    assert body["coupons"][0]["name"] == "새 이름"

    # 더 오래된 기기 사본이 나중에 올라와도 최신 이름을 유지한다
    stale = coupon(name="옛 이름", updated_at=1500)
    body = client.post("/api/coupon-sync/sync", json={"since": 0, "push": [stale], "deletes": []}).json()
    assert body["pushed"] == 0
    assert body["coupons"][0]["name"] == "새 이름"


def test_delete_leaves_tombstone_for_other_devices(client: TestClient):
    client.post("/api/coupon-sync/sync", json={"since": 0, "push": [coupon()], "deletes": []})
    deleted = client.post(
        "/api/coupon-sync/sync",
        json={"since": 0, "push": [], "deletes": ["9f3c1a77b210aaaa"]},
    ).json()
    assert deleted["deleted"] == 1
    assert deleted["coupons"][0]["deleted"] is True

    status = client.get("/api/coupon-sync/status").json()
    assert status["count"] == 0
    assert status["deleted"] == 1

    # 삭제 표시는 목록에서 빠지게 할 수도 있다
    alive = client.get("/api/coupon-sync/coupons", params={"include_deleted": False}).json()
    assert alive["count"] == 0


def test_image_upload_and_download(client: TestClient):
    jpeg = b"\xff\xd8\xff\xe0" + b"0" * 2048 + b"\xff\xd9"
    client.post("/api/coupon-sync/sync", json={"since": 0, "push": [coupon()], "deletes": []})
    upload = client.put(
        "/api/coupon-sync/coupons/9f3c1a77b210aaaa/image",
        content=jpeg,
        headers={"Content-Type": "image/jpeg"},
    )
    assert upload.status_code == 200
    assert upload.json()["size_bytes"] == len(jpeg)

    detail = client.get("/api/coupon-sync/coupons/9f3c1a77b210aaaa").json()["coupon"]
    assert detail["has_image"] is True

    download = client.get("/api/coupon-sync/coupons/9f3c1a77b210aaaa/image")
    assert download.status_code == 200
    assert download.content == jpeg
    assert download.headers["content-type"] == "image/jpeg"

    # 삭제하면 사진도 함께 사라진다
    client.delete("/api/coupon-sync/coupons/9f3c1a77b210aaaa")
    assert client.get("/api/coupon-sync/coupons/9f3c1a77b210aaaa/image").status_code == 404


def test_bad_ids_and_empty_image_are_rejected(client: TestClient):
    bad = client.post(
        "/api/coupon-sync/sync",
        json={"since": 0, "push": [{"id": "../evil", "name": "x", "updated_at": 1}], "deletes": []},
    ).json()
    assert bad["rejected"] == 1
    assert bad["count"] == 0
    assert client.get("/api/coupon-sync/coupons/..%2Fevil").status_code in (400, 404)
    assert client.put("/api/coupon-sync/coupons/9f3c1a77b210aaaa/image", content=b"").status_code == 400


def test_export_and_restore_include_coupon_sync(client: TestClient, tmp_path, monkeypatch):
    """주 서버(`/api/sync/export`)에 쿠폰·사진이 담기고 예비 서버 사본에서도 읽힌다."""
    jpeg = b"\xff\xd8\xff\xe0" + b"1" * 1024 + b"\xff\xd9"
    client.post("/api/coupon-sync/sync", json={"since": 0, "push": [coupon()], "deletes": []})
    client.put(
        "/api/coupon-sync/coupons/9f3c1a77b210aaaa/image",
        content=jpeg,
        headers={"Content-Type": "image/jpeg"},
    )
    payload = sync.build_archive()
    assert payload

    # 예비 서버 사본(다른 DATA_DIR)으로 옮긴다
    fallback_dir = tmp_path / "fallback"
    fallback_dir.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", fallback_dir)
    monkeypatch.setattr(config, "DB_PATH", fallback_dir / "autodialer.db")
    monkeypatch.setattr(config, "COUPON_SYNC_DIR", fallback_dir / "coupon_sync")
    summary = sync.restore_archive(payload)
    assert summary["coupon_records"] == 1
    assert summary["coupon_images"] == 1

    record = client.get("/api/coupon-sync/coupons/9f3c1a77b210aaaa").json()["coupon"]
    assert record["name"] == "스타벅스 아메리카노 T"
    assert record["has_image"] is True
    assert client.get("/api/coupon-sync/coupons/9f3c1a77b210aaaa/image").content == jpeg


def test_coupon_sync_dir_is_separate_from_other_data(isolate):
    import json

    from app import coupon_sync

    coupon_sync.upsert_coupon(coupon())
    root = config.COUPON_SYNC_DIR
    assert (root / "coupons" / "9f3c1a77b210aaaa.json").is_file()
    assert not (config.COUPON_SETTINGS_BACKUP_DIR).exists()
    saved = json.loads((root / "coupons" / "9f3c1a77b210aaaa.json").read_text(encoding="utf-8"))
    assert saved["updated_at"] == 1_790_000_000_000
    assert saved["deleted"] is False


def test_trashed_state_is_stored_and_returned(client: TestClient):
    """v1.0.2 — 휴지통 시각(trashed_at)이 여러 기기 사이에 그대로 오간다."""
    trashed = coupon(trashed_at=1_790_400_000_000, updated_at=1_790_400_000_000)
    body = client.post(
        "/api/coupon-sync/sync", json={"since": 0, "push": [trashed], "deletes": []}
    ).json()
    assert body["coupons"][0]["trashed_at"] == 1_790_400_000_000

    # 다른 기기가 받아 간다(휴지통 상태 그대로)
    other = client.post("/api/coupon-sync/sync", json={"since": 0, "push": []}).json()
    assert other["coupons"][0]["trashed_at"] == 1_790_400_000_000

    status = client.get("/api/coupon-sync/status").json()
    assert status["count"] == 1
    assert status["trashed"] == 1


def test_old_payload_without_trashed_at_defaults_to_zero(client: TestClient):
    """예전 앱이 보낸 본문(trashed_at 없음)은 휴지통 아님(0)으로 읽는다 — 하위 호환."""
    body = client.post(
        "/api/coupon-sync/sync", json={"since": 0, "push": [coupon()], "deletes": []}
    ).json()
    assert body["coupons"][0]["trashed_at"] == 0
