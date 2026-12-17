"""매물장(`/listings` · `/api/listings*`) 비밀번호 잠금 — 로그인·변경·초기화.

매물장만 잠근다. 자동 발신 대시보드(`/`)·기기·스케줄·문자·CCTV·쿠폰·앱 배포 API 는
이 모듈을 쓰지 않으므로 예전과 똑같이 동작한다.

비밀번호는 **평문으로 두지 않는다**
-----------------------------------
`/data/listings_auth.json`(권한 600, `{DATA_DIR}/listings_auth.json`)에
PBKDF2-HMAC-SHA256 해시(`pbkdf2_sha256$반복$salt_b64$hash_b64`)와 세션 서명 키만 둔다.
설정 파일이 없을 때만 **처음 비밀번호의 해시**(`INITIAL_PASSWORD_HASH`, 평문 아님)로
새로 만든다. 환경변수 `LISTINGS_INITIAL_PASSWORD_HASH` 로 바꿔 낄 수 있다.

세션
----
로그인하면 `exp` 와 HMAC 서명을 붙인 토큰을 `listings_session` 쿠키
(HttpOnly · SameSite=Lax · HTTPS 면 Secure, 30일)로 준다. 서버는 세션을 저장하지 않는다.
비밀번호를 바꾸면 서명 키를 새로 만들어 **이전 쿠키·토큰·사진 주소가 모두 무효**가 된다.

API 인증(브라우저 확장프로그램 등)
----------------------------------
1) 세션 쿠키, 2) `X-Listings-Password: <비밀번호>` 헤더, 3) `Authorization: Bearer <토큰>`
셋 중 하나면 통과한다. `<img>` 처럼 헤더를 못 보내는 곳을 위해 사진 주소에는
`?k=<서명>` 을 붙여 내려준다(서명 키를 모르면 만들 수 없고, 비밀번호를 바꾸면 무효).

비밀번호 분실 시 초기화
-----------------------
로그인 화면의 '텔레그램으로 초기화' → 서버가 6자리 일회용 코드(5분)를 텔레그램
(`/api/settings` 의 `telegram_bot_token`·`telegram_chat_id`)으로 보낸다. 화면에서 코드와
새 비밀번호를 넣으면 재설정된다. 텔레그램이 설정되지 않았으면 SSH 안내 문구를 돌려준다.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Optional

from fastapi import HTTPException, Request
from fastapi.responses import Response

from . import config, db, telegram_client

logger = logging.getLogger("auto-dialer.listings_auth")

COOKIE_NAME = "listings_session"
ALGORITHM = "pbkdf2_sha256"
# 처음 비밀번호(사용자 지정)의 PBKDF2 해시 — 평문은 코드·저장소 어디에도 두지 않는다.
INITIAL_PASSWORD_HASH = (
    "pbkdf2_sha256$260000$HnBqbmV9ZvCZISJ0EG5ITQ==$++6bX7DzP22S0kpWkcFOK3UXFN22I8WCzwHXG9N179U="
)
PASSWORD_MIN_LEN = 6
PASSWORD_MAX_LEN = 128
# 세션(쿠키·토큰) 유지 기간 — 30일
SESSION_DAYS = 30
# 인증번호 유효시간 5분 / 확인 시도 5회 / 다시 보내기 최소 간격 30초
RESET_CODE_TTL_SEC = 300
RESET_MAX_TRIES = 5
RESET_COOLDOWN_SEC = 30
TOKEN_VERSION = "v1"

_lock = threading.RLock()
# 같은 비밀번호를 매 요청마다 PBKDF2 로 다시 풀지 않도록, 마지막으로 확인된 값만 기억한다.
_verify_cache: dict[str, str] = {}
# 진행 중인 초기화 코드(메모리에만 둔다 — 5분이면 사라진다).
_reset_state: dict = {}


# --------------------------------------------------------------------------
# 해시
# --------------------------------------------------------------------------
def hash_password(password: str, salt: Optional[bytes] = None, iterations: Optional[int] = None) -> str:
    """비밀번호 → `pbkdf2_sha256$반복$salt_b64$hash_b64` 문자열."""
    rounds = int(iterations or getattr(config, "LISTINGS_AUTH_ITERATIONS", 0) or 260000)
    raw_salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), raw_salt, rounds)
    return "{}${}${}${}".format(
        ALGORITHM,
        rounds,
        base64.b64encode(raw_salt).decode("ascii"),
        base64.b64encode(digest).decode("ascii"),
    )


def _verify_hash(password: str, stored: str) -> bool:
    parts = (stored or "").split("$")
    if len(parts) != 4 or parts[0] != ALGORITHM:
        return False
    try:
        rounds = int(parts[1])
        salt = base64.b64decode(parts[2])
        expected = base64.b64decode(parts[3])
    except (ValueError, TypeError):
        return False
    if rounds <= 0 or not salt or not expected:
        return False
    try:
        got = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), salt, rounds)
    except (ValueError, OverflowError):
        return False
    return hmac.compare_digest(got, expected)


def verify_password(password: str, stored: str) -> bool:
    """비밀번호가 해시와 맞는지(성공한 값은 짧게 기억해 다음 요청을 빠르게 한다)."""
    if not password or not stored:
        return False
    digest = hashlib.sha256(str(password).encode("utf-8")).hexdigest()
    with _lock:
        if _verify_cache.get(digest) == stored:
            return True
    if not _verify_hash(password, stored):
        return False
    with _lock:
        _verify_cache.clear()
        _verify_cache[digest] = stored
    return True


# --------------------------------------------------------------------------
# 설정 파일(`/data/listings_auth.json`)
# --------------------------------------------------------------------------
def auth_path() -> Path:
    """비밀번호 해시·세션 키를 두는 파일 경로."""
    return Path(getattr(config, "LISTINGS_AUTH_PATH", Path(config.DATA_DIR) / "listings_auth.json"))


def _initial_hash() -> str:
    override = (os.getenv("LISTINGS_INITIAL_PASSWORD_HASH") or "").strip()
    if override.startswith(ALGORITHM + "$"):
        return override
    return str(getattr(config, "LISTINGS_INITIAL_PASSWORD_HASH", "") or INITIAL_PASSWORD_HASH)


def _new_config() -> dict:
    return {
        "version": 1,
        "password_hash": _initial_hash(),
        "session_secret": secrets.token_hex(32),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "initial": True,
    }


def _read_config(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if not str(data.get("password_hash") or "").startswith(ALGORITHM + "$"):
        return None
    if not data.get("session_secret"):
        return None
    return data


def _write_config(path: Path, data: dict) -> None:
    """임시 파일에 쓴 뒤 바꿔치기(원자적) — 쓰는 도중에 읽어도 깨지지 않는다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    payload = dict(data)
    payload["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def load_config() -> dict:
    """설정을 읽고(없으면 처음 비밀번호 해시로 만든다) 돌려준다."""
    path = auth_path()
    with _lock:
        data = _read_config(path)
        if data is not None:
            if path.exists():
                try:
                    if path.stat().st_mode & 0o077:
                        os.chmod(path, 0o600)
                except OSError:
                    pass
            return data
        data = _new_config()
        try:
            _write_config(path, data)
            logger.info("매물장 비밀번호 설정 파일을 만들었습니다: %s", path)
        except OSError as exc:  # 디스크가 읽기 전용이어도 서비스는 돈다(재시작하면 초기 비밀번호).
            logger.warning("매물장 비밀번호 설정 파일을 쓰지 못했습니다: %s (%s)", path, exc)
        return data


def init_config() -> None:
    """기동할 때 한 번 — 설정 파일이 없으면 만들어 둔다."""
    load_config()


def password_hash() -> str:
    return str(load_config()["password_hash"])


def session_secret() -> str:
    return str(load_config()["session_secret"])


def is_initial_password() -> bool:
    """아직 처음 비밀번호 그대로인지(화면에 '바꿔 두세요' 안내를 띄운다)."""
    data = load_config()
    return bool(data.get("initial")) or data.get("password_hash") == _initial_hash()


def set_password(new_password: str) -> None:
    """비밀번호를 바꾸고 서명 키를 새로 만든다(이전 세션·토큰·사진 주소가 모두 무효)."""
    password = str(new_password or "")
    if len(password) < PASSWORD_MIN_LEN:
        raise HTTPException(status_code=422, detail=f"새 비밀번호는 {PASSWORD_MIN_LEN}자 이상이어야 합니다.")
    if len(password) > PASSWORD_MAX_LEN:
        raise HTTPException(status_code=422, detail=f"새 비밀번호는 {PASSWORD_MAX_LEN}자 이하여야 합니다.")
    path = auth_path()
    with _lock:
        data = _read_config(path) or _new_config()
        data["password_hash"] = hash_password(password)
        data["session_secret"] = secrets.token_hex(32)
        data["initial"] = False
        data["changed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        _write_config(path, data)
        _verify_cache.clear()
        _reset_state.clear()
    logger.info("매물장 비밀번호를 바꿨습니다(기존 세션 무효).")


def change_password(current_password: str, new_password: str) -> None:
    """현재 비밀번호를 확인한 뒤 새 비밀번호로 바꾼다."""
    if not verify_password(str(current_password or ""), password_hash()):
        raise HTTPException(status_code=400, detail="현재 비밀번호가 맞지 않습니다.")
    if str(current_password or "") == str(new_password or ""):
        raise HTTPException(status_code=422, detail="새 비밀번호가 지금 비밀번호와 같습니다.")
    set_password(new_password)


# --------------------------------------------------------------------------
# 세션 토큰·쿠키
# --------------------------------------------------------------------------
def _sign(secret: str, payload: str) -> str:
    return hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def _session_days() -> int:
    try:
        return max(1, int(getattr(config, "LISTINGS_SESSION_DAYS", SESSION_DAYS) or SESSION_DAYS))
    except (TypeError, ValueError):
        return SESSION_DAYS


def make_token(days: Optional[int] = None) -> tuple[str, int]:
    """서명된 세션 토큰과 만료 시각(epoch 초)."""
    ttl = int(days or _session_days())
    expires_at = int(time.time()) + ttl * 86400
    secret = session_secret()
    token = "{}.{}.{}".format(TOKEN_VERSION, expires_at, _sign(secret, f"{TOKEN_VERSION}:{expires_at}"))
    return token, expires_at


_TOKEN_RE = re.compile(r"^v1\.(\d{9,12})\.([0-9a-f]{64})$")


def check_token(token: Optional[str]) -> bool:
    """토큰 서명·만료 확인(서버에 세션을 저장하지 않는다)."""
    match = _TOKEN_RE.match(str(token or "").strip())
    if not match:
        return False
    expires_at = int(match.group(1))
    if expires_at < int(time.time()):
        return False
    try:
        expected = _sign(session_secret(), f"{TOKEN_VERSION}:{expires_at}")
    except (OSError, ValueError):
        return False
    return hmac.compare_digest(match.group(2), expected)


def is_https(request: Request) -> bool:
    """브라우저가 HTTPS 로 보고 있는지(프록시 뒤에서도 맞게)."""
    forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if forwarded:
        return forwarded == "https"
    return request.url.scheme == "https"


def set_session_cookie(response: Response, request: Request, token: str, expires_at: int) -> None:
    max_age = max(60, int(expires_at) - int(time.time()))
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=is_https(request),
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


def _bearer(authorization: Optional[str]) -> str:
    header = str(authorization or "").strip()
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return ""


def is_authenticated(
    request: Request,
    password_header: Optional[str] = None,
    authorization: Optional[str] = None,
) -> bool:
    """세션 쿠키 · X-Listings-Password 헤더 · Bearer 토큰 중 하나라도 맞으면 통과."""
    if check_token(request.cookies.get(COOKIE_NAME)):
        return True
    token = _bearer(authorization)
    if token and check_token(token):
        return True
    supplied = str(password_header or "").strip()
    if supplied and verify_password(supplied, password_hash()):
        return True
    return False


# --------------------------------------------------------------------------
# 사진·문서 주소 서명(`?k=`) — <img> 는 헤더를 보낼 수 없어서
# --------------------------------------------------------------------------
def media_token(path: str) -> str:
    """경로 하나에 대한 서명(서명 키를 모르면 만들 수 없다)."""
    return _sign(session_secret(), "media:" + str(path))[:32]


def check_media_token(path: str, token: Optional[str]) -> bool:
    supplied = str(token or "").strip()
    if not supplied:
        return False
    try:
        expected = media_token(path)
    except (OSError, ValueError):
        return False
    return hmac.compare_digest(supplied, expected)


def signed_media_url(url: str) -> str:
    """사진 주소에 `?k=` 서명을 붙인다(이미 다른 쿼리가 있으면 `&k=`)."""
    target = str(url or "")
    if not target:
        return target
    token = media_token(target.split("?", 1)[0])
    joiner = "&" if "?" in target else "?"
    return f"{target}{joiner}k={token}"


# --------------------------------------------------------------------------
# 비밀번호 분실 → 텔레그램 인증번호
# --------------------------------------------------------------------------
def _code_digest(code: str) -> str:
    return hmac.new(session_secret().encode("utf-8"), f"reset:{code}".encode("utf-8"), hashlib.sha256).hexdigest()


def _telegram_settings() -> tuple[str, str]:
    conn = db.connect()
    try:
        settings = db.get_settings(conn)
    finally:
        conn.close()
    return (settings.get("telegram_bot_token") or "").strip(), (settings.get("telegram_chat_id") or "").strip()


def telegram_configured() -> bool:
    try:
        token, chat_id = _telegram_settings()
    except Exception:  # noqa: BLE001 - 설정을 못 읽어도 화면은 떠야 한다
        logger.exception("텔레그램 설정을 읽지 못했습니다")
        return False
    return bool(token and chat_id)


def ssh_reset_hint() -> str:
    """텔레그램이 없을 때 안내할 SSH 초기화 방법(설정 파일을 지우면 처음 비밀번호로 돌아간다)."""
    path = auth_path()
    return (
        "텔레그램 봇이 설정되어 있지 않아 인증번호를 보낼 수 없습니다. "
        "서버에 SSH로 접속해 아래 두 줄을 실행하면 비밀번호가 처음 값으로 돌아갑니다.\n"
        f"sudo rm -f {path}\n"
        "sudo systemctl restart auto-dial-server"
    )


def request_reset_code() -> dict:
    """6자리 인증번호를 만들어 텔레그램으로 보낸다(5분 유효 · 30초에 한 번)."""
    now = time.time()
    last_sent = float(_reset_state.get("last_sent") or 0)
    if last_sent and now - last_sent < RESET_COOLDOWN_SEC:
        wait = int(RESET_COOLDOWN_SEC - (now - last_sent)) + 1
        raise HTTPException(
            status_code=429,
            detail=f"인증번호는 {RESET_COOLDOWN_SEC}초에 한 번만 보낼 수 있습니다. {wait}초 뒤에 다시 시도하세요.",
            headers={"Retry-After": str(wait)},
        )
    token, chat_id = _telegram_settings()
    if not (token and chat_id):
        return {"ok": False, "configured": False, "message": ssh_reset_hint(), "ssh_hint": True}

    code = f"{secrets.randbelow(1000000):06d}"
    expires_at = now + RESET_CODE_TTL_SEC
    code_digest = _code_digest(code)
    with _lock:
        _reset_state.clear()
        _reset_state.update(
            {
                "code_digest": code_digest,
                "expires_at": expires_at,
                "tries": 0,
                "last_sent": now,
            }
        )
    text = (
        "🔒 [매물장] 비밀번호 초기화 인증번호\n"
        f"• 인증번호: {code}\n"
        f"• 유효시간: {RESET_CODE_TTL_SEC // 60}분\n"
        "본인이 요청하지 않았다면 이 번호를 쓰지 말고 비밀번호를 바꿔 두세요."
    )
    ok, error = telegram_client.send_message(token, chat_id, text)
    if not ok:
        with _lock:
            _reset_state.clear()
        logger.warning("매물장 초기화 인증번호 전송 실패: %s", error)
        raise HTTPException(status_code=502, detail=f"텔레그램으로 인증번호를 보내지 못했습니다: {error or '알 수 없는 오류'}")
    return {
        "ok": True,
        "configured": True,
        "expires_in": RESET_CODE_TTL_SEC,
        "message": f"텔레그램으로 6자리 인증번호를 보냈습니다. {RESET_CODE_TTL_SEC // 60}분 안에 입력하세요.",
    }


def reset_code_active() -> bool:
    """보낸 인증번호가 아직 유효한지(화면 안내용)."""
    state = _reset_state
    return bool(state.get("code_digest")) and float(state.get("expires_at") or 0) > time.time()


def confirm_reset(code: str, new_password: str) -> None:
    """인증번호를 확인하고 비밀번호를 재설정한다(성공하면 인증번호는 사라진다)."""
    supplied = re.sub(r"\D", "", str(code or ""))
    if len(supplied) != 6:
        raise HTTPException(status_code=422, detail="인증번호 6자리를 입력하세요.")
    state = dict(_reset_state)
    if not state.get("code_digest"):
        raise HTTPException(status_code=400, detail="먼저 '인증번호 받기'를 눌러 주세요.")
    if float(state.get("expires_at") or 0) <= time.time():
        with _lock:
            _reset_state.clear()
        raise HTTPException(status_code=400, detail="인증번호가 만료되었습니다(5분). 다시 받아 주세요.")
    tries = int(state.get("tries") or 0)
    if tries >= RESET_MAX_TRIES:
        with _lock:
            _reset_state.clear()
        raise HTTPException(status_code=429, detail="인증번호를 여러 번 틀렸습니다. 처음부터 다시 받아 주세요.")
    if not hmac.compare_digest(_code_digest(supplied), str(state.get("code_digest") or "")):
        with _lock:
            if _reset_state.get("code_digest") == state.get("code_digest"):
                _reset_state["tries"] = int(_reset_state.get("tries") or 0) + 1
                left = max(0, RESET_MAX_TRIES - int(_reset_state["tries"]))
        raise HTTPException(status_code=400, detail=f"인증번호가 맞지 않습니다. 남은 시도 {left}회.")
    set_password(new_password)


def reset_runtime_state() -> None:
    """테스트 도우미 — 메모리에 남은 인증번호·확인 캐시를 비운다."""
    with _lock:
        _reset_state.clear()
        _verify_cache.clear()
