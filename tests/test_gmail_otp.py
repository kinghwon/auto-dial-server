"""Gmail 인증번호(OTP) 메일 감시 자동 검증.

실행:  cd projects/auto-dial-server-repo && .venv/bin/python -m pytest tests/test_gmail_otp.py -v
"""
from __future__ import annotations

import imaplib
import json
import re
from datetime import datetime, timedelta, timezone
from email.header import Header
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, db, gmail_otp
from app.main import app

PASSWORD = "test-app-password"  # 가짜 값 — 실제 앱 비밀번호는 저장소에 두지 않는다


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    """모든 파일 경로를 임시 폴더로 돌리고 Gmail/텔레그램 실제 접속을 막는다."""
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "DB_PATH", data / "autodialer.db")
    monkeypatch.setattr(config, "MEDIA_DIR", data / "media")
    monkeypatch.setattr(config, "APK_DIR", data / "apks")
    monkeypatch.setattr(config, "MACRO_BACKUP_DIR", data / "macro_backups")
    monkeypatch.setattr(config, "GMAIL_OTP_CONFIG_PATH", data / "gmail_otp_config.json")
    monkeypatch.setattr(config, "GMAIL_OTP_STATE_PATH", data / "gmail_otp_state.json")
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(config, "SERVER_ROLE", "primary")
    monkeypatch.setattr(config, "API_KEY", "")
    monkeypatch.setattr(config, "APK_GITHUB_BASE_URL", "")
    monkeypatch.setattr(config, "APK_GITHUB_MANIFEST_URL", "")
    monkeypatch.setattr(config, "GITHUB_APPS_TOKEN", "")
    for name in (
        "GMAIL_OTP_USERNAME",
        "GMAIL_OTP_APP_PASSWORD",
        "GMAIL_OTP_INTERVAL_SEC",
        "GMAIL_OTP_ENABLED",
        "GMAIL_OTP_MAX_AGE_MIN",
        "GMAIL_OTP_MAX_PER_CYCLE",
    ):
        monkeypatch.delenv(name, raising=False)
    db.init_db()
    gmail_otp._status.update(
        {
            "last_check_at": None,
            "last_sent_at": None,
            "last_error": None,
            "last_uid": None,
            "sent_total": 0,
            "checked_total": 0,
            "started_at": None,
            "running": False,
            "last_poll": None,
        }
    )
    yield
    gmail_otp.stop_monitor(timeout=0.2)


# --------------------------------------------------------------------------
# 도우미
# --------------------------------------------------------------------------
def make_mail(
    subject: str,
    body: str,
    sender: str = "Google <no-reply@accounts.google.com>",
    sent_at: datetime | None = None,
    html: bool = False,
    subject_encoded: bool = False,
) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "kinghwon@gmail.com"
    if subject_encoded:
        msg["Subject"] = Header(subject, "utf-8").encode()
    else:
        msg["Subject"] = subject
    msg["Date"] = format_datetime(sent_at or datetime.now(timezone.utc))
    msg["Message-ID"] = f"<{abs(hash((subject, body)))}@mail.test>"
    if html:
        msg.set_content(f"<html><body>{body}</body></html>", subtype="html")
    else:
        msg.set_content(body)
    return msg.as_bytes()


def write_config(tmp_path_config: Path, **overrides) -> None:
    payload = {
        "username": "kinghwon@gmail.com",
        "app_password": PASSWORD,
        "imap_host": "imap.gmail.com",
        "imap_port": 993,
        "mailbox": "INBOX",
        "interval_sec": 18,
        "enabled": True,
        "max_age_min": 30,
    }
    payload.update(overrides)
    tmp_path_config.write_text(json.dumps(payload), encoding="utf-8")
    tmp_path_config.chmod(0o600)


class FakeIMAP:
    """imaplib.IMAP4_SSL 대역 — 실제 Gmail 에 접속하지 않는다."""

    def __init__(self, store: dict, uidvalidity: str = "7001"):
        self.store = store
        self.uidvalidity = uidvalidity
        self.logged_in = False
        self.selected = None
        self.logged_out = False
        self.full_body_fetches: list[int] = []

    # --- 연결 ---
    def login(self, user: str, password: str):
        if user != "kinghwon@gmail.com" or password != PASSWORD:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")
        self.logged_in = True
        return "OK", [b"logged in"]

    def select(self, mailbox: str, readonly: bool = False):
        self.selected = mailbox
        return "OK", [b"1"]

    def response(self, key: str):
        return "UIDVALIDITY", [self.uidvalidity.encode()]

    def logout(self):
        self.logged_out = True
        return "BYE", [b"bye"]

    # --- 검색/가져오기 ---
    def uid(self, command: str, *args):
        cmd = (command or "").lower()
        if cmd == "search":
            criteria = str(args[-1])
            if criteria.upper() == "ALL":
                uids = sorted(self.store)
            else:
                match = re.match(r"UID (\d+):\*", criteria, re.IGNORECASE)
                assert match, criteria
                start = int(match.group(1))
                uids = [uid for uid in sorted(self.store) if uid >= start]
            return "OK", [" ".join(str(uid) for uid in uids).encode()]
        if cmd == "fetch":
            uid = int(args[0])
            item = args[1]
            raw = self.store[uid]
            if "RFC822.SIZE" in item:
                return "OK", [f"{uid} (RFC822.SIZE {len(raw)})".encode(), b")"]
            if "HEADER.FIELDS" in item:
                header = re.split(rb"\r?\n\r?\n", raw, maxsplit=1)[0] + b"\r\n\r\n"
                return "OK", [(f"{uid} (BODY[HEADER] {{{len(header)}}}".encode(), header), b")"]
            self.full_body_fetches.append(uid)
            return "OK", [(f"{uid} (BODY[] {{{len(raw)}}}".encode(), raw), b")"]
        raise AssertionError(f"예상하지 못한 uid 명령: {command} {args}")


def fake_sender_factory(sent: list[str], ok: bool = True):
    def sender(text: str):
        sent.append(text)
        return (ok, None if ok else "텔레그램 거부")

    return sender


# --------------------------------------------------------------------------
# 판별·추출 — 정상 인증 메일
# --------------------------------------------------------------------------
@pytest.mark.parametrize(
    "sender,subject,body,expected_sender,expected_code",
    [
        (
            "Google <no-reply@accounts.google.com>",
            "Google 인증 코드",
            "Google 계정 인증 코드: 123456 입니다. 이 코드를 입력하세요.",
            "Google",
            "123456",
        ),
        (
            "Google <no-reply@accounts.google.com>",
            "Your Google verification code",
            "To verify your email address, use the following verification code: 482913",
            "Google",
            "482913",
        ),
        (
            "Google <no-reply@accounts.google.com>",
            "Google 보안 알림",
            "Your Google verification code is G-482913",
            "Google",
            "G-482913",
        ),
        (
            '"NAVER" <noreply@mail.naver.com>',
            "네이버 인증번호 안내",
            "인증번호는 [123456] 입니다. 3분 안에 입력해 주세요.",
            "네이버",
            "123456",
        ),
        (
            "카카오 <no-reply@kakao.com>",
            "카카오 인증번호",
            "카카오계정 본인확인 인증번호 1234 를 입력해 주세요.",
            "카카오",
            "1234",
        ),
        (
            "신한은행 <webmaster@shinhan.com>",
            "[신한은행] 인증번호 안내",
            "인증번호 : 654321",
            "신한은행",
            "654321",
        ),
        (
            "정부24 <no-reply@gov.kr>",
            "정부24 본인확인",
            "본인확인 인증번호 [778899] 를 입력해 주세요.",
            "정부24",
            "778899",
        ),
        (
            "GitHub <noreply@github.com>",
            "[GitHub] Please verify your device",
            "Your one-time password is 315204. Enter it to continue.",
            "GitHub",
            "315204",
        ),
        (
            "삼성증권 <noreply@samsungpop.com>",
            "Samsung Securities verification code",
            "Security code: 208417",
            "삼성증권",
            "208417",
        ),
        (
            "KB국민은행 <no-reply@kbstar.com>",
            "KB국민은행 인증번호",
            "인증번호 8자리: 12345678",
            "KB국민은행",
            "12345678",
        ),
    ],
)
def test_normal_otp_mails(sender, subject, body, expected_sender, expected_code):
    info = gmail_otp.analyze_message(make_mail(subject, body, sender=sender))
    assert info is not None
    assert info["code"] == expected_code
    assert info["sender"] == expected_sender
    assert info["subject"]
    assert info["keyword"]


def test_html_only_mail_and_mime_subject():
    raw = make_mail(
        "네이버 인증번호 안내",
        "인증번호는 <b>123456</b> 입니다.<br>5분 안에 입력해 주세요.",
        sender='"NAVER" <noreply@mail.naver.com>',
        html=True,
        subject_encoded=True,
    )
    info = gmail_otp.analyze_message(raw)
    assert info is not None
    assert info["code"] == "123456"
    assert info["subject"] == "네이버 인증번호 안내"
    assert info["sender"] == "네이버"


def test_code_is_not_taken_from_receipt_amount():
    """금액·날짜·전화번호·시각은 코드로 쓰지 않는다."""
    assert gmail_otp.analyze_text("결제 영수증", "주문 상품 결제 금액 123,456원이 결제되었습니다.") is None
    assert gmail_otp.analyze_text("안내", "2026년 11월 30일 오후 3:45 에 만료됩니다.") is None
    assert gmail_otp.analyze_text("인증번호 이벤트", "인증번호 입력하고 100000원 상품권 받으세요") is None
    assert gmail_otp.analyze_text("고객센터", "문의 전화 02-1234-5678") is None
    assert gmail_otp.analyze_text("배송 안내", "운송장 번호 123456789012") is None
    assert gmail_otp.analyze_text("카드 안내", "카드 1234 5678 9012 3456") is None


def test_codes_that_look_like_years_or_dates_are_kept():
    """4·6자리 코드가 연도·날짜처럼 보여도 인증번호 자리면 살린다(오탐보다 누락이 더 나쁘다)."""
    assert gmail_otp.analyze_text("인증번호", "인증번호 2026 를 입력하세요")["code"] == "2026"
    assert gmail_otp.analyze_text("인증번호", "인증번호는 261130 입니다")["code"] == "261130"
    # 뒤에 날짜 단위가 붙으면 날짜다
    assert gmail_otp.analyze_text("인증번호", "인증번호 2026년 까지 유효") is None


def test_otp_keyword_without_code_is_not_sent():
    assert gmail_otp.analyze_text("인증번호 안내", "인증번호를 요청하지 않으셨다면 이 메일을 무시하세요.") is None
    assert gmail_otp.analyze_text("뉴스레터", "2026년 11월 30일 이벤트 소식입니다.") is None


def test_message_format_matches_brief():
    info = {
        "sender": "네이버",
        "code": "123456",
        "subject": "네이버 인증번호 안내",
        "date": None,
    }
    text = gmail_otp.format_otp_message(info)
    lines = text.split("\n")
    assert lines[0] == "🔐 [이메일 인증번호]"
    assert lines[1] == "보낸 곳: 네이버"
    assert lines[2] == "인증번호: 123456"
    assert lines[3] == "제목: 네이버 인증번호 안내"


def test_service_name_fallbacks():
    assert gmail_otp.service_name("Some Service <hello@example.co.kr>") == "Some Service"
    assert gmail_otp.service_name("") == "알 수 없음"
    assert gmail_otp.service_name("no-reply@auth.mybank.example.com") == "Example"


# --------------------------------------------------------------------------
# 폴링·상태 파일
# --------------------------------------------------------------------------
def test_baseline_then_new_mail_sent_once(tmp_path, monkeypatch):
    cfg_path = config.GMAIL_OTP_CONFIG_PATH
    write_config(cfg_path)
    store = {
        100: make_mail("옛 메일", "인증번호 111111", sender="네이버 <noreply@naver.com>"),
        101: make_mail("옛 메일2", "인증번호 222222", sender="네이버 <noreply@naver.com>"),
    }
    sent: list[str] = []
    sender = fake_sender_factory(sent)
    imap = FakeIMAP(store)

    first = gmail_otp.poll_once(connector=lambda cfg: imap, sender=sender)
    assert first["ok"] is True
    assert first["initialized"] is True
    assert first["baseline"] == 101
    assert first["sent"] == 0 and sent == []
    state = gmail_otp.load_state()
    assert state["last_uid"] == 101
    assert state["uidvalidity"] == "7001"

    store[102] = make_mail(
        "카카오 인증번호",
        "인증번호 987654 를 입력해 주세요.",
        sender="카카오 <no-reply@kakao.com>",
    )
    second = gmail_otp.poll_once(connector=lambda cfg: imap, sender=sender)
    assert second["ok"] is True and second["sent"] == 1
    assert "987654" in sent[0] and "카카오" in sent[0]

    third = gmail_otp.poll_once(connector=lambda cfg: imap, sender=sender)
    assert third["sent"] == 0 and len(sent) == 1
    assert gmail_otp.load_state()["last_uid"] == 102


def test_state_survives_restart_and_prevents_duplicates(tmp_path):
    write_config(config.GMAIL_OTP_CONFIG_PATH)
    store = {5: make_mail("네이버 인증번호", "인증번호 123456", sender="네이버 <noreply@naver.com>")}
    imap = FakeIMAP(store)
    sent: list[str] = []
    gmail_otp.poll_once(connector=lambda cfg: imap, sender=fake_sender_factory(sent))  # 기준점
    store[6] = make_mail("네이버 인증번호", "인증번호 654321", sender="네이버 <noreply@naver.com>")
    assert gmail_otp.poll_once(connector=lambda cfg: imap, sender=fake_sender_factory(sent))["sent"] == 1

    # 서버 재시작: 디스크의 상태 파일을 그대로 다시 읽어도 중복 발송하지 않는다
    reloaded = gmail_otp.load_state()
    assert reloaded["last_uid"] == 6
    result = gmail_otp.poll_once(connector=lambda cfg: imap, sender=fake_sender_factory(sent), state=reloaded)
    assert result["sent"] == 0 and len(sent) == 1


def test_uidvalidity_change_rebaselines_without_flood():
    write_config(config.GMAIL_OTP_CONFIG_PATH)
    store = {1: make_mail("네이버", "인증번호 111111", sender="네이버 <noreply@naver.com>")}
    sent: list[str] = []
    gmail_otp.poll_once(connector=lambda cfg: FakeIMAP(store, "500"), sender=fake_sender_factory(sent))
    # Gmail 이 메일함을 새로 만들어 UIDVALIDITY 가 바뀐 상황
    store[2] = make_mail("네이버", "인증번호 222222", sender="네이버 <noreply@naver.com>")
    store[3] = make_mail("네이버", "인증번호 333333", sender="네이버 <noreply@naver.com>")
    result = gmail_otp.poll_once(connector=lambda cfg: FakeIMAP(store, "999"), sender=fake_sender_factory(sent))
    assert result.get("initialized") is True
    assert result["sent"] == 0 and sent == []
    state = gmail_otp.load_state()
    assert state["last_uid"] == 3 and state["uidvalidity"] == "999"


def test_old_mail_is_skipped_but_uid_advances():
    write_config(config.GMAIL_OTP_CONFIG_PATH, max_age_min=30)
    store = {10: make_mail("네이버", "인증번호 123456", sender="네이버 <noreply@naver.com>")}
    imap = FakeIMAP(store)
    sent: list[str] = []
    gmail_otp.poll_once(connector=lambda cfg: imap, sender=fake_sender_factory(sent))
    store[11] = make_mail(
        "네이버",
        "인증번호 777777",
        sender="네이버 <noreply@naver.com>",
        sent_at=datetime.now(timezone.utc) - timedelta(hours=3),
    )
    result = gmail_otp.poll_once(connector=lambda cfg: imap, sender=fake_sender_factory(sent))
    assert result["skipped_old"] == 1 and result["sent"] == 0
    assert gmail_otp.load_state()["last_uid"] == 11


def test_send_failure_is_reported_and_uid_advances():
    write_config(config.GMAIL_OTP_CONFIG_PATH)
    store = {20: make_mail("네이버", "인증번호 123456", sender="네이버 <noreply@naver.com>")}
    imap = FakeIMAP(store)
    gmail_otp.poll_once(connector=lambda cfg: imap, sender=fake_sender_factory([]))
    store[21] = make_mail("네이버", "인증번호 999999", sender="네이버 <noreply@naver.com>")
    result = gmail_otp.poll_once(connector=lambda cfg: imap, sender=fake_sender_factory([], ok=False))
    assert result["sent"] == 0 and result["failed"] == 1
    assert gmail_otp.load_state()["last_uid"] == 21


def test_large_mail_uses_header_only():
    write_config(config.GMAIL_OTP_CONFIG_PATH, max_body_bytes=4096)
    big_body = "인증번호 123456\n" + ("가" * 5000)
    store = {30: make_mail("네이버 인증번호", big_body, sender="네이버 <noreply@naver.com>")}
    imap = FakeIMAP(store)
    sent: list[str] = []
    state = {"last_uid": 29, "uidvalidity": "7001", "processed_uids": []}
    result = gmail_otp.poll_once(
        connector=lambda cfg: imap, sender=fake_sender_factory(sent), state=state
    )
    assert result["checked"] == 1
    assert result["sent"] == 0 and sent == []
    # 본문이 큰 메일은 BODY[] 를 받지 않고 헤더(제목)만으로 판별한다
    assert 30 not in imap.full_body_fetches
    assert gmail_otp.load_state()["last_uid"] == 30


def test_login_failure_returns_error():
    write_config(config.GMAIL_OTP_CONFIG_PATH)
    imap = FakeIMAP({1: b"x"})
    result = gmail_otp.poll_once(
        connector=lambda cfg: (_ for _ in ()).throw(imaplib.IMAP4.error("AUTHENTICATIONFAILED"))
    )
    assert result["ok"] is False
    assert "AUTHENTICATIONFAILED" in (result["error"] or "")


def test_config_env_overrides_file_and_strips_spaces(monkeypatch):
    write_config(config.GMAIL_OTP_CONFIG_PATH, username="old@gmail.com", app_password="oldpassword1234")
    monkeypatch.setenv("GMAIL_OTP_USERNAME", "kinghwon@gmail.com")
    monkeypatch.setenv("GMAIL_OTP_APP_PASSWORD", "abcd efgh ijkl mnop")
    cfg = gmail_otp.load_config()
    assert cfg["username"] == "kinghwon@gmail.com"
    assert cfg["app_password"] == "abcdefghijklmnop"
    assert cfg["configured"] is True


def test_status_never_contains_password():
    write_config(config.GMAIL_OTP_CONFIG_PATH)
    status = gmail_otp.status()
    assert status["configured"] is True
    assert status["account"] == "kinghwon@gmail.com"
    assert status["config_file_mode"] == "600"
    text = json.dumps(status, ensure_ascii=False)
    assert PASSWORD not in text
    assert "app_password" not in text


def test_monitor_skips_fallback_server(monkeypatch):
    write_config(config.GMAIL_OTP_CONFIG_PATH)
    monkeypatch.setattr(config, "SERVER_ROLE", "fallback")
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", True)
    assert gmail_otp.start_monitor() is None
    monkeypatch.setattr(config, "SERVER_ROLE", "primary")
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", False)
    assert gmail_otp.start_monitor() is None


def test_monitor_skips_when_not_configured():
    assert gmail_otp.start_monitor() is None
    assert gmail_otp.status()["configured"] is False


def test_api_status_and_check_endpoints(monkeypatch):
    write_config(config.GMAIL_OTP_CONFIG_PATH)
    # 테스트가 실제 Gmail 에 접속하지 않도록 IMAP 연결을 막는다
    monkeypatch.setattr(
        gmail_otp,
        "_imap_connect",
        lambda cfg, timeout=20.0: (_ for _ in ()).throw(RuntimeError("test: no network")),
    )
    with TestClient(app) as client:
        response = client.get("/api/gmail-otp/status")
        assert response.status_code == 200
        body = response.json()
        assert body["configured"] is True
        assert PASSWORD not in response.text
        check = client.post("/api/gmail-otp/check")
        assert check.status_code == 200
        payload = check.json()
        assert payload["ok"] is False
        assert PASSWORD not in check.text
