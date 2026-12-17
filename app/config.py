"""서버 전역 설정.

.env 파일(또는 환경변수)에서 값을 읽어옵니다. 별도 라이브러리 없이
아래 _load_env() 가 server/.env 를 파싱합니다.
"""
from __future__ import annotations

import os
from pathlib import Path
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_env() -> None:
    """server/.env 파일이 있으면 환경변수로 읽어들인다(이미 설정된 값 우선)."""
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_env()

DATA_DIR = Path(os.getenv("DATA_DIR") or (BASE_DIR / "data"))
DB_PATH = Path(os.getenv("DB_PATH") or (DATA_DIR / "autodialer.db"))
# MMS 첨부(사진)를 잠시 보관하는 곳. 재전송·재시도 때 파일을 다시 읽는다.
MEDIA_DIR = Path(os.getenv("MEDIA_DIR") or (DATA_DIR / "media"))

# ── 매물장(중개대상물) 사진 ───────────────────────────────────────
# 매물 사진은 `{MEDIA_DIR}/listings/<매물번호>/<파일명>` 에 둔다.
# 문자 첨부({MEDIA_DIR}/sms/)·자동 발신 DB·CCTV 녹화와는 완전히 분리한다.
LISTING_PHOTO_DIR = Path(os.getenv("LISTING_PHOTO_DIR") or (MEDIA_DIR / "listings"))
# 매물 한 건에 붙일 수 있는 사진 수 / 사진 한 장의 최대 크기(바이트)
LISTING_MAX_PHOTOS = int(os.getenv("LISTING_MAX_PHOTOS", "20"))
LISTING_PHOTO_MAX_BYTES = int(os.getenv("LISTING_PHOTO_MAX_BYTES", str(12 * 1024 * 1024)))
# 주소 → 위경도 지오코딩(무료 Nominatim). 꺼 두면 내장 역·대학 좌표와 주소 키워드만 쓴다.
LISTING_GEOCODE_ENABLED = (os.getenv("LISTING_GEOCODE_ENABLED", "1") or "1").strip().lower() not in (
    "0",
    "false",
    "no",
    "off",
)
LISTING_GEOCODE_URL = (os.getenv("LISTING_GEOCODE_URL") or "https://nominatim.openstreetmap.org/search").strip()
# 지오코딩 응답을 기다리는 최대 시간(초) — 광고 문구 생성이 늦어지지 않게 3초 안에서 끝낸다.
LISTING_GEOCODE_TIMEOUT_SEC = float(os.getenv("LISTING_GEOCODE_TIMEOUT_SEC", "3"))

# ── 매물장 비밀번호 잠금(`app/listings_auth.py`) ─────────────────
# 비밀번호 해시·세션 서명 키를 두는 파일(권한 600). 평문 비밀번호는 저장하지 않는다.
LISTINGS_AUTH_PATH = Path(os.getenv("LISTINGS_AUTH_PATH") or (DATA_DIR / "listings_auth.json"))
# 세션(쿠키·토큰) 유지 기간(일)
LISTINGS_SESSION_DAYS = int(os.getenv("LISTINGS_SESSION_DAYS", "30"))
# PBKDF2 반복 횟수(비밀번호를 만들 때만 쓴다 — 확인은 저장된 반복 수를 따른다)
LISTINGS_AUTH_ITERATIONS = int(os.getenv("LISTINGS_AUTH_ITERATIONS", "260000"))
# 처음 비밀번호의 해시(평문 아님). 비어 있으면 listings_auth.INITIAL_PASSWORD_HASH 를 쓴다.
LISTINGS_INITIAL_PASSWORD_HASH = (os.getenv("LISTINGS_INITIAL_PASSWORD_HASH") or "").strip()
# 공공데이터포털 인증키(건축HUB). 환경변수 DATA_GO_KR_API_KEY 가 없을 때 이 파일에서 읽는다.
LISTINGS_DATA_GO_KR_KEY_PATH = Path(os.getenv("LISTINGS_DATA_GO_KR_KEY_PATH") or (DATA_DIR / "data_go_kr_key"))
# 건축물대장 조회 응답을 기다리는 최대 시간(초)
LISTINGS_LOOKUP_TIMEOUT_SEC = float(os.getenv("LISTINGS_LOOKUP_TIMEOUT_SEC", "8"))

# 안드로이드 앱 APK 배포 폴더. 앱별 하위 폴더(app_id)에 latest.json + APK 를 둔다.
APK_DIR = Path(os.getenv("APK_DIR") or (DATA_DIR / "apks"))
# 앱이 돌려주는 download_url 에 쓸 공개 주소. 비어 있으면 요청 주소를 그대로 쓴다.
PUBLIC_BASE_URL = (os.getenv("PUBLIC_BASE_URL") or "").strip().rstrip("/")
# '자동 매크로' 같은 앱의 매크로 백업(JSON) 보관 폴더. 자동 발신 DB 와는 별개다.
MACRO_BACKUP_DIR = Path(os.getenv("MACRO_BACKUP_DIR") or (DATA_DIR / "macro_backups"))
# 앱 하나에 저장할 수 있는 매크로 백업 개수 상한
MAX_MACRO_BACKUPS = int(os.getenv("MAX_MACRO_BACKUPS", "200"))
# 업로드 허용 APK 최대 크기(바이트)
MAX_APK_BYTES = int(os.getenv("MAX_APK_BYTES", str(300 * 1024 * 1024)))

# 초경량 CCTV: 비밀번호·카메라 토큰·세션 키를 보관하는 설정 파일
CCTV_CONFIG_PATH = Path(os.getenv("CCTV_CONFIG_PATH") or (DATA_DIR / "cctv_config.json"))
# 전 앱 공용 진단 로그 — 앱별·기기별 파일로 저장한다(`/api/apps/<app_id>/logs`).
APP_LOG_DIR = Path(os.getenv("APP_LOG_DIR") or (DATA_DIR / "app_logs"))
# 뷰어가 이 시간(초) 안에 프레임을 요청한 적이 있어야 폰에 전송을 요청한다
CCTV_VIEWER_ACTIVE_SEC = int(os.getenv("CCTV_VIEWER_ACTIVE_SEC", "10"))
# 뷰어 로그인 세션 유지 시간(시간)
CCTV_SESSION_HOURS = int(os.getenv("CCTV_SESSION_HOURS", "72"))
# 카메라가 올리는 JPEG 한 장의 최대 크기(바이트)
CCTV_MAX_FRAME_BYTES = int(os.getenv("CCTV_MAX_FRAME_BYTES", str(4 * 1024 * 1024)))
# 폰 앱에 알려 주는 하트비트 주기(초)
CCTV_HEARTBEAT_SEC = int(os.getenv("CCTV_HEARTBEAT_SEC", "4"))
# 폰이 보내 준 녹화(구간)를 뷰어가 재생할 수 있게 잠시 풀어 두는 폴더.
# 자동 발신 DB(/data/autodialer.db)와 매크로 백업(macro_backups)과는 완전히 별개다.
CCTV_RECORDING_DIR = Path(os.getenv("CCTV_RECORDING_DIR") or (DATA_DIR / "cctv_recordings"))
# 뷰어 재생용으로 서버에 잠시 보관하는 녹화 사본의 전체 용량 상한.
#   · CCTV_CACHE_MAX_BYTES 가 있으면 그 값을 바이트로 그대로 쓴다.
#   · 없으면 CCTV_RECORDING_CACHE_MB(MB) → 그것도 없으면 역할별 기본값.
#     주 서버(오라클) 2048MB, 예비 서버(Render 무료 512MB) 100MB — 메모리·디스크를 넘기지 않게.
_CCTV_CACHE_DEFAULT_MB = {"fallback": 100}


def _cctv_cache_max_bytes() -> int:
    raw_bytes = (os.getenv("CCTV_CACHE_MAX_BYTES") or "").strip()
    if raw_bytes:
        try:
            return max(0, int(raw_bytes))
        except ValueError:
            pass
    raw_mb = (os.getenv("CCTV_RECORDING_CACHE_MB") or "").strip()
    if raw_mb:
        try:
            return max(0, int(raw_mb)) * 1024 * 1024
        except ValueError:
            pass
    return _CCTV_CACHE_DEFAULT_MB.get((os.getenv("SERVER_ROLE") or "").strip(), 2048) * 1024 * 1024


CCTV_CACHE_MAX_BYTES = _cctv_cache_max_bytes()
# 예전 이름(코드·문서 호환). 실제 상한은 CCTV_CACHE_MAX_BYTES 를 본다.
CCTV_RECORDING_CACHE_MB = CCTV_CACHE_MAX_BYTES // (1024 * 1024)
# 초경량 CCTV 앱·서버 설정 백업 보관 폴더.
# 자동 발신 DB(/data/autodialer.db)·매크로 백업(macro_backups)·녹화(cctv_recordings)와 완전히 분리한다.
CCTV_SETTINGS_BACKUP_DIR = Path(os.getenv("CCTV_SETTINGS_BACKUP_DIR") or (DATA_DIR / "cctv_settings_backups"))
# 앱 하나에 저장할 수 있는 설정 백업 개수 상한
MAX_SETTINGS_BACKUPS = int(os.getenv("MAX_SETTINGS_BACKUPS", "100"))
# '쿠폰 관리' 앱 설정 백업 보관 폴더 (전 앱 공통 표준 7번).
# 자동 발신 DB·매크로 백업·CCTV 녹화·CCTV 설정 백업과 완전히 분리한다.
COUPON_SETTINGS_BACKUP_DIR = Path(os.getenv("COUPON_SETTINGS_BACKUP_DIR") or (DATA_DIR / "coupon_settings_backups"))
# '자동 발신' 앱 설정 백업 보관 폴더 (전 앱 공통 표준 7번).
# 자동 발신 DB(autodialer.db)·매크로 백업·CCTV·쿠폰 설정 백업과 완전히 분리한다.
AUTO_DIALER_SETTINGS_BACKUP_DIR = Path(
    os.getenv("AUTO_DIALER_SETTINGS_BACKUP_DIR") or (DATA_DIR / "auto_dialer_settings_backups")
)
# '쿠폰 관리' 쿠폰·이미지 동기화(여러 기기 공동 관리) 보관 폴더.
# 쿠폰 하나에 JSON 파일 하나(삭제 표시 포함) + 사진(images/<id>.jpg)으로 둔다.
# 자동 발신 DB·매크로 백업·CCTV·쿠폰 설정 백업과 완전히 분리한다.
COUPON_SYNC_DIR = Path(os.getenv("COUPON_SYNC_DIR") or (DATA_DIR / "coupon_sync"))
# 쿠폰 사진 한 장의 최대 크기(바이트) — 앱은 2200px JPEG 로 저장한다.
COUPON_SYNC_MAX_IMAGE_BYTES = int(os.getenv("COUPON_SYNC_MAX_IMAGE_BYTES", str(8 * 1024 * 1024)))

# ── 예비 서버(Render) 동기화 ─────────────────────────────────────
# 이 서버가 다른 서버(주 서버)에서 데이터를 받아 올 때 쓰는 원본 주소.
# 비어 있으면 동기화는 꺼진 채 동작한다(주 서버인 오라클은 비워 둔다).
SYNC_SOURCE_URL = (os.getenv("SYNC_SOURCE_URL") or "").strip().rstrip("/")
# 동기화 API(내보내기/받기/상태)의 공용 비밀 키. **비어 있으면 API 가 아예 잠긴다(403)**.
SYNC_API_KEY = (os.getenv("SYNC_API_KEY") or "").strip()
# 주 서버에서 데이터를 다시 받아 오는 주기(초). 0 이면 기동할 때 한 번만 받는다.
SYNC_INTERVAL_SEC = int(os.getenv("SYNC_INTERVAL_SEC", "300"))
# 이 서버의 역할(primary · fallback) — /api/sync/status 에 그대로 보여 준다.
SERVER_ROLE = (os.getenv("SERVER_ROLE") or "primary").strip()
# 기동할 때 동기화를 기다리는 최대 시간(초). 넘으면 기동을 먼저 끝내고 백그라운드에서 마무리한다.
SYNC_STARTUP_TIMEOUT_SEC = int(os.getenv("SYNC_STARTUP_TIMEOUT_SEC", "20"))

# ── 예비 서버의 APK 배포(GitHub Releases) ────────────────────────
# 주 서버가 죽어도 APK 를 내려받을 수 있게, 같은 APK 를 GitHub Release 에도 올려 둔다.
# 예비 서버에 APK 파일이 없으면 이 릴리스의 자산으로 307 리다이렉트(또는 분할 자산을 이어 붙여 전송)한다.
APK_GITHUB_BASE_URL = (
    os.getenv("APK_GITHUB_BASE_URL")
    or "https://github.com/kinghwon/auto-dial-server/releases/download/apps-latest"
).strip().rstrip("/")
# 릴리스에 함께 올린 apps.json(앱별 자산 이름·크기·sha256). 분할 자산 목록도 여기서 읽는다.
APK_GITHUB_MANIFEST_URL = (
    os.getenv("APK_GITHUB_MANIFEST_URL") or (f"{APK_GITHUB_BASE_URL}/apps.json" if APK_GITHUB_BASE_URL else "")
).strip()
# /api/apps/<app>/upload 로 APK 를 올릴 때 GitHub Release 까지 함께 갱신하려면 토큰(contents: write)을 넣는다.
# 비어 있으면 GitHub 갱신만 건너뛴다(업로드 자체는 그대로 성공).
GITHUB_APPS_TOKEN = (os.getenv("GITHUB_APPS_TOKEN") or "").strip()
GITHUB_APPS_REPO = (os.getenv("GITHUB_APPS_REPO") or "kinghwon/auto-dial-server").strip()
GITHUB_APPS_RELEASE_TAG = (os.getenv("GITHUB_APPS_RELEASE_TAG") or "apps-latest").strip()

# ── Gmail 인증번호(OTP) 메일 감시 ─────────────────────────────────
# 서버가 Gmail IMAP 을 주기적으로 확인해 인증번호 메일을 텔레그램으로 요약한다.
# **앱 비밀번호는 저장소에 두지 않는다** — 서버 전용 환경변수(GMAIL_OTP_APP_PASSWORD)
# 또는 <DATA_DIR>/gmail_otp_config.json(권한 600)에만 둔다.
GMAIL_OTP_CONFIG_PATH = Path(os.getenv("GMAIL_OTP_CONFIG_PATH") or (DATA_DIR / "gmail_otp_config.json"))
GMAIL_OTP_STATE_PATH = Path(os.getenv("GMAIL_OTP_STATE_PATH") or (DATA_DIR / "gmail_otp_state.json"))
# 감시 사용 여부(테스트에서는 0 으로 끈다)
GMAIL_OTP_ENABLED = (os.getenv("GMAIL_OTP_ENABLED", "1") or "1").strip().lower() not in (
    "0",
    "false",
    "no",
    "off",
)
# 확인 주기(초). 15~20초 권장.
GMAIL_OTP_INTERVAL_SEC = int(os.getenv("GMAIL_OTP_INTERVAL_SEC", "18"))

# ── 문자 첨부(media/) 동기화 ──────────────────────────────────────
# 예비 서버에서도 문자 사진을 볼 수 있게 동기화 압축에 media/ 를 담는다.
# 파일 하나·전체 상한을 두어 압축이 커지지 않게 한다(예비 서버는 디스크가 임시다).
MEDIA_SYNC_MAX_FILE_BYTES = int(os.getenv("MEDIA_SYNC_MAX_FILE_BYTES", str(20 * 1024 * 1024)))
MEDIA_SYNC_MAX_TOTAL_BYTES = int(os.getenv("MEDIA_SYNC_MAX_TOTAL_BYTES", str(40 * 1024 * 1024)))

TZ_NAME = os.getenv("APP_TZ", "Asia/Seoul")
TZ = ZoneInfo(TZ_NAME)

# 대시보드/앱 공통 API 키. 비어 있으면 인증 없이 동작한다(내부망 전용).
API_KEY = (os.getenv("SERVER_API_KEY") or "").strip()

# 이 시간(초) 안에 하트비트가 없으면 오프라인으로 표시
ONLINE_TIMEOUT_SEC = int(os.getenv("ONLINE_TIMEOUT_SEC", "90"))

# 스케줄러 사용 여부(테스트에서는 0 으로 끈다)
SCHEDULER_ENABLED = (os.getenv("SCHEDULER_ENABLED", "1") or "1").strip().lower() not in ("0", "false", "no", "off")

# 스케줄러가 만기된 스케줄을 확인하는 주기(초)
SCHEDULER_INTERVAL_SEC = int(os.getenv("SCHEDULER_INTERVAL_SEC", "10"))

# 기기가 가져간 작업이 이 시간(초) 넘게 응답이 없으면 회수한다
TASK_TIMEOUT_SEC = int(os.getenv("TASK_TIMEOUT_SEC", "900"))

# 앱이 서버에 묻는 기본 주기(초) - 앱이 자체 설정을 쓰면 그 값이 우선
DEFAULT_POLL_INTERVAL_SEC = int(os.getenv("DEFAULT_POLL_INTERVAL_SEC", "5"))


# 텔레그램 전송 재시도 최대 횟수
TELEGRAM_MAX_ATTEMPTS = int(os.getenv("TELEGRAM_MAX_ATTEMPTS", "3"))

# MMS 첨부 한 건 최대 크기(바이트). 앱이 1.5MB 넘는 사진은 줄여서 보내지만 서버에서도 막는다.
MAX_ATTACHMENT_BYTES = int(os.getenv("MAX_ATTACHMENT_BYTES", str(6 * 1024 * 1024)))
# 한 문자에 붙일 수 있는 첨부 개수
MAX_SMS_ATTACHMENTS = 10

DEFAULT_CALL_MAX_SEC = 30
MAX_CALL_MAX_SEC = 3600
MAX_REPEAT_COUNT = 1000
# 한 스케줄 1회 실행에서 만들 수 있는 최대 발신 건수 (총 발신 횟수 상한)
MAX_TOTAL_CALLS = 5000

HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8000"))
