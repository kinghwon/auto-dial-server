""""전 앱 공용 진단 로그 저장소.

폰 앱(초경량 CCTV·자동 매크로·쿠폰 관리 등)이 올린 최근 로그를
**앱별·기기별로 디스크에 저장**해 두고, 나중에 원인을 분석할 수 있게 한다.

· 저장 위치: `/data/app_logs/<app_id>/<기기키>.log` (앱 ID 폴더 안, 기기별 파일 하나)
· 기기마다 **최근 500줄 또는 200KB** 만 남긴다(오래된 것부터 버린다).
· 앱 하나에 기기 20대까지, 한 요청에 200줄까지 받는다(디스크·메모리 보호).
· 기존 CCTV 메모리 로그(`_state.logs`)와 별개로 쌓이며, `/api/cctv/camera/logs`
  같은 옛 경로로 들어온 로그도 여기에 함께 남는다.

엔드포인트(전 앱 공통):

· `POST /api/apps/{app_id}/logs` — 앱이 로그를 올린다.
  본문: `{"device_id": ..., "device_name": ..., "app_version": ..., "logs": [...], "source": ...}`
  (`logs` 는 줄 배열 또는 한 덩어리 문자열)
· `GET  /api/apps/{app_id}/logs?device=<기기키>&limit=500[&format=text]` — 저장된 로그를 읽는다.
  뷰어 로그인(쿠키·Basic) 또는 `X-API-Key` 가 있어야 한다.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from . import config

logger = logging.getLogger("auto-dialer.app_logs")

router = APIRouter(prefix="/api/apps", tags=["app-logs"])

# 앱 ID 는 APK 배포 때와 같은 모양만 받는다(폴더 이름으로 쓰므로).
APP_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
# 기기 키(파일 이름) 최대 길이 — 기기 ID·이름을 정리한 값
DEVICE_KEY_MAX = 64
# 기기 하나에 저장하는 로그 줄 수·바이트 상한
LOG_MAX_ENTRIES = 500
LOG_MAX_BYTES = 200 * 1024
# 한 요청에서 받는 줄 수·한 줄 길이 상한
LOG_MAX_LINES_PER_POST = 200
LOG_MAX_LINE_CHARS = 4000
# 앱 하나에 두는 기기 파일 수 상한
LOG_MAX_DEVICES_PER_APP = 20
# 기록을 구분하는 문자(앱 로그 파일과 같은 방식)
RECORD_SEP = "\x1e"


def _log_root() -> Path:
    root = getattr(config, "APP_LOG_DIR", None)
    if root is None:
        root = Path(config.DATA_DIR) / "app_logs"
    return Path(root)


def normalize_device_key(raw) -> str:
    """기기 ID·이름을 파일 이름으로 쓸 수 있는 짧은 문자열로 만든다."""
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
    return key.strip("-.")[:DEVICE_KEY_MAX] or "device"


def check_app_id(app_id: str) -> str:
    cleaned = (app_id or "").strip().lower()
    if not APP_ID_PATTERN.match(cleaned):
        raise HTTPException(status_code=400, detail="앱 ID 가 올바르지 않습니다.")
    return cleaned


def _now_text() -> str:
    """사람이 읽는 시각(서버 시간대, 기본 Asia/Seoul)."""
    return datetime.now(config.TZ).strftime("%Y-%m-%d %H:%M:%S")


class _DeviceLog:
    """기기 한 대의 로그 — 최근 줄을 메모리에 들고 파일에도 남긴다."""

    def __init__(self, app_id: str, key: str) -> None:
        self.app_id = app_id
        self.key = key
        self.name = ""
        self.version = ""
        self.entries: list[dict] = []
        self.updated_at = 0.0
        self.loaded = False

    # ---- 파일 ----------------------------------------------------------
    def path(self) -> Path:
        return _log_root() / self.app_id / f"{self.key}.log"

    def load(self) -> None:
        """처음 볼 때 파일에서 읽어 온다(서버를 다시 켜도 로그가 남아 있게)."""
        if self.loaded:
            return
        self.loaded = True
        path = self.path()
        try:
            if not path.is_file():
                return
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        entries: list[dict] = []
        for chunk in text.split(RECORD_SEP):
            chunk = chunk.strip("\n")
            if not chunk:
                continue
            head, _, body = chunk.partition("\n")
            at = ""
            meta = ""
            if head.startswith("[") and "]" in head:
                end = head.index("]")
                at = head[1:end]
                meta = head[end + 1:].strip()
            entries.append({
                "at": at,
                "app_version": meta,
                "line": body if body else head,
            })
        self.entries = entries[-LOG_MAX_ENTRIES:]
        if self.entries:
            self.version = str(self.entries[-1].get("app_version") or "")

    def save(self) -> None:
        path = self.path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".part")
            tmp.write_text(render(self.entries), encoding="utf-8")
            tmp.replace(path)
        except OSError as exc:
            logger.warning("앱 로그를 저장하지 못했습니다(%s): %s", path, exc)

    # ---- 쌓기·자르기 ----------------------------------------------------
    def append(self, lines: Iterable, version: str = "") -> int:
        self.load()
        accepted = 0
        for raw in lines:
            text = str(raw if raw is not None else "")
            if not text.strip():
                continue
            if len(text) > LOG_MAX_LINE_CHARS:
                text = text[:LOG_MAX_LINE_CHARS] + " …(잘림)"
            self.entries.append({
                "at": _now_text(),
                "at_epoch": round(time.time(), 3),
                "app_version": str(version or "")[:32],
                "line": text,
            })
            accepted += 1
        if version:
            self.version = str(version)[:32]
        self.trim()
        self.updated_at = time.time()
        if accepted:
            self.save()
        return accepted

    def trim(self) -> None:
        if len(self.entries) > LOG_MAX_ENTRIES:
            del self.entries[: len(self.entries) - LOG_MAX_ENTRIES]
        # 바이트 상한 — 오래된 항목부터 버린다
        total = sum(len(str(item.get("line") or "")) + 60 for item in self.entries)
        while len(self.entries) > 1 and total > LOG_MAX_BYTES:
            item = self.entries.pop(0)
            total -= len(str(item.get("line") or "")) + 60

    def summary(self) -> dict:
        self.load()
        return {
            "device": self.key,
            "device_name": self.name,
            "app_version": self.version,
            "entries": len(self.entries),
            "bytes": len(render(self.entries).encode("utf-8")),
            "updated_at": (
                datetime.fromtimestamp(self.updated_at, config.TZ).strftime("%Y-%m-%d %H:%M:%S")
                if self.updated_at else ""
            ),
        }


_logs: dict[str, "OrderedDict[str, _DeviceLog]"] = {}
_lock = threading.RLock()


def reset_state() -> None:
    """테스트에서 메모리 상태를 비운다(파일은 건드리지 않는다)."""
    with _lock:
        _logs.clear()


def _device(app_id: str, key: str) -> _DeviceLog:
    with _lock:
        bucket = _logs.setdefault(app_id, OrderedDict())
        item = bucket.get(key)
        if item is None:
            item = _DeviceLog(app_id, key)
            bucket[key] = item
            # 기기 수 상한 — 가장 오래 안 쓴 기기부터 지운다.
            while len(bucket) > LOG_MAX_DEVICES_PER_APP:
                old_key, old_item = next(iter(bucket.items()))
                if old_key == key:
                    break
                bucket.pop(old_key, None)
                try:
                    old_item.path().unlink()
                except OSError:
                    pass
        return item


def record(
    app_id: str,
    device_id: str = "",
    device_name: str = "",
    app_version: str = "",
    lines: Iterable = (),
    source: str = "app",
) -> dict:
    """앱이 올린 로그를 기기별로 저장한다. 받은 줄 수와 보관 상태를 돌려준다."""
    app_id = check_app_id(app_id)
    key = normalize_device_key(device_id) if str(device_id or "").strip() else normalize_device_key(device_name)
    items = list(lines)[:LOG_MAX_LINES_PER_POST] if isinstance(lines, (list, tuple)) else [lines]
    item = _device(app_id, key)
    with _lock:
        if device_name:
            item.name = str(device_name)[:80]
        accepted = item.append(items, app_version)
        summary = item.summary()
        total = len(item.entries)
    if accepted:
        logger.info("앱 로그 %s줄 도착(%s/%s, %s) 보관 %s줄", accepted, app_id, key,
                    source or "app", total)
    return {
        "ok": True,
        "app_id": app_id,
        "device": key,
        "received": accepted,
        "stored": total,
        "keep": LOG_MAX_ENTRIES,
        **summary,
    }


def list_devices(app_id: str) -> list[dict]:
    app_id = check_app_id(app_id)
    with _lock:
        bucket = _logs.get(app_id) or OrderedDict()
    result = []
    for item in bucket.values():
        result.append(item.summary())
    result.sort(key=lambda row: (row.get("updated_at") or ""), reverse=True)
    return result


def read(app_id: str, device: str = "", limit: int = LOG_MAX_ENTRIES) -> dict:
    app_id = check_app_id(app_id)
    limit = max(1, min(int(limit or LOG_MAX_ENTRIES), LOG_MAX_ENTRIES))
    key = normalize_device_key(device) if str(device or "").strip() else ""
    if key:
        with _lock:
            bucket = _logs.get(app_id) or OrderedDict()
            item = bucket.get(key)
        if item is None:
            # 파일만 있고 아직 안 읽었을 수 있다 — 디스크에서 읽어 본다.
            item = _device(app_id, key)
            item.load()
            if not item.entries:
                raise HTTPException(status_code=404, detail="저장된 로그가 없습니다.")
        item.load()
        entries = list(item.entries)[-limit:]
        return {
            "ok": True,
            "app_id": app_id,
            "device": key,
            "device_name": item.name,
            "app_version": item.version,
            "count": len(entries),
            "limit": limit,
            "order": "oldest_first",
            "logs": entries,
        }
    return {
        "ok": True,
        "app_id": app_id,
        "count": 0,
        "devices": list_devices(app_id),
    }


def render(entries: Iterable[dict]) -> str:
    """저장 파일에 쓰는 글 — 항목마다 `[시각] 버전` 머리글 + 본문, RS 로 구분."""
    parts = []
    for item in entries:
        head = "[{}]{}".format(item.get("at") or "", (" " + str(item.get("app_version"))) if item.get("app_version") else "")
        body = str(item.get("line") or "")
        parts.append(head + "\n" + body)
    return RECORD_SEP + RECORD_SEP.join(parts) + RECORD_SEP if parts else ""


def render_text(entries: Iterable[dict]) -> str:
    """사람이 읽는 글 — 항목 사이에 빈 줄."""
    blocks = []
    for item in entries:
        version = item.get("app_version") or ""
        head = "[{}]".format(item.get("at") or "")
        if version:
            head += " (" + str(version) + ")"
        blocks.append(head + " " + str(item.get("line") or ""))
    return "\n\n".join(blocks)


def _require_reader(request: Request, api_key: Optional[str]) -> None:
    """로그를 읽을 수 있는 사람인지 — 뷰어 로그인(쿠키·Basic) 또는 X-API-Key."""
    cleaned = (api_key or "").strip()
    configured = str(getattr(config, "API_KEY", "") or "").strip()
    if configured and cleaned and cleaned == configured:
        return
    # cctv 모듈의 뷰어 인증을 그대로 쓴다(순환 import 를 피하려고 함수 안에서 가져온다).
    from . import cctv
    if cctv.check_session(request.cookies.get(cctv.COOKIE_NAME)):
        return
    if cctv._check_basic(request.headers.get("authorization")):
        return
    raise HTTPException(
        status_code=401,
        detail="로그를 보려면 CCTV 뷰어 로그인(또는 X-API-Key)이 필요합니다.",
        headers={"WWW-Authenticate": 'Basic realm="cctv"'},
    )


@router.post("/{app_id}/logs")
async def app_logs_post(
    app_id: str,
    request: Request,
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
):
    """앱이 최근 로그를 올린다 — 앱별·기기별 파일로 저장한다."""
    app_id = check_app_id(app_id)
    try:
        body = await request.json()
    except ValueError:
        body = None
    if isinstance(body, list):
        lines = body
        device_id = ""
        device_name = ""
        version = ""
        source = "app"
    elif isinstance(body, dict):
        lines = body.get("logs", body.get("lines"))
        if lines is None:
            lines = []
        if isinstance(lines, str):
            lines = [line for line in lines.splitlines() if line.strip()]
        if not isinstance(lines, list):
            raise HTTPException(status_code=400, detail="logs 는 줄 배열(또는 문자열)이어야 합니다.")
        device_id = str(body.get("device_id") or "")
        device_name = str(body.get("device_name") or "")
        version = str(body.get("app_version") or "")
        source = str(body.get("source") or "app")
    else:
        raise HTTPException(status_code=400, detail="로그 본문이 필요합니다.")
    if not (lines or []):
        return {"ok": True, "app_id": app_id, "received": 0, "stored": 0, "keep": LOG_MAX_ENTRIES}
    return record(app_id, device_id, device_name, version, lines, source)


@router.get("/{app_id}/logs")
def app_logs_get(
    app_id: str,
    request: Request,
    device: str = Query(default=""),
    limit: int = Query(default=LOG_MAX_ENTRIES),
    format: str = Query(default="json"),
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
):
    """저장된 앱 로그를 읽는다 — 기기를 지정하지 않으면 기기 목록을 돌려준다."""
    app_id = check_app_id(app_id)
    _require_reader(request, x_api_key)
    result = read(app_id, device, limit)
    if (format or "").lower() == "text":
        entries = result.get("logs") or []
        head = "{} {} · {}줄\n\n".format(app_id, result.get("device") or "전체", len(entries))
        return PlainTextResponse(head + render_text(entries))
    result["server_time"] = _now_text()
    return result
