"""앱·서버 설정 백업 보관소(전 앱 공통 표준).

'자동 매크로' 의 매크로 백업(`macro_store`)과 같은 방식이지만, 담는 내용이
매크로가 아니라 **앱 설정 값 묶음**(기기 이름·서버 주소·화질·FPS·자동 촬영 등)이다.

자동 발신 DB(`autodialer.db`)·매크로 백업(`macro_backups`)·CCTV 녹화(`cctv_recordings`)와는
완전히 분리된 JSON 파일에 보관한다.

보관 위치::

    {CCTV_SETTINGS_BACKUP_DIR}/{app_id}/backups.json   (기본 /data/cctv_settings_backups/cctv/backups.json)

파일 형식::

    {"app_id": "cctv", "updated_at": "...", "backups": [
        {"id": "1a2b3c4d5e6f", "name": "거실 4.4폰 2026-11-29",
         "device_name": "거실 4.4폰", "keys": 11,
         "created_at": "...", "updated_at": "...", "seq": 3,
         "settings": {"device_name": "...", "quality": "mid", ...}}
    ]}

· 비밀 값(카메라 토큰·비밀번호)은 **저장하지 않는다** — 앱이 백업 본문에서 뺀다.
· 쓰기는 임시 파일에 쓴 뒤 교체(원자적)하고, 한 프로세스 안에서는 락으로 직렬화한다.
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import config
from .timeutil import TZ, now_iso

BACKUP_ID_RE = re.compile(r"^[a-z0-9]{8,32}$")

MAX_NAME_LEN = 60
MAX_DEVICE_NAME_LEN = 60
# 한 백업에 담을 수 있는 설정 항목 수·전체 크기(안전장치)
MAX_SETTINGS_KEYS = 200
MAX_SETTINGS_BYTES = 128 * 1024

_lock = threading.Lock()


def _root() -> Path:
    return Path(getattr(config, "CCTV_SETTINGS_BACKUP_DIR", Path(config.DATA_DIR) / "cctv_settings_backups"))


def _max_backups() -> int:
    try:
        return max(1, int(getattr(config, "MAX_SETTINGS_BACKUPS", 100) or 100))
    except (TypeError, ValueError):
        return 100


def _file(app_id: str) -> Path:
    return _root() / app_id / "backups.json"


def _read(app_id: str) -> list[dict]:
    path = _file(app_id)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("backups") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict) and item.get("id")]


def _write(app_id: str, backups: list[dict]) -> None:
    path = _file(app_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"app_id": app_id, "updated_at": now_iso(), "backups": backups}
    tmp = path.with_suffix(".json.part")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _meta(item: dict) -> dict:
    """목록에 보여 줄 요약(설정 본문 제외)."""
    settings = item.get("settings") if isinstance(item.get("settings"), dict) else {}
    return {
        "id": str(item.get("id") or ""),
        "name": str(item.get("name") or ""),
        "device_name": str(item.get("device_name") or ""),
        "keys": int(item.get("keys") or len(settings)),
        "created_at": str(item.get("created_at") or ""),
        "updated_at": str(item.get("updated_at") or ""),
    }


def clean_settings(settings) -> dict:
    """앱이 보낸 설정 값을 저장해도 되는 모양(문자열 키 → 단순 값)으로 다듬는다."""
    if not isinstance(settings, dict):
        raise ValueError("settings 는 JSON 객체여야 합니다.")
    cleaned: dict = {}
    for key, value in settings.items():
        if not isinstance(key, str) or not key.strip():
            continue
        name = key.strip()[:60]
        if isinstance(value, (str, bool, int, float)) or value is None:
            cleaned[name] = value
        elif isinstance(value, (list, dict)):
            cleaned[name] = value
        if len(cleaned) > MAX_SETTINGS_KEYS:
            raise ValueError(f"한 백업에 담을 수 있는 설정은 {MAX_SETTINGS_KEYS}개까지입니다.")
    encoded = json.dumps(cleaned, ensure_ascii=False).encode("utf-8")
    if len(encoded) > MAX_SETTINGS_BYTES:
        raise ValueError("설정 내용이 너무 큽니다.")
    return cleaned


def list_backups(app_id: str) -> list[dict]:
    """최신 저장 순으로 백업 요약 목록."""
    with _lock:
        backups = _read(app_id)
    metas = [_meta(item) for item in backups]
    order = {item["id"]: int(item.get("seq") or 0) for item in backups}
    metas.sort(key=lambda item: (item["updated_at"], order.get(item["id"], 0)), reverse=True)
    return metas


def get_backup(app_id: str, backup_id: str) -> Optional[dict]:
    """백업 하나의 전체 내용(설정 값 포함)."""
    with _lock:
        backups = _read(app_id)
    for item in backups:
        if item.get("id") == backup_id:
            payload = _meta(item)
            settings = item.get("settings")
            payload["settings"] = settings if isinstance(settings, dict) else {}
            return payload
    return None


def delete_backup(app_id: str, backup_id: str) -> bool:
    with _lock:
        backups = _read(app_id)
        remaining = [item for item in backups if item.get("id") != backup_id]
        if len(remaining) == len(backups):
            return False
        _write(app_id, remaining)
    return True


def save_backup(app_id: str, name: str, device_name: Optional[str], settings: dict) -> tuple[dict, bool]:
    """백업을 저장한다. 같은 이름이 있으면 그 백업을 덮어쓴다.

    @return (백업 요약, 새로 만들었는지 여부)
    """
    cleaned_settings = clean_settings(settings)
    cleaned_name = (name or "").strip()[:MAX_NAME_LEN]
    if not cleaned_name:
        cleaned_name = datetime.now(TZ).strftime("백업 %Y-%m-%d %H:%M")
    cleaned_device = (device_name or "").strip()[:MAX_DEVICE_NAME_LEN]
    stamp = now_iso()
    with _lock:
        backups = _read(app_id)
        existing = next((item for item in backups if str(item.get("name") or "") == cleaned_name), None)
        created = existing is None
        if existing is None:
            if len(backups) >= _max_backups():
                raise ValueError(
                    f"서버에 저장할 수 있는 설정 백업은 {_max_backups()}개까지입니다. 필요 없는 백업을 먼저 지워 주세요."
                )
            existing = {"id": uuid.uuid4().hex[:12], "name": cleaned_name, "created_at": stamp}
            backups.append(existing)
        existing["seq"] = max([int(item.get("seq") or 0) for item in backups] + [0]) + 1
        existing["name"] = cleaned_name
        existing["device_name"] = cleaned_device
        existing["keys"] = len(cleaned_settings)
        existing["updated_at"] = stamp
        existing["settings"] = cleaned_settings
        _write(app_id, backups)
        return _meta(existing), created
