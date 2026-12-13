"""수/발신 문자 구분과 부재중 전화 발신번호 하이픈 표기 검증.

실행:  cd server && .venv/bin/python -m pytest -v tests/test_sms_direction.py

· 부재중 전화 발신번호는 `01012345678` → `010-1234-5678` 처럼 하이픈을 넣어 저장하고
  텔레그램 메시지에도 그 표기로 나간다.
· 부재중 전화 알림은 텔레그램 본문 그대로 `sms_inbox` 에 `direction='outbound'` 로 남아
  웹의 `수/발신 문자` 탭에서 받은 문자처럼 보인다(기존 문자는 `inbound`).
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import config, db, telegram_client
from app.main import app
from app.phoneutil import format_phone, normalize_phone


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
# 1. 전화번호 하이픈 표기
# --------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("01012345678", "010-1234-5678"),
        ("010 1234 5678", "010-1234-5678"),
        ("+821012345678", "010-1234-5678"),
        ("010-1234-5678", "010-1234-5678"),  # 이미 하이픈이 있어도 그대로
        ("0212345678", "02-1234-5678"),
        ("021234567", "02-123-4567"),
        ("0311234567", "031-123-4567"),
        ("03112345678", "031-1234-5678"),
        ("07012345678", "070-1234-5678"),
        ("15881234", "1588-1234"),
        ("16701234", "1670-1234"),
    ],
)
def test_format_phone_adds_hyphens(raw, expected):
    assert format_phone(raw) == expected
    # 두 번 적용해도(이미 하이픈이 붙은 값) 결과가 같다.
    assert format_phone(expected) == expected


def test_format_phone_keeps_unreadable_values():
    assert format_phone("") == ""
    assert format_phone(None) == ""
    assert format_phone("  발신번호 표시제한 ") == "발신번호 표시제한"
    assert normalize_phone("발신번호 표시제한") == ""


# --------------------------------------------------------------------------
# 2. 부재중 전화 발신번호 · 발신 메시지 저장
# --------------------------------------------------------------------------
def test_missed_call_caller_number_is_hyphenated(client, monkeypatch):
    _prepare_telegram(client)
    sent = _capture_telegram(monkeypatch)
    _register_device(client)

    body = client.post("/api/devices/missed-call", json=_missed_payload(caller_number="01011112222")).json()
    assert body["missed"]["caller_number"] == "010-1111-2222"
    assert len(sent) == 1
    assert "• 발신번호: 010-1111-2222" in sent[0]["text"]

    # 저장된 값도 하이픈 표기다(웹 목록·텔레그램 다시 전송 모두 같은 값).
    conn = db.connect()
    try:
        row = conn.execute("SELECT caller_number FROM missed_calls").fetchone()
    finally:
        conn.close()
    assert row["caller_number"] == "010-1111-2222"


def test_missed_call_number_without_name_is_still_hyphenated(client, monkeypatch):
    _prepare_telegram(client)
    sent = _capture_telegram(monkeypatch)
    _register_device(client)

    client.post("/api/devices/missed-call", json=_missed_payload(caller_number="15881234"))
    assert "• 발신번호: 1588-1234" in sent[0]["text"]


def test_missed_call_saved_as_outbound_message(client, monkeypatch):
    _prepare_telegram(client)
    sent = _capture_telegram(monkeypatch)
    _register_device(client)

    created = client.post("/api/devices/missed-call", json=_missed_payload(caller_number="01011112222")).json()

    listing = client.get("/api/sms", params={"direction": "outbound"}).json()
    assert listing["count"] == 1
    message = listing["messages"][0]
    assert message["direction"] == "outbound"
    assert message["direction_text"] == "발신"
    assert message["id"] == created["sms_id"]
    assert message["device_name"] == "5656 갤23+"
    assert message["receiver_number"] == "010-5656-3939"
    assert message["sender"] == "010-1111-2222"
    assert message["telegram_status"] == "sent"
    # 본문은 텔레그램으로 보낸 그 메시지 그대로다.
    assert message["body"] == sent[0]["text"]
    assert message["body"].startswith("📞 [부재중 전화] 5656 갤23+ (010-5656-3939)")
    assert "• 발신번호: 010-1111-2222" in message["body"]

    # 부재중 전화 기록과 서로 연결되어 있다.
    assert created["missed"]["sms_id"] == message["id"]


def test_missed_call_message_saved_even_when_telegram_off(client, monkeypatch):
    """텔레그램을 꺼 두어도 웹에서는 발신 메시지로 볼 수 있어야 한다."""
    sent = _capture_telegram(monkeypatch)
    _register_device(client)

    created = client.post("/api/devices/missed-call", json=_missed_payload()).json()
    assert created["telegram_status"] == "skipped"
    assert sent == []

    listing = client.get("/api/sms", params={"direction": "outbound"}).json()
    assert listing["count"] == 1
    assert listing["messages"][0]["telegram_status"] == "skipped"
    assert "📞 [부재중 전화]" in listing["messages"][0]["body"]


def test_missed_call_duplicate_creates_one_outbound_message(client, monkeypatch):
    _prepare_telegram(client)
    sent = _capture_telegram(monkeypatch)
    _register_device(client)

    first = client.post("/api/devices/missed-call", json=_missed_payload()).json()
    second = client.post("/api/devices/missed-call", json=_missed_payload(caller_number="010-1111-2222")).json()
    assert second["duplicate"] is True
    assert second["sms_id"] == first["sms_id"]
    assert len(sent) == 1

    listing = client.get("/api/sms", params={"direction": "outbound"}).json()
    assert listing["count"] == 1


# --------------------------------------------------------------------------
# 3. 수신/발신 구분 조회 (기존 수신 문자 호환)
# --------------------------------------------------------------------------
def _insert_inbound(client: TestClient, sender: str = "010-2222-3333", body: str = "수신 문자 본문") -> dict:
    response = client.post(
        "/api/sms/incoming",
        json={"device_id": "010-5656-3939", "sender": sender, "body": body, "receiver_number": "010-5656-3939"},
    )
    assert response.status_code == 200, response.text
    return response.json()["sms"]


def test_sms_list_filters_by_direction_and_counts(client, monkeypatch):
    _prepare_telegram(client)
    _capture_telegram(monkeypatch)
    _register_device(client)

    inbound = _insert_inbound(client)
    assert inbound["direction"] == "inbound"
    assert inbound["direction_text"] == "수신"
    client.post("/api/devices/missed-call", json=_missed_payload())

    everything = client.get("/api/sms").json()
    assert everything["total"] == 2
    assert everything["counts"] == {"all": 2, "inbound": 1, "outbound": 1}

    # 최신순 — 방금 만든 발신 메시지가 위에 온다.
    assert [m["direction"] for m in everything["messages"]] == ["outbound", "inbound"]

    received = client.get("/api/sms", params={"direction": "inbound"}).json()
    assert received["total"] == 1
    assert received["messages"][0]["body"] == "수신 문자 본문"
    assert received["counts"] == everything["counts"]

    sent_only = client.get("/api/sms", params={"direction": "outbound"}).json()
    assert sent_only["total"] == 1
    assert sent_only["messages"][0]["direction"] == "outbound"

    # 알 수 없는 값은 전체로 본다(예전 화면 호환).
    fallback = client.get("/api/sms", params={"direction": "??"}).json()
    assert fallback["direction"] == "all"
    assert fallback["total"] == 2


def test_existing_inbound_rows_get_inbound_direction(tmp_path, monkeypatch):
    """예전 DB(구분 칸 없음)를 열면 기존 문자는 모두 수신으로 채워진다."""
    import sqlite3

    old_db = tmp_path / "old.db"
    raw = sqlite3.connect(old_db)
    raw.executescript(
        """
        CREATE TABLE devices (
            id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', model TEXT DEFAULT '',
            android_version TEXT DEFAULT '', app_version TEXT DEFAULT '', battery INTEGER,
            network TEXT DEFAULT '', phone_number TEXT DEFAULT '', note TEXT DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1, last_seen TEXT, created_at TEXT NOT NULL
        );
        CREATE TABLE sms_inbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT, sender TEXT DEFAULT '',
            receiver_number TEXT DEFAULT '', body TEXT DEFAULT '', received_at TEXT,
            created_at TEXT NOT NULL, telegram_status TEXT NOT NULL DEFAULT 'pending',
            telegram_error TEXT, telegram_attempts INTEGER NOT NULL DEFAULT 0, telegram_sent_at TEXT
        );
        """
    )
    raw.execute(
        """INSERT INTO sms_inbox(device_id, sender, body, received_at, created_at, telegram_status)
           VALUES ('010-5656-3939', '010-2222-3333', '옛 문자', '2026-12-12T09:00:00+09:00',
                   '2026-12-12T09:00:01+09:00', 'sent')"""
    )
    raw.commit()
    raw.close()

    db.init_db(old_db)

    conn = sqlite3.connect(old_db)
    conn.row_factory = sqlite3.Row
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(sms_inbox)")}
    stored = conn.execute("SELECT * FROM sms_inbox").fetchone()
    missed_columns = {row["name"] for row in conn.execute("PRAGMA table_info(missed_calls)")}
    conn.close()
    assert "direction" in columns
    assert stored["direction"] == "inbound"
    assert stored["body"] == "옛 문자"
    assert "sms_id" in missed_columns

    monkeypatch.setattr(config, "DB_PATH", old_db)
    with TestClient(app) as migrated_client:
        messages = migrated_client.get("/api/sms").json()["messages"]
        assert messages[0]["direction"] == "inbound"
        assert messages[0]["body"] == "옛 문자"


# --------------------------------------------------------------------------
# 4. 다시 전송 · 삭제 · 복원
# --------------------------------------------------------------------------
def test_resend_outbound_message_uses_missed_call_text(client, monkeypatch):
    _prepare_telegram(client)
    sent = _capture_telegram(monkeypatch)
    _register_device(client)

    created = client.post("/api/devices/missed-call", json=_missed_payload()).json()
    resent = client.post(f"/api/sms/{created['sms_id']}/resend")
    assert resent.status_code == 200
    assert resent.json()["ok"] is True
    assert len(sent) == 2
    # 다시 전송해도 '수신 문자' 형식이 아니라 부재중 전화 본문 그대로 나간다.
    assert sent[1]["text"] == sent[0]["text"]
    assert "📞 [부재중 전화]" in sent[1]["text"]
    assert "📩 수신 문자" not in sent[1]["text"]

    listing = client.get("/api/sms", params={"direction": "outbound"}).json()
    assert listing["messages"][0]["telegram_status"] == "sent"


def test_outbound_message_delete_and_restore(client, monkeypatch):
    _prepare_telegram(client)
    _capture_telegram(monkeypatch)
    _register_device(client)

    created = client.post("/api/devices/missed-call", json=_missed_payload()).json()
    deleted = client.delete(f"/api/sms/{created['sms_id']}").json()
    assert deleted["deleted_count"] == 1
    assert client.get("/api/sms", params={"direction": "outbound"}).json()["total"] == 0

    archive = client.get("/api/archive", params={"kind": "sms"}).json()
    assert archive["total"] == 1
    item = archive["items"][0]
    assert item["direction"] == "outbound"
    assert item["direction_text"] == "발신"

    restored = client.post("/api/archive/restore", json={"kind": "sms", "id": created["sms_id"]})
    assert restored.status_code == 200, restored.text
    assert client.get("/api/sms", params={"direction": "outbound"}).json()["total"] == 1


def test_old_missed_call_rows_are_shown_with_hyphens(client, monkeypatch):
    """예전에 하이픈 없이 저장된 부재중 기록도 목록에서는 하이픈 표기로 보인다."""
    _prepare_telegram(client)
    _capture_telegram(monkeypatch)
    _register_device(client)

    conn = db.connect()
    try:
        conn.execute(
            """INSERT INTO missed_calls(device_id, receiver_number, caller_number, caller_name,
                                        ring_seconds, ringing_at, status, created_at, telegram_status)
               VALUES ('010-5656-3939', '010-5656-3939', '01056563939', '', 6,
                       '2026-12-13T09:57:16+09:00', 'missed', '2026-12-13T09:57:16+09:00', 'sent')"""
        )
    finally:
        conn.close()

    listing = client.get("/api/devices/missed-calls").json()
    assert listing["count"] == 1
    assert listing["missed_calls"][0]["caller_number"] == "010-5656-3939"


def test_stats_count_only_received_messages(client, monkeypatch):
    _prepare_telegram(client)
    _capture_telegram(monkeypatch)
    _register_device(client)

    _insert_inbound(client)
    client.post("/api/devices/missed-call", json=_missed_payload())

    stats = client.get("/api/stats").json()
    assert stats["sms"]["today"] == 1  # 발신(부재중 알림)은 '오늘 수신 문자'에 들어가지 않는다
    assert stats["sms"]["outbound_today"] == 1
