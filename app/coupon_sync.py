"""'쿠폰 관리' 앱 쿠폰·이미지 동기화 (여러 기기에서 같은 쿠폰을 함께 관리).

자동 발신 DB(`autodialer.db`)·매크로 백업·CCTV 녹화/설정과는 **완전히 분리된 폴더**에
쿠폰 하나에 파일 하나(`<id>.json`)로 보관한다. 삭제도 기록을 지우지 않고
`deleted: true` 로 남겨(무덤 표시) 다른 기기가 그 삭제를 받아 갈 수 있게 한다.

보관 위치::

    {DATA_DIR}/coupon_sync/coupons/<id>.json    쿠폰 하나에 파일 하나(삭제 표시 포함)
    {DATA_DIR}/coupon_sync/images/<id>.jpg      쿠폰 사진(앱이 저장한 사본 그대로)

쿠폰 파일 형식::

    {"id": "9f3c1a77b210xxxx", "name": "스타벅스 아메리카노", "memo": "",
     "expiry": "2026-12-31", "status": "unused|used",
     "created_at": 1790000000000, "used_at": 0, "used_place": "", "used_memo": "",
     "barcode": "1234567890123", "source": "gallery",
     "updated_at": 1790000000000, "trashed_at": 0, "deleted": false,
     "device_name": "SM-S916N", "server_updated_at": "2026-12-01T06:10:00+09:00",
     "has_image": true}

동기화 방식(기기 여러 대)
------------------------
* 각 쿠폰의 `updated_at`(기기 시각, ms)이 **더 큰 쪽이 이긴다**(늘 최신 한 벌만 남긴다).
* 기기는 마지막으로 받아 간 시각(`since`) 이후 바뀐 쿠폰만 받아 간다
  (`POST /api/coupon-sync/sync` 의 응답, 삭제 표시 포함).
* 사진은 따로 올리고(`PUT …/image`) 내려받는다(`GET …/image`). 쿠폰 파일에는
  `has_image` 만 두어 사진이 있는지만 알려 준다.
* 비밀 번호·토큰 같은 값은 담지 않는다(쿠폰 이름·유효기간·사용 기록·바코드 번호뿐).
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse

from . import config
from .timeutil import now_iso

logger = logging.getLogger("auto-dialer.coupon_sync")

COUPON_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
SUFFIX = ".json"
PART_SUFFIX = ".part"

MAX_COUPONS = 2000
MAX_NAME_LEN = 200
MAX_MEMO_LEN = 2000
MAX_BARCODE_LEN = 64
# 쿠폰 사진 한 장의 최대 크기(앱은 2200px JPEG 95 로 저장한다 — 보통 1MB 안팎).
MAX_IMAGE_BYTES = int(getattr(config, "COUPON_SYNC_MAX_IMAGE_BYTES", 8 * 1024 * 1024))

_lock = threading.Lock()

# 응답에 그대로 내보내는 필드(서버가 계산하는 has_image·server_updated_at 포함)
FIELDS = (
    "id",
    "name",
    "memo",
    "expiry",
    "status",
    "created_at",
    "used_at",
    "used_place",
    "used_memo",
    "barcode",
    "source",
    "updated_at",
    "trashed_at",
    "deleted",
    "device_name",
    "server_updated_at",
)


# --------------------------------------------------------------------------
# 경로
# --------------------------------------------------------------------------
def _root() -> Path:
    """쿠폰 동기화 보관 루트(자동 발신 DB·CCTV·매크로와 분리)."""
    return Path(getattr(config, "COUPON_SYNC_DIR", Path(config.DATA_DIR) / "coupon_sync"))


def coupons_dir() -> Path:
    return _root() / "coupons"


def images_dir() -> Path:
    return _root() / "images"


def record_path(coupon_id: str) -> Path:
    return coupons_dir() / f"{coupon_id}{SUFFIX}"


def image_path(coupon_id: str) -> Path:
    return images_dir() / f"{coupon_id}.jpg"


def _valid_id(coupon_id: str) -> bool:
    return bool(COUPON_ID_RE.match(coupon_id or ""))


def now_ms() -> int:
    return int(time.time() * 1000)


# --------------------------------------------------------------------------
# 읽기·쓰기
# --------------------------------------------------------------------------
def _as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clean_str(value, limit: int) -> str:
    text = str(value or "").strip()
    return text[:limit]


def _clean_record(payload: dict, *, device_name: str = "") -> Optional[dict]:
    """앱이 보낸 쿠폰 하나를 저장 모양으로 다듬는다(모양이 틀리면 None)."""
    if not isinstance(payload, dict):
        return None
    coupon_id = _clean_str(payload.get("id"), 64)
    if not _valid_id(coupon_id):
        return None
    status = "used" if _clean_str(payload.get("status"), 10) == "used" else "unused"
    expiry = _clean_str(payload.get("expiry"), 10)
    if expiry and not re.match(r"^\d{4}-\d{2}-\d{2}$", expiry):
        expiry = ""
    barcode = re.sub(r"[^0-9A-Za-z]", "", _clean_str(payload.get("barcode"), MAX_BARCODE_LEN))
    record = {
        "id": coupon_id,
        "name": _clean_str(payload.get("name"), MAX_NAME_LEN),
        "memo": _clean_str(payload.get("memo"), MAX_MEMO_LEN),
        "expiry": expiry,
        "status": status,
        "created_at": max(0, _as_int(payload.get("created_at"), 0)),
        "used_at": max(0, _as_int(payload.get("used_at"), 0)),
        "used_place": _clean_str(payload.get("used_place"), MAX_NAME_LEN),
        "used_memo": _clean_str(payload.get("used_memo"), MAX_MEMO_LEN),
        "barcode": barcode,
        "source": _clean_str(payload.get("source"), 20) or "manual",
        "updated_at": max(0, _as_int(payload.get("updated_at"), 0)),
        # v1.0.2 — 휴지통에 버린 시각(0 이면 휴지통 아님). 예전 앱은 보내지 않는다.
        "trashed_at": max(0, _as_int(payload.get("trashed_at"), 0)),
        "deleted": bool(payload.get("deleted", False)),
        "device_name": _clean_str(payload.get("device_name") or device_name, 60),
    }
    if record["updated_at"] <= 0:
        record["updated_at"] = now_ms()
    return record


def _read(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and _valid_id(str(data.get("id") or "")) else None


def _write(record: dict) -> None:
    target = record_path(record["id"])
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + PART_SUFFIX)
    tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)


def _public(record: dict) -> dict:
    """응답에 보낼 모양(사진 유무를 실제 파일로 계산한다)."""
    out = {key: record.get(key) for key in FIELDS}
    out["has_image"] = image_path(str(record["id"])).is_file()
    return out


def get_coupon(coupon_id: str) -> Optional[dict]:
    if not _valid_id(coupon_id):
        return None
    record = _read(record_path(coupon_id))
    return _public(record) if record else None


def list_coupons(*, since: int = 0, include_deleted: bool = True, limit: int = 2000) -> list[dict]:
    """`since`(ms) 이후에 바뀐 쿠폰 목록(최신 순). `since` 0 이면 전부."""
    folder = coupons_dir()
    if not folder.is_dir():
        return []
    items: list[dict] = []
    try:
        paths = sorted(p for p in folder.iterdir() if p.is_file() and p.name.endswith(SUFFIX))
    except OSError:
        return []
    for path in paths:
        record = _read(path)
        if not record:
            continue
        if not include_deleted and record.get("deleted"):
            continue
        if since and _as_int(record.get("updated_at"), 0) <= since:
            continue
        items.append(_public(record))
    items.sort(key=lambda item: -_as_int(item.get("updated_at"), 0))
    return items if limit <= 0 else items[:limit]


def upsert_coupon(payload: dict, *, device_name: str = "") -> tuple[Optional[dict], bool]:
    """쿠폰 하나를 저장한다. 기존 것이 더 최신이면 그대로 둔다.

    @return (저장된(또는 남아 있는) 쿠폰, 새로 반영했는지)
    """
    record = _clean_record(payload, device_name=device_name)
    if record is None:
        return None, False
    with _lock:
        existing = _read(record_path(record["id"]))
        if existing is not None:
            if _as_int(existing.get("updated_at"), 0) >= record["updated_at"]:
                return _public(existing), False
        record["server_updated_at"] = now_iso()
        count = _count_files(coupons_dir())
        if existing is None and count >= MAX_COUPONS:
            return None, False
        _write(record)
    return _public(record), True


def delete_coupon(coupon_id: str, *, device_name: str = "", updated_at: int = 0) -> Optional[dict]:
    """쿠폰 삭제 — 기록은 무덤 표시로 남기고 사진만 지운다."""
    if not _valid_id(coupon_id):
        return None
    with _lock:
        record = _read(record_path(coupon_id))
        if record is None:
            record = {
                "id": coupon_id,
                "name": "",
                "memo": "",
                "expiry": "",
                "status": "unused",
                "created_at": 0,
                "used_at": 0,
                "used_place": "",
                "used_memo": "",
                "barcode": "",
                "source": "manual",
                "trashed_at": 0,
                "device_name": _clean_str(device_name, 60),
            }
        incoming = max(0, _as_int(updated_at, 0)) or now_ms()
        if _as_int(record.get("updated_at"), 0) > incoming:
            return _public(record)
        record["deleted"] = True
        record["updated_at"] = incoming
        record["server_updated_at"] = now_iso()
        if _clean_str(device_name, 60):
            record["device_name"] = _clean_str(device_name, 60)
        _write(record)
    try:
        image_path(coupon_id).unlink(missing_ok=True)
    except OSError:
        pass
    return _public(record)


def save_image(coupon_id: str, payload: bytes) -> int:
    """쿠폰 사진을 저장하고 바이트 수를 돌려준다."""
    if not _valid_id(coupon_id):
        raise ValueError("쿠폰 ID가 올바르지 않습니다.")
    if not payload:
        raise ValueError("빈 사진입니다.")
    if len(payload) > MAX_IMAGE_BYTES:
        raise ValueError(f"사진이 너무 큽니다(최대 {MAX_IMAGE_BYTES // (1024 * 1024)}MB).")
    target = image_path(coupon_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + PART_SUFFIX)
    tmp.write_bytes(payload)
    tmp.replace(target)
    # 사진이 있으면 쿠폰 기록에도 시각을 남긴다(다른 기기가 '바뀐 것'으로 알아보게).
    record = _read(record_path(coupon_id))
    if record is not None:
        record["server_updated_at"] = now_iso()
        try:
            _write(record)
        except OSError:
            pass
    return len(payload)


def _count_files(folder: Path) -> int:
    if not folder.is_dir():
        return 0
    try:
        return sum(1 for path in folder.iterdir() if path.is_file() and path.name.endswith(SUFFIX))
    except OSError:
        return 0


def status() -> dict:
    """동기화 상태(쿠폰 수·사진 수·마지막 변경 시각)."""
    coupons = list_coupons(include_deleted=True)
    alive = [item for item in coupons if not item.get("deleted")]
    trashed = [item for item in alive if _as_int(item.get("trashed_at"), 0) > 0]
    last = max([_as_int(item.get("updated_at"), 0) for item in coupons] or [0])
    images = 0
    folder = images_dir()
    if folder.is_dir():
        try:
            images = sum(1 for path in folder.iterdir() if path.is_file())
        except OSError:
            images = 0
    return {
        "ok": True,
        "dir": str(_root()),
        "count": len(alive),
        "trashed": len(trashed),
        "deleted": len(coupons) - len(alive),
        "images": images,
        "last_updated_at": last,
        "server_time": now_ms(),
    }


# --------------------------------------------------------------------------
# API 라우터 — 앱은 키 없이 쓴다(쿠폰 내용에 비밀 값이 없다).
# --------------------------------------------------------------------------
router: APIRouter = APIRouter(prefix="/api/coupon-sync")


@router.get("/status")
def coupon_sync_status():
    """쿠폰 동기화 현황(개수·사진 수·마지막 변경 시각)."""
    return status()


@router.get("/coupons")
def coupon_sync_list(since: int = 0, include_deleted: bool = True):
    """저장된 쿠폰 목록(읽기 전용 — 예비 서버에서 조회할 때도 쓴다)."""
    items = list_coupons(since=max(0, since), include_deleted=include_deleted)
    return {"ok": True, "server_time": now_ms(), "count": len(items), "coupons": items}


@router.post("/sync")
async def coupon_sync_sync(request: Request):
    """기기가 바꾼 쿠폰을 올리고(push), 마지막 동기화 이후 바뀐 쿠폰을 내려준다(pull).

    본문: `{"since": 1790000000000, "device_name": "SM-S916N",
            "push": [쿠폰…], "deletes": ["<id>", …]}`
    """
    try:
        body = await request.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    since = max(0, _as_int(body.get("since"), 0))
    device = _clean_str(body.get("device_name"), 60)

    pushed = 0
    rejected = 0
    push_items = body.get("push")
    if isinstance(push_items, list):
        for item in push_items[:MAX_COUPONS]:
            if not isinstance(item, dict):
                rejected += 1
                continue
            record, applied = upsert_coupon(item, device_name=device)
            if record is None:
                rejected += 1
            elif applied:
                pushed += 1

    deleted_count = 0
    delete_ids = body.get("deletes")
    if isinstance(delete_ids, list):
        for coupon_id in delete_ids[:MAX_COUPONS]:
            if delete_coupon(_clean_str(coupon_id, 64), device_name=device) is not None:
                deleted_count += 1

    changes = list_coupons(since=since, include_deleted=True)
    return {
        "ok": True,
        "server_time": now_ms(),
        "pushed": pushed,
        "rejected": rejected,
        "deleted": deleted_count,
        "count": len(changes),
        "coupons": changes,
    }


@router.delete("/coupons/{coupon_id}")
def coupon_sync_delete(coupon_id: str, device_name: str = ""):
    """쿠폰 하나 삭제(무덤 표시로 남긴다)."""
    record = delete_coupon(coupon_id.strip(), device_name=device_name)
    if record is None:
        raise HTTPException(status_code=404, detail="쿠폰 ID가 올바르지 않습니다.")
    logger.info("쿠폰 동기화 삭제: %s", coupon_id)
    return {"ok": True, "coupon": record}


@router.put("/coupons/{coupon_id}/image")
async def coupon_sync_image_upload(coupon_id: str, request: Request):
    """쿠폰 사진 업로드(본문은 JPEG 바이트)."""
    payload = await request.body()
    try:
        size = save_image(coupon_id.strip(), payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        logger.error("쿠폰 사진 저장 실패: %s", exc)
        raise HTTPException(status_code=500, detail="쿠폰 사진을 저장하지 못했습니다.") from exc
    logger.info("쿠폰 사진 업로드: %s (%d bytes)", coupon_id, size)
    return {"ok": True, "id": coupon_id.strip(), "size_bytes": size}


@router.get("/coupons/{coupon_id}/image")
def coupon_sync_image_download(coupon_id: str):
    """쿠폰 사진 내려받기(JPEG). 없는 쿠폰·사진은 404."""
    path = image_path(coupon_id.strip())
    if not path.is_file():
        raise HTTPException(status_code=404, detail="저장된 쿠폰 사진이 없습니다.")
    return FileResponse(
        str(path),
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store", "X-Coupon-Id": coupon_id.strip()},
    )


@router.get("/coupons/{coupon_id}")
def coupon_sync_detail(coupon_id: str):
    """쿠폰 하나(읽기)."""
    record = get_coupon(coupon_id.strip())
    if record is None:
        raise HTTPException(status_code=404, detail="저장된 쿠폰이 없습니다.")
    return {"ok": True, "coupon": record}


@router.head("/health")
def coupon_sync_head() -> Response:
    """가벼운 연결 확인용."""
    return Response(status_code=200)
