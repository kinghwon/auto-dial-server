"""부재중 전화 텔레그램 알림(v1.4.0) 서버 검증.

실행:  cd server && ../.venv/bin/python -m pytest -v tests/test_missed_call.py
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import config, db, telegram_client
from app.main import app


@pytest.fixture(autouse=True)
def isolate_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "MEDIA_DIR", tmp_path / "media")
    monkeypatch.setattr(config, "APK_DIR", tmp_path / "apks")
    monkeypatch.setattr(config, "MACRO_BACKUP_DIR", tmp_path / "macro_backups")
    monkeypatch.setattr(config, "AUTO_DIALER_SETTINGS_BACKUP_DIR", tmp_path / "auto_dialer_settings_backups")
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(config, "API_KEY", "")
    db.init_db()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def _capture_telegram(monkeypatch) -> list[dict]:
    """텔레그램으로 나간 메시지를 모은다(실제 전송하지 않는다)."""
    sent: list[dict] = []

    def fake_send(token, chat_id, text, timeout=10.0):
        sent.append({"token": token, "chat_id": chat_id, "text": text})
        return True, None

    monkeypatch.setattr(telegram_client, "send_message", fake_send)
    return sent


def _prepare_telegram(client: TestClient) -> None:
    response = client.post(
        "/api/settings/telegram",
        json={"bot_token": "123456789:AA-test-token", "chat_id": "8758944420"},
    )
    assert response.status_code == 200, response.text


def _register_device(client: TestClient, phone: str = "010-5656-3939", name: str = "5656 갤23+") -> None:
    response = client.post(
        "/api/devices",
        json={
            "device_id": phone,
            "name": name,
            "model": "SM-S916N",
            "android_version": "14",
            "app_version": "1.4.0",
            "phone_number": phone,
        },
    )
    assert response.status_code == 200, response.text


def _missed_payload(**overrides) -> dict:
    payload = {
        "device_id": "010-5656-3939",
        "caller_number": "010-1111-2222",
        "caller_name": "",
        "ring_seconds": 24,
        "receiver_number": "010-5656-3939",
        "ringing_ts": 1765591200000,  # 2025-12-13 11:00:00 (서울)
    }
    payload.update(overrides)
    return payload


# --------------------------------------------------------------------------
# 1. 메시지 형식
# --------------------------------------------------------------------------
def test_format_missed_call_has_all_lines():
    text = telegram_client.format_missed_call(
        device_id="010-5656-3939",
        device_name="5656 갤23+",
        receiver_number="010-5656-3939",
        caller_number="010-1111-2222",
        caller_name="김철수",
        ringing_at="2026-12-13T09:08:04+09:00",
        ring_seconds=24,
    )
    lines = text.split("\n")
    assert lines[0] == "📞 [부재중 전화] 5656 갤23+ (010-5656-3939)"
    assert lines[1] == "• 발신번호: 010-1111-2222 (김철수)"
    assert lines[2] == "• 시각: 2026-12-13 09:08:04"
    assert lines[3] == "• 상태: 벨 울림 미응답 (약 24초)"


def test_format_missed_call_without_name_uses_number_only():
    text = telegram_client.format_missed_call(
        device_id="010-5656-3939",
        device_name="5656 갤23+",
        receiver_number="010-5656-3939",
        caller_number="02-123-4567",
        caller_name="",
        ringing_at="2026-12-13T09:08:04+09:00",
        ring_seconds=0,
    )
    assert "• 발신번호: 02-123-4567" in text
    assert "• 상태: 벨 울림 미응답" in text
    assert "약" not in text.split("• 상태:")[1]


# --------------------------------------------------------------------------
# 2. 저장 + 텔레그램 전달
# --------------------------------------------------------------------------
def test_missed_call_saved_and_forwarded(client, monkeypatch):
    _prepare_telegram(client)
    sent = _capture_telegram(monkeypatch)
    _register_device(client)

    response = client.post("/api/devices/missed-call", json=_missed_payload())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["duplicate"] is False
    assert body["missed"]["caller_number"] == "010-1111-2222"
    assert body["missed"]["ring_seconds"] == 24

    assert len(sent) == 1
    text = sent[0]["text"]
    assert text.startswith("📞 [부재중 전화] 5656 갤23+ (010-5656-3939)")
    assert "• 발신번호: 010-1111-2222" in text
    assert "• 시각: 2025-12-13 11:00:00" in text  # epoch millis → 서울 시각
    assert "• 상태: 벨 울림 미응답 (약 24초)" in text

    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM missed_calls WHERE id = ?", (body["id"],)).fetchone()
    finally:
        conn.close()
    assert row is not None
    assert row["device_id"] == "010-5656-3939"
    assert row["receiver_number"] == "010-5656-3939"
    assert row["telegram_status"] == "sent"


def test_missed_call_duplicate_within_a_minute_is_one_row(client, monkeypatch):
    _prepare_telegram(client)
    sent = _capture_telegram(monkeypatch)
    _register_device(client)

    first = client.post("/api/devices/missed-call", json=_missed_payload()).json()
    second = client.post("/api/devices/missed-call", json=_missed_payload()).json()
    assert first["id"] == second["id"]
    assert second["duplicate"] is True
    assert len(sent) == 1

    conn = db.connect()
    try:
        count = conn.execute("SELECT COUNT(*) AS n FROM missed_calls").fetchone()["n"]
    finally:
        conn.close()
    assert count == 1


def test_missed_call_skipped_when_disabled(client, monkeypatch):
    _prepare_telegram(client)
    sent = _capture_telegram(monkeypatch)
    _register_device(client)

    saved = client.post("/api/settings/remote", json={"missed_call_forward_enabled": False})
    assert saved.status_code == 200
    assert saved.json()["remote"]["missed_call_forward_enabled"] is False

    response = client.post("/api/devices/missed-call", json=_missed_payload())
    assert response.status_code == 200
    assert response.json()["telegram_status"] == "skipped"
    assert sent == []


def test_missed_call_skipped_when_telegram_missing(client, monkeypatch):
    sent = _capture_telegram(monkeypatch)
    _register_device(client)

    response = client.post("/api/devices/missed-call", json=_missed_payload())
    assert response.status_code == 200
    assert response.json()["telegram_status"] == "skipped"
    assert sent == []


def test_missed_call_list_and_device_filter(client, monkeypatch):
    _prepare_telegram(client)
    _capture_telegram(monkeypatch)
    _register_device(client)
    _register_device(client, phone="010-2222-3333", name="보조폰")

    client.post("/api/devices/missed-call", json=_missed_payload())
    client.post(
        "/api/devices/missed-call",
        json=_missed_payload(
            device_id="010-2222-3333",
            caller_number="02-999-0000",
            receiver_number="010-2222-3333",
            ring_seconds=7,
        ),
    )

    listing = client.get("/api/devices/missed-calls")
    assert listing.status_code == 200
    body = listing.json()
    assert body["count"] == 2
    assert body["missed_calls"][0]["caller_number"] == "02-999-0000"

    filtered = client.get("/api/devices/missed-calls", params={"device_id": "010-2222-3333"}).json()
    assert filtered["count"] == 1
    assert filtered["missed_calls"][0]["receiver_number"] == "010-2222-3333"


def test_remote_config_includes_missed_call_default_on(client):
    _register_device(client)
    _prepare_telegram(client)
    client.post("/api/devices", json={"device_id": "010-5656-3939", "name": "5656 갤23+"})
    poll = client.get("/api/tasks/poll", params={"device_id": "010-5656-3939"}).json()
    assert poll["config"]["missed_call_forward_enabled"] is True
    settings = client.get("/api/settings").json()
    assert settings["telegram"]["missed_call_forward_enabled"] is True
    assert settings["remote"]["missed_call_forward_enabled"] is True


# --------------------------------------------------------------------------
# 3. 자동 발신 앱 설정 백업 (공통 표준 7번)
# --------------------------------------------------------------------------
def test_auto_dialer_settings_backups_roundtrip(client):
    saved = client.post(
        "/api/apps/auto-dialer/settings-backups",
        json={
            "name": "폰 설정 2026-12-13 09:08:04",
            "device_name": "5656 갤23+",
            "settings": {"server_url": "https://168.110.24.43.sslip.io", "device_name": "5656 갤23+"},
        },
    )
    assert saved.status_code == 200, saved.text
    meta = saved.json()["backup"]
    assert meta["keys"] == 2

    listed = client.get("/api/apps/auto-dialer/settings-backups").json()
    assert listed["count"] == 1
    assert listed["backups"][0]["id"] == meta["id"]

    detail = client.get(f"/api/apps/auto-dialer/settings-backups/{meta['id']}").json()
    assert detail["backup"]["settings"]["device_name"] == "5656 갤23+"

    deleted = client.delete(f"/api/apps/auto-dialer/settings-backups/{meta['id']}")
    assert deleted.status_code == 200
    assert client.get("/api/apps/auto-dialer/settings-backups").json()["count"] == 0
