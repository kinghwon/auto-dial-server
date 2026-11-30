"""Gmail 인증번호(OTP) 메일 실시간 감시 → 텔레그램 요약.

김형원 님의 Gmail(`kinghwon@gmail.com`)에 인증번호 메일이 들어오면
15~20초 간격으로 IMAP 을 확인해 보낸 곳·인증번호·제목만 짧게 텔레그램으로 보낸다.

동작 방식
---------
· `main.py` 의 lifespan 에서 `start_monitor()` 로 **백그라운드 스레드**를 띄운다.
  (imaplib 은 동기 라이브러리라 이벤트 루프를 막지 않도록 스레드에서 돈다.)
· 주 서버(오라클, `SCHEDULER_ENABLED=1` · `SERVER_ROLE=primary`)에서만 폴링한다.
  예비 서버(Render)는 `SCHEDULER_ENABLED=0`/`SERVER_ROLE=fallback` 이라 같은 메일을
  두 번 보내지 않는다.
· 최초 실행(`last_uid` 없음)에는 현재 INBOX 의 최신 UID 를 기준점으로 저장만 하고
  아무것도 보내지 않는다. 그 뒤 새 UID 만 확인한다.
· 처리한 UID 는 `<DATA_DIR>/gmail_otp_state.json` 에 남겨 재시작해도 중복 발송하지 않는다.
  IMAP `UIDVALIDITY` 가 바뀌면 기준점을 다시 잡는다(과거 메일 폭주 방지).
· 너무 오래된 메일(기본 30분 초과)은 인증번호가 이미 만료됐으므로 보내지 않고
  UID 만 진행시킨다.

보안
----
· 앱 비밀번호는 **저장소에 두지 않는다**. 서버 전용 환경변수
  (`GMAIL_OTP_APP_PASSWORD`) 또는 서버 로컬 파일 `<DATA_DIR>/gmail_otp_config.json`
  (권한 600 권장)에만 둔다.
· `/api/settings`·`/api/sync/export` 등 외부 노출 경로에 비밀번호를 담지 않는다.
  `status()` 는 비밀번호를 절대 돌려주지 않는다.
· IMAP 은 `BODY.PEEK[]` 로 읽어 메일을 '읽음'으로 바꾸지 않는다. 첨부가 큰 메일은
  본문을 받지 않고 헤더만 확인한다(1GB RAM 보호).

설정 파일 형식(`/data/gmail_otp_config.json`):::

    {
      "username": "kinghwon@gmail.com",
      "app_password": "xxxxxxxxxxxxxxxx",
      "imap_host": "imap.gmail.com",
      "imap_port": 993,
      "mailbox": "INBOX",
      "interval_sec": 18,
      "enabled": true,
      "max_age_min": 30
    }

같은 이름의 환경변수(`GMAIL_OTP_USERNAME`, `GMAIL_OTP_APP_PASSWORD`, …)가 있으면
그 값이 파일보다 우선한다.
"""
from __future__ import annotations

import email
import html
import imaplib
import json
import logging
import os
import re
import threading
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from . import config, db, telegram_client
from .timeutil import local_str

logger = logging.getLogger(__name__)

MESSAGE_HEADER = "🔐 [이메일 인증번호]"

# 한 번의 폴링에서 처리할 최대 메일 수(남으면 다음 주기에 이어서)
DEFAULT_MAX_PER_CYCLE = 20
# 본문을 받아 볼 최대 크기(바이트). 넘으면 헤더(제목)만으로 판별한다.
DEFAULT_MAX_BODY_BYTES = 512 * 1024
# 본문에서 코드를 찾을 때 살펴보는 최대 글자 수
MAX_BODY_CHARS = 20000
# 상태 파일에 남겨 두는 최근 처리 UID 개수(UID 재사용 대비)
MAX_TRACKED_UIDS = 300
# 확인 주기 허용 범위(초)
MIN_INTERVAL_SEC = 10
MAX_INTERVAL_SEC = 300
DEFAULT_INTERVAL_SEC = 18

_HANGUL = "가-힣"


# --------------------------------------------------------------------------
# 공통 텍스트 도우미
# --------------------------------------------------------------------------
def normalize_ws(text: str) -> str:
    """줄바꿈·탭·연속 공백을 하나의 공백으로 줄인다(키워드/코드 판별용)."""
    return re.sub(r"\s+", " ", (text or "").replace("\u00a0", " ")).strip()


def decode_mime_header(value: Optional[str]) -> str:
    """MIME 인코딩된 헤더(=?UTF-8?B?...?=)를 사람이 읽는 문자열로 푼다."""
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value))).strip()
    except Exception:  # 깨진 인코딩은 원문 그대로
        return str(value).strip()


class _TextExtractor(HTMLParser):
    """HTML 에서 화면에 보이는 글자만 모은다(script/style 은 버린다)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in ("script", "style", "head", "title"):
            self._skip += 1
        elif tag in ("br", "p", "div", "tr", "li", "table", "h1", "h2", "h3", "h4"):
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "head", "title") and self._skip:
            self._skip -= 1
        elif tag in ("p", "div", "tr", "li", "table", "h1", "h2", "h3", "h4"):
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._skip and data:
            self.parts.append(data)

    def text(self) -> str:
        return "".join(self.parts)


def html_to_text(markup: str) -> str:
    """HTML 태그를 걷어 내고 보이는 글자만 남긴다."""
    if not markup:
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(markup)
        parser.close()
        text = parser.text()
    except Exception:
        text = re.sub(r"<[^>]+>", " ", markup)
    return html.unescape(text)


def _decode_part(part: email.message.Message) -> str:
    payload = part.get_payload(decode=True)
    if payload is None:
        raw = part.get_payload()
        return raw if isinstance(raw, str) else ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, "replace")
    except (LookupError, UnicodeDecodeError):
        return payload.decode("utf-8", "replace")


def extract_body(msg: email.message.Message) -> str:
    """메일 본문 텍스트. text/plain 우선, 없으면 text/html 태그 제거."""
    plain: list[str] = []
    markup: list[str] = []
    parts: Iterable[email.message.Message]
    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        if part.get_content_maintype() == "multipart":
            continue
        ctype = (part.get_content_type() or "").lower()
        if ctype == "text/plain":
            plain.append(_decode_part(part))
        elif ctype == "text/html":
            markup.append(_decode_part(part))
    if plain:
        return "\n".join(plain)
    if markup:
        return "\n".join(html_to_text(block) for block in markup)
    return ""


# --------------------------------------------------------------------------
# 인증번호 메일 판별·추출
# --------------------------------------------------------------------------
# 강한 키워드 — 이 중 하나가 있어야 인증번호 메일로 본다.
_KO_KEYWORDS = (
    "인증번호",
    "인증 번호",
    "인증코드",
    "인증 코드",
    "확인코드",
    "확인 코드",
    "보안코드",
    "보안 코드",
    "일회용 비밀번호",
    "일회용 암호",
    "일회용 코드",
    "본인확인",
    "본인 확인",
    "로그인 코드",
    "인증을 위한",
)
_EN_KEYWORDS = (
    "verification code",
    "verify code",
    "security code",
    "login code",
    "sign-in code",
    "sign in code",
    "authentication code",
    "confirmation code",
    "one-time password",
    "one time password",
    "one-time passcode",
    "one time passcode",
    "one-time code",
    "two-factor",
    "two factor",
    "passcode",
    "otp",
    "2fa",
)

# 코드를 찾을 때 기준점으로 쓰는 말(강한 키워드 뒤쪽에서 먼저 찾는다)
_GENERIC_ANCHORS = ("코드", "비밀번호", "code", "password", "인증", "번호")


def _keyword_pattern() -> re.Pattern[str]:
    ko = "|".join(re.escape(word) for word in sorted(_KO_KEYWORDS, key=len, reverse=True))
    en = "|".join(re.escape(word) for word in sorted(_EN_KEYWORDS, key=len, reverse=True))
    return re.compile(rf"(?:{ko}|(?<![a-z])(?:{en})(?![a-z]))", re.IGNORECASE)


_KEYWORD_RE = _keyword_pattern()


def find_keywords(text: str) -> list[str]:
    """글 안에 있는 인증 관련 키워드 목록(없으면 인증 메일이 아니다)."""
    if not text:
        return []
    found: list[str] = []
    for match in _KEYWORD_RE.finditer(text):
        word = match.group(0)
        if word.lower() not in (item.lower() for item in found):
            found.append(word)
    return found


# 코드 후보 — 6자리 숫자를 가장 먼저 본다(가장 흔한 OTP 형식).
_CODE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![A-Za-z0-9])([A-Za-z]-\d{5,7})(?![A-Za-z0-9])"),  # G-123456 (Google)
    re.compile(r"(?<![A-Za-z0-9])(\d{6})(?![A-Za-z0-9])"),
    re.compile(r"(?<![A-Za-z0-9])(\d{8})(?![A-Za-z0-9])"),
    re.compile(r"(?<![A-Za-z0-9])(\d{7})(?![A-Za-z0-9])"),
    re.compile(r"(?<![A-Za-z0-9])(\d{5})(?![A-Za-z0-9])"),
    re.compile(r"(?<![A-Za-z0-9])(\d{4})(?![A-Za-z0-9])"),
    re.compile(
        r"(?<![A-Za-z0-9])((?=[A-Za-z0-9]*[A-Za-z])(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{6,8})(?![A-Za-z0-9])"
    ),
)

_DATE_UNIT_RE = re.compile(r"\s*(년|년도|월|일|원|만원|억|천만|개|명|건|회|차|시|분|초|%|주|개월|층|호|번지)")
_SEPARATORS = "-./:,"

# 영수증·광고·배송 안내처럼 인증번호와 무관한 메일 표시(강한 키워드가 없을 때만 적용)
_NOT_OTP_SUBJECT_HINTS = (
    "영수증",
    "receipt",
    "주문",
    "order",
    "배송",
    "shipping",
    "청구서",
    "명세서",
    "statement",
    "invoice",
    "뉴스레터",
    "newsletter",
    "이벤트",
    "광고",
    "쿠폰",
)


def _looks_like_date(value: str) -> bool:
    """YYYYMMDD · YYMMDD 형태의 날짜인지."""
    if len(value) == 8 and value.isdigit():
        year, month, day = int(value[:4]), int(value[4:6]), int(value[6:])
        return 1900 <= year <= 2100 and 1 <= month <= 12 and 1 <= day <= 31
    if len(value) == 6 and value.isdigit():
        month, day = int(value[2:4]), int(value[4:])
        return 1 <= month <= 12 and 1 <= day <= 31
    return False


def _touching_longer_number(text: str, start: int, end: int) -> bool:
    """코드 앞뒤가 구분자(- . / : ,)로 이어진 더 긴 수(전화번호·날짜·금액)인지."""
    before = text[max(0, start - 1):start]
    if before in _SEPARATORS and re.search(r"\d\s*$", text[max(0, start - 4):start - 1]):
        return True
    after = text[end:end + 1]
    if after in _SEPARATORS and re.match(r"\s*\d", text[end + 1:end + 4]):
        return True
    return False


def _code_ok(text: str, match: re.Match[str]) -> bool:
    """후보가 진짜 인증번호처럼 보이는지(날짜·금액·전화번호·시각 오탐 배제)."""
    value = match.group(1)
    start, end = match.span(1)
    if _touching_longer_number(text, start, end):
        return False
    if value.isdigit():
        if len(value) == 4 and 1900 <= int(value) <= 2100:
            return False
        # 카드·전화번호처럼 4자리씩 띄어 쓴 묶음의 일부면 코드가 아니다
        if len(value) in (3, 4) and (
            re.search(r"\d[\s-]$", text[max(0, start - 6):start])
            or re.match(r"[\s-]\d{2,4}(?![\d])", text[end:end + 6])
        ):
            return False
        if _looks_like_date(value):
            return False
        if _DATE_UNIT_RE.match(text[end:end + 6]):
            return False
        # 코드 바로 뒤에 쉼표+숫자(금액 1,234,567 처럼)가 이어지면 금액이다
        if re.match(r",\d{3}", text[end:end + 5]):
            return False
    return True


def _code_near(text: str, start: int, end: int, window: int = 60) -> Optional[str]:
    """기준점(keyword) 뒤 → 앞 순서로 가까운 코드 후보를 찾는다."""
    ahead_start, ahead_end = end, min(len(text), end + window)
    for pattern in _CODE_PATTERNS:
        for match in pattern.finditer(text, ahead_start, ahead_end):
            if _code_ok(text, match):
                return match.group(1)
    if start > 0:
        back_start = max(0, start - window)
        best: Optional[re.Match[str]] = None
        for pattern in _CODE_PATTERNS:
            for match in pattern.finditer(text, back_start, start):
                if _code_ok(text, match):
                    best = match  # 가장 뒤(기준점에 가까운) 후보
                    break
            if best is not None:
                return best.group(1)
    return None


def _unique_standalone_code(text: str) -> Optional[str]:
    """키워드 근처에서 못 찾았을 때: 글 전체에 6자리 코드가 딱 하나뿐이면 그것을 쓴다."""
    found: list[str] = []
    for pattern in _CODE_PATTERNS[:2]:
        for match in pattern.finditer(text):
            if _code_ok(text, match) and match.group(1) not in found:
                found.append(match.group(1))
    return found[0] if len(found) == 1 else None


def extract_code(text: str) -> Optional[str]:
    """인증번호 메일 본문/제목에서 코드를 뽑는다(키워드 근처 우선)."""
    if not text:
        return None
    for match in _KEYWORD_RE.finditer(text):
        code = _code_near(text, match.start(), match.end())
        if code:
            return code
    # '코드'·'code' 같은 일반 말 근처도 본다(강한 키워드는 이미 확인된 상태)
    lowered = text.lower()
    for anchor in _GENERIC_ANCHORS:
        for match in re.finditer(re.escape(anchor), lowered):
            code = _code_near(text, match.start(), match.end(), window=40)
            if code:
                return code
    return _unique_standalone_code(text)


def analyze_text(subject: str, body: str) -> Optional[dict[str, str]]:
    """제목·본문으로 인증번호 메일인지 판별하고 (코드, 근거 키워드)를 돌려준다."""
    clean_subject = normalize_ws(subject)
    clean_body = normalize_ws(body)[:MAX_BODY_CHARS]
    if not clean_subject and not clean_body:
        return None
    keywords = find_keywords(clean_subject) or find_keywords(clean_body)
    if not keywords:
        return None
    lowered_subject = clean_subject.lower()
    if any(hint in lowered_subject for hint in _NOT_OTP_SUBJECT_HINTS) and not find_keywords(
        clean_subject
    ):
        return None
    code = extract_code(clean_subject)
    if not code:
        code = extract_code(clean_body)
    if not code:
        return None
    return {"code": code, "keyword": keywords[0]}


# --------------------------------------------------------------------------
# 보낸 곳(서비스명)
# --------------------------------------------------------------------------
_DOMAIN_SERVICES: tuple[tuple[str, str], ...] = (
    ("google.com", "Google"),
    ("googlemail.com", "Google"),
    ("naver.com", "네이버"),
    ("kakao.com", "카카오"),
    ("kakaocorp.com", "카카오"),
    ("daum.net", "카카오"),
    ("github.com", "GitHub"),
    ("microsoft.com", "Microsoft"),
    ("live.com", "Microsoft"),
    ("outlook.com", "Microsoft"),
    ("apple.com", "Apple"),
    ("icloud.com", "Apple"),
    ("instagram.com", "Instagram"),
    ("facebookmail.com", "Facebook"),
    ("facebook.com", "Facebook"),
    ("x.com", "X"),
    ("twitter.com", "X"),
    ("discord.com", "Discord"),
    ("telegram.org", "Telegram"),
    ("toss.im", "토스"),
    ("tosspayments.com", "토스페이먼츠"),
    ("tossbank.co.kr", "토스뱅크"),
    ("kakaobank.com", "카카오뱅크"),
    ("kbank.net", "케이뱅크"),
    ("shinhan.com", "신한은행"),
    ("shinhanbank.net", "신한은행"),
    ("kbstar.com", "KB국민은행"),
    ("kbcard.com", "KB카드"),
    ("wooribank.co.kr", "우리은행"),
    ("wooribank.com", "우리은행"),
    ("hanabank.com", "하나은행"),
    ("ibk.co.kr", "IBK기업은행"),
    ("nhbank.com", "NH농협은행"),
    ("nonghyup.com", "NH농협"),
    ("scfirstbank.com", "SC제일은행"),
    ("standardchartered.com", "SC제일은행"),
    ("citibank.co.kr", "한국씨티은행"),
    ("samsungpop.com", "삼성증권"),
    ("samsung.com", "삼성"),
    ("truefriend.com", "한국투자증권"),
    ("miraeasset.com", "미래에셋"),
    ("nhqv.com", "NH투자증권"),
    ("kiwoom.com", "키움증권"),
    ("seibro.or.kr", "예탁결제원"),
    ("hometax.go.kr", "홈택스"),
    ("minwon24.go.kr", "정부24"),
    ("gov.kr", "정부24"),
    ("eais.go.kr", "세움터"),
    ("coupang.com", "쿠팡"),
    ("baemin.com", "배달의민족"),
    ("daangn.com", "당근"),
    ("11st.co.kr", "11번가"),
    ("gmarket.co.kr", "G마켓"),
    ("auction.co.kr", "옥션"),
    ("interpark.com", "인터파크"),
    ("tworld.co.kr", "T world"),
    ("kt.com", "KT"),
    ("uplus.co.kr", "LG U+"),
    ("nexon.com", "넥슨"),
    ("netmarble.com", "넷마블"),
    ("ncsoft.com", "엔씨소프트"),
    ("sktelecom.com", "SK텔레콤"),
)

# 표시 이름에서 떼어 내는 수식어
_NAME_NOISE_RE = re.compile(
    r"(인증|보안|알림|안내|공지|고객센터|verification|security|notification|notice|alert|team|support|no-?reply)",
    re.IGNORECASE,
)
_BAD_DISPLAY_RE = re.compile(r"(@|no-?reply|do-?not-?reply|mailer|postmaster)", re.IGNORECASE)


def _service_from_domain(domain: str) -> Optional[str]:
    domain = (domain or "").lower().strip(".")
    for known, label in _DOMAIN_SERVICES:
        if domain == known or domain.endswith("." + known):
            return label
    return None


def _clean_display_name(raw: str) -> str:
    name = decode_mime_header(raw).strip().strip('"').strip("'")
    name = re.sub(r"\(.*?\)", " ", name)  # (Google) 같은 괄호 설명 제거
    name = _NAME_NOISE_RE.sub(" ", name)
    name = normalize_ws(name).strip(" -_|·[]<>")
    return name


def service_name(from_header: str, subject: str = "") -> str:
    """발신자 표시 이름·도메인에서 깔끔한 서비스명을 만든다."""
    addresses = getaddresses([from_header or ""])
    display = ""
    address = ""
    for name, addr in addresses:
        display = display or (name or "")
        address = address or (addr or "")
    domain = address.split("@")[-1].lower() if "@" in address else ""

    known = _service_from_domain(domain)
    if known:
        return known
    cleaned = _clean_display_name(display)
    if cleaned and len(cleaned) <= 40 and not _BAD_DISPLAY_RE.search(cleaned) and re.search(
        r"[가-힣A-Za-z]", cleaned
    ):
        return cleaned
    if domain:
        base = domain.split(".")
        if len(base) >= 2 and base[0] in ("mail", "email", "no-reply", "noreply", "account", "accounts", "auth", "id"):
            return base[-2].capitalize()
        return base[-2].capitalize() if len(base) >= 2 else domain
    return "알 수 없음"


# --------------------------------------------------------------------------
# 설정·상태 파일
# --------------------------------------------------------------------------
def _config_path() -> Path:
    return Path(getattr(config, "GMAIL_OTP_CONFIG_PATH", Path(config.DATA_DIR) / "gmail_otp_config.json"))


def _state_path() -> Path:
    return Path(getattr(config, "GMAIL_OTP_STATE_PATH", Path(config.DATA_DIR) / "gmail_otp_state.json"))


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _env(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _as_bool(value: Any, default: bool = True) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("0", "false", "no", "off")


def _as_int(value: Any, default: int, low: int | None = None, high: int | None = None) -> int:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        number = default
    if low is not None:
        number = max(low, number)
    if high is not None:
        number = min(high, number)
    return number


def load_config() -> dict[str, Any]:
    """환경변수 + 로컬 설정 파일을 합친 감시 설정(비밀번호 포함 — 밖으로 내보내지 않는다)."""
    file_cfg = _read_json(_config_path())
    username = _env("GMAIL_OTP_USERNAME") or str(file_cfg.get("username") or "").strip()
    password = _env("GMAIL_OTP_APP_PASSWORD") or str(file_cfg.get("app_password") or "")
    password = re.sub(r"\s+", "", password)  # 앱 비밀번호는 공백 없이 16자리
    host = _env("GMAIL_OTP_IMAP_HOST") or str(file_cfg.get("imap_host") or "imap.gmail.com").strip()
    port = _as_int(_env("GMAIL_OTP_IMAP_PORT") or file_cfg.get("imap_port"), 993, 1, 65535)
    mailbox = _env("GMAIL_OTP_MAILBOX") or str(file_cfg.get("mailbox") or "INBOX").strip() or "INBOX"
    interval = _as_int(
        _env("GMAIL_OTP_INTERVAL_SEC") or file_cfg.get("interval_sec"),
        DEFAULT_INTERVAL_SEC,
        MIN_INTERVAL_SEC,
        MAX_INTERVAL_SEC,
    )
    enabled = _as_bool(_env("GMAIL_OTP_ENABLED") or file_cfg.get("enabled"), True)
    max_age = _as_int(
        _env("GMAIL_OTP_MAX_AGE_MIN") or file_cfg.get("max_age_min"), 30, 0, 24 * 60
    )
    max_body = _as_int(
        _env("GMAIL_OTP_MAX_BODY_BYTES") or file_cfg.get("max_body_bytes"),
        DEFAULT_MAX_BODY_BYTES,
        4096,
        20 * 1024 * 1024,
    )
    return {
        "username": username,
        "app_password": password,
        "imap_host": host,
        "imap_port": port,
        "mailbox": mailbox,
        "interval_sec": interval,
        "enabled": enabled,
        "max_age_min": max_age,
        "max_body_bytes": max_body,
        "configured": bool(username and password),
        "config_file": str(_config_path()),
    }


def load_state() -> dict[str, Any]:
    state = _read_json(_state_path())
    state.setdefault("last_uid", 0)
    state.setdefault("uidvalidity", None)
    state.setdefault("processed_uids", [])
    if not isinstance(state["processed_uids"], list):
        state["processed_uids"] = []
    return state


def save_state(state: dict[str, Any]) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    uids = [int(uid) for uid in state.get("processed_uids", []) if str(uid).isdigit()]
    state["processed_uids"] = uids[-MAX_TRACKED_UIDS:]
    payload = json.dumps(state, ensure_ascii=False, indent=1)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


# --------------------------------------------------------------------------
# IMAP
# --------------------------------------------------------------------------
def _imap_connect(cfg: dict[str, Any], timeout: float = 20.0):
    """Gmail IMAP 에 로그인하고 INBOX 를 읽기 전용으로 연다."""
    client = imaplib.IMAP4_SSL(cfg["imap_host"], int(cfg["imap_port"]), timeout=timeout)
    try:
        client.login(cfg["username"], cfg["app_password"])
        typ, data = client.select(cfg.get("mailbox") or "INBOX", readonly=True)
        if typ != "OK":
            raise RuntimeError(f"메일함을 열 수 없습니다: {data!r}")
    except Exception:
        try:
            client.logout()
        except Exception:
            pass
        raise
    return client


def _uidvalidity(imap) -> Optional[str]:
    try:
        typ, data = imap.response("UIDVALIDITY")
    except Exception:
        return None
    if typ != "UIDVALIDITY" or not data:
        return None
    value = data[0]
    if isinstance(value, bytes):
        value = value.decode("ascii", "replace")
    return str(value).strip() or None


def _all_uids(imap) -> list[int]:
    typ, data = imap.uid("search", None, "ALL")
    if typ != "OK" or not data:
        return []
    raw = data[0]
    if isinstance(raw, bytes):
        raw = raw.decode("ascii", "replace")
    uids: list[int] = []
    for token in str(raw or "").split():
        if token.isdigit():
            uids.append(int(token))
    return sorted(uids)


def _search_new_uids(imap, last_uid: int) -> list[int]:
    """last_uid 이후 UID 목록(오름차순). Gmail 의 `n:*` 는 n 이상이 없어도 마지막 UID 를 준다."""
    typ, data = imap.uid("search", None, f"UID {last_uid + 1}:*")
    if typ != "OK" or not data:
        return []
    raw = data[0]
    if isinstance(raw, bytes):
        raw = raw.decode("ascii", "replace")
    uids = [int(token) for token in str(raw or "").split() if token.isdigit()]
    return sorted(uid for uid in uids if uid > last_uid)


def _fetch_size(imap, uid: int) -> Optional[int]:
    typ, data = imap.uid("fetch", str(uid), "(RFC822.SIZE)")
    if typ != "OK" or not data:
        return None
    for item in data:
        text = item.decode("ascii", "replace") if isinstance(item, bytes) else str(item)
        match = re.search(r"RFC822\.SIZE\s+(\d+)", text, re.IGNORECASE)
        if match:
            return int(match.group(1))
    return None


def _fetch_message(imap, uid: int, max_body_bytes: int) -> Optional[bytes]:
    """메일 원문(헤더 포함). 너무 큰 메일은 헤더만 받는다."""
    size = _fetch_size(imap, uid)
    if size is not None and size > max_body_bytes:
        typ, data = imap.uid(
            "fetch", str(uid), "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])"
        )
    else:
        typ, data = imap.uid("fetch", str(uid), "(BODY.PEEK[])")
    if typ != "OK" or not data:
        return None
    chunks = [item[1] for item in data if isinstance(item, tuple) and len(item) >= 2 and item[1]]
    if not chunks:
        return None
    return b"".join(chunks)


# --------------------------------------------------------------------------
# 메일 분석
# --------------------------------------------------------------------------
def _message_datetime(msg: email.message.Message) -> Optional[datetime]:
    raw = msg.get("Date")
    if not raw:
        return None
    try:
        value = parsedate_to_datetime(str(raw))
    except (TypeError, ValueError):
        return None
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def analyze_message(raw: bytes) -> Optional[dict[str, str]]:
    """메일 원문 → 인증번호 정보(인증 메일이 아니면 None)."""
    if not raw:
        return None
    msg = email.message_from_bytes(raw)
    subject = decode_mime_header(msg.get("Subject"))
    body = extract_body(msg)
    result = analyze_text(subject, body)
    if not result:
        return None
    sender = service_name(msg.get("From", ""), subject)
    sent_at = _message_datetime(msg)
    return {
        "sender": sender,
        "code": result["code"],
        "keyword": result["keyword"],
        "subject": normalize_ws(subject)[:160] or "(제목 없음)",
        "message_id": str(msg.get("Message-ID") or "").strip(),
        "date": sent_at,
    }


def format_otp_message(info: dict[str, Any]) -> str:
    """텔레그램에 보낼 짧은 요약."""
    lines = [
        MESSAGE_HEADER,
        f"보낸 곳: {info.get('sender') or '알 수 없음'}",
        f"인증번호: {info.get('code')}",
        f"제목: {info.get('subject') or '(제목 없음)'}",
    ]
    sent_at = info.get("date")
    if isinstance(sent_at, datetime):
        try:
            lines.append(f"수신: {local_str(sent_at)}")
        except Exception:
            pass
    return "\n".join(lines)


# --------------------------------------------------------------------------
# 폴링
# --------------------------------------------------------------------------
_lock = threading.Lock()
_thread: Optional[threading.Thread] = None
_stop = threading.Event()
_status: dict[str, Any] = {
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


def _log(message: str, level: str = "info", category: str = "telegram") -> None:
    """서버 활동 로그에도 남긴다(DB 가 잠겨 있어도 폴링은 계속되게)."""
    logger.log(logging.WARNING if level == "warning" else logging.INFO, message)
    conn = None
    try:
        conn = db.connect()
        db.log(conn, message, level, category=category)
    except Exception:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _telegram_target() -> tuple[str, str]:
    """기존 설정(settings 테이블)의 봇 토큰·chat_id."""
    conn = None
    try:
        conn = db.connect()
        settings = db.get_settings(conn)
        return settings.get("telegram_bot_token", ""), settings.get("telegram_chat_id", "")
    finally:
        if conn is not None:
            conn.close()


def _send_summary(info: dict[str, Any], sender: Optional[Callable[[str], tuple[bool, Optional[str]]]] = None) -> tuple[bool, Optional[str]]:
    text = format_otp_message(info)
    if sender is not None:
        return sender(text)
    token, chat_id = _telegram_target()
    return telegram_client.send_message(token, chat_id, text)


def _should_poll(cfg: dict[str, Any]) -> bool:
    if not cfg.get("enabled") or not cfg.get("configured"):
        return False
    if not getattr(config, "SCHEDULER_ENABLED", True):
        return False
    return (getattr(config, "SERVER_ROLE", "primary") or "primary").strip().lower() == "primary"


def poll_once(
    cfg: Optional[dict[str, Any]] = None,
    connector: Optional[Callable[[dict[str, Any]], Any]] = None,
    sender: Optional[Callable[[str], tuple[bool, Optional[str]]]] = None,
    state: Optional[dict[str, Any]] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """한 번 확인한다. (테스트에서는 connector·sender 를 바꿔 끼운다.)"""
    cfg = cfg or load_config()
    if not cfg.get("configured"):
        return {"ok": False, "error": "Gmail 계정/앱 비밀번호가 설정되지 않았습니다.", "sent": 0}
    current = now or datetime.now(timezone.utc)
    st = state if state is not None else load_state()
    connect = connector or _imap_connect

    result: dict[str, Any] = {"ok": True, "sent": 0, "failed": 0, "checked": 0, "skipped_old": 0}
    imap = None
    try:
        imap = connect(cfg)
        uidvalidity = _uidvalidity(imap)
        last_uid = int(st.get("last_uid") or 0)
        if last_uid and st.get("uidvalidity") and uidvalidity and str(st["uidvalidity"]) != uidvalidity:
            # 메일함이 새로 만들어짐(UID 재사용) → 과거 메일을 보내지 않도록 기준점 재설정
            uids = _all_uids(imap)
            last_uid = max(uids) if uids else 0
            st.update({"last_uid": last_uid, "processed_uids": [], "uidvalidity": uidvalidity,
                       "initialized_at": current.isoformat()})
            save_state(st)
            _log(f"Gmail UIDVALIDITY 변경({uidvalidity}) → 기준점 재설정(UID {last_uid})", "warning", "system")
            result.update({"baseline": last_uid, "initialized": True})
            return result
        if not last_uid:
            uids = _all_uids(imap)
            last_uid = max(uids) if uids else 0
            st.update({"last_uid": last_uid, "processed_uids": [], "uidvalidity": uidvalidity,
                       "initialized_at": current.isoformat()})
            save_state(st)
            _log(f"Gmail 인증번호 감시 기준점 설정: {cfg['username']} INBOX 최신 UID {last_uid} (이전 메일은 보내지 않음)")
            result.update({"baseline": last_uid, "initialized": True})
            return result

        pending = _search_new_uids(imap, last_uid)
        processed = {int(uid) for uid in st.get("processed_uids", []) if str(uid).isdigit()}
        pending = [uid for uid in pending if uid not in processed]
        max_per_cycle = _as_int(
            _env("GMAIL_OTP_MAX_PER_CYCLE") or (cfg.get("max_per_cycle") if isinstance(cfg, dict) else None),
            DEFAULT_MAX_PER_CYCLE,
            1,
            200,
        )
        result["pending"] = len(pending)

        for uid in pending[:max_per_cycle]:
            raw = _fetch_message(imap, uid, int(cfg.get("max_body_bytes") or DEFAULT_MAX_BODY_BYTES))
            if raw is None:
                st["last_uid"] = max(int(st.get("last_uid") or 0), uid)
                continue
            st.setdefault("processed_uids", []).append(uid)
            st["last_uid"] = max(int(st.get("last_uid") or 0), uid)
            result["checked"] += 1
            info = analyze_message(raw)
            if not info:
                save_state(st)
                continue
            info["uid"] = uid
            sent_at = info.get("date")
            max_age_min = int(cfg.get("max_age_min") or 0)
            if sent_at is not None and max_age_min > 0:
                age_min = (current - sent_at.astimezone(timezone.utc)).total_seconds() / 60.0
                if age_min > max_age_min:
                    result["skipped_old"] += 1
                    save_state(st)
                    continue
            ok, error = _send_summary(info, sender)
            if ok:
                result["sent"] += 1
                _status["sent_total"] = int(_status.get("sent_total") or 0) + 1
                _status["last_sent_at"] = current.isoformat()
                _log(f"Gmail 인증번호 텔레그램 발송: {info['sender']}")
            else:
                result["failed"] += 1
                _log(f"Gmail 인증번호 텔레그램 발송 실패: {error or '알 수 없는 오류'}", "warning")
            if "sent_messages" not in result:
                result["sent_messages"] = []
            # 코드 값은 응답·로그에 남기지 않는다(텔레그램 본문에만 들어간다)
            result["sent_messages"].append({"uid": uid, "sender": info["sender"], "sent": ok})
            save_state(st)
        result["last_uid"] = int(st.get("last_uid") or 0)
        result["remaining"] = max(0, len(pending) - max_per_cycle)
        _status["last_uid"] = result["last_uid"]
        return result
    except Exception as exc:  # IMAP 로그인 실패·네트워크 오류 등
        result.update({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        return result
    finally:
        if imap is not None:
            try:
                imap.logout()
            except Exception:
                pass


def _run_loop(interval_sec: int) -> None:
    _status["running"] = True
    _status["started_at"] = datetime.now(timezone.utc).isoformat()
    failures = 0
    while not _stop.is_set():
        started = datetime.now(timezone.utc)
        try:
            outcome = poll_once()
            if outcome.get("ok"):
                failures = 0
                _status["last_error"] = None
            else:
                failures += 1
                _status["last_error"] = outcome.get("error")
                if failures in (1, 3, 10):
                    _log(f"Gmail 인증번호 확인 실패({failures}회): {outcome.get('error')}", "warning", "system")
            _status["last_poll"] = outcome
        except Exception as exc:  # 루프는 절대 죽지 않게
            failures += 1
            _status["last_error"] = f"{type(exc).__name__}: {exc}"
            _log(f"Gmail 인증번호 감시 오류: {_status['last_error']}", "warning", "system")
        finally:
            _status["last_check_at"] = datetime.now(timezone.utc).isoformat()
        wait = interval_sec * (2 if failures >= 3 else 1)
        wait = min(wait, MAX_INTERVAL_SEC)
        _stop.wait(wait)
    _status["running"] = False


def start_monitor(cfg: Optional[dict[str, Any]] = None) -> Optional[threading.Thread]:
    """lifespan 에서 호출. 주 서버가 아니거나 설정이 없으면 아무 것도 하지 않는다."""
    global _thread
    cfg = cfg or load_config()
    with _lock:
        if _thread is not None and _thread.is_alive():
            return _thread
        if not cfg.get("enabled"):
            logger.info("Gmail 인증번호 감시 꺼짐 (GMAIL_OTP_ENABLED/enabled=false)")
            return None
        if not cfg.get("configured"):
            logger.info("Gmail 인증번호 감시 대기: 계정/앱 비밀번호가 아직 없습니다 (%s)", cfg.get("config_file"))
            return None
        if not _should_poll(cfg):
            logger.info(
                "Gmail 인증번호 감시 생략: 이 서버는 주 서버가 아닙니다 (role=%s, scheduler=%s)",
                getattr(config, "SERVER_ROLE", "primary"),
                getattr(config, "SCHEDULER_ENABLED", True),
            )
            return None
        _stop.clear()
        interval = int(cfg.get("interval_sec") or DEFAULT_INTERVAL_SEC)
        thread = threading.Thread(target=_run_loop, args=(interval,), name="gmail-otp", daemon=True)
        thread.start()
        _thread = thread
        logger.info("Gmail 인증번호 감시 시작 (%s초 주기, %s)", interval, cfg["username"])
        return thread


def stop_monitor(timeout: float = 5.0) -> None:
    global _thread
    _stop.set()
    thread = _thread
    _thread = None
    if thread is not None and thread.is_alive():
        thread.join(timeout=timeout)
    _status["running"] = False


def status() -> dict[str, Any]:
    """비밀번호를 뺀 상태(대시보드·점검용)."""
    cfg = load_config()
    path = _config_path()
    try:
        mode = oct(path.stat().st_mode & 0o777)[2:]
        exists = True
    except OSError:
        mode = None
        exists = False
    state = load_state()
    return {
        "enabled": bool(cfg["enabled"]),
        "configured": bool(cfg["configured"]),
        "account": cfg["username"],
        "imap": f"{cfg['imap_host']}:{cfg['imap_port']}",
        "mailbox": cfg["mailbox"],
        "interval_sec": cfg["interval_sec"],
        "polling_this_server": _should_poll(cfg),
        "server_role": getattr(config, "SERVER_ROLE", "primary"),
        "scheduler_enabled": bool(getattr(config, "SCHEDULER_ENABLED", True)),
        "config_file": str(path),
        "config_file_exists": exists,
        "config_file_mode": mode,
        "state_file": str(_state_path()),
        "last_uid": state.get("last_uid"),
        "running": bool(_status.get("running")),
        "started_at": _status.get("started_at"),
        "last_check_at": _status.get("last_check_at"),
        "last_sent_at": _status.get("last_sent_at"),
        "sent_total": int(_status.get("sent_total") or 0),
        "last_error": _status.get("last_error"),
        "last_poll": _status.get("last_poll"),
    }


def check_now() -> dict[str, Any]:
    """/api/gmail-otp/check 용 — 즉시 한 번 확인(5초 안에 이미 확인했으면 건너뛴다)."""
    last = _status.get("last_check_at")
    if last:
        try:
            elapsed = (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds()
        except ValueError:
            elapsed = 999
        if elapsed < 5:
            return {"ok": True, "skipped": True, "reason": "방금 확인했습니다.", **status()}
    outcome = poll_once()
    _status["last_check_at"] = datetime.now(timezone.utc).isoformat()
    _status["last_poll"] = outcome
    if not outcome.get("ok"):
        _status["last_error"] = outcome.get("error")
    return {**outcome, **status()}
