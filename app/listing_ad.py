"""매물 주소 기반 홍보 문구 자동 생성 (외부 유료 AI 없이 서버에서 계산).

주소를 지오코딩(무료 Nominatim, 3초 제한)해 위경도를 얻고, 내장한 서울 주요 지하철역·
대학교 좌표와의 직선거리로 가까운 역·학교와 예상 도보 시간을 구해 광고 문구에 반영한다.
외부 지오코딩이 실패하거나 꺼져 있으면 **주소의 구·동·도로명 키워드**로 내장 좌표를 찾고,
그마저 없으면 매물 조건만으로 문구를 만든다(어떤 경우에도 문구는 나온다).

문구는 한방·직방·당근에 그대로 붙일 수 있도록 1,000자 이내로 만들고,
과장·허위 표현 없이 확인된 조건만 적는다.
"""
from __future__ import annotations

import logging
import math
import re
import time
from typing import Optional

import httpx

from . import config

logger = logging.getLogger("auto-dialer.listing_ad")

MAX_LENGTH = 1000
WALK_METERS_PER_MIN = 67.0  # 시속 약 4km
EARTH_RADIUS_M = 6371000.0

# 내장 좌표(위도, 경도). 서울 성동구·인접 지역 위주로 실제 역·학교 위치를 적어 둔다.
LANDMARKS: tuple[dict, ...] = (
    # 지하철역
    {"name": "왕십리역", "category": "station", "lines": "2·5호선·경의중앙·수인분당", "lat": 37.56126, "lon": 127.03707},
    {"name": "한양대역", "category": "station", "lines": "2호선", "lat": 37.55554, "lon": 127.04347},
    {"name": "뚝섬역", "category": "station", "lines": "2호선", "lat": 37.54733, "lon": 127.04751},
    {"name": "성수역", "category": "station", "lines": "2호선", "lat": 37.54458, "lon": 127.05552},
    {"name": "용답역", "category": "station", "lines": "2호선 성수지선", "lat": 37.56600, "lon": 127.05079},
    {"name": "신답역", "category": "station", "lines": "2호선 성수지선", "lat": 37.57002, "lon": 127.04529},
    {"name": "마장역", "category": "station", "lines": "5호선", "lat": 37.56604, "lon": 127.04290},
    {"name": "답십리역", "category": "station", "lines": "5호선", "lat": 37.56677, "lon": 127.05260},
    {"name": "장한평역", "category": "station", "lines": "5호선", "lat": 37.56138, "lon": 127.06452},
    {"name": "행당역", "category": "station", "lines": "5호선", "lat": 37.55749, "lon": 127.02970},
    {"name": "신금호역", "category": "station", "lines": "5호선", "lat": 37.55470, "lon": 127.02063},
    {"name": "응봉역", "category": "station", "lines": "경의중앙선", "lat": 37.55072, "lon": 127.03455},
    {"name": "옥수역", "category": "station", "lines": "3호선·경의중앙", "lat": 37.54062, "lon": 127.01766},
    {"name": "금호역", "category": "station", "lines": "3호선", "lat": 37.54799, "lon": 127.01591},
    {"name": "서울숲역", "category": "station", "lines": "수인분당선", "lat": 37.54340, "lon": 127.04470},
    {"name": "건대입구역", "category": "station", "lines": "2·7호선", "lat": 37.54041, "lon": 127.06945},
    {"name": "청량리역", "category": "station", "lines": "1호선·경의중앙·수인분당", "lat": 37.58010, "lon": 127.04677},
    {"name": "신설동역", "category": "station", "lines": "1·2호선", "lat": 37.57530, "lon": 127.02489},
    {"name": "제기동역", "category": "station", "lines": "1호선", "lat": 37.57813, "lon": 127.03489},
    {"name": "동대문역사문화공원역", "category": "station", "lines": "2·4·5호선", "lat": 37.56520, "lon": 127.00904},
    {"name": "동대문역", "category": "station", "lines": "1·4호선", "lat": 37.57144, "lon": 127.00979},
    {"name": "압구정역", "category": "station", "lines": "3호선", "lat": 37.52707, "lon": 127.02856},
    {"name": "강남역", "category": "station", "lines": "2호선·신분당", "lat": 37.49795, "lon": 127.02761},
    {"name": "시청역", "category": "station", "lines": "1·2호선", "lat": 37.56572, "lon": 126.97700},
    {"name": "서울역", "category": "station", "lines": "1·4호선·공항철도", "lat": 37.55471, "lon": 126.97072},
    # 대학교
    {"name": "한양대학교", "category": "university", "lat": 37.55735, "lon": 127.04518},
    {"name": "한양여자대학교", "category": "university", "lat": 37.55690, "lon": 127.04680},
    {"name": "서울시립대학교", "category": "university", "lat": 37.58364, "lon": 127.05865},
    {"name": "건국대학교", "category": "university", "lat": 37.54040, "lon": 127.07930},
    {"name": "세종대학교", "category": "university", "lat": 37.55093, "lon": 127.07370},
    {"name": "동국대학교", "category": "university", "lat": 37.55805, "lon": 127.00024},
    # 생활 거점
    {"name": "성동구청", "category": "town", "lat": 37.56365, "lon": 127.03695},
    {"name": "마장축산물시장", "category": "market", "lat": 37.56767, "lon": 127.04326},
    {"name": "서울숲", "category": "park", "lat": 37.54444, "lon": 127.03732},
    {"name": "뚝섬한강공원", "category": "park", "lat": 37.53260, "lon": 127.06950},
)

# 주소에 동·도로명이 들어 있을 때 좌표를 잡아 주는 키워드(지오코딩 실패 시 대비).
DONG_POINTS: dict[str, tuple[float, float]] = {
    "사근동": (37.55860, 127.04490),
    "행당동": (37.55749, 127.02970),
    "응봉동": (37.55070, 127.03460),
    "금호동": (37.54800, 127.02000),
    "옥수동": (37.54060, 127.01770),
    "성수동": (37.54460, 127.05550),
    "송정동": (37.55170, 127.06680),
    "용답동": (37.56600, 127.05080),
    "마장동": (37.56600, 127.04290),
    "상왕십리동": (37.56440, 127.02930),
    "하왕십리동": (37.56130, 127.03710),
    "도선동": (37.55690, 127.03830),
    "홍익동": (37.56390, 127.03050),
    "중곡동": (37.56500, 127.08300),
    "자양동": (37.53330, 127.08000),
    "화양동": (37.54540, 127.07040),
}

_geocode_cache: dict[str, tuple[float, float, str, float]] = {}
GEOCODE_TTL_SEC = 24 * 3600


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """두 좌표의 직선거리(미터)."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def walk_minutes(distance_m: float) -> int:
    """직선거리 → 예상 도보 시간(분). 실제 보행로보다 짧게 나오는 것을 감안해 최소 1분."""
    return max(1, int(round(distance_m / WALK_METERS_PER_MIN)))


def _extract_region(address: str) -> tuple[str, str]:
    gu = ""
    dong = ""
    match = re.search(r"([가-힣]+구)", address)
    if match:
        gu = match.group(1)
    match = re.search(r"([가-힣]+(?:동|가))(?:\s|$|\d)", address)
    if match:
        dong = match.group(1)
    return gu, dong


def _keyword_point(address: str) -> tuple[float, float, str] | None:
    """주소의 동·역·대학 이름으로 내장 좌표를 찾는다(지오코딩 실패 시)."""
    for keyword, point in DONG_POINTS.items():
        if keyword in address:
            return point[0], point[1], f"keyword:{keyword}"
    for landmark in LANDMARKS:
        short = landmark["name"].replace("역", "").replace("대학교", "")
        if short and len(short) >= 2 and short in address:
            return landmark["lat"], landmark["lon"], f"keyword:{landmark['name']}"
    return None


def geocode(address: str) -> tuple[float, float, str] | None:
    """주소 → (위도, 경도, 출처). 실패하면 None(예외를 밖으로 던지지 않는다)."""
    address = (address or "").strip()
    if not address:
        return None
    cached = _geocode_cache.get(address)
    if cached and time.time() - cached[3] < GEOCODE_TTL_SEC:
        return cached[0], cached[1], cached[2]

    if getattr(config, "LISTING_GEOCODE_ENABLED", True):
        url = getattr(config, "LISTING_GEOCODE_URL", "")
        timeout = float(getattr(config, "LISTING_GEOCODE_TIMEOUT_SEC", 3.0))
        try:
            response = httpx.get(
                url,
                params={"q": address, "format": "jsonv2", "limit": 1, "countrycodes": "kr"},
                headers={"User-Agent": "MiraeRealtyListingBot/1.0 (+82-10-8899-2164)"},
                timeout=timeout,
            )
            if response.status_code == 200:
                payload = response.json()
                if isinstance(payload, list) and payload:
                    lat = float(payload[0]["lat"])
                    lon = float(payload[0]["lon"])
                    _geocode_cache[address] = (lat, lon, "nominatim", time.time())
                    return lat, lon, "nominatim"
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:  # noqa: BLE001
            logger.info("지오코딩 실패(주소 키워드로 대체): %s (%s)", address, exc)

    fallback = _keyword_point(address)
    if fallback:
        _geocode_cache[address] = (fallback[0], fallback[1], fallback[2], time.time())
        return fallback
    return None


def nearby_landmarks(lat: float, lon: float, max_m: float = 2000) -> list[dict]:
    """가까운 역·대학·생활 거점을 거리순으로 돌려준다."""
    found: list[dict] = []
    for landmark in LANDMARKS:
        distance = haversine_m(lat, lon, landmark["lat"], landmark["lon"])
        if distance > max_m:
            continue
        found.append(
            {
                "name": landmark["name"],
                "category": landmark["category"],
                "lines": landmark.get("lines", ""),
                "distance_m": int(round(distance)),
                "walk_min": walk_minutes(distance),
            }
        )
    found.sort(key=lambda item: item["distance_m"])
    return found


def _won(value: Optional[float]) -> str:
    if value is None:
        return ""
    number = float(value)
    text = f"{int(number):,}" if abs(number - int(number)) < 1e-9 else f"{number:,.1f}"
    return f"{text}만원"


def _fmt_area(value: Optional[float]) -> str:
    if value is None:
        return ""
    return f"{float(value):g}㎡"


def _price_line(data: dict) -> str:
    trade = (data.get("trade_type") or "월세").strip() or "월세"
    deposit = data.get("deposit")
    rent = data.get("monthly_rent")
    if trade == "매매":
        return f"매매 {_won(deposit)}" if deposit is not None else "매매"
    if trade == "전세":
        return f"전세 보증금 {_won(deposit)}" if deposit is not None else "전세"
    deposit_text = _won(deposit) or "0"
    rent_text = _won(rent) or "0"
    return f"보증금 {deposit_text} / 월세 {rent_text}"


def _mgmt_line(data: dict) -> str:
    fee = data.get("mgmt_fee")
    if fee is None:
        return "관리비 없음"
    text = f"관리비 {_won(fee)}"
    text += " 정액" if data.get("mgmt_is_fixed", True) else " (변동)"
    items = [item for item in (data.get("mgmt_items") or []) if isinstance(item, dict) and item.get("name")]
    if items:
        parts = []
        for item in items:
            amount = item.get("amount")
            parts.append(f"{item['name']} {_won(amount)}" if amount is not None else str(item["name"]))
        text += "(" + ", ".join(parts) + " 포함)"
    return text


def _title_line(data: dict, station: Optional[dict]) -> str:
    trade = (data.get("trade_type") or "월세").strip() or "월세"
    kind = (data.get("listing_type") or trade).strip() or trade
    bits: list[str] = []
    if station:
        bits.append(f"{station['name']} 도보 {station['walk_min']}분")
    direction = (data.get("direction") or "").strip()
    if direction:
        bits.append(direction)
    head = " · ".join(bits)
    detail = []
    area = _fmt_area(data.get("exclusive_area"))
    if area:
        detail.append(f"전용 {area}")
    floor = str(data.get("floor") or "").strip()
    total = str(data.get("total_floors") or "").strip()
    if floor:
        detail.append(f"{floor}층" + (f"/{total}층" if total else ""))
    tail = f" ({', '.join(detail)})" if detail else ""
    if head:
        return f"{head} {kind} {trade}{tail}"
    return f"{kind} {trade}{tail}".strip()


def _location_line(data: dict, geo_source: str, landmarks: list[dict], gu: str, dong: str) -> str:
    address = (data.get("address") or "").strip()
    where = address
    if not where and (gu or dong):
        where = f"{gu} {dong}".strip()
    parts: list[str] = []
    if where:
        parts.append(where)
    stations = [item for item in landmarks if item["category"] == "station"][:2]
    for station in stations:
        lines = f"({station['lines']})" if station.get("lines") else ""
        parts.append(f"{station['name']}{lines} 도보 약 {station['walk_min']}분(약 {station['distance_m']}m)")
    universities = [item for item in landmarks if item["category"] == "university"][:1]
    for uni in universities:
        parts.append(f"{uni['name']}까지 도보 약 {uni['walk_min']}분")
    if not stations and not universities:
        if gu or dong:
            parts.append(f"{gu} {dong}".strip() + " 일대")
        if geo_source == "none":
            parts.append("가까운 역·학교는 상담 시 위치로 안내드립니다")
    return " · ".join(part for part in parts if part)


def _spec_line(data: dict) -> str:
    trade = (data.get("trade_type") or "월세").strip() or "월세"
    kind = (data.get("listing_type") or "").strip()
    bits: list[str] = []
    building_name = str(data.get("building_name") or "").strip()
    if building_name:
        bits.append(f"건물 {building_name}")
    if kind:
        bits.append(kind)
    bits.append(_price_line(data))
    exclusive = _fmt_area(data.get("exclusive_area"))
    supply = _fmt_area(data.get("supply_area"))
    if exclusive:
        bits.append(f"전용 {exclusive}" + (f"(공급 {supply})" if supply else ""))
    elif supply:
        bits.append(f"공급 {supply}")
    floor = str(data.get("floor") or "").strip()
    total = str(data.get("total_floors") or "").strip()
    if floor:
        bits.append(f"{floor}층" + (f"/{total}층" if total else ""))
    direction = (data.get("direction") or "").strip()
    basis = (data.get("direction_basis") or "").strip()
    if direction:
        bits.append(f"{direction}" + (f"({basis} 기준)" if basis else ""))
    if data.get("rooms") is not None:
        bits.append(f"방 {data['rooms']}개")
    if data.get("bathrooms") is not None:
        bits.append(f"욕실 {data['bathrooms']}개")
    bits.append(_mgmt_line(data))
    loan = _loan_line(data)
    if loan:
        bits.append(loan)
    rental_type = str(data.get("rental_type") or "").strip()
    if rental_type and rental_type != "전체 임대":
        bits.append(f"임대구분 {rental_type}")
    heating_method = str(data.get("heating_method") or "").strip()
    heating_fuel = str(data.get("heating_fuel") or "").strip()
    if heating_method or heating_fuel:
        fuel = f"({heating_fuel})" if heating_fuel else ""
        bits.append(f"난방 {heating_method or '있음'}{fuel}")
    if data.get("household_parking") is not None:
        count = float(data["household_parking"])
        bits.append(f"가구당 주차 {count:g}대")
    duplex = str(data.get("duplex") or "").strip()
    if duplex and duplex != "단층":
        bits.append(duplex)
    building_use = str(data.get("building_use") or "").strip()
    if building_use:
        bits.append(f"건축물용도 {building_use}")
    options = [str(item) for item in (data.get("options") or []) if str(item).strip()]
    if options:
        bits.append("옵션 " + ", ".join(options))
    if data.get("move_in_immediate"):
        bits.append("즉시입주")
    else:
        move_in = str(data.get("move_in_date") or "").strip()
        if move_in:
            bits.append(f"입주 {move_in}")
    parking = str(data.get("parking") or "").strip()
    if parking:
        bits.append(f"주차 {parking}")
    return " · ".join(bits)


def _loan_line(data: dict) -> str:
    """융자금·융자금비율 표기(값이 있을 때만)."""
    amount = data.get("loan_amount")
    ratio = str(data.get("loan_ratio") or "").strip()
    if ratio == "융자금 없음" and (amount is None or float(amount) == 0):
        return "융자금 없음"
    parts: list[str] = []
    if amount is not None:
        parts.append(f"융자금 {_won(amount)}")
    if ratio:
        parts.append(f"비율 {ratio}" if amount is not None else ratio)
    return " · ".join(parts)


def _audience_line(data: dict, station: Optional[dict], university: Optional[dict], target: str) -> str:
    kind = (data.get("listing_type") or "").strip()
    people: list[str] = []
    if "대학생" in target and university:
        people.append(f"{university['name']} 통학생")
    if "직장인" in target and station:
        people.append(f"{station['name']} 인근으로 출퇴근하는 직장인")
    if "신혼" in target or kind in ("투룸", "쓰리룸", "아파트", "빌라"):
        people.append("신혼부부·소가족")
    if "1인" in target or kind in ("원룸", "오피스텔"):
        people.append("1인 가구")
    if "가족" in target:
        people.append("아이와 함께 사는 가족")
    if not people:
        people.append("실거주를 알아보는 분")
    seen: list[str] = []
    for person in people:
        if person not in seen:
            seen.append(person)
    head = " · ".join(seen[:2])
    return f"{head}에게 맞는 조건입니다. 방문 상담과 현장 확인 모두 가능합니다."


def _note_line(data: dict) -> str:
    bits: list[str] = []
    illegal = (data.get("is_illegal_building") or "").strip()
    if illegal == "yes":
        bits.append("위반건축물")
    elif illegal == "no":
        bits.append("위반건축물 아님")
    approval = str(data.get("approval_date") or "").strip()
    if approval:
        bits.append(f"사용승인 {approval}")
    elevator = str(data.get("elevator") or "").strip()
    if elevator:
        bits.append(f"엘리베이터 {elevator}")
    if not bits:
        return ""
    return " · ".join(bits)


def _office_line() -> str:
    from .listings import OFFICE

    return (
        f"{OFFICE['name']} {OFFICE['phone']} · 등록번호 {OFFICE['registration_no']} · {OFFICE['address']}"
    )


def generate_ad(data: dict, target: str = "대학생·직장인") -> dict:
    """매물 정보(dict)로 홍보 문구를 만든다.

    `data` 는 `listings.listing_dict()` 또는 저장 전 매물 정보(dict)면 된다.
    1,000자 이내를 넘으면 덜 중요한 줄부터 덜어 낸다.
    """
    address = str(data.get("address") or "").strip()
    gu, dong = _extract_region(address)
    point = geocode(address) if address else None
    geo = {"source": "none", "lat": None, "lon": None}
    landmarks: list[dict] = []
    if point:
        lat, lon, source = point
        geo = {"source": source, "lat": lat, "lon": lon}
        landmarks = nearby_landmarks(lat, lon)

    station = next((item for item in landmarks if item["category"] == "station"), None)
    university = next((item for item in landmarks if item["category"] == "university"), None)

    sections: list[tuple[str, str]] = [
        ("title", f"[제목] {_title_line(data, station)}"),
        ("location", f"[교통·입지] {_location_line(data, geo['source'], landmarks, gu, dong)}"),
        ("spec", f"[매물 정보] {_spec_line(data)}"),
        ("feature", f"[매물특징] {str(data.get('feature_summary') or '').strip()}"),
        ("audience", f"[추천 대상] {_audience_line(data, station, university, target)}"),
        ("note", f"[안내] {_note_line(data)}"),
        ("office", f"[문의] {_office_line()}"),
    ]
    # 비어 있는 줄은 뺀다.
    sections = [(key, text) for key, text in sections if text.split("] ", 1)[-1].strip()]

    def compose(items: list[tuple[str, str]]) -> str:
        return "\n".join(text for _, text in items)

    text = compose(sections)
    # 1,000자를 넘으면 안내 → 추천 대상 → 매물 정보의 뒤쪽 항목 순서로 덜어 낸다.
    for drop_key in ("note", "audience"):
        if len(text) <= MAX_LENGTH:
            break
        sections = [(key, value) for key, value in sections if key != drop_key]
        text = compose(sections)
    if len(text) > MAX_LENGTH:
        office = [item for item in sections if item[0] == "office"]
        body = [item for item in sections if item[0] != "office"]
        trimmed: list[tuple[str, str]] = []
        for key, value in body:
            if len(compose(trimmed + [(key, value)] + office)) <= MAX_LENGTH:
                trimmed.append((key, value))
            else:
                room = MAX_LENGTH - len(compose(trimmed + office)) - 8
                if key == "spec" and room > 40:
                    trimmed.append((key, value[:room].rstrip() + "…"))
                break
        sections = trimmed + office
        text = compose(sections)
    if len(text) > MAX_LENGTH:
        text = text[:MAX_LENGTH]

    return {
        "ok": True,
        "text": text,
        "length": len(text),
        "max_length": MAX_LENGTH,
        "target": target,
        "address": address,
        "region": {"gu": gu, "dong": dong},
        "geo": geo,
        "landmarks": landmarks[:6],
        "sections": {key: value for key, value in sections},
        "geocoded": geo["source"] != "none",
    }
