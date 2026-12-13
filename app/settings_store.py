"""앱·서버 설정 백업 보관소(전 앱 공통 표준).

'자동 매크로' 의 매크로 백업(`macro_store`)과 같은 방식이지만, 담는 내용이
매크로가 아니라 **앱 설정 값 묶음**(기기 이름·서버 주소·화질·FPS·자동 촬영 등)이다.

자동 발신 DB(`autodialer.db`)·매크로 백업(`macro_backups`)·CCTV 녹화(`cctv_recordings`)와는
완전히 분리된 JSON 파일에 보관한다.

보관 위치(v1.0.9 — 백업 하나에 파일 하나, **덮어쓰지 않는다**)::

    {CCTV_SETTINGS_BACKUP_DIR}/{app_id}/<id>.json
    예) /data/cctv_settings_backups/cctv/9f3c1a77b210.json

파일 형식::

    {"app_id": "cctv", "backup": {
        "id": "9f3c1a77b210", "name": "거실 4.4폰 2026-11-30 06:37:38",
        "device_name": "거실 4.4폰", "keys": 12, "seq": 3,
        "created_at": "...", "updated_at": "...",
        "settings": {"device_name": "...", "quality": "mid", ...}
    }}

· **같은 이름으로 저장해도 기존 백업을 덮어쓰지 않고** 새 ID 의 새 파일로 따로 남긴다.
  (그래서 이름이 같아도 모든 저장 이력이 남는다.)
· 예전 형식(`{app_id}/backups.json` 한 파일에 목록)이 있으면 **읽어서 각 백업을 별도
  파일로 옮기고**, 원본은 `backups.json.migrated` 로 이름만 바꿔 보관한다(지우지 않는다).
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
SUFFIX = ".json"
PART_SUFFIX = ".json.part"
LEGACY_NAME = "backups.json"
LEGACY_MIGRATED_NAME = "backups.json.migrated"

MAX_NAME_LEN = 60
MAX_DEVICE_NAME_LEN = 60
# 한 백업에 담을 수 있는 설정 항목 수·전체 크기(안전장치)
MAX_SETTINGS_KEYS = 200
MAX_SETTINGS_BYTES = 128 * 1024

_lock = threading.Lock()


def _root(app_id: str) -> Path:
    """앱별 설정 백업 루트 — 앱마다 자기 폴더를 쓴다(기존 데이터와 분리)."""
    if app_id == "coupon":
        return Path(
            getattr(config, "COUPON_SETTINGS_BACKUP_DIR", Path(config.DATA_DIR) / "coupon_settings_backups")
        )
    if app_id == "auto-dialer":
        return Path(
            getattr(
                config,
                "AUTO_DIALER_SETTINGS_BACKUP_DIR",
                Path(config.DATA_DIR) / "auto_dialer_settings_backups",
            )
        )
    return Path(getattr(config, "CCTV_SETTINGS_BACKUP_DIR", Path(config.DATA_DIR) / "cctv_settings_backups"))


def _max_backups() -> int:
    try:
        return max(1, int(getattr(config, "MAX_SETTINGS_BACKUPS", 100) or 100))
    except (TypeError, ValueError):
        return 100


def settings_dir(app_id: str) -> Path:
    """한 앱의 설정 백업 폴더(백업 파일이 하나씩 들어 있다)."""
    return _root(app_id) / app_id


def backup_file(app_id: str, backup_id: str) -> Path:
    """백업 하나의 파일 경로(`<id>.json`)."""
    return settings_dir(app_id) / f"{backup_id}{SUFFIX}"


def _legacy_file(app_id: str) -> Path:
    return settings_dir(app_id) / LEGACY_NAME


def _valid_id(backup_id: str) -> bool:
    return bool(BACKUP_ID_RE.match(backup_id or ""))


def _read_file(path: Path) -> Optional[dict]:
    """백업 파일 하나를 읽는다(모양이 맞지 않으면 None)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    item = data.get("backup") if isinstance(data.get("backup"), dict) else data
    if not isinstance(item, dict) or not _valid_id(str(item.get("id") or "")):
        return None
    return item


def _write_one(app_id: str, item: dict) -> Path:
    """백업 하나를 `<id>.json` 에 원자적으로 쓴다(임시 파일 → 교체)."""
    target = backup_file(app_id, str(item["id"]))
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"app_id": app_id, "backup": item}
    tmp = target.with_name(target.name + PART_SUFFIX)
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)
    return target


def _migrate_legacy(app_id: str) -> None:
    """예전 `backups.json`(목록 한 파일)을 백업별 별도 파일로 옮긴다.

    원본은 지우지 않고 `backups.json.migrated` 로 이름만 바꿔 둔다(다시 읽지 않게).
    """
    legacy = _legacy_file(app_id)
    if not legacy.is_file():
        return
    try:
        data = json.loads(legacy.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    items = data.get("backups") if isinstance(data, dict) else None
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict) or not _valid_id(str(item.get("id") or "")):
                continue
            if not backup_file(app_id, str(item["id"])).is_file():
                try:
                    _write_one(app_id, item)
                except OSError:
                    pass
    try:
        legacy.replace(legacy.with_name(LEGACY_MIGRATED_NAME))
    except OSError:
        pass


def _all_locked(app_id: str) -> list[dict]:
    """앱의 모든 백업(파일 하나씩). 예전 형식은 먼저 별도 파일로 옮긴다(락 안에서 부른다)."""
    _migrate_legacy(app_id)
    items: list[dict] = []
    folder = settings_dir(app_id)
    if folder.is_dir():
        for path in sorted(folder.glob("*" + SUFFIX)):
            item = _read_file(path)
            if item is not None:
                items.append(item)
    return items


def _meta(item: dict) -> dict:
    """목록에 보여 줄 요약(설정 본문 제외)."""
    settings = item.get("settings") if isinstance(item.get("settings"), dict) else {}
    return {
        "id": str(item.get("id") or ""),
        "name": str(item.get("name") or ""),
        "device_name": str(item.get("device_name") or ""),
        "keys": int(item.get("keys") or len(settings)),
        "seq": int(item.get("seq") or 0),
        "created_at": str(item.get("created_at") or ""),
        "updated_at": str(item.get("updated_at") or ""),
    }


def default_name() -> str:
    """이름을 비워 저장할 때 쓰는 기본 이름 — 저장 시각(초까지)."""
    return "백업 " + datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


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


def count_backups(app_id: str) -> int:
    with _lock:
        return len(_all_locked(app_id))


def list_backups(app_id: str) -> list[dict]:
    """최신 저장 순으로 백업 요약 목록."""
    with _lock:
        items = _all_locked(app_id)
    metas = [_meta(item) for item in items]
    metas.sort(key=lambda meta: (meta["updated_at"], meta["seq"]), reverse=True)
    return metas


def get_backup(app_id: str, backup_id: str) -> Optional[dict]:
    """백업 하나의 전체 내용(설정 값 포함)."""
    cleaned = (backup_id or "").strip()
    if not _valid_id(cleaned):
        return None
    with _lock:
        item = _read_file(backup_file(app_id, cleaned))
    if item is None:
        return None
    payload = _meta(item)
    settings = item.get("settings")
    payload["settings"] = settings if isinstance(settings, dict) else {}
    return payload


def delete_backup(app_id: str, backup_id: str) -> bool:
    """백업 파일 하나를 지운다. 없으면 False."""
    cleaned = (backup_id or "").strip()
    if not _valid_id(cleaned):
        return False
    with _lock:
        path = backup_file(app_id, cleaned)
        if not path.is_file():
            return False
        try:
            path.unlink()
        except OSError:
            return False
    return True


def save_backup(app_id: str, name: str, device_name: Optional[str], settings: dict) -> tuple[dict, bool]:
    """백업을 **새 파일로** 저장한다(같은 이름이어도 덮어쓰지 않는다).

    @return (백업 요약, 새로 만들었는지 여부) — 항상 새로 만든다(True).
    """
    cleaned_settings = clean_settings(settings)
    cleaned_name = (name or "").strip()[:MAX_NAME_LEN]
    if not cleaned_name:
        cleaned_name = default_name()
    cleaned_device = (device_name or "").strip()[:MAX_DEVICE_NAME_LEN]
    stamp = now_iso()
    with _lock:
        items = _all_locked(app_id)
        if len(items) >= _max_backups():
            raise ValueError(
                f"서버에 저장할 수 있는 설정 백업은 {_max_backups()}개까지입니다. 필요 없는 백업을 먼저 지워 주세요."
            )
        item = {
            "id": uuid.uuid4().hex[:12],
            "name": cleaned_name,
            "device_name": cleaned_device,
            "keys": len(cleaned_settings),
            "seq": max([int(other.get("seq") or 0) for other in items] + [0]) + 1,
            "created_at": stamp,
            "updated_at": stamp,
            "settings": cleaned_settings,
        }
        _write_one(app_id, item)
    return _meta(item), True
