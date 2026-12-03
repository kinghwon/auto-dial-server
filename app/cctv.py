"""초경량 CCTV 중계 모듈.

폰(안드로이드 4.4 카메라 앱)이 올려 주는 JPEG 한 장을 **메모리에만** 들고 있다가,
로그인한 뷰어가 보고 있을 때만 폰에 "지금 보내라"고 알려 주는 방식이다.

· 디스크에 영상을 저장하지 않는다(디스크 사용 0MB) — 최신 프레임 1장이 메모리에만 있다.
· 뷰어가 최근 CCTV_VIEWER_ACTIVE_SEC(기본 10초) 안에 프레임을 요청한 적이 없으면
  streaming_wanted=false 를 돌려줘 폰이 대기 중 트래픽을 쓰지 않게 한다.
· 뷰어 페이지·영상·제어 API 는 모두 로그인(쿠키 세션 또는 HTTP Basic)이 필요하다.
· 카메라 업로드·하트비트는 CCTV_CAMERA_TOKEN 헤더가 있어야 한다.

비밀번호·카메라 토큰·세션 서명 키는 /data/cctv_config.json 에 저장한다(파일 권한 600).
처음 실행할 때 추측하기 어려운 값을 자동으로 만들어 둔다.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from . import app_logs, cctv_page, config, settings_store

logger = logging.getLogger("auto-dialer.cctv")

COOKIE_NAME = "cctv_session"
PASSWORD_ITERATIONS = 120_000
ALLOWED_COMMANDS = {
    "front",
    "back",
    "flash_on",
    "flash_off",
    "quality_low",
    "quality_mid",
    "quality_high",
    "fps",
}
# 뷰어·앱에서 고를 수 있는 초당 프레임
FPS_CHOICES = (1, 2, 3, 5, 8, 10)
DEFAULT_FPS = 3
# 이 시간(초) 동안 하트비트가 없으면 그 기기는 오프라인으로 본다.
DEVICE_ONLINE_SEC = 20
DEVICE_KEY_MAX = 64
LOGIN_MAX_FAILS = 5
LOGIN_LOCK_SEC = 10 * 60
# 앱이 보내는 진단 로그: 디스크에는 쓰지 않고 메모리에 최근 1000줄만 들고 있는다.
LOG_MAX_LINES = 1000
# 한 번의 요청에서 받아 주는 로그 줄 수 상한(앱이 밀린 로그를 몰아 보낼 때 대비)
LOG_MAX_LINES_PER_POST = 200
# 로그 한 줄(스택트레이스는 여러 줄) 최대 길이
LOG_MAX_CHARS = 4000

# --- 폰에 저장된 녹화(사진 프레임 + 소리) --------------------------------------
# 구간 이름은 폰이 만든 값(예: seg-1764402612345). 경로에 쓰이므로 모양을 검사한다.
RECORDING_ID_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_-]{0,47}$")
# 한 기기가 알려 줄 수 있는 구간(목록) 수 상한
RECORDING_MAX_ENTRIES = 500
# 폰이 올리는 녹화 zip 최대 크기(바이트)
RECORDING_MAX_ZIP_BYTES = 400 * 1024 * 1024
# 뷰어가 요청한 녹화가 이 시간(초) 안에 올라오지 않으면 요청을 버린다.
RECORDING_REQUEST_TIMEOUT_SEC = 180
# 서버가 zip 에서 풀어 주는 파일 수·바이트 상한(안전장치)
RECORDING_MAX_FILES = 20000


def _now() -> float:
    """현재 시각(초). 테스트에서 monkeypatch 로 바꿔 쓴다."""
    return time.time()


def _now_text() -> str:
    """사람이 읽는 시각(서버 시간대, 기본 Asia/Seoul)."""
    return datetime.now(config.TZ).strftime("%Y-%m-%d %H:%M:%S")


def _config_path() -> Path:
    path = getattr(config, "CCTV_CONFIG_PATH", None)
    if path is None:
        path = Path(config.DATA_DIR) / "cctv_config.json"
    return Path(path)


# --------------------------------------------------------------------------
# 설정 파일 (비밀번호 해시·카메라 토큰·세션 서명 키)
# --------------------------------------------------------------------------
_READABLE = "abcdefghjkmnpqrstuvwxyz23456789"


def _readable_secret(groups: int = 4, size: int = 4) -> str:
    """눈으로 읽고 옮겨 적기 쉬운 임의 문자열(예: k7fm-2xqd-9wrt-h3np)."""
    parts = ["".join(secrets.choice(_READABLE) for _ in range(size)) for _ in range(groups)]
    return "-".join(parts)


def hash_password(password: str, salt: Optional[bytes] = None, iterations: int = PASSWORD_ITERATIONS) -> str:
    """PBKDF2-HMAC-SHA256 해시 문자열(pbkdf2_sha256$반복$salt_b64$hash_b64)."""
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "pbkdf2_sha256${}${}${}".format(
        iterations,
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(digest).decode("ascii"),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt_b64, hash_b64 = (stored or "").split("$")
        if algo != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iterations))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, expected)


def _new_config(password: Optional[str] = None, camera_token: Optional[str] = None) -> dict:
    return {
        "username": "admin",
        "password_hash": hash_password(password or _readable_secret()),
        "camera_token": camera_token or secrets.token_hex(16),
        "session_secret": secrets.token_hex(32),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def _save_config(data: dict) -> None:
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(path)


def load_config(create: bool = True) -> dict:
    """설정 파일을 읽고, 없으면 새로 만든다."""
    path = _config_path()
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.error("cctv_config.json 을 읽지 못했습니다: %s", exc)
            data = None
        if isinstance(data, dict) and data.get("password_hash") and data.get("camera_token"):
            data.setdefault("username", "admin")
            if not data.get("session_secret"):
                data["session_secret"] = secrets.token_hex(32)
                _save_config(data)
            return data
    if not create:
        raise HTTPException(status_code=503, detail="CCTV 설정이 없습니다.")
    data = _new_config()
    _save_config(data)
    logger.info("CCTV 설정을 새로 만들었습니다: %s", path)
    return data


def set_viewer_password(new_password: str) -> None:
    if len(new_password or "") < 6:
        raise HTTPException(status_code=400, detail="비밀번호는 6자 이상이어야 합니다.")
    data = load_config()
    data["password_hash"] = hash_password(new_password)
    _save_config(data)
    logger.info("CCTV 뷰어 비밀번호를 변경했습니다.")


def regenerate_camera_token() -> str:
    data = load_config()
    data["camera_token"] = secrets.token_hex(16)
    _save_config(data)
    logger.info("CCTV 카메라 토큰을 새로 만들었습니다.")
    return data["camera_token"]


# --------------------------------------------------------------------------
# 메모리 상태 -- 기기별로 독립된 카메라 슬롯
#   최신 프레임 1장 + 카메라 상태 + 제어 큐 + 뷰어 활동 시각을 기기마다 따로 둔다.
#   디스크에는 아무것도 쓰지 않는다.
# --------------------------------------------------------------------------
def normalize_device_key(raw) -> str:
    """기기 ID·이름을 딕셔너리 키와 URL 에 쓸 수 있는 짧은 문자열로 만든다.

    예: "LENOVO TB371FC" -> "lenovo-tb371fc", "갤럭시 S23+" -> "갤럭시-s23"
    """
    text = str(raw or "").strip().lower()
    if not text:
        return ""
    chars: list[str] = []
    for ch in text:
        if ch.isalnum():
            chars.append(ch)
        elif ch in " -_.:/|,":
            chars.append("-")
    key = "".join(chars)
    while "--" in key:
        key = key.replace("--", "-")
    return key.strip("-.")[:DEVICE_KEY_MAX]


def _camera_device_key(device_id: str = "", device_name: str = "") -> str:
    """폰이 보낸 고유 ID(없으면 기기 이름)로 슬롯 키를 만든다."""
    return normalize_device_key(device_id) or normalize_device_key(device_name) or "default"


class _Device:
    """카메라 한 대의 메모리 슬롯."""

    def __init__(self, key: str, device_id: str = "") -> None:
        self.key = key
        self.device_id = device_id or key
        self.frame: Optional[bytes] = None
        self.frame_seq = 0
        self.frame_at = 0.0
        self.camera: dict = {}
        self.camera_seen = 0.0
        self.commands: list[str] = []
        self.viewer_last = 0.0
        self.viewer_streams = 0
        # 뷰어가 '촬영 중지'(실시간 보기 정지)를 눌렀는지 — 폰에 영상을 요청하지 않는다.
        self.viewer_paused = False
        self.frames_from_camera = 0
        # 폰이 알려 준 녹화 목록(구간)과 뷰어가 요청한 구간
        self.recordings: list[dict] = []
        self.recordings_at = 0.0
        self.recordings_total = 0
        self.recordings_capacity = 0
        self.recording_request: Optional[dict] = None
        self.recording_error = ""
        # 뷰어가 폰에 지워 달라고 한 구간(다음 하트비트에 폰이 지우고 목록을 다시 보낸다)
        self.recording_delete: Optional[dict] = None
        # 뷰어 재생용으로 풀어 둔 구간: id -> {dir, frames, audio, started_at, bytes, at}
        self.recording_cache: dict[str, dict] = {}

    @property
    def name(self) -> str:
        return str(self.camera.get("device_name") or self.key)

    def online(self) -> bool:
        return self.camera_seen > 0 and (_now() - self.camera_seen) < DEVICE_ONLINE_SEC

    def reset(self) -> None:
        self.frame = None
        self.frame_seq = 0
        self.frame_at = 0.0
        self.camera = {}
        self.camera_seen = 0.0
        self.commands = []
        self.viewer_last = 0.0
        self.viewer_streams = 0
        self.viewer_paused = False
        self.frames_from_camera = 0
        self.recordings = []
        self.recordings_at = 0.0
        self.recordings_total = 0
        self.recordings_capacity = 0
        self.recording_request = None
        self.recording_error = ""
        self.recording_delete = None
        self.recording_cache = {}


class _Registry:
    """기기 슬롯 모음 + 앱 진단 로그(전체 공용)."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.devices: dict[str, _Device] = {}
        self.logs: list[dict] = []

    def reset(self) -> None:
        with self.lock:
            self.devices = {}
            self.logs = []

    def get(self, key: Optional[str]) -> Optional[_Device]:
        if not key:
            return None
        with self.lock:
            return self.devices.get(key)

    def ensure(self, key: str, device_id: str = "", device_name: str = "") -> _Device:
        with self.lock:
            device = self.devices.get(key)
            if device is None:
                device = _Device(key, device_id)
                # 기기가 붙기 전에 뷰어가 보낸 명령은 'default' 자리표시자에 쌓여 있다.
                # 첫 실제 기기가 등록되면 그 명령을 넘겨 받는다(하위 호환).
                placeholder = self.devices.get("default")
                if key != "default" and placeholder is not None and not placeholder.camera_seen:
                    device.commands = list(placeholder.commands)
                    device.viewer_last = placeholder.viewer_last
                    self.devices.pop("default", None)
                # v1.0.3 처럼 기기 이름으로만 등록되던 옛 자리를 새 기기(device_id)로 합친다.
                # (업데이트 후 같은 폰이 온라인·오프라인 두 탭으로 보이지 않게)
                legacy_key = normalize_device_key(device_name)
                if legacy_key and legacy_key != key:
                    legacy = self.devices.get(legacy_key)
                    if legacy is not None and not str(legacy.camera.get("device_id") or ""):
                        device.frame = legacy.frame or device.frame
                        device.frame_seq = max(device.frame_seq, legacy.frame_seq)
                        device.frame_at = legacy.frame_at or device.frame_at
                        device.camera.update(legacy.camera)
                        device.camera_seen = legacy.camera_seen
                        device.commands = list(legacy.commands) + list(device.commands)
                        device.viewer_last = max(device.viewer_last, legacy.viewer_last)
                        device.viewer_streams = legacy.viewer_streams
                        device.frames_from_camera = legacy.frames_from_camera
                        self.devices.pop(legacy_key, None)
                        logger.info("CCTV 옛 기기 자리(%s)를 새 기기(%s)로 합쳤습니다.", legacy_key, key)
                self.devices[key] = device
                logger.info("CCTV 기기 등록: %s (%s)", key, device.name)
            elif device_id and not device.device_id:
                device.device_id = device_id
            return device

    def ordered(self) -> list[_Device]:
        """온라인 기기 먼저, 그다음 최근에 들은 기기 순."""
        with self.lock:
            items = list(self.devices.values())
        items.sort(key=lambda d: (0 if d.online() else 1, -(d.camera_seen or 0), -(d.frame_at or 0), d.key))
        return items

    def pick(self, key: Optional[str] = None) -> Optional[_Device]:
        """지정한 기기, 없으면 최근 온라인 기기(하위 호환: 기기 미지정 호출)."""
        if key and str(key).strip():
            wanted = normalize_device_key(key)
            device = self.get(wanted)
            if device is not None:
                return device
            # 키가 아니라 기기 ID 로 온 경우도 받아 준다
            with self.lock:
                for item in self.devices.values():
                    if normalize_device_key(item.device_id) == wanted:
                        return item
            return None
        items = self.ordered()
        return items[0] if items else None


_state = _Registry()
_login_fails: dict[str, list[float]] = {}


def reset_state() -> None:
    """테스트에서 메모리 상태를 비운다."""
    _state.reset()
    _login_fails.clear()


def _viewer_active(device: _Device) -> bool:
    """이 기기의 영상을 지금 뷰어가 보고 있는가.

    뷰어가 [촬영 중지](실시간 보기 정지)를 누른 기기는 상태를 조회해도
    폰에 영상을 요청하지 않는다 — 폰의 데이터·배터리를 아낀다.
    """
    window = float(getattr(config, "CCTV_VIEWER_ACTIVE_SEC", 10) or 10)
    with _state.lock:
        if device.viewer_paused:
            return False
        last = device.viewer_last
        streams = device.viewer_streams
    return streams > 0 or (_now() - last) <= window


def _touch_viewer(device: Optional[_Device]) -> None:
    if device is None:
        return
    with _state.lock:
        device.viewer_last = _now()


def _append_logs(
    lines: list,
    device: str = "",
    version: str = "",
    source: str = "",
    device_key: str = "",
) -> int:
    """폰이 보낸 로그 줄을 메모리와 **전 앱 공용 로그 저장소**에 함께 남긴다.

    메모리에는 최근 LOG_MAX_LINES 줄만 두고(웹 뷰어가 바로 봄),
    공용 저장소(`app_logs`)에는 앱별·기기별 파일로 최근 500줄을 남겨
    서버를 다시 켜도 분석할 수 있게 한다.
    """
    if not isinstance(lines, list):
        return 0
    accepted = 0
    with _state.lock:
        for raw in lines[:LOG_MAX_LINES_PER_POST]:
            text = str(raw if raw is not None else "")
            if not text.strip():
                continue
            if len(text) > LOG_MAX_CHARS:
                text = text[:LOG_MAX_CHARS] + " …(잘림)"
            _state.logs.append(
                {
                    "at": _now_text(),
                    "at_epoch": round(_now(), 3),
                    "device": str(device or "")[:80],
                    "device_key": str(device_key or "")[:DEVICE_KEY_MAX],
                    "version": str(version or "")[:32],
                    "source": str(source or "")[:16],
                    "line": text,
                }
            )
            accepted += 1
        if len(_state.logs) > LOG_MAX_LINES:
            del _state.logs[: len(_state.logs) - LOG_MAX_LINES]
    try:
        app_logs.record("cctv", device_key, device, version, lines, source or "camera")
    except Exception as exc:   # 로그 저장 실패가 카메라 동작을 막지 않게
        logger.warning("CCTV 로그를 공용 저장소에 남기지 못했습니다: %s", exc)
    return accepted


# --------------------------------------------------------------------------
# 폰에 저장된 녹화(구간) — 목록은 메모리에, 재생용 사본만 디스크에 잠시 둔다
#
#   · 원본은 폰 저장소다. 뷰어가 한 구간을 고르면 폰이 zip 으로 올려 주고,
#     서버는 그것을 풀어 프레임·소리를 뷰어에 내준다(용량 상한을 두고 오래된 것부터 지운다).
#   · 자동 발신 DB(/data/autodialer.db)와 macro_backups 는 건드리지 않는다.
# --------------------------------------------------------------------------
def _recording_root() -> Path:
    root = getattr(config, "CCTV_RECORDING_DIR", None)
    if root is None:
        root = Path(config.DATA_DIR) / "cctv_recordings"
    return Path(root)


def _recording_cache_limit_bytes() -> int:
    """서버에 잠시 보관하는 녹화 사본의 전체 용량 상한(바이트).

    예비 서버(Render 무료 512MB)는 config 의 역할별 기본값(100MB)이 작용하고,
    주 서버(오라클)는 2GB 다. CCTV_CACHE_MAX_BYTES 환경변수로 덮어쓸 수 있다.
    """
    raw = getattr(config, "CCTV_CACHE_MAX_BYTES", None)
    if raw is None:
        try:
            return max(0, int(getattr(config, "CCTV_RECORDING_CACHE_MB", 2048) or 0)) * 1024 * 1024
        except (TypeError, ValueError):
            return 0
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def _recording_upload_max_bytes() -> int:
    """폰이 한 번에 올릴 수 있는 녹화 zip 상한. 예비 서버에서는 작게 잡아 메모리·디스크를 보호한다."""
    raw = (os.getenv("CCTV_UPLOAD_MAX_BYTES") or "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    if (getattr(config, "SERVER_ROLE", "primary") or "").strip() == "fallback":
        return min(RECORDING_MAX_ZIP_BYTES, 80 * 1024 * 1024)
    return RECORDING_MAX_ZIP_BYTES


def valid_recording_id(value) -> str:
    """폰이 만든 구간 이름(seg-1764402612345)인지 확인한다(경로 탈출 방지)."""
    text = str(value or "").strip()
    return text if RECORDING_ID_RE.match(text) else ""


def _dir_bytes(path: Path) -> int:
    total = 0
    try:
        for item in path.rglob("*"):
            if item.is_file():
                try:
                    total += item.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _drop_cached_recording(device: "_Device", segment: str) -> None:
    entry = device.recording_cache.pop(segment, None)
    if not entry:
        return
    shutil.rmtree(entry.get("dir"), ignore_errors=True)


def _prune_recording_cache() -> None:
    """서버 사본 전체가 상한을 넘으면 가장 오래 전에 풀어 둔 구간부터 지운다."""
    limit = _recording_cache_limit_bytes()
    if limit <= 0:
        return
    with _state.lock:
        entries = []
        for device in _state.devices.values():
            for segment, entry in device.recording_cache.items():
                entries.append((float(entry.get("at") or 0), device, segment, entry))
    entries.sort(key=lambda item: item[0])
    total = sum(int(entry.get("bytes") or 0) for _, _, _, entry in entries)
    for _, device, segment, entry in entries:
        if total <= limit:
            break
        with _state.lock:
            _drop_cached_recording(device, segment)
        total -= int(entry.get("bytes") or 0)


def _extract_recording(zip_path: Path, target: Path) -> dict:
    """폰이 올린 zip 을 풀어 프레임·소리로 나눈다(안전한 이름만 받는다)."""
    frames: list[int] = []
    frames_dir = target / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    audio_path: Optional[Path] = None
    audio_name = ""
    audio_type = "audio/aac"
    started_at = 0
    duration_ms = 0
    written = 0
    extracted = 0
    max_bytes = max(RECORDING_MAX_ZIP_BYTES, 1) * 2
    try:
        with zipfile.ZipFile(zip_path) as archive:
            for info in archive.infolist():
                if info.is_dir() or written >= RECORDING_MAX_FILES or extracted > max_bytes:
                    continue
                name = info.filename.replace("\\", "/")
                if not name or name.startswith("/") or ".." in name.split("/"):
                    continue
                base = name.rsplit("/", 1)[-1]
                lower = base.lower()
                if lower.startswith("f") and lower.endswith(".jpg") and lower[1:-4].isdigit():
                    offset = int(lower[1:-4])
                    with archive.open(info) as src, open(frames_dir / ("f%08d.jpg" % offset), "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    frames.append(offset)
                    extracted += max(0, int(info.file_size or 0))
                    written += 1
                elif lower in ("audio.aac", "audio.m4a", "audio.mp4") and audio_path is None:
                    audio_name = "audio.m4a" if lower.endswith(("m4a", "mp4")) else "audio.aac"
                    audio_type = "audio/mp4" if audio_name.endswith("m4a") else "audio/aac"
                    audio_path = target / audio_name
                    with archive.open(info) as src, open(audio_path, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    extracted += max(0, int(info.file_size or 0))
                    written += 1
                elif lower == "meta.json":
                    try:
                        meta = json.loads(archive.read(info).decode("utf-8"))
                        started_at = int(meta.get("started_at") or 0)
                        duration_ms = int(meta.get("duration_ms") or 0)
                    except (ValueError, TypeError, OSError):
                        started_at = int(started_at or 0)
    except (zipfile.BadZipFile, OSError) as exc:
        raise HTTPException(status_code=400, detail="녹화 zip 을 풀지 못했습니다.") from exc
    frames.sort()
    if not duration_ms and frames:
        duration_ms = int(frames[-1]) + 1
    return {
        "frames": frames,
        "audio": audio_path is not None and audio_path.is_file(),
        "audio_name": audio_name or "audio.aac",
        "audio_type": audio_type,
        "started_at": started_at,
        "duration_ms": duration_ms,
        "bytes": _dir_bytes(target),
    }


def _media_response(request: Request, path: Path, media_type: str, cache_seconds: int = 86400) -> Response:
    """녹화 프레임·소리 파일을 내준다(Range 요청도 받아 준다 — 소리 되감기)."""
    if not path.is_file():
        raise HTTPException(status_code=404, detail="파일이 없습니다.")
    size = path.stat().st_size
    headers = {"Cache-Control": "private, max-age={}".format(cache_seconds), "Accept-Ranges": "bytes"}
    range_header = (request.headers.get("range") or "").strip()
    if range_header.lower().startswith("bytes=") and size > 0:
        spec = range_header[6:].split(",")[0].strip()
        start_text, _, end_text = spec.partition("-")
        try:
            start = int(start_text) if start_text else 0
            end = int(end_text) if end_text else size - 1
        except ValueError:
            start, end = 0, size - 1
        start = max(0, min(start, size - 1))
        end = max(start, min(end, size - 1))
        length = end - start + 1
        with open(path, "rb") as handle:
            handle.seek(start)
            chunk = handle.read(length)
        headers["Content-Range"] = "bytes {}-{}/{}".format(start, end, size)
        headers["Content-Length"] = str(len(chunk))
        return Response(content=chunk, status_code=206, media_type=media_type, headers=headers)
    return Response(content=path.read_bytes(), media_type=media_type, headers=headers)


# --------------------------------------------------------------------------
# 로그인 세션 (서명된 쿠키)
# --------------------------------------------------------------------------
def _sign(secret: str, payload: str) -> str:
    return hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def make_session(data: Optional[dict] = None) -> tuple[str, int]:
    data = data or load_config()
    hours = int(getattr(config, "CCTV_SESSION_HOURS", 72) or 72)
    exp = int(_now()) + hours * 3600
    sig = _sign(data["session_secret"], "v1:" + str(exp))
    return "v1.{}.{}".format(exp, sig), exp


def check_session(token: Optional[str]) -> bool:
    if not token:
        return False
    try:
        version, exp_text, sig = token.split(".", 2)
        if version != "v1":
            return False
        exp = int(exp_text)
    except (ValueError, TypeError):
        return False
    if exp < _now():
        return False
    try:
        data = load_config(create=False)
    except HTTPException:
        return False
    expected = _sign(data["session_secret"], "v1:" + str(exp))
    return hmac.compare_digest(sig, expected)


def _check_basic(header: Optional[str]) -> bool:
    if not header or not header.lower().startswith("basic "):
        return False
    try:
        raw = base64.b64decode(header.split(" ", 1)[1].strip()).decode("utf-8")
        username, _, password = raw.partition(":")
    except (ValueError, UnicodeDecodeError):
        return False
    try:
        data = load_config(create=False)
    except HTTPException:
        return False
    return username == data.get("username", "admin") and verify_password(password, data["password_hash"])


def require_viewer(request: Request, device: Optional[_Device] = None) -> None:
    """뷰어 인증(쿠키 세션 또는 HTTP Basic). 없으면 401.

    device 를 주면 그 기기의 '봄' 시각을 지금으로 미룬다(그 기기만 전송).
    """
    if check_session(request.cookies.get(COOKIE_NAME)):
        _touch_viewer(device)
        return
    if _check_basic(request.headers.get("authorization")):
        _touch_viewer(device)
        return
    raise HTTPException(
        status_code=401,
        detail="CCTV 뷰어 비밀번호가 필요합니다.",
        headers={"WWW-Authenticate": 'Basic realm="cctv"'},
    )


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for") or ""
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "?"


def _login_locked(ip: str) -> bool:
    now = _now()
    fails = [t for t in _login_fails.get(ip, []) if now - t < LOGIN_LOCK_SEC]
    _login_fails[ip] = fails
    return len(fails) >= LOGIN_MAX_FAILS


def _login_failed(ip: str) -> None:
    _login_fails.setdefault(ip, []).append(_now())


def _login_ok(ip: str) -> None:
    _login_fails.pop(ip, None)


def _is_https(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if proto:
        return proto == "https"
    return request.url.scheme == "https"


def _set_cookie(response, request: Request, value: str, max_age: int) -> None:
    response.set_cookie(
        COOKIE_NAME,
        value,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=_is_https(request),
        path="/",
    )


def require_camera(*tokens: Optional[str]) -> None:
    """카메라 업로드·하트비트 인증.

    헤더 이름은 `X-CCTV-Token` 을 쓴다. Caddy(Go) 뒤에서는 밑줄이 들어간
    헤더(`CCTV_CAMERA_TOKEN`)가 전달 과정에서 사라지기 때문에, 예전 이름도
    함께 받아 준다(직접 8000 포트로 붙을 때 유용).
    """
    data = load_config()
    supplied = next((str(t).strip() for t in tokens if t and str(t).strip()), "")
    if not supplied or not hmac.compare_digest(supplied, data["camera_token"]):
        logger.warning("CCTV 카메라 토큰 불일치(받은 값 길이 %s)", len(supplied))
        raise HTTPException(status_code=401, detail="카메라 토큰이 올바르지 않습니다.")


# --------------------------------------------------------------------------
# 라우터
# --------------------------------------------------------------------------
router = APIRouter(tags=["cctv"])


@router.get("/cctv", include_in_schema=False)
def cctv_page_view(request: Request):
    """뷰어 페이지. 로그인하지 않았으면 로그인 화면만 돌려준다(401)."""
    if check_session(request.cookies.get(COOKIE_NAME)) or _check_basic(request.headers.get("authorization")):
        return HTMLResponse(cctv_page.render_viewer(), headers={"Cache-Control": "no-store"})
    return HTMLResponse(cctv_page.render_login(), status_code=401, headers={"Cache-Control": "no-store"})


@router.post("/cctv/login", include_in_schema=False)
async def cctv_login(request: Request):
    """뷰어 로그인(폼 또는 JSON). 성공하면 서명 쿠키를 준다."""
    ip = _client_ip(request)
    if _login_locked(ip):
        return HTMLResponse(
            cctv_page.render_login("로그인 시도가 너무 많습니다. 10분 뒤에 다시 시도해 주세요."),
            status_code=429,
            headers={"Cache-Control": "no-store"},
        )
    content_type = (request.headers.get("content-type") or "").lower()
    username = ""
    password = ""
    if "application/json" in content_type:
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if isinstance(body, dict):
            username = str(body.get("username") or "")
            password = str(body.get("password") or "")
    else:
        form = await request.form()
        username = str(form.get("username") or "")
        password = str(form.get("password") or "")

    data = load_config()
    username = username or data.get("username", "admin")
    if username == data.get("username", "admin") and verify_password(password, data["password_hash"]):
        _login_ok(ip)
        token, exp = make_session(data)
        if "application/json" in content_type:
            response = JSONResponse({"ok": True, "expires_at": exp})
        else:
            response = Response(status_code=303, headers={"Location": "/cctv"})
        _set_cookie(response, request, token, max_age=max(60, exp - int(_now())))
        logger.info("CCTV 뷰어 로그인 성공: %s", ip)
        return response

    _login_failed(ip)
    logger.warning("CCTV 뷰어 로그인 실패: %s", ip)
    if "application/json" in content_type:
        return JSONResponse({"ok": False, "detail": "아이디 또는 비밀번호가 올바르지 않습니다."}, status_code=401)
    return HTMLResponse(
        cctv_page.render_login("아이디 또는 비밀번호가 올바르지 않습니다."),
        status_code=401,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/cctv/logout", include_in_schema=False)
def cctv_logout():
    response = Response(status_code=303, headers={"Location": "/cctv"})
    response.delete_cookie(COOKIE_NAME, path="/")
    return response


@router.get("/api/cctv/status")
def cctv_status(request: Request, device: Optional[str] = None):
    """선택한 기기(?device=)의 상태. 기기를 지정하지 않으면 최근 온라인 기기."""
    require_viewer(request)
    data = load_config(create=False)
    with _state.lock:
        target = _state.pick(device)
    _touch_viewer(target)
    if target is None:
        # 아직 등록된 기기가 없어도 기존 형식(오프라인)으로 답한다.
        return {
            "ok": True,
            "device": None,
            "device_count": 0,
            "camera_online": False,
            "streaming_wanted": False,
            "viewer_paused": False,
            "viewer_streams": 0,
            "viewer_window_sec": float(getattr(config, "CCTV_VIEWER_ACTIVE_SEC", 10) or 10),
            "battery": None,
            "charging": None,
            "charging_status": None,
            "camera": None,
            "flash": None,
            "quality": None,
            "fps": None,
            "device_name": None,
            "app_version": None,
            "model": None,
            "android": None,
            "sdk": None,
            "engine": None,
            "screen_on": None,
            "last_seen_sec_ago": None,
            "last_frame_sec_ago": None,
            "frame_seq": 0,
            "log_lines": 0,
            "recording": None,
            "recorded_segments": 0,
            "recorded_bytes": 0,
            "storage_limit_bytes": 0,
            "server_time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "camera_token_hint": data["camera_token"][:4] + "…" + data["camera_token"][-4:],
            "username": data.get("username", "admin"),
        }
    summary = _device_summary(target)
    with _state.lock:
        log_lines = sum(1 for item in _state.logs if item.get("device_key") == target.key)
        device_count = len(_state.devices)
    result = {"ok": True, "device_count": device_count, "log_lines": log_lines}
    result.update(summary)
    result.update(
        {
            "viewer_window_sec": float(getattr(config, "CCTV_VIEWER_ACTIVE_SEC", 10) or 10),
            "server_time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "camera_token_hint": data["camera_token"][:4] + "…" + data["camera_token"][-4:],
            "username": data.get("username", "admin"),
        }
    )
    return result


@router.get("/api/cctv/devices")
def cctv_devices(request: Request, device: Optional[str] = None):
    """연결된 전체 기기 목록(온라인 먼저, 최근에 들은 순)."""
    require_viewer(request)
    with _state.lock:
        items = _state.ordered()
        selected = _state.pick(device)
        payload = [_device_summary(item) for item in items]
        selected_key = selected.key if selected else None
    return {
        "ok": True,
        "count": len(payload),
        "devices": payload,
        "selected": selected_key,
        "server_time": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


@router.get("/api/cctv/frame")
def cctv_frame(request: Request, device: Optional[str] = None):
    """선택한 기기의 최신 JPEG 한 장(메모리)."""
    require_viewer(request)
    with _state.lock:
        target = _state.pick(device)
    if target is None:
        raise HTTPException(status_code=404, detail="등록된 기기가 없습니다.")
    _touch_viewer(target)
    with _state.lock:
        frame = target.frame
        seq = target.frame_seq
    if not frame:
        raise HTTPException(status_code=404, detail="아직 카메라 영상이 없습니다.")
    return Response(
        content=frame,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store", "X-Frame-Seq": str(seq), "X-CCTV-Device": target.key},
    )


def _mjpeg_chunk(jpeg: bytes) -> bytes:
    return (
        b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
        + str(len(jpeg)).encode("ascii")
        + b"\r\n\r\n"
        + jpeg
        + b"\r\n"
    )


@router.get("/api/cctv/stream")
async def cctv_stream(request: Request, device: Optional[str] = None):
    """MJPEG 실시간 스트림(이 기기를 보는 동안만 그 기기에 전송 요청)."""
    require_viewer(request)
    with _state.lock:
        target = _state.pick(device)
    if target is None:
        raise HTTPException(status_code=404, detail="등록된 기기가 없습니다.")
    with _state.lock:
        target.viewer_streams += 1

    async def gen():
        last_seq = -1
        try:
            while True:
                if await request.is_disconnected():
                    break
                _touch_viewer(target)
                with _state.lock:
                    frame = target.frame
                    seq = target.frame_seq
                if frame and seq != last_seq:
                    last_seq = seq
                    yield _mjpeg_chunk(frame)
                await asyncio.sleep(0.2)
        except (asyncio.CancelledError, ConnectionError, OSError):
            pass
        finally:
            with _state.lock:
                target.viewer_streams = max(0, target.viewer_streams - 1)

    return StreamingResponse(
        gen(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no", "X-CCTV-Device": target.key},
    )


def _parse_fps_command(command: str, body: dict) -> Optional[str]:
    """'fps' 명령을 'fps_5' 형태로 바꾸고, 고를 수 없는 값이면 None."""
    raw = body.get("fps", body.get("value"))
    if raw is None and command.startswith("fps_"):
        raw = command[len("fps_"):]
    try:
        value = int(float(str(raw).strip()))
    except (TypeError, ValueError):
        return None
    if value not in FPS_CHOICES:
        return None
    return "fps_{}".format(value)


@router.post("/api/cctv/command")
async def cctv_command(request: Request, device: Optional[str] = None):
    """뷰어가 기기에 전/후면·플래시·화질·FPS 명령을 넣는다.

    `stream_on`/`stream_off` 는 폰에 보내지 않고 서버가 뷰어별로 기억한다
    (뷰어의 '촬영 시작/중지' — 폰이 영상을 보낼지 말지).
    """
    require_viewer(request)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    command = str(body.get("command") or "").strip().lower()
    if command in ("stream_on", "stream_off"):
        with _state.lock:
            target = _state.pick(device or body.get("device"))
            if target is None:
                raise HTTPException(status_code=404, detail="등록된 기기가 없습니다.")
            target.viewer_paused = command == "stream_off"
            if not target.viewer_paused:
                target.viewer_last = _now()
            paused = target.viewer_paused
            target_key = target.key
        logger.info("CCTV 뷰어 실시간 보기 %s(%s)", "정지" if paused else "시작", target_key)
        return {
            "ok": True,
            "command": command,
            "device": target_key,
            "viewer_paused": paused,
            "queued": 0,
        }
    if command == "fps" or command.startswith("fps_"):
        parsed = _parse_fps_command(command, body)
        if parsed is None:
            raise HTTPException(
                status_code=400,
                detail="FPS 는 " + ", ".join(str(v) for v in FPS_CHOICES) + " 중 하나여야 합니다.",
            )
        command = parsed
    elif command not in ALLOWED_COMMANDS:
        raise HTTPException(status_code=400, detail="알 수 없는 명령입니다.")
    with _state.lock:
        target = _state.pick(device or body.get("device"))
        if target is None:
            # 아직 기기가 안 붙었어도 명령을 쌓아 둔다(첫 기기가 등록되면 넘겨 받는다).
            target = _state.ensure("default")
        target.commands.append(command)
        queued = len(target.commands)
        target_key = target.key
    logger.info("CCTV 명령 대기열 추가(%s): %s", target_key, command)
    return {"ok": True, "command": command, "queued": queued, "device": target_key}


def _device_summary(device: _Device) -> dict:
    """기기 한 대의 상태(목록·상태 응답 공용)."""
    with _state.lock:
        camera = dict(device.camera)
        camera_seen = device.camera_seen
        frame_at = device.frame_at
        frame_seq = device.frame_seq
        streams = device.viewer_streams
        frames = device.frames_from_camera
    return {
        "device": device.key,
        "device_id": device.device_id,
        "device_name": camera.get("device_name") or device.key,
        "camera_online": device.online(),
        "online": device.online(),
        "streaming_wanted": _viewer_active(device),
        "viewer_paused": device.viewer_paused,
        "viewer_streams": streams,
        "battery": camera.get("battery"),
        "charging": camera.get("charging"),
        "charging_status": camera.get("charging_status"),
        "camera": camera.get("camera"),
        "flash": camera.get("flash"),
        "quality": camera.get("quality"),
        "fps": camera.get("fps"),
        "app_version": camera.get("app_version"),
        "model": camera.get("model"),
        "android": camera.get("android"),
        "sdk": camera.get("sdk"),
        "engine": camera.get("engine"),
        "screen_on": camera.get("screen_on"),
        "last_seen_sec_ago": round(_now() - camera_seen) if camera_seen else None,
        "last_frame_sec_ago": round(_now() - frame_at) if frame_at else None,
        "frame_seq": frame_seq,
        "frames_from_camera": frames,
        # 폰 저장(로컬 녹화) 상태
        "recording": bool(camera.get("recording")),
        "recorded_segments": len(device.recordings),
        "recorded_bytes": device.recordings_total,
        "storage_limit_bytes": device.recordings_capacity,
    }


@router.post("/api/cctv/settings")
async def cctv_settings(request: Request):
    """뷰어 비밀번호 변경 / 카메라 토큰 재발급(로그인 필요)."""
    require_viewer(request)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    new_password = str(body.get("new_password") or "")
    regenerate = bool(body.get("regenerate_camera_token"))
    if not new_password and not regenerate:
        raise HTTPException(status_code=400, detail="바꿀 항목이 없습니다.")
    result: dict = {"ok": True}
    if new_password:
        set_viewer_password(new_password)
        result["password_changed"] = True
    if regenerate:
        result["camera_token"] = regenerate_camera_token()
    response = JSONResponse(result)
    if new_password:
        data = load_config()
        token, exp = make_session(data)
        result["session_expires_at"] = exp
        response = JSONResponse(result)
        _set_cookie(response, request, token, max_age=max(60, exp - int(_now())))
    return response


# --- 녹화(폰에 저장된 것) 뷰어 API ------------------------------------------
@router.get("/api/cctv/recordings")
def cctv_recordings(request: Request, device: Optional[str] = None):
    """폰에 저장된 녹화 구간 목록(오래된 것 → 최근 것)."""
    require_viewer(request)
    with _state.lock:
        target = _state.pick(device)
        if target is None:
            return {
                "ok": True,
                "device": None,
                "device_name": None,
                "count": 0,
                "recordings": [],
                "total_bytes": 0,
                "capacity_bytes": 0,
                "recording": False,
                "index_age_sec": None,
                "server_time": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
        items = []
        for item in target.recordings:
            entry = dict(item)
            cached = target.recording_cache.get(item.get("id"))
            entry["cached"] = bool(cached)
            entry["cache_frames"] = len(cached.get("frames") or []) if cached else 0
            items.append(entry)
        result = {
            "ok": True,
            "device": target.key,
            "device_name": target.name,
            "count": len(items),
            "recordings": items,
            "total_bytes": target.recordings_total,
            "capacity_bytes": target.recordings_capacity,
            "recording": bool(target.camera.get("recording")),
            "index_age_sec": round(_now() - target.recordings_at) if target.recordings_at else None,
            "cache_limit_bytes": _recording_cache_limit_bytes(),
            "cache_used_bytes": sum(int(entry.get("bytes") or 0) for entry in target.recording_cache.values()),
            "server_time": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
    return result


@router.post("/api/cctv/recordings/request")
async def cctv_recordings_request(request: Request, device: Optional[str] = None):
    """뷰어가 고른 구간을 폰에 요청한다(다음 하트비트에 폰이 zip 으로 올린다)."""
    require_viewer(request)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    segment = valid_recording_id(body.get("segment"))
    if not segment:
        raise HTTPException(status_code=400, detail="구간 이름이 올바르지 않습니다.")
    with _state.lock:
        target = _state.pick(device or body.get("device"))
        if target is None:
            raise HTTPException(status_code=404, detail="등록된 기기가 없습니다.")
        if segment in target.recording_cache:
            return {"ok": True, "state": "ready", "segment": segment, "device": target.key}
        if not any(item.get("id") == segment for item in target.recordings):
            raise HTTPException(status_code=404, detail="그 구간이 폰에 없습니다. 목록을 새로 고쳐 주세요.")
        target.recording_request = {"segment": segment, "at": _now()}
        target.recording_error = ""
        target_key = target.key
    logger.info("CCTV 녹화 요청: %s / %s", target_key, segment)
    return {"ok": True, "state": "queued", "segment": segment, "device": target_key}


@router.get("/api/cctv/recordings/status")
def cctv_recordings_status(
    request: Request,
    segment: str = Query(default=""),
    device: Optional[str] = None,
):
    """뷰어가 고른 구간이 올라왔는지 알려 준다(준비되면 프레임 목록까지)."""
    require_viewer(request)
    rid = valid_recording_id(segment)
    if not rid:
        raise HTTPException(status_code=400, detail="구간 이름이 올바르지 않습니다.")
    with _state.lock:
        target = _state.pick(device)
        if target is None:
            raise HTTPException(status_code=404, detail="등록된 기기가 없습니다.")
        cached = target.recording_cache.get(rid)
        pending = target.recording_request or {}
        waiting = pending.get("segment") == rid
        waited = round(_now() - float(pending.get("at") or 0)) if waiting else None
        error = target.recording_error if waiting else ""
        known = any(item.get("id") == rid for item in target.recordings)
        if cached:
            result = {
                "state": "ready",
                "segment": rid,
                "device": target.key,
                "started_at": cached.get("started_at") or 0,
                "duration_ms": cached.get("duration_ms") or 0,
                "frames": cached.get("frames") or [],
                "audio": bool(cached.get("audio")),
                "bytes": cached.get("bytes") or 0,
            }
        elif waiting:
            result = {
                "state": "uploading" if (waited or 0) >= 4 else "queued",
                "segment": rid,
                "device": target.key,
                "waited_sec": waited,
                "error": error,
            }
        elif known:
            result = {"state": "idle", "segment": rid, "device": target.key}
        else:
            result = {"state": "missing", "segment": rid, "device": target.key}
    return result


@router.get("/api/cctv/recordings/frame")
def cctv_recordings_frame(
    request: Request,
    segment: str = Query(default=""),
    offset: int = 0,
    device: Optional[str] = None,
):
    """녹화 구간의 사진 한 장(offset = 구간 시작에서 지난 밀리초)."""
    require_viewer(request)
    rid = valid_recording_id(segment)
    if not rid:
        raise HTTPException(status_code=400, detail="구간 이름이 올바르지 않습니다.")
    with _state.lock:
        target = _state.pick(device)
        cached = target.recording_cache.get(rid) if target is not None else None
    if not cached:
        raise HTTPException(status_code=404, detail="아직 올라오지 않은 구간입니다.")
    frames = cached.get("frames") or []
    if not frames:
        raise HTTPException(status_code=404, detail="이 구간에 사진이 없습니다.")
    if offset not in frames:
        offset = min(frames, key=lambda value: abs(int(value) - int(offset)))
    path = Path(cached["dir"]) / "frames" / ("f%08d.jpg" % int(offset))
    return _media_response(request, path, "image/jpeg")


@router.get("/api/cctv/recordings/audio")
def cctv_recordings_audio(
    request: Request,
    segment: str = Query(default=""),
    device: Optional[str] = None,
):
    """녹화 구간의 소리 파일(구간 전체)."""
    require_viewer(request)
    rid = valid_recording_id(segment)
    if not rid:
        raise HTTPException(status_code=400, detail="구간 이름이 올바르지 않습니다.")
    with _state.lock:
        target = _state.pick(device)
        cached = target.recording_cache.get(rid) if target is not None else None
    if not cached or not cached.get("audio"):
        raise HTTPException(status_code=404, detail="이 구간에는 소리가 없습니다.")
    name = cached.get("audio_name") or "audio.aac"
    kind = cached.get("audio_type") or "audio/aac"
    return _media_response(request, Path(cached["dir"]) / name, kind)


@router.get("/api/cctv/recordings/download")
def cctv_recordings_download(
    request: Request,
    segment: str = Query(default=""),
    device: Optional[str] = None,
):
    """서버에 풀어 둔 녹화 사본을 zip 하나로 내려준다(사진 + 소리 + meta.json).

    폰의 원본을 지우지 않는다 — 내려받기 사본만 만든다.
    아직 폰에서 올라오지 않은 구간은 404 로 알려 주고, 뷰어가 재생(요청)부터 하게 한다.
    """
    require_viewer(request)
    rid = valid_recording_id(segment)
    if not rid:
        raise HTTPException(status_code=400, detail="구간 이름이 올바르지 않습니다.")
    with _state.lock:
        target = _state.pick(device)
        cached = target.recording_cache.get(rid) if target is not None else None
    if not cached:
        raise HTTPException(
            status_code=404,
            detail="아직 폰에서 올라오지 않은 구간입니다. [재생]을 눌러 폰에서 받아 온 뒤 내려받아 주세요.",
        )
    folder = Path(cached["dir"])
    zip_path = folder.parent / ("download-" + rid + ".zip")
    try:
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_STORED) as archive:
            frames_dir = folder / "frames"
            for frame in sorted(frames_dir.glob("*.jpg")):
                archive.write(frame, "frames/" + frame.name)
            audio_name = cached.get("audio_name") or "audio.aac"
            audio_file = folder / audio_name
            if cached.get("audio") and audio_file.is_file():
                archive.write(audio_file, audio_name)
            meta = {
                "id": rid,
                "started_at": int(cached.get("started_at") or 0),
                "duration_ms": int(cached.get("duration_ms") or 0),
                "frames": len(cached.get("frames") or []),
                "has_audio": bool(cached.get("audio")),
            }
            archive.writestr("meta.json", json.dumps(meta, ensure_ascii=False))
    except (OSError, zipfile.BadZipFile) as exc:
        try:
            zip_path.unlink()
        except OSError:
            pass
        raise HTTPException(status_code=500, detail="녹화 zip 을 만들지 못했습니다.") from exc

    def _cleanup() -> None:
        try:
            zip_path.unlink()
        except OSError:
            pass

    headers = {"Content-Disposition": 'attachment; filename="cctv-%s.zip"' % rid}
    return FileResponse(
        zip_path,
        media_type="application/zip",
        headers=headers,
        background=BackgroundTask(_cleanup),
    )


@router.post("/api/cctv/recordings/delete")
async def cctv_recordings_delete(request: Request, device: Optional[str] = None):
    """뷰어가 고른 녹화 구간을 폰에서 지워 달라고 요청한다.

    · 원본은 폰에 있다 — 폰이 다음 하트비트(≤4초)에 그 구간 폴더를 지우고 목록을 다시 보낸다.
    · 서버가 들고 있던 재생용 사본도 함께 지운다(디스크만 정리, 자동 발신 DB 는 건드리지 않는다).
    """
    require_viewer(request)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    raw = body.get("segments")
    if raw is None:
        raw = [body.get("segment")] if body.get("segment") else []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raise HTTPException(status_code=400, detail="segments 는 배열이어야 합니다.")
    segments = [valid_recording_id(item) for item in raw[:200]]
    segments = [item for item in segments if item]
    if not segments:
        raise HTTPException(status_code=400, detail="지울 구간 이름이 올바르지 않습니다.")
    with _state.lock:
        target = _state.pick(device or body.get("device"))
        if target is None:
            raise HTTPException(status_code=404, detail="등록된 기기가 없습니다.")
        known = {item.get("id") for item in target.recordings}
        for segment in segments:
            _drop_cached_recording(target, segment)
        target.recordings = [item for item in target.recordings if item.get("id") not in set(segments)]
        target.recordings_total = sum(int(item.get("bytes") or 0) for item in target.recordings)
        pending = target.recording_request or {}
        if pending.get("segment") in set(segments):
            target.recording_request = None
        previous = target.recording_delete or {}
        merged = [item for item in (previous.get("segments") or []) if item not in set(segments)]
        target.recording_delete = {"segments": merged + segments, "at": _now()}
        target_key = target.key
    logger.info("CCTV 녹화 삭제 요청: %s / %s", target_key, ", ".join(segments))
    return {
        "ok": True,
        "device": target_key,
        "requested": segments,
        "on_phone": sum(1 for item in segments if item in known),
    }


# --- 카메라(폰) 쪽 -----------------------------------------------------------
def _body_device(body: dict, header_id: Optional[str], header_name: Optional[str]) -> tuple[str, str]:
    """폰이 보낸 본문·헤더에서 (device_id, device_name) 을 꺼낸다."""
    device_id = str(body.get("device_id") or header_id or "").strip()
    device_name = str(body.get("device_name") or header_name or "").strip()
    return device_id, device_name


@router.post("/api/cctv/camera/heartbeat")
async def cctv_camera_heartbeat(
    request: Request,
    x_cctv_token: Optional[str] = Header(default=None, alias="X-CCTV-Token"),
    legacy_token: Optional[str] = Header(default=None, alias="CCTV_CAMERA_TOKEN"),
    x_cctv_device_id: Optional[str] = Header(default=None, alias="X-CCTV-Device-Id"),
    x_cctv_device_name: Optional[str] = Header(default=None, alias="X-CCTV-Device-Name"),
):
    """폰이 3~5초마다 보내는 상태. 그 기기의 streaming_wanted 와 제어 명령을 돌려준다."""
    require_camera(x_cctv_token, legacy_token)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    device_id, device_name = _body_device(body, x_cctv_device_id, x_cctv_device_name)
    key = _camera_device_key(device_id, device_name)
    with _state.lock:
        if not device_id and not device_name:
            # 예전 앱(기기 정보 없이 보냄)은 지금 기본 기기의 하트비트로 본다.
            device = _state.pick(None) or _state.ensure("default")
        else:
            device = _state.ensure(key, device_id, device_name)
        device.camera_seen = _now()
        for field in (
            "battery",
            "charging",
            "charging_status",
            "camera",
            "flash",
            "quality",
            "device_name",
            "app_version",
            "screen_on",
            "fps",
            "model",
            "android",
            "sdk",
            "engine",
            "fps_setting",
            "recording",
        ):
            if field in body:
                device.camera[field] = body[field]
        if device_name:
            device.camera["device_name"] = device_name
        if device_id:
            device.camera["device_id"] = device_id
        if isinstance(body.get("logs"), list):
            _append_logs(
                body["logs"],
                device=device_name or device.name,
                version=str(body.get("app_version") or device.camera.get("app_version") or ""),
                source="heartbeat",
                device_key=device.key,
            )
        wanted = _viewer_active(device)
        commands = device.commands
        device.commands = []
        # 뷰어가 고른 녹화 구간이 있으면 폰에 알려 준다(폰이 zip 으로 올린다).
        request_info = device.recording_request
        if request_info and (_now() - float(request_info.get("at") or 0)) > RECORDING_REQUEST_TIMEOUT_SEC:
            device.recording_request = None
            device.recording_error = "제한 시간 안에 올리지 못했습니다."
            request_info = None
        index_wanted = (not device.recordings_at) or (_now() - device.recordings_at) > 60
        # 뷰어가 지워 달라고 한 구간이 있으면 폰에 알려 준다(폰이 지우고 목록을 다시 보낸다).
        delete_info = device.recording_delete
        if delete_info and (_now() - float(delete_info.get("at") or 0)) > RECORDING_REQUEST_TIMEOUT_SEC:
            delete_info = None
        # 한 번 전달하면 비운다(폰이 지운 뒤 목록을 다시 보내 확인된다).
        device.recording_delete = None
        resolved_name = device.name
        resolved_key = device.key
    return {
        "ok": True,
        "device": resolved_key,
        "device_name": resolved_name,
        "streaming_wanted": wanted,
        "commands": commands,
        "viewer_active": wanted,
        "recording_request": request_info,
        "recording_delete": delete_info,
        "recording_index_wanted": index_wanted,
        "heartbeat_sec": int(getattr(config, "CCTV_HEARTBEAT_SEC", 4) or 4),
        "fps_choices": list(FPS_CHOICES),
        "server_time": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


@router.post("/api/cctv/camera/frame")
async def cctv_camera_frame(
    request: Request,
    device: Optional[str] = None,
    x_cctv_token: Optional[str] = Header(default=None, alias="X-CCTV-Token"),
    legacy_token: Optional[str] = Header(default=None, alias="CCTV_CAMERA_TOKEN"),
    x_cctv_device_id: Optional[str] = Header(default=None, alias="X-CCTV-Device-Id"),
    x_cctv_device_name: Optional[str] = Header(default=None, alias="X-CCTV-Device-Name"),
):
    """폰이 JPEG 한 장을 올린다(raw image/jpeg 또는 multipart 'file')."""
    require_camera(x_cctv_token, legacy_token)
    limit = int(getattr(config, "CCTV_MAX_FRAME_BYTES", 4 * 1024 * 1024) or 4 * 1024 * 1024)
    content_type = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in content_type:
        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(status_code=400, detail="file 필드가 필요합니다.")
        data = await upload.read()
        sent_name = str(form.get("device_name") or "")
        sent_id = str(form.get("device_id") or "")
    else:
        data = await request.body()
        sent_name = ""
        sent_id = ""
    if not data:
        raise HTTPException(status_code=400, detail="빈 프레임입니다.")
    if len(data) > limit:
        raise HTTPException(status_code=413, detail="프레임이 너무 큽니다.")
    if not data.startswith(b"\xff\xd8"):
        raise HTTPException(status_code=400, detail="JPEG 파일이 아닙니다.")
    device_id = sent_id or (x_cctv_device_id or "")
    device_name = sent_name or (x_cctv_device_name or "")
    with _state.lock:
        if device_id or device_name:
            target = _state.ensure(_camera_device_key(device_id, device_name), device_id, device_name)
        else:
            # 예전 앱(기기 정보 없이 올림)은 지금 기본 기기 슬롯에 넣는다.
            target = _state.pick(device or None) or _state.ensure("default")
        target.frame = data
        target.frame_seq += 1
        target.frame_at = _now()
        target.frames_from_camera += 1
        target.camera_seen = _now()
        if device_name:
            target.camera["device_name"] = device_name
        wanted = _viewer_active(target)
        target_key = target.key
    return {"ok": True, "streaming_wanted": wanted, "bytes": len(data), "device": target_key}


@router.post("/api/cctv/camera/logs")
async def cctv_camera_logs(
    request: Request,
    x_cctv_token: Optional[str] = Header(default=None, alias="X-CCTV-Token"),
    legacy_token: Optional[str] = Header(default=None, alias="CCTV_CAMERA_TOKEN"),
    x_cctv_device_id: Optional[str] = Header(default=None, alias="X-CCTV-Device-Id"),
    x_cctv_device_name: Optional[str] = Header(default=None, alias="X-CCTV-Device-Name"),
):
    """폰이 진단 로그(오류·스택트레이스)를 올린다(`X-CCTV-Token` 필요).

    본문은 {"logs": [...], "device_name": ..., "app_version": ...} 또는 줄 배열 그대로다.
    메모리(최근 1000줄)와 공용 저장소(`/data/app_logs/cctv/<기기>.log`, 최근 500줄)에 함께 남긴다.
    """
    return await _ingest_camera_logs(
        request, x_cctv_token, legacy_token, x_cctv_device_id, x_cctv_device_name
    )


@router.post("/api/cctv/logs")
async def cctv_device_logs(
    request: Request,
    x_cctv_token: Optional[str] = Header(default=None, alias="X-CCTV-Token"),
    legacy_token: Optional[str] = Header(default=None, alias="CCTV_CAMERA_TOKEN"),
    x_cctv_device_id: Optional[str] = Header(default=None, alias="X-CCTV-Device-Id"),
    x_cctv_device_name: Optional[str] = Header(default=None, alias="X-CCTV-Device-Name"),
):
    """기기 로그 업로드 — `/api/cctv/camera/logs` 와 같은 일을 하는 짧은 주소.

    인증은 기존 카메라 API(`/api/cctv/camera/frame`·`/heartbeat`)와 같은 `X-CCTV-Token` 이다.
    """
    return await _ingest_camera_logs(
        request, x_cctv_token, legacy_token, x_cctv_device_id, x_cctv_device_name
    )


async def _ingest_camera_logs(
    request: Request,
    x_cctv_token: Optional[str],
    legacy_token: Optional[str],
    x_cctv_device_id: Optional[str],
    x_cctv_device_name: Optional[str],
):
    """카메라 토큰을 확인하고 로그를 받아 저장한다(두 주소가 함께 쓴다)."""
    require_camera(x_cctv_token, legacy_token)
    try:
        body = await request.json()
    except ValueError:
        body = None
    if isinstance(body, list):
        lines = body
        device = x_cctv_device_name or ""
        version = ""
        source = "push"
        device_id = x_cctv_device_id or ""
    elif isinstance(body, dict):
        lines = body.get("logs", body.get("lines"))
        if lines is None:
            lines = []
        if isinstance(lines, str):
            lines = [line for line in lines.splitlines() if line.strip()]
        if not isinstance(lines, list):
            raise HTTPException(status_code=400, detail="logs 는 줄 배열이어야 합니다.")
        device = str(body.get("device_name") or x_cctv_device_name or "")
        version = str(body.get("app_version") or "")
        source = str(body.get("source") or "push")
        device_id = str(body.get("device_id") or x_cctv_device_id or "")
    else:
        raise HTTPException(status_code=400, detail="로그 본문이 필요합니다.")
    key = _camera_device_key(device_id, device) if (device_id or device) else ""
    accepted = _append_logs(lines, device=device, version=version, source=source, device_key=key)
    with _state.lock:
        total = len(_state.logs)
    if accepted:
        logger.info("CCTV 로그 %s줄 도착(%s), 보관 중 %s줄", accepted, device or "?", total)
    return {"ok": True, "received": accepted, "total": total, "keep": LOG_MAX_LINES, "device": key}


@router.get("/api/cctv/logs")
def cctv_logs(request: Request, limit: int = LOG_MAX_LINES, device: Optional[str] = None):
    """뷰어 로그인 상태에서 진단 로그를 읽는다(옛것 → 새것 순). device 로 거를 수 있다.

    함께 돌려주는 `stored_devices` 는 **공용 로그 저장소**에 파일로 남은 기기별 로그 현황이다
    (서버를 다시 켜도 남는다). 기기별 파일 내용은 `/api/apps/cctv/logs?device=…` 로 읽는다.
    """
    require_viewer(request)
    limit = max(1, min(int(limit or LOG_MAX_LINES), LOG_MAX_LINES))
    wanted = normalize_device_key(device) if device else ""
    with _state.lock:
        items = _state.logs
        if wanted:
            items = [item for item in items if item.get("device_key") == wanted]
        logs = list(items[-limit:])
    try:
        stored = app_logs.list_devices("cctv")
    except Exception:
        stored = []
    return {
        "ok": True,
        "count": len(logs),
        "limit": limit,
        "order": "oldest_first",
        "device": wanted or None,
        "server_time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "logs": logs,
        "stored_devices": stored,
    }


@router.post("/api/cctv/camera/recordings/index")
async def cctv_camera_recordings_index(
    request: Request,
    x_cctv_token: Optional[str] = Header(default=None, alias="X-CCTV-Token"),
    legacy_token: Optional[str] = Header(default=None, alias="CCTV_CAMERA_TOKEN"),
    x_cctv_device_id: Optional[str] = Header(default=None, alias="X-CCTV-Device-Id"),
    x_cctv_device_name: Optional[str] = Header(default=None, alias="X-CCTV-Device-Name"),
):
    """폰이 '지금 폰에 저장돼 있는 녹화 구간 목록'을 알려 준다(주기적으로)."""
    require_camera(x_cctv_token, legacy_token)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    raw_items = body.get("recordings")
    if not isinstance(raw_items, list):
        raise HTTPException(status_code=400, detail="recordings 는 배열이어야 합니다.")
    device_id, device_name = _body_device(body, x_cctv_device_id, x_cctv_device_name)
    cleaned: list[dict] = []
    for raw in raw_items[:RECORDING_MAX_ENTRIES]:
        if not isinstance(raw, dict):
            continue
        rid = valid_recording_id(raw.get("id"))
        if not rid:
            continue
        try:
            cleaned.append(
                {
                    "id": rid,
                    "started_at": int(raw.get("started_at") or 0),
                    "duration_ms": int(raw.get("duration_ms") or 0),
                    "frames": int(raw.get("frames") or 0),
                    "has_audio": bool(raw.get("has_audio")),
                    "bytes": int(raw.get("bytes") or 0),
                }
            )
        except (TypeError, ValueError):
            continue
    cleaned.sort(key=lambda item: item["started_at"])
    with _state.lock:
        device = _state.ensure(_camera_device_key(device_id, device_name), device_id, device_name)
        device.recordings = cleaned
        device.recordings_at = _now()
        try:
            device.recordings_total = int(body.get("total_bytes") or sum(item["bytes"] for item in cleaned))
        except (TypeError, ValueError):
            device.recordings_total = sum(item["bytes"] for item in cleaned)
        try:
            device.recordings_capacity = int(body.get("capacity_bytes") or 0)
        except (TypeError, ValueError):
            device.recordings_capacity = 0
        # 폰에서 이미 지워진 구간(순환 삭제)의 서버 사본도 같이 지운다.
        alive = {item["id"] for item in cleaned}
        for segment in [key for key in device.recording_cache if key not in alive]:
            _drop_cached_recording(device, segment)
        key = device.key
    _prune_recording_cache()
    return {"ok": True, "device": key, "count": len(cleaned)}


@router.post("/api/cctv/camera/recordings/upload")
async def cctv_camera_recordings_upload(
    request: Request,
    segment: str = Query(default=""),
    x_cctv_token: Optional[str] = Header(default=None, alias="X-CCTV-Token"),
    legacy_token: Optional[str] = Header(default=None, alias="CCTV_CAMERA_TOKEN"),
    x_cctv_device_id: Optional[str] = Header(default=None, alias="X-CCTV-Device-Id"),
    x_cctv_device_name: Optional[str] = Header(default=None, alias="X-CCTV-Device-Name"),
):
    """뷰어가 요청한 구간 하나를 폰이 zip 으로 올린다(raw application/zip).

    예비 서버(Render 512MB)에서도 견디도록 본문을 통째로 메모리에 올리지 않고
    디스크로 흘려 쓰다가, 상한(_recording_upload_max_bytes)을 넘으면 즉시 버린다.
    """
    require_camera(x_cctv_token, legacy_token)
    rid = valid_recording_id(segment)
    if not rid:
        raise HTTPException(status_code=400, detail="구간 이름이 올바르지 않습니다.")
    max_bytes = _recording_upload_max_bytes()
    declared = str(request.headers.get("content-length") or "").strip()
    if declared.isdigit() and int(declared) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail="녹화 파일이 너무 큽니다. 더 짧은 구간으로 나뉘어 올려 주세요.",
        )
    device_id = x_cctv_device_id or ""
    device_name = x_cctv_device_name or ""
    with _state.lock:
        device = _state.ensure(_camera_device_key(device_id, device_name), device_id, device_name)
        device.camera_seen = _now()
        key = device.key
    base = _recording_root() / key
    base.mkdir(parents=True, exist_ok=True)
    target = base / rid
    shutil.rmtree(target, ignore_errors=True)
    tmp_zip = base / (rid + ".upload.zip")
    written = 0
    head = b""
    try:
        with tmp_zip.open("wb") as handle:
            async for chunk in request.stream():
                if not chunk:
                    continue
                if len(head) < 2:
                    head += chunk[: 2 - len(head)]
                written += len(chunk)
                if written > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail="녹화 파일이 너무 큽니다. 더 짧은 구간으로 나뉘어 올려 주세요.",
                    )
                handle.write(chunk)
        if written == 0:
            raise HTTPException(status_code=400, detail="빈 녹화 파일입니다.")
        if head != b"PK":
            raise HTTPException(status_code=400, detail="zip 파일이 아닙니다.")
        info = _extract_recording(tmp_zip, target)
    except HTTPException:
        shutil.rmtree(target, ignore_errors=True)
        raise
    finally:
        try:
            tmp_zip.unlink()
        except OSError:
            pass
    with _state.lock:
        device = _state.devices.get(key) or device
        _drop_cached_recording(device, rid)
        device.recording_cache[rid] = {
            "dir": target,
            "frames": info["frames"],
            "audio": info["audio"],
            "audio_name": info.get("audio_name") or "audio.aac",
            "audio_type": info.get("audio_type") or "audio/aac",
            "started_at": info["started_at"],
            "duration_ms": info["duration_ms"],
            "bytes": info["bytes"],
            "at": _now(),
        }
        pending = device.recording_request or {}
        if pending.get("segment") == rid:
            device.recording_request = None
        device.recording_error = ""
    _prune_recording_cache()
    logger.info("CCTV 녹화 도착: %s / %s (사진 %s장, 소리 %s)", key, rid, len(info["frames"]), info["audio"])
    return {
        "ok": True,
        "device": key,
        "segment": rid,
        "frames": len(info["frames"]),
        "audio": info["audio"],
        "bytes": info["bytes"],
    }


@router.get("/api/cctv/camera/config")
def cctv_camera_config(
    x_cctv_token: Optional[str] = Header(default=None, alias="X-CCTV-Token"),
    legacy_token: Optional[str] = Header(default=None, alias="CCTV_CAMERA_TOKEN"),
):
    """앱이 처음 켜질 때 확인용(토큰 검사만)."""
    require_camera(x_cctv_token, legacy_token)
    return {
        "ok": True,
        "server_time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "heartbeat_sec": int(getattr(config, "CCTV_HEARTBEAT_SEC", 4) or 4),
    }


# --- 앱·서버 설정 백업(전 앱 공통 표준: '자동 매크로' 백업과 같은 방식) ---------
# 보관(v1.0.9): /data/cctv_settings_backups/cctv/<id>.json — 백업 하나에 파일 하나.
#       같은 이름으로 저장해도 덮어쓰지 않고 새 파일로 남겨 이력을 보존한다.
#       (예전 backups.json 한 파일은 읽을 때 자동으로 별도 파일로 옮긴다)
#       자동 발신 DB(/data/autodialer.db)·매크로 백업·녹화 사본과 완전히 분리)
# 인증: 폰 앱이 보내는 카메라 토큰(X-CCTV-Token)이 있어야 저장·조회·삭제할 수 있다.
SETTINGS_APP_ID = "cctv"


@router.get("/api/apps/cctv/settings-backups")
def cctv_settings_backups_list(
    x_cctv_token: Optional[str] = Header(default=None, alias="X-CCTV-Token"),
    legacy_token: Optional[str] = Header(default=None, alias="CCTV_CAMERA_TOKEN"),
):
    """서버에 저장된 설정 백업 목록(최신 저장 순, 설정 본문 제외)."""
    require_camera(x_cctv_token, legacy_token)
    backups = settings_store.list_backups(SETTINGS_APP_ID)
    return {
        "ok": True,
        "app_id": SETTINGS_APP_ID,
        "count": len(backups),
        "max": int(getattr(config, "MAX_SETTINGS_BACKUPS", 100) or 100),
        "backups": backups,
    }


@router.post("/api/apps/cctv/settings-backups")
async def cctv_settings_backups_save(
    request: Request,
    x_cctv_token: Optional[str] = Header(default=None, alias="X-CCTV-Token"),
    legacy_token: Optional[str] = Header(default=None, alias="CCTV_CAMERA_TOKEN"),
):
    """지금 앱 설정을 서버에 백업한다(같은 이름이어도 새 백업 파일로 따로 저장)."""
    require_camera(x_cctv_token, legacy_token)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    settings = body.get("settings")
    if not isinstance(settings, dict):
        raise HTTPException(status_code=400, detail="settings 는 JSON 객체여야 합니다.")
    try:
        meta, created = settings_store.save_backup(
            SETTINGS_APP_ID,
            str(body.get("name") or ""),
            str(body.get("device_name") or ""),
            settings,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except OSError as exc:
        logger.error("CCTV 설정 백업 저장 실패: %s", exc)
        raise HTTPException(status_code=500, detail="설정 백업을 저장하지 못했습니다.")
    logger.info("CCTV 설정 백업 저장: '%s' %s개 항목", meta["name"], meta["keys"])
    return {"ok": True, "app_id": SETTINGS_APP_ID, "created": created, "backup": meta}


@router.get("/api/apps/cctv/settings-backups/{backup_id}")
def cctv_settings_backups_detail(
    backup_id: str,
    x_cctv_token: Optional[str] = Header(default=None, alias="X-CCTV-Token"),
    legacy_token: Optional[str] = Header(default=None, alias="CCTV_CAMERA_TOKEN"),
):
    """백업 하나의 전체 설정 값(불러오기)."""
    require_camera(x_cctv_token, legacy_token)
    backup = settings_store.get_backup(SETTINGS_APP_ID, (backup_id or "").strip())
    if backup is None:
        raise HTTPException(status_code=404, detail="저장된 설정 백업이 없습니다.")
    return {"ok": True, "app_id": SETTINGS_APP_ID, "backup": backup}


@router.delete("/api/apps/cctv/settings-backups/{backup_id}")
def cctv_settings_backups_delete(
    backup_id: str,
    x_cctv_token: Optional[str] = Header(default=None, alias="X-CCTV-Token"),
    legacy_token: Optional[str] = Header(default=None, alias="CCTV_CAMERA_TOKEN"),
):
    """설정 백업 삭제."""
    require_camera(x_cctv_token, legacy_token)
    cleaned = (backup_id or "").strip()
    if not settings_store.delete_backup(SETTINGS_APP_ID, cleaned):
        raise HTTPException(status_code=404, detail="저장된 설정 백업이 없습니다.")
    logger.info("CCTV 설정 백업 삭제: %s", cleaned)
    return {"ok": True, "app_id": SETTINGS_APP_ID, "deleted": cleaned}
