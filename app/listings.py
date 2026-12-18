"""매물장(중개대상물 관리) — 매물 CRUD API 와 표시·광고법 필수항목 점검.

자동 발신·문자·CCTV·쿠폰·앱 배포 기능과는 **완전히 분리된 모듈**이다. 같은 SQLite
DB(`autodialer.db`)에 `listings` 테이블 하나만 더 만들고, 다른 테이블은 건드리지
않는다(테이블이 없으면 만들 뿐, 기존 데이터는 읽지도 쓰지도 않는다).

매물 한 건의 필드
-----------------
* `title` 매물 제목 · `listing_type` 원룸/투룸/빌라/오피스텔/아파트/상가 …
* `trade_type` 월세/전세/매매
* `address` 소재지 주소 · `dong_ho` 동/호수 · `floor` 해당층 · `total_floors` 총층수
* `exclusive_area` 전용면적(㎡) · `supply_area` 공급면적(㎡)
* `deposit` 보증금/매매가(만원) · `monthly_rent` 월세(만원)
* `mgmt_fee` 관리비(만원) · `mgmt_is_fixed` 정액 여부 · `mgmt_items` 비목별 금액
  (`[{"name": "청소비", "amount": 3}, …]`, 10만원 이상이면 비목별 금액까지)
* `rooms` 방 수 · `bathrooms` 욕실 수 · `direction` 방향 · `direction_basis` 방향 기준
  (거실/주실/주된출입구)
* `approval_date` 사용승인일 · `parking` 주차 · `elevator` 엘리베이터
* `move_in_date` 입주가능일 · `is_illegal_building` 위반건축물 여부
  (`""` 미확인 · `"no"` 아님 · `"yes"` 위반건축물)
* `options` 옵션 목록(`["에어컨", "세탁기", …]`) · `description` 광고 설명(1000자 이내)
* `memo` 비공개 메모(비밀번호·임대인 연락처 등) · `created_at` · `updated_at`

표시·광고법 점검
----------------
`ad_check()` 는 중개대상물 표시·광고에서 자주 빠지는 항목을 한 번에 본다
(전용면적 ㎡, 정액 관리비와 10만원 초과 시 비목별 금액, 방향과 그 기준,
위반건축물 여부, 중개사무소 정보, 거래 가격·소재지 등).
점검 결과는 매물을 저장하지 않고도 볼 수 있도록 `POST /api/listings/ad-check` 로도 연다.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from . import config, db, listing_ad, listing_lookup, listing_photos, listing_records, listings_auth
from .timeutil import now_iso

logger = logging.getLogger("auto-dialer.listings")

# 중개사무소 정보 — 광고에 함께 표시해야 하는 값(사용자 확인값: 미래공인중개사사무소).
OFFICE = {
    "name": "미래공인중개사사무소",
    "brand": "미래부동산",
    "representative": "김형원",
    "registration_no": "제11200-2026-00094호",
    "address": "서울특별시 성동구 사근동길 49",
    "phone": "010-8899-2164",
}

LISTING_TYPES = [
    "원룸",
    "투룸",
    "쓰리룸",
    "오피스텔",
    "빌라",
    "다세대",
    "다가구",
    "단독주택",
    "아파트",
    "상가",
    "사무실",
    "창고",
    "토지",
    "기타",
]
TRADE_TYPES = ["월세", "전세", "매매"]
# 한방 매물등록 화면 기준 항목(임대구분·융자금비율·난방·복층·건축물용도)
RENTAL_TYPES = ["전체 임대", "부분 임대"]
LOAN_RATIOS = ["융자금 없음", "30% 미만", "30% 이상"]
HEATING_METHODS = ["개별난방", "중앙난방", "지역난방"]
HEATING_FUELS = ["도시가스", "LPG", "전기", "기름"]
DUPLEX_OPTIONS = ["단층", "복층"]
BUILDING_USES = [
    "단독주택",
    "공동주택",
    "제1종근린생활시설",
    "제2종근린생활시설",
    "업무시설",
    "상업시설",
    "공업시설",
    "교육연구시설",
    "기타",
]
DIRECTION_BASES = ["거실", "주실", "주된출입구"]
DIRECTIONS = ["동향", "서향", "남향", "북향", "남동향", "남서향", "북동향", "북서향"]
COMMON_OPTIONS = [
    "에어컨",
    "냉장고",
    "세탁기",
    "인덕션",
    "가스레인지",
    "전자레인지",
    "TV",
    "침대",
    "책상",
    "옷장",
    "신발장",
    "식탁",
    "인터넷",
    "도어락",
    "비데",
]

ILLEGAL_BUILDING_LABELS = {"": "미확인", "no": "위반건축물 아님", "yes": "위반건축물"}

DESCRIPTION_MAX = 1000
FEATURE_SUMMARY_MAX = 40
MEMO_MAX = 1500
MAX_LISTINGS = 5000

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    title               TEXT NOT NULL DEFAULT '',
    listing_type        TEXT NOT NULL DEFAULT '',
    trade_type          TEXT NOT NULL DEFAULT '월세',
    address             TEXT NOT NULL DEFAULT '',
    dong_ho             TEXT NOT NULL DEFAULT '',
    floor               TEXT NOT NULL DEFAULT '',
    total_floors        TEXT NOT NULL DEFAULT '',
    exclusive_area      REAL,
    supply_area         REAL,
    deposit             INTEGER,
    monthly_rent        INTEGER,
    mgmt_fee            INTEGER,
    mgmt_is_fixed       INTEGER NOT NULL DEFAULT 1,
    mgmt_items          TEXT NOT NULL DEFAULT '[]',
    rooms               INTEGER,
    bathrooms           INTEGER,
    direction           TEXT NOT NULL DEFAULT '',
    direction_basis     TEXT NOT NULL DEFAULT '',
    approval_date       TEXT NOT NULL DEFAULT '',
    parking             TEXT NOT NULL DEFAULT '',
    elevator            TEXT NOT NULL DEFAULT '',
    move_in_date        TEXT NOT NULL DEFAULT '',
    is_illegal_building TEXT NOT NULL DEFAULT '',
    options             TEXT NOT NULL DEFAULT '[]',
    feature_summary     TEXT NOT NULL DEFAULT '',
    description         TEXT NOT NULL DEFAULT '',
    memo                TEXT NOT NULL DEFAULT '',
    -- 한방 매물등록 화면 기준으로 더한 항목
    internal_no         TEXT NOT NULL DEFAULT '',
    rental_type         TEXT NOT NULL DEFAULT '',
    move_in_immediate   INTEGER NOT NULL DEFAULT 0,
    building_name       TEXT NOT NULL DEFAULT '',
    building_location   TEXT NOT NULL DEFAULT '',
    loan_amount         INTEGER,
    loan_ratio          TEXT NOT NULL DEFAULT '',
    heating_method      TEXT NOT NULL DEFAULT '',
    heating_fuel        TEXT NOT NULL DEFAULT '',
    household_parking   REAL,
    duplex              TEXT NOT NULL DEFAULT '',
    building_use        TEXT NOT NULL DEFAULT '',
    show_on_map         INTEGER NOT NULL DEFAULT 0,
    floor_as_tier       INTEGER NOT NULL DEFAULT 0,
    -- 공적장부 4종 요약(건축물대장·등기부등본·토지대장·토지이용계획) JSON
    public_records      TEXT NOT NULL DEFAULT '{}',
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_listings_updated ON listings(updated_at);
CREATE INDEX IF NOT EXISTS idx_listings_type ON listings(trade_type, listing_type);
"""

# 예전 DB(공적장부·한방 항목 칸이 없음)에도 손실 없이 칸만 더한다.
_EXTRA_COLUMNS: dict[str, str] = {
    "public_records": "TEXT NOT NULL DEFAULT '{}'",
    "feature_summary": "TEXT NOT NULL DEFAULT ''",
    "internal_no": "TEXT NOT NULL DEFAULT ''",
    "rental_type": "TEXT NOT NULL DEFAULT ''",
    "move_in_immediate": "INTEGER NOT NULL DEFAULT 0",
    "building_name": "TEXT NOT NULL DEFAULT ''",
    "building_location": "TEXT NOT NULL DEFAULT ''",
    "loan_amount": "INTEGER",
    "loan_ratio": "TEXT NOT NULL DEFAULT ''",
    "heating_method": "TEXT NOT NULL DEFAULT ''",
    "heating_fuel": "TEXT NOT NULL DEFAULT ''",
    "household_parking": "REAL",
    "duplex": "TEXT NOT NULL DEFAULT ''",
    "building_use": "TEXT NOT NULL DEFAULT ''",
    "show_on_map": "INTEGER NOT NULL DEFAULT 0",
    "floor_as_tier": "INTEGER NOT NULL DEFAULT 0",
}

# 스키마를 이미 만든 DB 파일(경로) — 요청마다 CREATE TABLE 을 다시 돌리지 않는다.
_ready_paths: set[str] = set()
_ready_lock = threading.Lock()


def _db_file(conn: sqlite3.Connection) -> str:
    """연결이 열린 DB 파일 경로(같은 프로세스에서 여러 DB 를 쓸 때 구분용)."""
    try:
        for row in conn.execute("PRAGMA database_list").fetchall():
            if row[1] == "main":
                return str(row[2] or "")
    except sqlite3.Error:
        pass
    return ""


def init_schema() -> None:
    """기동할 때 한 번 호출해 매물 테이블을 준비한다(없으면 만들 뿐, 기존 데이터는 건드리지 않는다)."""
    conn = db.connect()
    try:
        ensure_schema(conn)
    finally:
        conn.close()


def ensure_schema(conn: sqlite3.Connection) -> None:
    """`listings` 테이블이 없으면 만들고, 예전 DB에는 빠진 칸만 안전하게 더한다."""
    path = _db_file(conn)
    if path and path in _ready_paths:
        return
    with _ready_lock:
        if path and path in _ready_paths:
            return
        conn.executescript(SCHEMA)
        # 예전 DB(공적장부·한방 항목 칸이 없음)에도 손실 없이 칸만 더한다.
        columns = {row[1] for row in conn.execute("PRAGMA table_info(listings)").fetchall()}
        for column, definition in _EXTRA_COLUMNS.items():
            if column not in columns:
                conn.execute(f"ALTER TABLE listings ADD COLUMN {column} {definition}")
                logger.info("listings.%s 칸을 추가했습니다.", column)
        if path:
            conn.commit()
            _ready_paths.add(path)


# --------------------------------------------------------------------------
# 모델
# --------------------------------------------------------------------------
class MgmtItem(BaseModel):
    name: str = Field(default="", max_length=40)
    amount: Optional[float] = None


class ListingIn(BaseModel):
    """매물 등록·수정 입력. 보내지 않은 항목은 등록 시 기본값, 수정 시 기존 값을 둔다."""

    title: str = Field(default="", max_length=200)
    listing_type: str = Field(default="", max_length=30)
    trade_type: str = Field(default="월세", max_length=10)
    address: str = Field(default="", max_length=300)
    dong_ho: str = Field(default="", max_length=60)
    floor: str = Field(default="", max_length=20)
    total_floors: str = Field(default="", max_length=20)
    exclusive_area: Optional[float] = None
    supply_area: Optional[float] = None
    deposit: Optional[float] = None
    monthly_rent: Optional[float] = None
    mgmt_fee: Optional[float] = None
    mgmt_is_fixed: bool = True
    mgmt_items: list[MgmtItem] = Field(default_factory=list)
    rooms: Optional[int] = None
    bathrooms: Optional[int] = None
    direction: str = Field(default="", max_length=30)
    direction_basis: str = Field(default="", max_length=20)
    approval_date: str = Field(default="", max_length=30)
    parking: str = Field(default="", max_length=60)
    elevator: str = Field(default="", max_length=30)
    move_in_date: str = Field(default="", max_length=60)
    is_illegal_building: str = Field(default="", max_length=10)
    options: list[str] = Field(default_factory=list)
    feature_summary: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=4000)
    memo: str = Field(default="", max_length=4000)
    # 한방 매물등록 화면 기준 항목
    internal_no: str = Field(default="", max_length=30)
    rental_type: str = Field(default="", max_length=20)
    move_in_immediate: bool = False
    building_name: str = Field(default="", max_length=100)
    building_location: str = Field(default="", max_length=200)
    loan_amount: Optional[float] = None
    loan_ratio: str = Field(default="", max_length=30)
    heating_method: str = Field(default="", max_length=20)
    heating_fuel: str = Field(default="", max_length=20)
    household_parking: Optional[float] = None
    duplex: str = Field(default="", max_length=10)
    building_use: str = Field(default="", max_length=40)
    show_on_map: bool = False
    floor_as_tier: bool = False
    # 공적장부 4종 요약(받은 종류·항목만 겹쳐 넣는다)
    public_records: dict = Field(default_factory=dict)


TEXT_FIELDS = (
    "title",
    "listing_type",
    "trade_type",
    "address",
    "dong_ho",
    "floor",
    "total_floors",
    "direction",
    "direction_basis",
    "approval_date",
    "parking",
    "elevator",
    "move_in_date",
    "is_illegal_building",
    "feature_summary",
    "description",
    "memo",
    "internal_no",
    "rental_type",
    "building_name",
    "building_location",
    "loan_ratio",
    "heating_method",
    "heating_fuel",
    "duplex",
    "building_use",
)
NUMBER_FIELDS = (
    "exclusive_area",
    "supply_area",
    "deposit",
    "monthly_rent",
    "mgmt_fee",
    "loan_amount",
    "household_parking",
)
INT_FIELDS = ("rooms", "bathrooms")
BOOL_FIELDS = ("move_in_immediate", "show_on_map", "floor_as_tier")


# --------------------------------------------------------------------------
# 변환 도우미
# --------------------------------------------------------------------------
def _json_load(value: Any, fallback: Any) -> Any:
    if isinstance(value, (list, dict)):
        return value
    try:
        parsed = json.loads(value or "")
    except (TypeError, ValueError):
        return fallback
    if isinstance(parsed, list):
        return parsed
    return fallback


def _json_dict(value: Any) -> dict:
    """JSON 문자열·dict → dict(아니면 빈 dict). 공적장부 요약 읽기에 쓴다."""
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or "")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _num(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number


def _mgmt_items(value: Any) -> list[dict]:
    """비목별 관리비를 `[{"name": ..., "amount": ...}]` 로 정리한다(빈 이름은 버린다)."""
    items: list[dict] = []
    for entry in _json_load(value, []):
        if isinstance(entry, dict):
            name = str(entry.get("name") or "").strip()[:40]
            amount = _num(entry.get("amount"))
        else:
            name = str(entry or "").strip()[:40]
            amount = None
        if not name:
            continue
        items.append({"name": name, "amount": amount})
    return items[:30]


def _signed_photos(items: Optional[list[dict]]) -> list[dict]:
    """사진 목록의 주소마다 `?k=` 서명을 붙인다.

    `<img>`·`<a>` 는 헤더를 보낼 수 없어서, 서명이 붙은 주소만 있으면 비밀번호 없이도
    그 사진 한 장을 읽을 수 있다(주소를 아는 사람만 · 비밀번호를 바꾸면 무효).
    """
    signed: list[dict] = []
    for item in items or []:
        entry = dict(item)
        if entry.get("url"):
            entry["url"] = listings_auth.signed_media_url(str(entry["url"]))
        signed.append(entry)
    return signed


def listing_dict(row: sqlite3.Row, photos: Optional[list[dict]] = None, documents: Optional[dict] = None) -> dict:
    """DB 행 → API 응답(화면·확장프로그램이 바로 쓰는 형태).

    `photos`·`documents` 를 넘기면 그 값을 쓰고(목록용 일괄 조회), 아니면 이 매물 폴더를 읽는다.
    """
    data = {
        "id": row["id"],
        "title": row["title"] or "",
        "listing_type": row["listing_type"] or "",
        "trade_type": row["trade_type"] or "",
        "address": row["address"] or "",
        "dong_ho": row["dong_ho"] or "",
        "floor": row["floor"] or "",
        "total_floors": row["total_floors"] or "",
        "exclusive_area": row["exclusive_area"],
        "supply_area": row["supply_area"],
        "deposit": row["deposit"],
        "monthly_rent": row["monthly_rent"],
        "mgmt_fee": row["mgmt_fee"],
        "mgmt_is_fixed": bool(row["mgmt_is_fixed"]),
        "mgmt_items": _mgmt_items(row["mgmt_items"]),
        "rooms": row["rooms"],
        "bathrooms": row["bathrooms"],
        "direction": row["direction"] or "",
        "direction_basis": row["direction_basis"] or "",
        "approval_date": row["approval_date"] or "",
        "parking": row["parking"] or "",
        "elevator": row["elevator"] or "",
        "move_in_date": row["move_in_date"] or "",
        "is_illegal_building": row["is_illegal_building"] or "",
        "options": [str(item) for item in _json_load(row["options"], [])],
        "feature_summary": row["feature_summary"] or "",
        "description": row["description"] or "",
        "memo": row["memo"] or "",
        # 한방 매물등록 화면 기준 항목
        "internal_no": row["internal_no"] or "",
        "rental_type": row["rental_type"] or "",
        "move_in_immediate": bool(row["move_in_immediate"]),
        "building_name": row["building_name"] or "",
        "building_location": row["building_location"] or "",
        "loan_amount": row["loan_amount"],
        "loan_ratio": row["loan_ratio"] or "",
        "heating_method": row["heating_method"] or "",
        "heating_fuel": row["heating_fuel"] or "",
        "household_parking": row["household_parking"],
        "duplex": row["duplex"] or "",
        "building_use": row["building_use"] or "",
        "show_on_map": bool(row["show_on_map"]),
        "floor_as_tier": bool(row["floor_as_tier"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "photos": _signed_photos(photos if photos is not None else listing_photos.photo_list(row["id"])),
        "public_records": listing_records.merge_public_records(_json_dict(row["public_records"])),
    }
    data["photo_count"] = len(data["photos"])
    data["illegal_building_text"] = ILLEGAL_BUILDING_LABELS.get(data["is_illegal_building"], "미확인")
    data["price_text"] = price_text(data)
    data["area_text"] = area_text(data)
    data["mgmt_text"] = mgmt_text(data)
    data["full_address"] = full_address(data)
    return data


def _won(manwon: Optional[float]) -> str:
    """만원 단위 금액을 화면 표기(1,000만원 / 5,000만원)로."""
    if manwon is None:
        return ""
    number = float(manwon)
    text = f"{int(number):,}" if abs(number - int(number)) < 1e-9 else f"{number:,.1f}"
    return f"{text}만원"


def price_text(data: dict) -> str:
    """거래 유형에 맞춘 가격 표기(보증금 1,000 / 월세 50)."""
    trade = (data.get("trade_type") or "").strip()
    deposit = _num(data.get("deposit"))
    rent = _num(data.get("monthly_rent"))
    if trade == "매매":
        return _won(deposit) or ""
    if trade == "전세":
        return _won(deposit) or ""
    if deposit is None and rent is None:
        return ""
    return f"{_won(deposit) or '0'} / 월세 {_won(rent) or '0'}"


def area_text(data: dict) -> str:
    exclusive = _num(data.get("exclusive_area"))
    supply = _num(data.get("supply_area"))

    def fmt(value: float) -> str:
        return f"{value:.2f}".rstrip("0").rstrip(".") + "㎡"

    parts = []
    if exclusive is not None:
        parts.append(f"전용 {fmt(exclusive)}")
    if supply is not None:
        parts.append(f"공급 {fmt(supply)}")
    return " / ".join(parts)


def mgmt_text(data: dict) -> str:
    fee = _num(data.get("mgmt_fee"))
    if fee is None:
        return ""
    base = f"관리비 {_won(fee)}"
    if not data.get("mgmt_is_fixed"):
        base += "(변동)"
    items = _mgmt_items(data.get("mgmt_items"))
    if items:
        detail = []
        for item in items:
            amount = item.get("amount")
            detail.append(f"{item['name']} {_won(amount)}" if amount is not None else item["name"])
        base += " · " + ", ".join(detail)
    return base


def full_address(data: dict) -> str:
    return " ".join(
        part for part in (str(data.get("address") or "").strip(), str(data.get("dong_ho") or "").strip()) if part
    )


# --------------------------------------------------------------------------
# 표시·광고법 점검
# --------------------------------------------------------------------------
def office_footer() -> str:
    return (
        f"[{OFFICE['name']}] 대표 {OFFICE['representative']} · 등록번호 {OFFICE['registration_no']} · "
        f"{OFFICE['address']} · {OFFICE['phone']}"
    )


def ad_check(data: dict) -> dict:
    """중개대상물 표시·광고 필수 항목 점검.

    status 의미
      * `error`   — 법정 필수 표시가 비어 있다(광고 전에 반드시 채운다)
      * `warning` — 확인이 필요하거나 빠지면 문제가 될 수 있다
      * `info`    — 채우면 좋은 항목(권장)
      * `ok`      — 확인됨
    """
    trade = (data.get("trade_type") or "").strip()
    items: list[dict] = []

    def add(key: str, label: str, status: str, message: str) -> None:
        items.append({"key": key, "label": label, "status": status, "message": message})

    # 1) 소재지·가격
    if not (data.get("address") or "").strip():
        add("address", "소재지", "error", "소재지 주소가 비어 있습니다.")
    else:
        add("address", "소재지", "ok", "소재지가 입력됐습니다.")

    deposit = _num(data.get("deposit"))
    rent = _num(data.get("monthly_rent"))
    if trade == "매매":
        if deposit is None:
            add("price", "매매가", "error", "매매가가 비어 있습니다.")
        else:
            add("price", "매매가", "ok", f"매매가 {_won(deposit)}")
    elif trade == "전세":
        if deposit is None:
            add("price", "전세 보증금", "error", "전세 보증금이 비어 있습니다.")
        else:
            add("price", "전세 보증금", "ok", f"보증금 {_won(deposit)}")
    else:
        if deposit is None and rent is None:
            add("price", "보증금·월세", "error", "보증금과 월세가 모두 비어 있습니다.")
        else:
            add("price", "보증금·월세", "ok", f"{price_text(data)}")

    # 2) 전용면적(㎡) — 표시·광고 필수
    exclusive = _num(data.get("exclusive_area"))
    if exclusive is None or exclusive <= 0:
        add("exclusive_area", "전용면적(㎡)", "error", "전용면적이 비어 있습니다. ㎡ 단위로 표시해야 합니다.")
    else:
        add("exclusive_area", "전용면적(㎡)", "ok", f"전용 {exclusive:g}㎡")
        supply = _num(data.get("supply_area"))
        if supply is not None and exclusive > supply + 0.01:
            add("supply_area", "공급면적(㎡)", "warning", "공급면적이 전용면적보다 작습니다. 값을 확인하세요.")
    if _num(data.get("supply_area")) is None:
        add("supply_area", "공급면적(㎡)", "info", "공급면적을 넣으면 광고에 함께 표시할 수 있습니다.")

    # 3) 관리비 — 정액 표시, 10만원 초과 시 비목별 금액
    fee = _num(data.get("mgmt_fee"))
    mgmt_items = _mgmt_items(data.get("mgmt_items"))
    if fee is None:
        add("mgmt_fee", "관리비", "warning", "관리비가 비어 있습니다. 관리비가 없으면 ‘관리비 없음’으로 표시하세요.")
    elif fee >= 10:
        missing = [item["name"] for item in mgmt_items if item.get("amount") is None]
        if not mgmt_items:
            add(
                "mgmt_items",
                "관리비 비목별 금액",
                "error",
                f"관리비가 {_won(fee)}(10만원 이상)인데 비목별 금액이 없습니다. 항목별 금액을 나눠 표시해야 합니다.",
            )
        elif missing:
            add(
                "mgmt_items",
                "관리비 비목별 금액",
                "error",
                f"관리비가 {_won(fee)}(10만원 이상)입니다. 다음 비목의 금액이 비어 있습니다: "
                + ", ".join(missing),
            )
        else:
            add("mgmt_items", "관리비 비목별 금액", "ok", mgmt_text(data))
        if not data.get("mgmt_is_fixed", True):
            add("mgmt_is_fixed", "관리비 정액 여부", "warning", "관리비가 변동(정액 아님)으로 표시돼 있습니다.")
    else:
        add("mgmt_fee", "관리비", "ok", mgmt_text(data))
        if not data.get("mgmt_is_fixed", True):
            add("mgmt_is_fixed", "관리비 정액 여부", "warning", "관리비가 변동(정액 아님)으로 표시돼 있습니다.")
        if not mgmt_items:
            add(
                "mgmt_items",
                "관리비 포함 항목",
                "info",
                "10만원 미만이면 비목별 금액은 필수는 아니지만, 포함 항목을 적어 두면 문의가 줄어듭니다.",
            )

    # 4) 방향과 방향 기준
    if not (data.get("direction") or "").strip():
        add("direction", "방향", "error", "방향이 비어 있습니다(예: 남향).")
    else:
        add("direction", "방향", "ok", f"방향 {data['direction']}")
    if not (data.get("direction_basis") or "").strip():
        add(
            "direction_basis",
            "방향 기준",
            "error",
            "방향 기준(거실·주실·주된출입구)이 비어 있습니다. 기준을 함께 표시해야 합니다.",
        )
    else:
        add("direction_basis", "방향 기준", "ok", f"기준 {data['direction_basis']}")

    # 5) 위반건축물 여부
    illegal = (data.get("is_illegal_building") or "").strip()
    if illegal == "yes":
        add("is_illegal_building", "위반건축물 여부", "warning", "위반건축물입니다. 광고에 ‘위반건축물’을 표시해야 합니다.")
    elif illegal == "no":
        add("is_illegal_building", "위반건축물 여부", "ok", "위반건축물 아님으로 확인됐습니다.")
    else:
        add("is_illegal_building", "위반건축물 여부", "warning", "위반건축물 여부를 확인해 표시하세요(건축물대장 확인).")

    # 6) 층·입주·옵션 (권장)
    if not (str(data.get("floor") or "").strip()):
        add("floor", "해당층", "warning", "해당층이 비어 있습니다.")
    else:
        add("floor", "해당층", "ok", f"{data['floor']}층")
    if not (str(data.get("total_floors") or "").strip()):
        add("total_floors", "총층수", "warning", "총층수가 비어 있습니다.")
    else:
        add("total_floors", "총층수", "ok", f"총 {data['total_floors']}층")
    if not (data.get("move_in_immediate") or (data.get("move_in_date") or "").strip()):
        add("move_in_date", "입주가능일", "warning", "입주가능일이 비어 있습니다(즉시입주/협의 등).")
    elif data.get("move_in_immediate"):
        add("move_in_date", "입주가능일", "ok", "즉시입주")
    else:
        add("move_in_date", "입주가능일", "ok", str(data["move_in_date"]))
    if not (data.get("rooms") is not None or (data.get("listing_type") or "").startswith("원룸")):
        add("rooms", "방 수", "info", "방 수를 넣으면 광고가 더 분명해집니다.")

    # 7) 광고 설명과 중개사무소 정보
    feature = (data.get("feature_summary") or "").strip()
    if feature and len(feature) > FEATURE_SUMMARY_MAX:
        add(
            "feature_summary",
            "매물 특징",
            "warning",
            f"매물 특징이 {len(feature)}자입니다. {FEATURE_SUMMARY_MAX}자 이내로 줄이세요.",
        )
    elif feature:
        add("feature_summary", "매물 특징", "ok", f"{len(feature)}자")
    else:
        add("feature_summary", "매물 특징", "info", "매물 특징을 40자 이내로 한 줄 적으면 목록에서 눈에 띕니다.")
    description = (data.get("description") or "").strip()
    if not description:
        add("description", "광고 설명", "info", "광고 설명이 비어 있습니다.")
    elif len(description) > DESCRIPTION_MAX:
        add(
            "description",
            "광고 설명",
            "warning",
            f"광고 설명이 {len(description)}자입니다. {DESCRIPTION_MAX}자 이내로 줄이세요.",
        )
    else:
        add("description", "광고 설명", "ok", f"{len(description)}자")
    if description:
        missing_parts = [
            label
            for label, needle in (
                ("상호", OFFICE["name"]),
                ("등록번호", OFFICE["registration_no"]),
                ("연락처", OFFICE["phone"]),
            )
            if needle.replace(" ", "") not in description.replace(" ", "") and needle not in description
        ]
        if missing_parts:
            add(
                "office_info",
                "중개사무소 정보",
                "warning",
                "광고 설명에 " + ", ".join(missing_parts) + "가 없습니다. 아래 문구를 붙여 넣으세요.",
            )
        else:
            add("office_info", "중개사무소 정보", "ok", "상호·등록번호·연락처가 포함됐습니다.")
    else:
        add("office_info", "중개사무소 정보", "info", "광고 설명을 쓰면 사무소 정보가 들어갔는지 자동으로 확인합니다.")

    errors = sum(1 for item in items if item["status"] == "error")
    warnings = sum(1 for item in items if item["status"] == "warning")
    infos = sum(1 for item in items if item["status"] == "info")
    if errors:
        summary = f"필수 {errors}건 누락 · 확인 {warnings}건"
    elif warnings:
        summary = f"확인 필요 {warnings}건"
    elif infos:
        summary = f"필수 항목 모두 확인 · 권장 {infos}건"
    else:
        summary = "표시·광고 필수 항목 모두 확인"
    return {
        "ok": errors == 0,
        "errors": errors,
        "warnings": warnings,
        "infos": infos,
        "summary": summary,
        "items": items,
        "office": OFFICE,
        "office_footer": office_footer(),
    }


# --------------------------------------------------------------------------
# 입력 검증·저장
# --------------------------------------------------------------------------
def _clean_text(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def normalize_payload(payload: ListingIn, existing: dict | None = None) -> dict:
    """입력값을 DB에 넣을 형태로 정리한다. 수정 시 보내지 않은 항목은 기존 값을 둔다."""
    provided = set(payload.model_fields_set)
    base = dict(existing or {})
    data: dict[str, Any] = {field: base.get(field) for field in TEXT_FIELDS}
    for field in NUMBER_FIELDS + INT_FIELDS:
        data[field] = base.get(field)
    data["mgmt_is_fixed"] = base.get("mgmt_is_fixed", True)
    data["mgmt_items"] = base.get("mgmt_items", [])
    data["options"] = base.get("options", [])
    for field in BOOL_FIELDS:
        data[field] = bool(base.get(field, False))
    data["public_records"] = base.get("public_records") or listing_records.empty_public_records()

    for field in TEXT_FIELDS:
        if existing is None or field in provided:
            limit = {"description": 2000, "memo": 2000, "feature_summary": 200}.get(field, 300)
            data[field] = _clean_text(getattr(payload, field), limit)
    for field in NUMBER_FIELDS:
        if existing is None or field in provided:
            number = _num(getattr(payload, field))
            if number is not None and number < 0:
                raise HTTPException(status_code=422, detail=f"{field} 값은 0 이상이어야 합니다.")
            data[field] = number
    for field in INT_FIELDS:
        if existing is None or field in provided:
            number = _num(getattr(payload, field))
            data[field] = int(number) if number is not None and number >= 0 else None
    if existing is None or "mgmt_is_fixed" in provided:
        data["mgmt_is_fixed"] = bool(payload.mgmt_is_fixed)
    for field in BOOL_FIELDS:
        if existing is None or field in provided:
            data[field] = bool(getattr(payload, field))
    if existing is None or "mgmt_items" in provided:
        data["mgmt_items"] = _mgmt_items([item.model_dump() for item in payload.mgmt_items])
    if existing is None or "options" in provided:
        seen: list[str] = []
        for item in payload.options:
            name = _clean_text(item, 30)
            if name and name not in seen:
                seen.append(name)
        data["options"] = seen[:40]
    if existing is None or "public_records" in provided:
        base_records = (base.get("public_records") or {}) if base else {}
        data["public_records"] = listing_records.merge_public_records(base_records, payload.public_records)

    trade = data.get("trade_type") or "월세"
    if trade not in TRADE_TYPES:
        raise HTTPException(status_code=422, detail=f"거래 유형은 {' · '.join(TRADE_TYPES)} 중 하나여야 합니다.")
    data["trade_type"] = trade
    if data.get("is_illegal_building") not in ILLEGAL_BUILDING_LABELS:
        raise HTTPException(status_code=422, detail="위반건축물 여부는 미확인 · 위반건축물 아님 · 위반건축물 중 하나여야 합니다.")
    if len(data.get("description") or "") > DESCRIPTION_MAX:
        raise HTTPException(
            status_code=422,
            detail=f"광고 설명은 {DESCRIPTION_MAX}자 이내로 입력하세요(현재 {len(data['description'] or '')}자).",
        )
    if (existing is None or "feature_summary" in provided) and len(data.get("feature_summary") or "") > FEATURE_SUMMARY_MAX:
        raise HTTPException(
            status_code=422,
            detail=f"매물 특징은 {FEATURE_SUMMARY_MAX}자 이내로 입력하세요(현재 {len(data['feature_summary'] or '')}자).",
        )
    if (existing is None or "memo" in provided) and len(data.get("memo") or "") > MEMO_MAX:
        raise HTTPException(
            status_code=422,
            detail=f"비공개 메모는 {MEMO_MAX:,}자 이내로 입력하세요(현재 {len(data['memo'] or '')}자).",
        )
    if trade in ("전세", "매매") and data.get("monthly_rent") is not None:
        # 전세·매매에 월세가 남아 있으면 광고에 잘못 표시되므로 지운다.
        data["monthly_rent"] = None
    if not data.get("title"):
        address = data.get("address") or ""
        kind = data.get("listing_type") or trade
        data["title"] = _clean_text(f"{address} {kind}".strip() or "새 매물", 200)
    return data


def _row_values(data: dict) -> tuple:
    """INSERT·UPDATE 에서 같은 순서로 쓰는 값 목록."""
    return (
        data["title"],
        data["listing_type"],
        data["trade_type"],
        data["address"],
        data["dong_ho"],
        data["floor"],
        data["total_floors"],
        data["exclusive_area"],
        data["supply_area"],
        data["deposit"],
        data["monthly_rent"],
        data["mgmt_fee"],
        1 if data["mgmt_is_fixed"] else 0,
        json.dumps(data["mgmt_items"], ensure_ascii=False),
        data["rooms"],
        data["bathrooms"],
        data["direction"],
        data["direction_basis"],
        data["approval_date"],
        data["parking"],
        data["elevator"],
        data["move_in_date"],
        data["is_illegal_building"],
        json.dumps(data["options"], ensure_ascii=False),
        data["feature_summary"],
        data["description"],
        data["memo"],
        data["internal_no"],
        data["rental_type"],
        1 if data["move_in_immediate"] else 0,
        data["building_name"],
        data["building_location"],
        data["loan_amount"],
        data["loan_ratio"],
        data["heating_method"],
        data["heating_fuel"],
        data["household_parking"],
        data["duplex"],
        data["building_use"],
        1 if data["show_on_map"] else 0,
        1 if data["floor_as_tier"] else 0,
        json.dumps(data["public_records"], ensure_ascii=False),
    )


_ROW_COLUMNS = (
    "title, listing_type, trade_type, address, dong_ho, floor, total_floors, "
    "exclusive_area, supply_area, deposit, monthly_rent, mgmt_fee, mgmt_is_fixed, "
    "mgmt_items, rooms, bathrooms, direction, direction_basis, approval_date, "
    "parking, elevator, move_in_date, is_illegal_building, options, feature_summary, "
    "description, memo, internal_no, rental_type, move_in_immediate, building_name, "
    "building_location, loan_amount, loan_ratio, heating_method, heating_fuel, "
    "household_parking, duplex, building_use, show_on_map, floor_as_tier, public_records"
)


def _create(conn: sqlite3.Connection, data: dict) -> int:
    stamp = now_iso()
    placeholders = ", ".join(["?"] * (_ROW_COLUMNS.count(",") + 1))
    cursor = conn.execute(
        f"INSERT INTO listings({_ROW_COLUMNS}, created_at, updated_at) VALUES ({placeholders}, ?, ?)",
        _row_values(data) + (stamp, stamp),
    )
    return int(cursor.lastrowid)


def _update(conn: sqlite3.Connection, listing_id: int, data: dict) -> None:
    assignments = ", ".join(f"{column.strip()} = ?" for column in _ROW_COLUMNS.split(","))
    conn.execute(
        f"UPDATE listings SET {assignments}, updated_at = ? WHERE id = ?",
        _row_values(data) + (now_iso(), listing_id),
    )


def _fetch(conn: sqlite3.Connection, listing_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()


# --------------------------------------------------------------------------
# 라우터
# --------------------------------------------------------------------------
def require_api_key(x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")) -> None:
    """본 서버 API 와 같은 규칙(SERVER_API_KEY 가 비어 있으면 인증 없이 연다)."""
    if not config.API_KEY:
        return
    if (x_api_key or "").strip() != config.API_KEY:
        raise HTTPException(status_code=401, detail="API 키가 필요합니다. X-API-Key 헤더를 확인하세요.")


def require_listings_auth(
    request: Request,
    x_listings_password: Optional[str] = Header(default=None, alias="X-Listings-Password"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> None:
    """매물장 비밀번호 잠금 — 세션 쿠키 · X-Listings-Password 헤더 · Bearer 토큰."""
    if listings_auth.is_authenticated(request, x_listings_password, authorization):
        return
    raise HTTPException(
        status_code=401,
        detail="매물장 비밀번호가 필요합니다. /listings 에서 로그인하거나 X-Listings-Password 헤더를 보내세요.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_listings_media(
    request: Request,
    k: Optional[str] = Query(default=None, description="사진 주소에 붙는 서명"),
    x_listings_password: Optional[str] = Header(default=None, alias="X-Listings-Password"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> None:
    """사진·문서 원본 — <img>·<a> 도 쓸 수 있게 주소 서명(`?k=`)까지 허용한다."""
    if listings_auth.is_authenticated(request, x_listings_password, authorization):
        return
    if listings_auth.check_media_token(request.url.path, k):
        return
    raise HTTPException(status_code=401, detail="매물장 비밀번호가 필요합니다.")


# 로그인 전에도 열려 있어야 하는 곳(로그인·상태·초기화, 그리고 사무소 정보만 있는 /meta).
router = APIRouter(prefix="/api/listings", tags=["listings"], dependencies=[Depends(require_api_key)])
auth_router = APIRouter(
    prefix="/api/listings/auth", tags=["listings-auth"], dependencies=[Depends(require_api_key)]
)
# 비밀번호를 확인해야 하는 API
protected = APIRouter(
    prefix="/api/listings",
    tags=["listings"],
    dependencies=[Depends(require_api_key), Depends(require_listings_auth)],
)
# 사진·문서 원본(주소 서명 허용)
media_router = APIRouter(
    prefix="/api/listings",
    tags=["listings"],
    dependencies=[Depends(require_api_key), Depends(require_listings_media)],
)
page_router = APIRouter(include_in_schema=False)


def get_conn():
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


@router.get("/meta")
def listings_meta() -> dict:
    """화면·확장프로그램이 쓰는 공통 목록(유형·옵션·사무소 정보)."""
    return {
        "office": OFFICE,
        "office_footer": office_footer(),
        "listing_types": LISTING_TYPES,
        "trade_types": TRADE_TYPES,
        "directions": DIRECTIONS,
        "direction_bases": DIRECTION_BASES,
        "options": COMMON_OPTIONS,
        "illegal_building": ILLEGAL_BUILDING_LABELS,
        "rental_types": RENTAL_TYPES,
        "loan_ratios": LOAN_RATIOS,
        "heating_methods": HEATING_METHODS,
        "heating_fuels": HEATING_FUELS,
        "duplex_options": DUPLEX_OPTIONS,
        "building_uses": BUILDING_USES,
        "description_max": DESCRIPTION_MAX,
        "feature_summary_max": FEATURE_SUMMARY_MAX,
        "memo_max": MEMO_MAX,
    }


# --------------------------------------------------------------------------
# 비밀번호 잠금 — 로그인 · 변경 · 분실 초기화
# --------------------------------------------------------------------------
class LoginIn(BaseModel):
    password: str = Field(default="", max_length=200)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(default="", max_length=200)
    new_password: str = Field(default="", max_length=200)


class ResetConfirmIn(BaseModel):
    code: str = Field(default="", max_length=12)
    new_password: str = Field(default="", max_length=200)


class LookupAddressIn(BaseModel):
    """주소 자동 조회 입력(주소 + 동 + 호수).

    매물장은 `dong`·`ho` 두 칸으로 보내고, `dong_ho` 는 예전 버전·확장프로그램 호환으로 남긴다.
    """

    address: str = Field(default="", max_length=300)
    dong: str = Field(default="", max_length=30)
    ho: str = Field(default="", max_length=30)
    dong_ho: str = Field(default="", max_length=60)


# 로그인 실패가 잠긴 횟수 — 같은 주소에서 10분에 10번 넘게 틀리면 잠시 막는다.
LOGIN_FAIL_WINDOW_SEC = 600
LOGIN_FAIL_LIMIT = 10
_login_failures: dict[str, list[float]] = {}
_login_lock = threading.Lock()


def _client_key(request: Request) -> str:
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    return forwarded or (request.client.host if request.client else "-")


def _check_login_throttle(request: Request) -> None:
    now = time.time()
    key = _client_key(request)
    with _login_lock:
        recent = [stamp for stamp in _login_failures.get(key, []) if now - stamp < LOGIN_FAIL_WINDOW_SEC]
        _login_failures[key] = recent
        if len(recent) >= LOGIN_FAIL_LIMIT:
            raise HTTPException(
                status_code=429,
                detail="비밀번호를 여러 번 틀렸습니다. 10분 뒤에 다시 시도하세요.",
                headers={"Retry-After": "600"},
            )


def _note_login_failure(request: Request) -> None:
    now = time.time()
    key = _client_key(request)
    with _login_lock:
        recent = [stamp for stamp in _login_failures.get(key, []) if now - stamp < LOGIN_FAIL_WINDOW_SEC]
        recent.append(now)
        _login_failures[key] = recent


def _clear_login_failures(request: Request) -> None:
    with _login_lock:
        _login_failures.pop(_client_key(request), None)


def _login_response(request: Request, extra: Optional[dict] = None) -> JSONResponse:
    """로그인 성공 응답 — 세션 쿠키를 싣고 토큰도 함께 돌려준다(확장프로그램·앱용)."""
    token, expires_at = listings_auth.make_token()
    data = dict(extra or {})
    data.update(
        {
            "ok": True,
            "token": token,
            "expires_at": expires_at,
            "session_days": int(getattr(config, "LISTINGS_SESSION_DAYS", 30) or 30),
        }
    )
    response = JSONResponse(data)
    listings_auth.set_session_cookie(response, request, token, expires_at)
    return response


@auth_router.get("/status")
def auth_status(
    request: Request,
    x_listings_password: Optional[str] = Header(default=None, alias="X-Listings-Password"),
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
) -> dict:
    """잠금 상태·로그인 여부·텔레그램 설정 여부(로그인 화면·확장프로그램 진단용)."""
    return {
        "ok": True,
        "locked": True,
        "authenticated": listings_auth.is_authenticated(request, x_listings_password, authorization),
        "telegram_configured": listings_auth.telegram_configured(),
        "initial_password": listings_auth.is_initial_password(),
        "session_days": int(getattr(config, "LISTINGS_SESSION_DAYS", 30) or 30),
    }


@auth_router.post("/login")
def auth_login(payload: LoginIn, request: Request) -> JSONResponse:
    """비밀번호 로그인 — 성공하면 30일짜리 세션 쿠키를 준다."""
    _check_login_throttle(request)
    password = (payload.password or "").strip()
    if not password:
        raise HTTPException(status_code=422, detail="비밀번호를 입력하세요.")
    if not listings_auth.verify_password(password, listings_auth.password_hash()):
        _note_login_failure(request)
        raise HTTPException(status_code=401, detail="비밀번호가 맞지 않습니다.")
    _clear_login_failures(request)
    return _login_response(request)


@auth_router.post("/logout")
def auth_logout() -> JSONResponse:
    """로그아웃 — 브라우저의 세션 쿠키를 지운다."""
    response = JSONResponse({"ok": True, "message": "로그아웃했습니다."})
    listings_auth.clear_session_cookie(response)
    return response


@auth_router.post("/reset/request")
def auth_reset_request() -> dict:
    """비밀번호 분실 — 텔레그램으로 6자리 인증번호를 보낸다(5분 유효)."""
    return listings_auth.request_reset_code()


@auth_router.post("/reset/confirm")
def auth_reset_confirm(payload: ResetConfirmIn, request: Request) -> JSONResponse:
    """인증번호 + 새 비밀번호 → 재설정. 성공하면 바로 로그인 상태로 만든다."""
    new_password = (payload.new_password or "").strip()
    listings_auth.confirm_reset(payload.code, new_password)
    conn = db.connect()
    try:
        db.log(conn, "매물장 비밀번호를 텔레그램 인증번호로 재설정했습니다.", "warning", category="listing")
    finally:
        conn.close()
    return _login_response(request, {"message": "비밀번호를 새로 정했습니다."})


@auth_router.post("/change-password", dependencies=[Depends(require_listings_auth)])
def auth_change_password(payload: ChangePasswordIn, request: Request) -> JSONResponse:
    """비밀번호 변경 — 현재 비밀번호를 확인하고 바꾼다(다른 기기 세션은 모두 무효)."""
    current = (payload.current_password or "").strip()
    new_password = (payload.new_password or "").strip()
    listings_auth.change_password(current, new_password)
    conn = db.connect()
    try:
        db.log(conn, "매물장 비밀번호를 바꿨습니다.", category="listing")
    finally:
        conn.close()
    return _login_response(request, {"message": "비밀번호를 바꿨습니다."})


@protected.get("")
def list_listings(
    q: Optional[str] = Query(default=None, description="제목·주소·동/호수·설명 검색어"),
    listing_type: Optional[str] = None,
    trade_type: Optional[str] = None,
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    my_place: Optional[str] = Query(default=None, description="(예전) 위치 필터 — 무시됩니다"),
    conn: sqlite3.Connection = Depends(get_conn),
) -> dict:
    """매물 목록(최근 수정 순). 검색어는 제목·주소·동/호수·설명·메모에서 찾는다."""
    ensure_schema(conn)
    clauses: list[str] = []
    values: list = []
    term = (q or "").strip()
    if term:
        like = f"%{term.lower()}%"
        columns = (
            "title",
            "address",
            "dong_ho",
            "description",
            "memo",
            "listing_type",
            "trade_type",
            "internal_no",
            "building_name",
            "feature_summary",
        )
        clauses.append("(" + " OR ".join(f"LOWER(COALESCE({column}, '')) LIKE ?" for column in columns) + ")")
        values.extend([like] * len(columns))
    if (listing_type or "").strip():
        clauses.append("listing_type = ?")
        values.append(listing_type.strip())
    if (trade_type or "").strip():
        clauses.append("trade_type = ?")
        values.append(trade_type.strip())
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    total = conn.execute(f"SELECT COUNT(*) AS c FROM listings {where}", values).fetchone()["c"]
    rows = conn.execute(
        f"SELECT * FROM listings {where} ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
        values + [limit, offset],
    ).fetchall()
    photos = listing_photos.photo_map()
    listings = [listing_dict(row, photos.get(row["id"], [])) for row in rows]
    for item in listings:
        # 목록의 점검 배지는 건수만 보여 준다(항목 전문은 상세·/ad-check 에서).
        counts = ad_check(item)
        item["check_ok"] = counts["ok"]
        item["check_errors"] = counts["errors"]
        item["check_warnings"] = counts["warnings"]
        item["check_summary"] = counts["summary"]
    return {"listings": listings, "count": len(listings), "total": int(total or 0)}


@protected.post("/ad-check")
def ad_check_payload(payload: ListingIn) -> dict:
    """저장하기 전 초안의 표시·광고 필수 항목 점검(매물을 만들지 않는다)."""
    data = normalize_payload(payload)
    result = ad_check(data)
    result["draft"] = True
    return result


@protected.post("/lookup-address")
def lookup_address(payload: LookupAddressIn) -> dict:
    """주소로 공공데이터를 조회한다(건축HUB 건축물대장 + 지역지구구역).

    `🔍 건축물·토지 조회` 버튼을 눌렀을 때만 부른다(저장할 때 자동으로 부르지 않는다).
    돌려준 `fields` 는 매물의 빈 칸을, `records` 는 공적장부 4종 요약 칸을 채우는 값이다.
    인증키가 없거나 주소를 해석하지 못하면 그 이유를 담은 4xx·5xx 로 답한다.
    """
    address = (payload.address or "").strip()
    if not address:
        raise HTTPException(status_code=422, detail="주소를 먼저 적어 주세요.")
    try:
        return listing_lookup.lookup_address(
            address,
            (payload.dong_ho or "").strip(),
            dong=payload.dong or "",
            ho=payload.ho or "",
        )
    except listing_lookup.LookupError_ as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


class GenerateAdIn(ListingIn):
    """홍보 문구 생성 입력(매물 항목 + 타깃 + 저장된 매물 번호)."""

    target: str = Field(default="대학생·직장인", max_length=60)
    listing_id: Optional[int] = None


@protected.post("/generate-ad")
def generate_ad(payload: GenerateAdIn, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
    """매물 주소를 확인해 그에 맞는 홍보 문구를 만든다(저장하지 않는다).

    `listing_id` 를 보내면 저장된 매물을 바탕으로, 보내지 않으면 지금 입력한 값으로 만든다.
    주소 지오코딩은 3초 안에서 끝내고, 실패해도 내장 좌표·주소 키워드·매물 조건만으로 문구를 낸다.
    """
    ensure_schema(conn)
    existing = None
    if payload.listing_id:
        row = _fetch(conn, payload.listing_id)
        if row is None:
            raise HTTPException(status_code=404, detail="매물을 찾을 수 없습니다.")
        existing = listing_dict(row)
    data = normalize_payload(payload, existing)
    return listing_ad.generate_ad(data, (payload.target or "대학생·직장인").strip())


@protected.get("/{listing_id}")
def get_listing(listing_id: int, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
    ensure_schema(conn)
    row = _fetch(conn, listing_id)
    if row is None:
        raise HTTPException(status_code=404, detail="매물을 찾을 수 없습니다.")
    return {
        "listing": listing_dict(row, documents=listing_records.list_documents(listing_id)),
        "check": ad_check(listing_dict(row)),
    }


@protected.post("")
def create_listing(payload: ListingIn, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
    """매물 등록. 저장 뒤 표시·광고 점검 결과(check)를 함께 돌려준다."""
    ensure_schema(conn)
    count = conn.execute("SELECT COUNT(*) AS c FROM listings").fetchone()["c"]
    if int(count or 0) >= MAX_LISTINGS:
        raise HTTPException(status_code=409, detail=f"매물은 최대 {MAX_LISTINGS}건까지 저장할 수 있습니다.")
    data = normalize_payload(payload)
    with db.transaction(conn):
        listing_id = _create(conn, data)
        db.log(conn, f"매물 등록: #{listing_id} '{data['title']}' ({data['trade_type']})", category="listing")
    row = _fetch(conn, listing_id)
    assert row is not None
    result = listing_dict(row)
    return {"ok": True, "listing": result, "check": ad_check(result)}


@protected.put("/{listing_id}")
@protected.patch("/{listing_id}")
def update_listing(listing_id: int, payload: ListingIn, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
    """매물 수정. 보내지 않은 항목은 기존 값을 그대로 둔다."""
    ensure_schema(conn)
    row = _fetch(conn, listing_id)
    if row is None:
        raise HTTPException(status_code=404, detail="매물을 찾을 수 없습니다.")
    if not payload.model_fields_set:
        raise HTTPException(status_code=400, detail="수정할 항목을 하나 이상 보내야 합니다.")
    data = normalize_payload(payload, listing_dict(row))
    with db.transaction(conn):
        _update(conn, listing_id, data)
        db.log(conn, f"매물 수정: #{listing_id} '{data['title']}'", category="listing")
    updated = _fetch(conn, listing_id)
    assert updated is not None
    result = listing_dict(updated)
    return {"ok": True, "listing": result, "check": ad_check(result)}


@protected.delete("/{listing_id}")
def delete_listing(listing_id: int, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
    """매물 삭제(행을 지운다 — 필요하면 삭제 전에 화면에서 복사해 둔다)."""
    ensure_schema(conn)
    row = _fetch(conn, listing_id)
    if row is None:
        raise HTTPException(status_code=404, detail="매물을 찾을 수 없습니다.")
    with db.transaction(conn):
        conn.execute("DELETE FROM listings WHERE id = ?", (listing_id,))
        db.log(conn, f"매물 삭제: #{listing_id} '{row['title']}'", "warning", category="listing")
    # 이 매물의 사진 폴더만 지운다(다른 매물 사진·문자 첨부는 그대로).
    listing_photos.remove_listing_photos(listing_id)
    return {"ok": True, "deleted": listing_id}


@protected.get("/{listing_id}/ad-check")
def listing_ad_check(listing_id: int, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
    """저장된 매물의 표시·광고 필수 항목 점검."""
    ensure_schema(conn)
    row = _fetch(conn, listing_id)
    if row is None:
        raise HTTPException(status_code=404, detail="매물을 찾을 수 없습니다.")
    result = ad_check(listing_dict(row))
    result["listing_id"] = listing_id
    result["listing"] = listing_dict(row)
    return result


# --------------------------------------------------------------------------
# 매물 사진 — `{MEDIA_DIR}/listings/<매물번호>/`
# --------------------------------------------------------------------------
@protected.post("/{listing_id}/photos")
async def upload_listing_photos(
    listing_id: int,
    files: list[UploadFile] = File(..., description="사진 파일(여러 장 가능)"),
    conn: sqlite3.Connection = Depends(get_conn),
) -> dict:
    """매물 사진 여러 장을 한 번에 올린다( JPG · PNG · WEBP · GIF ).

    파일 이름은 서버가 안전한 이름으로 바꿔 저장하고, 매물당 상한(`LISTING_MAX_PHOTOS`)을 넘으면
    409 로 돌려준다. 용량·형식이 맞지 않는 파일은 나머지를 살리고 `skipped` 로 알려 준다.
    """
    ensure_schema(conn)
    if _fetch(conn, listing_id) is None:
        raise HTTPException(status_code=404, detail="매물을 찾을 수 없습니다.")
    if not files:
        raise HTTPException(status_code=400, detail="올릴 사진을 선택하세요.")
    existing = listing_photos.photo_count(listing_id)
    max_photos = int(getattr(config, "LISTING_MAX_PHOTOS", 20))
    if existing + len(files) > max_photos:
        raise HTTPException(
            status_code=409,
            detail=f"사진은 매물 한 건에 {max_photos}장까지 올릴 수 있습니다(지금 {existing}장).",
        )
    max_bytes = int(getattr(config, "LISTING_PHOTO_MAX_BYTES", 12 * 1024 * 1024))
    saved: list[dict] = []
    skipped: list[dict] = []
    for upload in files:
        name = (upload.filename or "photo").strip()
        if not listing_photos.extension_for(name, upload.content_type or ""):
            skipped.append({"name": name, "reason": "이미지 파일이 아닙니다(JPG · PNG · WEBP · GIF)."})
            continue
        chunks: list[bytes] = []
        size = 0
        too_large = False
        while True:
            chunk = await upload.read(262144)
            if not chunk:
                break
            size += len(chunk)
            if size > max_bytes:
                too_large = True
                break
            chunks.append(chunk)
        if too_large:
            skipped.append(
                {"name": name, "reason": f"사진 한 장은 {max_bytes // (1024 * 1024)}MB 까지 올릴 수 있습니다."}
            )
            continue
        if size == 0:
            skipped.append({"name": name, "reason": "빈 파일입니다."})
            continue
        try:
            saved.append(listing_photos.save_photo(listing_id, name, upload.content_type or "", b"".join(chunks)))
        except (ValueError, OSError) as exc:
            skipped.append({"name": name, "reason": str(exc)})
    if saved:
        with db.transaction(conn):
            conn.execute("UPDATE listings SET updated_at = ? WHERE id = ?", (now_iso(), listing_id))
            db.log(conn, f"매물 사진 첨부: #{listing_id} {len(saved)}장", category="listing")
    return {
        "ok": bool(saved),
        "added": len(saved),
        "photos": _signed_photos(listing_photos.photo_list(listing_id)),
        "skipped": skipped,
    }


@protected.get("/{listing_id}/photos")
def list_listing_photos(listing_id: int, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
    """매물 사진 목록(파일명·주소·크기)."""
    ensure_schema(conn)
    if _fetch(conn, listing_id) is None:
        raise HTTPException(status_code=404, detail="매물을 찾을 수 없습니다.")
    items = _signed_photos(listing_photos.photo_list(listing_id))
    return {"photos": items, "count": len(items)}


@media_router.get("/{listing_id}/photos/{filename}")
def get_listing_photo(listing_id: int, filename: str, conn: sqlite3.Connection = Depends(get_conn)) -> FileResponse:
    """사진 파일 그대로 내려준다(화면·확장프로그램의 썸네일·자동 첨부용)."""
    ensure_schema(conn)
    path = listing_photos.safe_path(listing_id, filename)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="사진을 찾을 수 없습니다.")
    media_type = listing_photos.MIME_TYPES.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(
        str(path),
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@protected.delete("/{listing_id}/photos/{filename}")
def delete_listing_photo(
    listing_id: int, filename: str, conn: sqlite3.Connection = Depends(get_conn)
) -> dict:
    """매물 사진 한 장 삭제."""
    ensure_schema(conn)
    if _fetch(conn, listing_id) is None:
        raise HTTPException(status_code=404, detail="매물을 찾을 수 없습니다.")
    if not listing_photos.delete_photo(listing_id, filename):
        raise HTTPException(status_code=404, detail="사진을 찾을 수 없습니다.")
    with db.transaction(conn):
        conn.execute("UPDATE listings SET updated_at = ? WHERE id = ?", (now_iso(), listing_id))
        db.log(conn, f"매물 사진 삭제: #{listing_id} {filename}", "warning", category="listing")
    items = _signed_photos(listing_photos.photo_list(listing_id))
    return {"ok": True, "deleted": filename, "photos": items, "count": len(items)}


# --------------------------------------------------------------------------
# 공적장부 4종 — 보관·열람·삭제 + 자동 병출·자동 채우기
#   `{MEDIA_DIR}/listings/<매물번호>/records/<종류>/`
# --------------------------------------------------------------------------
def _apply_fields(conn: sqlite3.Connection, listing_id: int, fields: dict, overwrite: bool = False) -> list[str]:
    """공적장부에서 찾은 값을 매물 기본 칸에 넣는다.

    기본은 **번 칸만** 채운다(이미 사장님이 입력한 값은 건드리지 않는다).
    """
    row = _fetch(conn, listing_id)
    if row is None or not fields:
        return []
    current = listing_dict(row)
    changed: dict = {}
    for key, value in fields.items():
        if value in (None, "") or key not in current:
            continue
        existing_value = current.get(key)
        empty = existing_value is None or (isinstance(existing_value, str) and not existing_value.strip())
        if overwrite or empty:
            changed[key] = value
    if not changed:
        return []
    payload = dict(current)
    payload.update(changed)
    with db.transaction(conn):
        _update(conn, listing_id, payload)
        labels = {
            "total_floors": "총층수",
            "approval_date": "사용승인일",
            "exclusive_area": "전용면적",
            "supply_area": "공급면적",
            "parking": "주차",
            "elevator": "엘리베이터",
            "is_illegal_building": "위반건축물",
            "address": "소재지",
            "building_use": "건축물용도",
            "building_name": "건물명",
            "internal_no": "내매물번호",
        }
        db.log(
            conn,
            f"공적장부로 매물 칸 자동 추기: #{listing_id} " + ", ".join(labels.get(key, key) for key in changed),
            category="listing",
        )
    return list(changed)


def _record_result(
    conn: sqlite3.Connection,
    listing_id: int,
    kind: str,
    filename: str,
    content_type: str,
    data: Optional[bytes],
    text: str,
) -> dict:
    """문서(또는 붙여넣은 텍스트) → 추출 결과. 매물번호가 있으면 문서 보관·요약 저장까지 한다."""
    warnings: list[str] = []
    extracted = ""
    if data is not None:
        extracted, warns = listing_records.text_from_bytes(filename, content_type, data)
        warnings.extend(warns)
    if not (text or "").strip():
        text = extracted
    result = listing_records.parse_document(text, kind)
    warnings.extend(result.get("warnings") or [])
    detected = result.get("kind") or kind or "building"
    result["kind"] = detected
    result["kind_label"] = listing_records.RECORD_KINDS.get(detected, detected)

    document = None
    applied: list[str] = []
    documents = None
    listing = None
    if listing_id:
        row = _fetch(conn, listing_id)
        if row is None:
            raise HTTPException(status_code=404, detail="매물을 찾을 수 없습니다.")
        if data is not None:
            try:
                document = listing_records.save_document(listing_id, detected, filename, content_type, data)
            except ValueError as exc:
                warnings.append(str(exc))
        current = listing_dict(row)
        merged = listing_records.merge_public_records(current.get("public_records"), result.get("records"))
        if merged != current.get("public_records"):
            payload = dict(current)
            payload["public_records"] = merged
            with db.transaction(conn):
                _update(conn, listing_id, payload)
                db.log(conn, f"공적장부 요약 저장: #{listing_id} {listing_records.RECORD_KINDS.get(detected, detected)}", category="listing")
        applied = _apply_fields(conn, listing_id, result.get("fields") or {})
        documents = listing_records.list_documents(listing_id)
        fresh = _fetch(conn, listing_id)
        if fresh is not None:
            listing = listing_dict(fresh, documents=documents)
            result["records"] = listing["public_records"]
    result["warnings"] = list(dict.fromkeys(warnings))
    result["document"] = document
    result["applied"] = applied
    result["documents"] = documents
    if listing is not None:
        result["listing"] = listing
        result["check"] = ad_check(listing)
    return result


@protected.post("/parse-record")
async def parse_record(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
    """공적장부 문서(PDF·텍스트·이미지) 또는 붙여넣은 글자에서 핵심 값을 추출한다.

    multipart(`file`·`text`·`kind`·`listing_id`)와 JSON(`{"text": ..., "kind": ...}`) 둘 다 받는다.
    `listing_id` 를 함께 보내면 문서를 매물 폴더에 보관하고 요약·기본 칸까지 채운다.
    """
    ensure_schema(conn)
    content_type_header = (request.headers.get("content-type") or "").lower()
    kind = ""
    text = ""
    listing_id = 0
    upload: Optional[UploadFile] = None
    if content_type_header.startswith("multipart/form-data") or content_type_header.startswith(
        "application/x-www-form-urlencoded"
    ):
        form = await request.form()
        kind = str(form.get("kind") or "")
        text = str(form.get("text") or "")
        try:
            listing_id = int(str(form.get("listing_id") or "0") or 0)
        except (TypeError, ValueError):
            listing_id = 0
        candidate = form.get("file")
        if candidate is not None and getattr(candidate, "filename", ""):
            upload = candidate  # type: ignore[assignment]
    else:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 - 본문이 비어 있어도 텍스트 없음으로 처리
            body = {}
        if isinstance(body, dict):
            kind = str(body.get("kind") or "")
            text = str(body.get("text") or "")
            try:
                listing_id = int(body.get("listing_id") or 0)
            except (TypeError, ValueError):
                listing_id = 0

    data: Optional[bytes] = None
    filename = ""
    file_type = ""
    if upload is not None:
        data = await upload.read()
        filename = upload.filename or "document"
        file_type = upload.content_type or ""
        if len(data) > listing_records.MAX_DOC_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"문서 한 건은 {listing_records.MAX_DOC_BYTES // (1024 * 1024)}MB 까지 올릴 수 있습니다.",
            )
    if not (text or "").strip() and data is None:
        raise HTTPException(status_code=400, detail="공적장부 문서를 올리거나 페이지 텍스트를 붙여넣으세요.")
    if kind and kind not in listing_records.RECORD_KINDS:
        raise HTTPException(
            status_code=422,
            detail="공적장부 종류는 building(건축물대장) · registry(등기부등본) · land(토지대장) · land_use(토지이용계획) 중 하나입니다.",
        )
    return _record_result(conn, listing_id, kind, filename, file_type, data, text)


@protected.post("/{listing_id}/records")
async def upload_record(
    listing_id: int,
    kind: str = Form(default=""),
    file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(get_conn),
) -> dict:
    """공적장부 문서를 매물에 보관한다(글자를 뽑아 요약·기본 칸까지 자동으로 채운다)."""
    ensure_schema(conn)
    if kind and kind not in listing_records.RECORD_KINDS:
        raise HTTPException(
            status_code=422,
            detail="공적장부 종류는 building(건축물대장) · registry(등기부등본) · land(토지대장) · land_use(토지이용계획) 중 하나입니다.",
        )
    data = await file.read()
    if len(data) > listing_records.MAX_DOC_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"문서 한 건은 {listing_records.MAX_DOC_BYTES // (1024 * 1024)}MB 까지 올릴 수 있습니다.",
        )
    return _record_result(conn, listing_id, kind, file.filename or "document", file.content_type or "", data, "")


@protected.get("/{listing_id}/records")
def list_records(listing_id: int, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
    """매물의 공적장부 4종 문서 목록과 요약."""
    ensure_schema(conn)
    row = _fetch(conn, listing_id)
    if row is None:
        raise HTTPException(status_code=404, detail="매물을 찾을 수 없습니다.")
    documents = listing_records.list_documents(listing_id)
    return {
        "listing_id": listing_id,
        "kinds": listing_records.RECORD_KINDS,
        "fields": listing_records.RECORD_FIELDS,
        "documents": documents,
        "count": sum(len(items) for items in documents.values()),
        "public_records": listing_dict(row)["public_records"],
    }


@media_router.get("/{listing_id}/records/{kind}/{filename}")
def get_record_document(
    listing_id: int, kind: str, filename: str, conn: sqlite3.Connection = Depends(get_conn)
) -> FileResponse:
    """공적장부 문서 원본(브라우저에서 바로 보기·내려받기)."""
    ensure_schema(conn)
    path = listing_records.safe_doc_path(listing_id, kind, filename)
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail="문서를 찾을 수 없습니다.")
    media_type = listing_records.DOC_MIME.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(
        str(path),
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=600"},
    )


@protected.delete("/{listing_id}/records/{kind}/{filename}")
def delete_record_document(
    listing_id: int, kind: str, filename: str, conn: sqlite3.Connection = Depends(get_conn)
) -> dict:
    """공적장부 문서 한 건 삭제(요약 값은 남긴다)."""
    ensure_schema(conn)
    if not listing_records.delete_document(listing_id, kind, filename):
        raise HTTPException(status_code=404, detail="문서를 찾을 수 없습니다.")
    with db.transaction(conn):
        db.log(conn, f"공적장부 문서 삭제: #{listing_id} {kind}/{filename}", "warning", category="listing")
    documents = listing_records.list_documents(listing_id)
    return {"ok": True, "deleted": filename, "documents": documents}


@page_router.get("/listings")
def listings_page(request: Request):
    """매물장 웹 페이지 — 잠겨 있으면 비밀번호 로그인 화면을 보여 준다."""
    from . import listings_page as page

    if listings_auth.is_authenticated(request):
        return page.response()
    return page.login_response()
