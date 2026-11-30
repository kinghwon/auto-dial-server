"""주 서버(오라클) ↔ 예비 서버(Render) 데이터 동기화.

예비 서버(Render 무료)는 절전에서 깨어나거나 재배포될 때 로컬 디스크가 비워진다.
그래서 **기동할 때와 주기적으로** 주 서버에 있는 필수 데이터를 안전하게 받아 와
복원한다. 반대 방향(예비 → 주)으로도 같은 API 로 내려받을 수 있게 만들어 두었으니,
필요해지면 두 서버를 서로 바꿔 쓸 수 있다.

구성
----
· ``GET  /api/sync/export``  — 지금 데이터를 tar.gz 한 덩어리로 내려 준다.
  ``X-Sync-Key`` 헤더가 ``SYNC_API_KEY`` 와 같아야 하고, 키가 설정돼 있지 않으면
  **아예 잠긴다(403)** — 실수로 데이터가 공개되는 일이 없도록.
· ``POST /api/sync/pull``    — 이 서버가 ``SYNC_SOURCE_URL`` 에서 즉시 받아 온다.
· ``GET  /api/sync/status``  — 마지막 동기화 결과(비밀 값 없음).

담는 것(필수 데이터)
--------------------
* ``autodialer.db``          — 기기·스케줄·대기열·수신문자·설정 (SQLite 온라인 백업으로 일관성 확보)
* ``cctv_config.json``       — CCTV 카메라 토큰·세션 키
* ``cctv_settings_backups/`` · ``coupon_settings_backups/`` · ``macro_backups/`` — 앱 설정·매크로 백업
* ``apks/{app_id}/latest.json`` — 앱 최신 버전 정보(APK 파일 자체는 용량이 커서 담지 않는다)
* ``media/…``                — 문자 첨부(사진) 작은 파일 (파일 하나 MEDIA_SYNC_MAX_FILE_BYTES,
  전체 MEDIA_SYNC_MAX_TOTAL_BYTES 상한)

담지 않는 것: APK 본체(수백 MB), CCTV 녹화(cctv_recordings), 큰 첨부 상한 초과분,
로그·보관함 같은 휘발성 데이터.

안전 장치
---------
* 내려받은 압축은 먼저 임시 폴더에서 검사한다(경로 탈출 금지, manifest 존재,
  DB sha256 일치, ``PRAGMA integrity_check`` 통과).
* 기존 DB 는 지우지 않고 ``autodialer.db.pre-sync`` 로 한 벌 남긴 뒤 원자적으로 교체한다.
* 설정·매크로 백업·문자 첨부는 **더하기만 한다** — 예비 서버에 이미 있는 파일은 지우지 않는다.
* DB 안의 첨부 절대경로가 다른 DATA_DIR(예: 주 서버와 예비 서버의 폴더가 다를 때)을
  가리키면 이 서버의 DATA_DIR 로 고쳐 쓴다.
* 키는 로그에 남기지 않는다.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import logging
import os
import shutil
import sqlite3
import tarfile
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import Response

from . import config
from .timeutil import now_iso

logger = logging.getLogger("auto-dialer.sync")

SYNC_FORMAT = "auto-dial-sync"
SYNC_VERSION = 1
MANIFEST_NAME = "manifest.json"
DATA_PREFIX = "data/"
MEDIA_PREFIX = "media/"
DB_NAME = "autodialer.db"
DB_PRE_SYNC_NAME = "autodialer.db.pre-sync"
STATE_NAME = "sync_state.json"
# 내려받는 압축의 최대 크기(안전 상한). 실제 백업은 1MB 안팎이다.
MAX_SYNC_BYTES = 64 * 1024 * 1024
EXPORT_MEDIA_TYPE = "application/gzip"

# 상태(기동 때 한 번 읽고, 동기화할 때마다 갱신한다)
_state_lock = threading.Lock()
_state: dict = {
    "last_attempt_at": "",
    "last_success_at": "",
    "last_error": "",
    "last_bytes": 0,
    "pull_count": 0,
    "restored_at": "",
}


# --------------------------------------------------------------------------
# 경로
# --------------------------------------------------------------------------
def _data_dir() -> Path:
    return Path(config.DATA_DIR)


def _db_path() -> Path:
    return Path(config.DB_PATH)


def _backup_dirs() -> list[tuple[str, Path]]:
    """(압축 안 이름, 실제 폴더) — 설정·매크로 백업 폴더들."""
    items = [
        ("cctv_settings_backups", Path(getattr(config, "CCTV_SETTINGS_BACKUP_DIR", _data_dir() / "cctv_settings_backups"))),
        ("coupon_settings_backups", Path(getattr(config, "COUPON_SETTINGS_BACKUP_DIR", _data_dir() / "coupon_settings_backups"))),
        ("macro_backups", Path(getattr(config, "MACRO_BACKUP_DIR", _data_dir() / "macro_backups"))),
    ]
    return items


def _cctv_config_path() -> Path:
    return Path(getattr(config, "CCTV_CONFIG_PATH", _data_dir() / "cctv_config.json"))


def _apk_dir() -> Path:
    return Path(getattr(config, "APK_DIR", _data_dir() / "apks"))


def _media_dir() -> Path:
    return Path(getattr(config, "MEDIA_DIR", _data_dir() / "media"))


def _coupon_sync_dir() -> Path:
    """'쿠폰 관리' 쿠폰·이미지 동기화 폴더(`coupon_sync/`)."""
    return Path(getattr(config, "COUPON_SYNC_DIR", _data_dir() / "coupon_sync"))


# --------------------------------------------------------------------------
# 상태 파일
# --------------------------------------------------------------------------
def _load_state() -> None:
    path = _data_dir() / STATE_NAME
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(data, dict):
        with _state_lock:
            for key in _state:
                if key in data:
                    _state[key] = data[key]


def _save_state() -> None:
    path = _data_dir() / STATE_NAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        with _state_lock:
            payload = dict(_state)
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _mark(field: str, value) -> None:
    with _state_lock:
        _state[field] = value


def status() -> dict:
    """동기화 상태 요약(비밀 값 없음)."""
    with _state_lock:
        snapshot = dict(_state)
    source = (getattr(config, "SYNC_SOURCE_URL", "") or "").strip()
    return {
        "role": (getattr(config, "SERVER_ROLE", "") or "primary"),
        "sync_enabled": bool(source),
        "source_url": source,
        "sync_key_configured": bool((getattr(config, "SYNC_API_KEY", "") or "").strip()),
        "interval_sec": int(getattr(config, "SYNC_INTERVAL_SEC", 0) or 0),
        "server_time": now_iso(),
        **snapshot,
    }


# --------------------------------------------------------------------------
# 내보내기(주 서버 쪽)
# --------------------------------------------------------------------------
def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 256), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _db_snapshot(dest: Path) -> bool:
    """SQLite 온라인 백업으로 일관된 DB 사본을 만든다(파일이 없으면 False)."""
    src_path = _db_path()
    if not src_path.is_file():
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True, timeout=10)
        try:
            dst = sqlite3.connect(str(dest))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
    except sqlite3.Error as exc:  # pragma: no cover - 디스크 오류 등
        logger.warning("DB 사본을 만들지 못했습니다: %s", exc)
        return False
    return dest.is_file()


def _collect_files() -> list[tuple[Path, str]]:
    """압축에 담을 (실제 경로, 압축 안 이름) 목록."""
    items: list[tuple[Path, str]] = []

    cctv_config = _cctv_config_path()
    if cctv_config.is_file():
        items.append((cctv_config, DATA_PREFIX + "cctv_config.json"))

    for arc_dir, folder in _backup_dirs():
        if not folder.is_dir():
            continue
        try:
            paths = sorted(p for p in folder.rglob("*") if p.is_file())
        except OSError:
            continue
        for path in paths:
            if path.name.endswith((".part", ".tmp")):
                continue
            rel = path.relative_to(folder).as_posix()
            items.append((path, f"{DATA_PREFIX}{arc_dir}/{rel}"))

    apk_root = _apk_dir()
    if apk_root.is_dir():
        try:
            folders = sorted(p for p in apk_root.iterdir() if p.is_dir())
        except OSError:
            folders = []
        for folder in folders:
            latest = folder / "latest.json"
            if latest.is_file():
                items.append((latest, f"{DATA_PREFIX}apks/{folder.name}/latest.json"))

    # '쿠폰 관리' 쿠폰·사진 동기화 — 예비 서버에서도 같은 쿠폰을 보고 쓸 수 있게 담는다.
    coupon_root = _coupon_sync_dir()
    if coupon_root.is_dir():
        try:
            coupon_paths = sorted(p for p in coupon_root.rglob("*") if p.is_file())
        except OSError:
            coupon_paths = []
        for path in coupon_paths:
            if path.name.endswith((".part", ".tmp")):
                continue
            rel = path.relative_to(coupon_root).as_posix()
            items.append((path, f"{DATA_PREFIX}coupon_sync/{rel}"))
    return items


def _collect_media_files() -> tuple[list[tuple[Path, str]], dict]:
    """문자 첨부(media/) 중 작은 파일만 (실제 경로, 압축 안 이름) 목록으로 모은다.

    예비 서버(Render)에서도 수신 문자 사진을 볼 수 있어야 하므로 담지만,
    압축·전송이 커지지 않게 파일 하나·전체 크기에 상한을 둔다.
    """
    max_file = max(0, int(getattr(config, "MEDIA_SYNC_MAX_FILE_BYTES", 20 * 1024 * 1024)))
    max_total = max(0, int(getattr(config, "MEDIA_SYNC_MAX_TOTAL_BYTES", 40 * 1024 * 1024)))
    info: dict = {
        "included": 0,
        "skipped": 0,
        "bytes": 0,
        "max_file_bytes": max_file,
        "max_total_bytes": max_total,
    }
    items: list[tuple[Path, str]] = []
    root = _media_dir()
    if not root.is_dir():
        return items, info
    try:
        paths = sorted(p for p in root.rglob("*") if p.is_file())
    except OSError:
        return items, info
    for path in paths:
        if path.name.endswith((".part", ".tmp")):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            info["skipped"] += 1
            continue
        if size <= 0 or (max_file and size > max_file) or (max_total and info["bytes"] + size > max_total):
            info["skipped"] += 1
            continue
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            info["skipped"] += 1
            continue
        items.append((path, f"{DATA_PREFIX}{MEDIA_PREFIX}{rel}"))
        info["bytes"] += size
        info["included"] += 1
    return items, info


def _media_stats() -> dict:
    """지금 이 서버가 들고 있는 문자 첨부 수·크기(상태 보고용)."""
    root = _media_dir()
    files = 0
    total = 0
    if root.is_dir():
        try:
            for path in root.rglob("*"):
                if not path.is_file():
                    continue
                try:
                    total += path.stat().st_size
                except OSError:
                    continue
                files += 1
        except OSError:
            pass
    return {"dir": str(root), "files": files, "bytes": total}


def build_archive() -> bytes:
    """지금 데이터를 tar.gz 한 덩어리로 만든다(주 서버의 export 가 쓴다)."""
    stamp = now_iso()
    with tempfile.TemporaryDirectory(prefix=".sync-export-") as tmp:
        tmp_dir = Path(tmp)
        staged: list[tuple[Path, str]] = []
        manifest_files: list[dict] = []

        snapshot = tmp_dir / DB_NAME
        db_info: dict = {"included": False}
        if _db_snapshot(snapshot):
            size = snapshot.stat().st_size
            digest = _sha256_file(snapshot)
            staged.append((snapshot, DATA_PREFIX + DB_NAME))
            db_info = {"included": True, "size_bytes": size, "sha256": digest}
            manifest_files.append({"name": DATA_PREFIX + DB_NAME, "size_bytes": size, "sha256": digest})

        for path, arc_name in _collect_files():
            size = path.stat().st_size
            digest = _sha256_file(path)
            staged.append((path, arc_name))
            manifest_files.append({"name": arc_name, "size_bytes": size, "sha256": digest})

        media_items, media_info = _collect_media_files()
        for path, arc_name in media_items:
            size = path.stat().st_size
            digest = _sha256_file(path)
            staged.append((path, arc_name))
            manifest_files.append({"name": arc_name, "size_bytes": size, "sha256": digest})

        manifest = {
            "format": SYNC_FORMAT,
            "version": SYNC_VERSION,
            "created_at": stamp,
            "role": getattr(config, "SERVER_ROLE", "primary"),
            "data_dir": str(_data_dir()),
            "db": db_info,
            "files": manifest_files,
            "media": media_info,
            "counts": {
                "files": len(manifest_files),
                "devices": _count_rows("devices"),
                "schedules": _count_rows("schedules"),
                "sms_inbox": _count_rows("sms_inbox"),
                "coupons": _count_coupon_sync(),
            },
        }

        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            payload = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
            info = tarfile.TarInfo(MANIFEST_NAME)
            info.size = len(payload)
            info.mtime = int(time.time())
            tar.addfile(info, io.BytesIO(payload))
            for path, arc_name in staged:
                tar.add(str(path), arcname=arc_name, recursive=False)
    return buffer.getvalue()


def _count_coupon_sync() -> int:
    """동기화 중인 쿠폰 수(삭제 표시는 빼고, 실패는 0)."""
    try:
        from . import coupon_sync

        return int(coupon_sync.status().get("count") or 0)
    except Exception:  # noqa: BLE001 - 내보내기는 어떤 오류에도 계속돼야 한다
        return 0


def _count_rows(table: str) -> int:
    try:
        conn = sqlite3.connect(f"file:{_db_path()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return 0
    try:
        row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


# --------------------------------------------------------------------------
# 복원(예비 서버 쪽)
# --------------------------------------------------------------------------
def _safe_member_name(name: str) -> bool:
    """압축 안 경로가 우리가 담는 모양인지 검사한다(경로 탈출 차단)."""
    cleaned = (name or "").replace("\\", "/")
    if cleaned == MANIFEST_NAME:
        return True
    if not cleaned.startswith(DATA_PREFIX):
        return False
    if cleaned.startswith("/") or ".." in cleaned.split("/"):
        return False
    return True


def _extract(payload: bytes, dest: Path) -> dict:
    """압축을 임시 폴더에 풀고 manifest 를 돌려준다(경로 탈출은 거부)."""
    try:
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tar:
            members = tar.getmembers()
            for member in members:
                if not _safe_member_name(member.name):
                    raise ValueError(f"허용되지 않은 경로가 들어 있습니다: {member.name}")
                if member.issym() or member.islnk():
                    raise ValueError("링크가 들어 있는 압축은 받지 않습니다.")
                if not (member.isfile() or member.isdir()):
                    raise ValueError(f"지원하지 않는 항목이 들어 있습니다: {member.name}")
            tar.extractall(path=str(dest), members=members, filter="data")
    except tarfile.TarError as exc:
        raise ValueError(f"압축을 풀 수 없습니다: {exc}") from exc

    manifest_path = dest / MANIFEST_NAME
    if not manifest_path.is_file():
        raise ValueError("manifest.json 이 없는 압축입니다.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("format") != SYNC_FORMAT:
        raise ValueError("이 서버의 동기화 백업 형식이 아닙니다.")
    return manifest


def _verify_db(path: Path, manifest: dict) -> None:
    """받은 DB 가 온전한지 확인한다(sha256 + SQLite 무결성 + 필수 표)."""
    info = manifest.get("db") if isinstance(manifest.get("db"), dict) else {}
    expected = str(info.get("sha256") or "")
    if expected:
        actual = _sha256_file(path)
        if not hmac.compare_digest(actual, expected):
            raise ValueError("받은 DB 의 지문(sha256)이 manifest 와 다릅니다.")
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            if not row or str(row[0]).lower() != "ok":
                raise ValueError("받은 DB 의 무결성 검사에 실패했습니다.")
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise ValueError(f"받은 DB 를 열 수 없습니다: {exc}") from exc
    if not {"devices", "schedules", "tasks"} <= tables:
        raise ValueError("받은 DB 에 필수 표가 없습니다.")


def _copy_add_only(src_dir: Path, dest_dir: Path) -> int:
    """폴더 안 파일을 **없는 것만** 복사한다(이미 있는 백업은 지우지 않는다)."""
    copied = 0
    if not src_dir.is_dir():
        return 0
    for path in sorted(p for p in src_dir.rglob("*") if p.is_file()):
        rel = path.relative_to(src_dir)
        target = dest_dir / rel
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".part")
        shutil.copyfile(path, tmp)
        tmp.replace(target)
        copied += 1
    return copied


def _merge_macro_backups(src_file: Path, dest_file: Path) -> int:
    """매크로 백업 목록(backups.json)을 이름 기준으로 합친다(같은 이름은 최신 것을 남긴다)."""
    try:
        remote = json.loads(src_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    remote_items = remote.get("backups") if isinstance(remote, dict) else None
    if not isinstance(remote_items, list) or not remote_items:
        return 0
    local_items: list[dict] = []
    if dest_file.is_file():
        try:
            local = json.loads(dest_file.read_text(encoding="utf-8"))
            if isinstance(local, dict) and isinstance(local.get("backups"), list):
                local_items = [item for item in local["backups"] if isinstance(item, dict)]
        except (OSError, ValueError):
            local_items = []
    by_name = {str(item.get("name") or item.get("id")): item for item in local_items}
    added = 0
    for item in remote_items:
        if not isinstance(item, dict):
            continue
        key = str(item.get("name") or item.get("id"))
        current = by_name.get(key)
        if current is None:
            added += 1
        elif str(item.get("updated_at") or "") > str(current.get("updated_at") or ""):
            added += 1
        else:
            continue
        by_name[key] = item
    if added == 0:
        return 0
    merged = list(by_name.values())
    dest_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest_file.with_name(dest_file.name + ".part")
    tmp.write_text(
        json.dumps({"app_id": "auto-touch", "updated_at": now_iso(), "backups": merged}, ensure_ascii=False),
        encoding="utf-8",
    )
    tmp.replace(dest_file)
    return added


def _restore_coupon_sync(src_dir: Path, dest_dir: Path) -> dict:
    """쿠폰·사진 동기화 데이터를 받아 온다.

    기기 사이 동기화와 같은 규칙(`updated_at` 이 큰 쪽이 이긴다)을 쓴다 —
    예비 서버에 이미 더 새로운 쿠폰이 있으면 덮어쓰지 않는다.
    """
    from . import coupon_sync as coupon_store

    summary = {"records": 0, "images": 0}
    touched: set[str] = set()
    src_coupons = src_dir / "coupons"
    if src_coupons.is_dir():
        for path in sorted(src_coupons.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            record, applied = coupon_store.upsert_coupon(payload)
            if record is None:
                continue
            if applied:
                summary["records"] += 1
            touched.add(str(record.get("id")))
    src_images = src_dir / "images"
    if src_images.is_dir():
        dest_images = dest_dir / "images"
        dest_images.mkdir(parents=True, exist_ok=True)
        for path in sorted(p for p in src_images.iterdir() if p.is_file()):
            target = dest_images / path.name
            if target.exists() and path.stem not in touched:
                continue
            tmp = target.with_name(target.name + ".part")
            shutil.copyfile(path, tmp)
            tmp.replace(target)
            summary["images"] += 1
    return summary


def _rewrite_attachment_paths(db_path: Path, old_root: str, new_root: str) -> int:
    """DB 안의 문자 첨부 절대경로를 이 서버의 DATA_DIR 기준으로 바꾼다.

    주 서버와 예비 서버가 같은 DATA_DIR(/data)을 쓰면 바꿀 것이 없고,
    다르면(예: 개발 PC) 첨부 사진을 찾을 수 없으므로 접두어만 치환한다.
    """
    old = (old_root or "").strip().rstrip("/")
    new = (new_root or "").strip().rstrip("/")
    if not old or not new or old == new:
        return 0
    try:
        conn = sqlite3.connect(str(db_path), timeout=10)
    except sqlite3.Error:
        return 0
    changed = 0
    try:
        rows = conn.execute(
            "SELECT id, attachment_paths FROM sms_inbox WHERE attachment_paths IS NOT NULL AND attachment_paths != ''"
        ).fetchall()
        for row in rows:
            try:
                items = json.loads(row[1] or "[]")
            except (TypeError, ValueError):
                continue
            if not isinstance(items, list) or not items:
                continue
            touched = False
            for item in items:
                if not isinstance(item, dict):
                    continue
                path = str(item.get("path") or "")
                if path == old or path.startswith(old + "/"):
                    item["path"] = new + path[len(old):]
                    touched = True
            if touched:
                conn.execute(
                    "UPDATE sms_inbox SET attachment_paths = ? WHERE id = ?",
                    (json.dumps(items, ensure_ascii=False), row[0]),
                )
                changed += 1
        if changed:
            conn.commit()
    except sqlite3.Error:
        return 0
    finally:
        conn.close()
    return changed


def restore_archive(payload: bytes) -> dict:
    """받은 압축을 검사한 뒤 로컬 데이터에 반영한다(원자적 교체)."""
    if not payload:
        raise ValueError("빈 응답입니다.")
    if len(payload) > MAX_SYNC_BYTES:
        raise ValueError("동기화 압축이 너무 큽니다.")
    data_dir = _data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    tmp_root = Path(tempfile.mkdtemp(prefix=".sync-in-", dir=str(data_dir)))
    try:
        manifest = _extract(payload, tmp_root)
        src_data = tmp_root / "data"
        summary: dict = {
            "restored_at": now_iso(),
            "source_created_at": str(manifest.get("created_at") or ""),
            "source_role": str(manifest.get("role") or ""),
            "files": 0,
            "backups_added": 0,
            "media_added": 0,
            "attachment_paths_fixed": 0,
            "db_replaced": False,
        }

        # 1) DB — 검사 후 원자적 교체
        src_db = src_data / DB_NAME
        if src_db.is_file():
            _verify_db(src_db, manifest)
            target = _db_path()
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file():
                try:
                    shutil.copyfile(target, target.with_name(DB_PRE_SYNC_NAME))
                except OSError:
                    pass
            for suffix in ("-wal", "-shm"):
                stale = target.with_name(target.name + suffix)
                if stale.exists():
                    try:
                        stale.unlink()
                    except OSError:
                        pass
            shutil.copyfile(src_db, target.with_name(target.name + ".incoming"))
            os.replace(target.with_name(target.name + ".incoming"), target)
            summary["db_replaced"] = True
            summary["files"] += 1
            # 받은 DB 안의 첨부 경로가 다른 DATA_DIR 을 가리키면 이 서버 기준으로 고친다.
            source_data_dir = str(manifest.get("data_dir") or "")
            if source_data_dir:
                summary["attachment_paths_fixed"] = _rewrite_attachment_paths(
                    target, source_data_dir, str(data_dir)
                )

        # 2) CCTV 설정 파일 — 원자적 교체(이전 파일은 .pre-sync 로 남긴다)
        src_cctv = src_data / "cctv_config.json"
        if src_cctv.is_file():
            target = _cctv_config_path()
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file():
                try:
                    shutil.copyfile(target, target.with_name(target.name + ".pre-sync"))
                except OSError:
                    pass
            tmp = target.with_name(target.name + ".part")
            shutil.copyfile(src_cctv, tmp)
            tmp.replace(target)
            summary["files"] += 1

        # 3) 설정 백업 — 없는 것만 더한다
        for arc_dir, folder in _backup_dirs():
            src_dir = src_data / arc_dir
            if not src_dir.is_dir():
                continue
            if arc_dir == "macro_backups":
                for src_app in sorted(p for p in src_dir.iterdir() if p.is_dir()):
                    src_file = src_app / "backups.json"
                    if not src_file.is_file():
                        continue
                    dest_file = folder / src_app.name / "backups.json"
                    added = _merge_macro_backups(src_file, dest_file)
                    summary["backups_added"] += added
                    summary["files"] += 1
                continue
            added = _copy_add_only(src_dir, folder)
            summary["backups_added"] += added
            summary["files"] += added

        # 4) APK 버전 정보(latest.json) — 최신 것으로 덮는다
        src_apks = src_data / "apks"
        if src_apks.is_dir():
            apk_root = _apk_dir()
            for src_app in sorted(p for p in src_apks.iterdir() if p.is_dir()):
                src_latest = src_app / "latest.json"
                if not src_latest.is_file():
                    continue
                target = apk_root / src_app.name / "latest.json"
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_name(target.name + ".part")
                shutil.copyfile(src_latest, tmp)
                tmp.replace(target)
                summary["files"] += 1

        # 5) 문자 첨부(media/) — 없는 파일만 더한다(예비 서버에서도 사진을 볼 수 있게)
        src_media = src_data / MEDIA_PREFIX.strip("/")
        if src_media.is_dir():
            media_dir = _media_dir()
            media_dir.mkdir(parents=True, exist_ok=True)
            added = _copy_add_only(src_media, media_dir)
            summary["media_added"] = added
            summary["files"] += added

        # 6) 쿠폰·사진 동기화 — 예비 서버에서도 같은 쿠폰을 보고 쓴다
        src_coupon_sync = src_data / "coupon_sync"
        if src_coupon_sync.is_dir():
            coupon_summary = _restore_coupon_sync(src_coupon_sync, _coupon_sync_dir())
            summary["coupon_records"] = coupon_summary["records"]
            summary["coupon_images"] = coupon_summary["images"]
            summary["files"] += coupon_summary["records"] + coupon_summary["images"]

        return summary
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


# --------------------------------------------------------------------------
# 주 서버에서 받아 오기
# --------------------------------------------------------------------------
def _source_url() -> str:
    return (getattr(config, "SYNC_SOURCE_URL", "") or "").strip().rstrip("/")


def pull_from_source(*, transport: Optional[httpx.BaseTransport] = None, timeout: float = 120.0) -> dict:
    """주 서버의 /api/sync/export 를 받아 복원한다. 실패하면 예외를 올린다."""
    source = _source_url()
    if not source:
        raise ValueError("SYNC_SOURCE_URL 이 설정되지 않았습니다.")
    key = (getattr(config, "SYNC_API_KEY", "") or "").strip()
    if not key:
        raise ValueError("SYNC_API_KEY 가 설정되지 않았습니다.")

    _mark("last_attempt_at", now_iso())
    url = f"{source}/api/sync/export"
    headers = {"X-Sync-Key": key, "Accept": EXPORT_MEDIA_TYPE, "User-Agent": "auto-dial-server-sync/1"}
    limits = httpx.Limits(max_connections=2, max_keepalive_connections=1)
    try:
        with httpx.Client(
            timeout=httpx.Timeout(connect=10.0, read=timeout, write=30.0, pool=10.0),
            follow_redirects=True,
            limits=limits,
            transport=transport,
        ) as client:
            response = client.get(url, headers=headers)
        if response.status_code != 200:
            _mark("last_error", f"HTTP {response.status_code}")
            _save_state()
            raise ValueError(f"주 서버가 {response.status_code} 로 응답했습니다.")
        payload = response.content
    except httpx.HTTPError as exc:
        _mark("last_error", f"{type(exc).__name__}: {exc}")
        _save_state()
        raise ValueError(f"주 서버에 연결하지 못했습니다: {type(exc).__name__}") from exc

    try:
        summary = restore_archive(payload)
    except ValueError as exc:
        _mark("last_error", f"복원 실패: {exc}")
        _save_state()
        raise
    _mark("last_success_at", summary["restored_at"])
    _mark("last_error", "")
    _mark("last_bytes", len(payload))
    with _state_lock:
        _state["pull_count"] = int(_state.get("pull_count") or 0) + 1
    _mark("restored_at", summary["restored_at"])
    _save_state()
    logger.info(
        "주 서버 데이터 동기화 완료: %s bytes, DB 교체=%s, 백업 추가=%s",
        len(payload),
        summary.get("db_replaced"),
        summary.get("backups_added"),
    )
    return {"ok": True, "bytes": len(payload), "summary": summary}


# --------------------------------------------------------------------------
# 기동·주기 동기화(서버 lifespan 에서 부른다)
# --------------------------------------------------------------------------
async def _sync_loop(interval: int) -> None:
    """주기적으로 주 서버 데이터를 받아 온다(실패해도 죽지 않는다)."""
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.to_thread(pull_from_source)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 주기 작업은 어떤 오류에도 살아 있어야 한다
            logger.warning("주기 동기화 실패: %s", exc)


async def startup_sync() -> Optional["asyncio.Task"]:
    """기동 시 한 번 동기화하고, 주기 작업이 켜져 있으면 task 를 돌려준다.

    SYNC_SOURCE_URL 이 비어 있으면(주 서버) 아무 일도 하지 않는다.
    """
    _load_state()
    if not _source_url():
        return None
    timeout = max(1, int(getattr(config, "SYNC_STARTUP_TIMEOUT_SEC", 20) or 20))
    try:
        await asyncio.wait_for(asyncio.to_thread(pull_from_source), timeout=timeout)
    except asyncio.TimeoutError:
        logger.warning("기동 동기화가 %s초를 넘겨 백그라운드에서 계속합니다.", timeout)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - 동기화 실패로 서버가 뜨지 않으면 안 된다
        logger.warning("기동 동기화 실패(가지고 있는 데이터로 동작합니다): %s", exc)
    interval = int(getattr(config, "SYNC_INTERVAL_SEC", 0) or 0)
    if interval > 0:
        return asyncio.create_task(_sync_loop(interval))
    return None


async def stop_sync(task: Optional["asyncio.Task"]) -> None:
    """주기 동기화 작업을 멈춘다."""
    if task is None:
        return
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):  # noqa: BLE001
        pass


# --------------------------------------------------------------------------
# API 라우터
# --------------------------------------------------------------------------
router: APIRouter = APIRouter(prefix="/api/sync")


def require_sync_key(x_sync_key: Optional[str] = Header(default=None, alias="X-Sync-Key")) -> None:
    """동기화 키 검사 — 키가 설정되지 않았으면 API 자체를 잠근다(공개 사고 방지)."""
    expected = (getattr(config, "SYNC_API_KEY", "") or "").strip()
    if not expected:
        raise HTTPException(
            status_code=403,
            detail="동기화 API 가 잠겨 있습니다. 서버에 SYNC_API_KEY 를 설정해야 열립니다.",
        )
    supplied = (x_sync_key or "").strip()
    if not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="X-Sync-Key 헤더가 올바르지 않습니다.")


@router.get("/export", dependencies=[Depends(require_sync_key)])
def sync_export():
    """지금 데이터를 tar.gz 으로 내려 준다(다른 서버가 받아 갈 때 쓴다)."""
    payload = build_archive()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Response(
        content=payload,
        media_type=EXPORT_MEDIA_TYPE,
        headers={
            "Content-Disposition": f'attachment; filename="auto-dial-sync-{stamp}.tar.gz"',
            "Cache-Control": "no-store",
            "X-Sync-Size": str(len(payload)),
        },
    )


@router.post("/pull", dependencies=[Depends(require_sync_key)])
def sync_pull():
    """이 서버가 주 서버(SYNC_SOURCE_URL)에서 지금 바로 받아 온다."""
    if not _source_url():
        raise HTTPException(status_code=400, detail="SYNC_SOURCE_URL 이 설정되지 않았습니다.")
    try:
        return pull_from_source()
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/status", dependencies=[Depends(require_sync_key)])
def sync_status():
    """동기화 상태(마지막 성공/실패 시각, 원본 주소, 데이터 개수)."""
    info = status()
    info["db"] = {
        "exists": _db_path().is_file(),
        "size_bytes": _db_path().stat().st_size if _db_path().is_file() else 0,
        "devices": _count_rows("devices"),
        "schedules": _count_rows("schedules"),
        "sms_inbox": _count_rows("sms_inbox"),
    }
    info["media"] = _media_stats()
    return info
