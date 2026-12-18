"""주소 → 건축HUB(건축물대장) + 지역지구구역(토지이용) 자동 조회.

매물장에서 **주소를 적고 `🔍 건축물·토지 조회` 버튼을 눌렀을 때만** 부른다. 저장·수정할 때
자동으로 부르지 않는다(공공데이터 API 일일 호출 한도를 아끼고, 엉뚱한 주소로 조회하지 않게).

무엇을 부르나
-------------
* `getBrTitleInfo`          표제부 — 주용도·지상층수·사용승인일·대지/건축/연면적·주차·승강기
* `getBrRecapTitleInfo`     총괄표제부 — 표제부가 비었을 때의 보조
* `getBrExposPubuseAreaInfo` 전유공용면적 — 동/호수를 적었을 때 전용·공용면적
* `getBrJijiguInfo`         지역지구구역 — 용도지역·지구·구역(토지이용규제정보와 같은 내용)

주소 → 법정동코드
-----------------
건축HUB 는 `sigunguCd`(5) · `bjdongCd`(5) · `bun`(4) · `ji`(4) 로만 조회된다. 그래서
행정안전부 행정표준코드 **법정동코드 전체자료**(2026-11-25 판)를 `app/data/legal_dong_codes.json.gz`
로 압축해 두고 주소 글자에서 시군구·동·번지를 찾는다(네트워크 없이 동작).
도로명 주소(`…길 49`)는 지번을 알 수 없어 조회하지 않고, 지번 주소를 적어 달라고 안내한다.

인증키
------
`DATA_GO_KR_API_KEY` 환경변수 또는 `{DATA_DIR}/data_go_kr_key` 파일(한 줄). 코드에 하드코딩하지
않는다. 인증키가 없으면 503 과 함께 넣는 방법을 안내한다. 활용가이드의 **Encoding/Decoding 키**
어느 쪽을 넣어도 되도록 두 형식을 차례로 시도한다.
"""
from __future__ import annotations

import gzip
import json
import logging
import re
import threading
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, unquote

import httpx

from . import config

logger = logging.getLogger("auto-dialer.listing_lookup")

BASE_URL = "https://apis.data.go.kr/1613000/BldRgstHubService"
OPS = {
    "title": "getBrTitleInfo",
    "recap": "getBrRecapTitleInfo",
    "area": "getBrExposPubuseAreaInfo",
    "jijigu": "getBrJijiguInfo",
}
SOURCE_LABEL = "건축HUB 건축물대장"
CODE_DATA_PATH = Path(__file__).resolve().parent / "data" / "legal_dong_codes.json.gz"
TIMEOUT_SEC = 8.0

SIDO_ALIASES = {
    "서울": "서울특별시",
    "서울시": "서울특별시",
    "부산": "부산광역시",
    "부산시": "부산광역시",
    "대구": "대구광역시",
    "대구시": "대구광역시",
    "인천": "인천광역시",
    "인천시": "인천광역시",
    "광주": "광주광역시",
    "광주시": "광주광역시",
    "대전": "대전광역시",
    "대전시": "대전광역시",
    "울산": "울산광역시",
    "울산시": "울산광역시",
    "세종": "세종특별자치시",
    "세종시": "세종특별자치시",
    "경기": "경기도",
    "경기도": "경기도",
    "강원": "강원특별자치도",
    "강원도": "강원특별자치도",
    "충북": "충청북도",
    "충청북도": "충청북도",
    "충남": "충청남도",
    "충청남도": "충청남도",
    "전북": "전북특별자치도",
    "전라북도": "전북특별자치도",
    "전남": "전라남도",
    "전라남도": "전라남도",
    "경북": "경상북도",
    "경상북도": "경상북도",
    "경남": "경상남도",
    "경상남도": "경상남도",
    "제주": "제주특별자치도",
    "제주도": "제주특별자치도",
    "제주특별자치도": "제주특별자치도",
}

# 시도 접두어만 있는 짧은 이름(예: "서울특별시")은 시군구가 아니다.
_SIDO_NAMES = set(SIDO_ALIASES.values())

_lock = threading.Lock()
_codes_cache: Optional[dict] = None
_dong_index: dict[str, list[tuple[str, str]]] = {}


class LookupError_(Exception):
    """조회 실패(사용자에게 그대로 보여 줄 한국어 메시지)."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


# --------------------------------------------------------------------------
# 법정동코드 표
# --------------------------------------------------------------------------
def codes_data() -> dict:
    """법정동코드 표(처음 한 번만 읽는다). 없으면 빈 표."""
    global _codes_cache
    with _lock:
        if _codes_cache is not None:
            return _codes_cache
        table: dict = {"sigungu": {}, "dong": {}}
        try:
            raw = gzip.decompress(CODE_DATA_PATH.read_bytes())
            data = json.loads(raw.decode("utf-8"))
            if isinstance(data, dict):
                table["sigungu"] = dict(data.get("sigungu") or {})
                table["dong"] = dict(data.get("dong") or {})
        except (OSError, ValueError, gzip.BadGzipFile) as exc:
            logger.warning("법정동코드 표를 읽지 못했습니다: %s (%s)", CODE_DATA_PATH, exc)
        _codes_cache = table
        return table


def reset_caches() -> None:
    """테스트 도우미 — 캐시를 비운다."""
    global _codes_cache
    with _lock:
        _codes_cache = None
        _dong_index.clear()


def _sigungu_list() -> list[tuple[str, str]]:
    """(시군구 이름, 5자리 코드) — 긴 이름부터 찾도록 정렬."""
    items = [(name, code) for code, name in codes_data()["sigungu"].items()]
    items.sort(key=lambda pair: len(pair[0]), reverse=True)
    return items


def _dongs_of(sigungu_cd: str) -> list[tuple[str, str]]:
    """한 시군구의 (동·리 이름, 5자리 코드) — 긴 이름부터."""
    cached = _dong_index.get(sigungu_cd)
    if cached is not None:
        return cached
    prefix = f"{sigungu_cd}|"
    items = [
        (key[len(prefix):], code)
        for key, code in codes_data()["dong"].items()
        if key.startswith(prefix)
    ]
    items.sort(key=lambda pair: len(pair[0]), reverse=True)
    _dong_index[sigungu_cd] = items
    return items


def normalize_address(address: str) -> str:
    """주소 글자를 비교하기 좋게 다듬는다(괄호·쉼표 제거, 시도 약칭 펴기)."""
    text = re.sub(r"[(),·ㆍ]", " ", str(address or ""))
    text = text.replace("\u00a0", " ")
    tokens = text.split()
    if tokens and tokens[0] in SIDO_ALIASES:
        tokens[0] = SIDO_ALIASES[tokens[0]]
    return " ".join(tokens)


def parse_address(address: str, dong_ho: str = "") -> dict:
    """주소 글자 → `sigunguCd`·`bjdongCd`·`bun`·`ji`·`platGbCd`.

    찾지 못하면 `LookupError_`(422)로 무엇이 빠졌는지 알려 준다.
    """
    normalized = normalize_address(address)
    if not normalized:
        raise LookupError_("주소를 먼저 적어 주세요.", 422)
    text = f" {normalized} "

    sido_hint = ""
    first = normalized.split()[0] if normalized.split() else ""
    if first in _SIDO_NAMES:
        sido_hint = first

    sigungu_name = ""
    sigungu_cd = ""
    fallback: Optional[tuple[str, str]] = None
    for name, code in _sigungu_list():
        if name and f" {name} " in text:
            if sido_hint and not name.startswith(sido_hint):
                fallback = fallback or (name, code)
                continue
            sigungu_name, sigungu_cd = name, code
            break
    if not sigungu_cd and fallback:
        sigungu_name, sigungu_cd = fallback
    if not sigungu_cd:
        raise LookupError_(
            "주소에서 시·군·구를 찾지 못했습니다. '서울특별시 성동구 사근동 49'처럼 "
            "시·군·구와 법정동(동)을 함께 적어 주세요.",
            422,
        )

    rest = text.replace(f" {sigungu_name} ", " ", 1)
    dong_name = ""
    dong_cd = ""
    road_name = ""
    for name, code in _dongs_of(sigungu_cd):
        marker = f" {name} "
        index = rest.find(marker)
        if index < 0:
            # '사근동49' 처럼 붙여 쓴 경우
            if re.search(rf"\s{re.escape(name)}(?=\d)", rest):
                index = rest.find(f" {name}")
            # '사근동길 49' 처럼 같은 이름의 도로가 있는 경우
            elif re.search(rf"\s{re.escape(name)}(?:번길|길|대로|로)\s*\d", rest):
                road_name = re.search(rf"\s({re.escape(name)}(?:번길|길|대로|로))\s*\d", rest).group(1)
                break
        if index < 0:
            continue
        after = rest[index + len(marker):].lstrip() if index + len(marker) <= len(rest) else ""
        dong_name, dong_cd = name, code
        road = re.match(r"^(번길|길|대로|로)", after)
        if road:
            road_name = f"{name}{road.group(1)}"
        break
    if not dong_cd and not road_name:
        road = re.search(r"(?<![가-힣])([가-힣0-9]+(?:번길|길|대로|로))\s*\d", rest)
        if road:
            road_name = road.group(1)
    if not dong_cd:
        if road_name:
            raise LookupError_(
                f"'{road_name}'은(는) 도로명입니다. 건축물대장은 지번으로만 조회되니 "
                f"'… {sigungu_name.split()[-1]} 사근동 49' 처럼 법정동과 번지를 적어 주세요.",
                422,
            )
        raise LookupError_(
            f"'{sigungu_name}'는 찾았지만 법정동(동)을 찾지 못했습니다. "
            "도로명 주소(예: 사근동길 49)로는 지번을 알 수 없으니 "
            f"'… {sigungu_name.split()[-1]} 사근동 49' 처럼 동과 번지를 적어 주세요.",
            422,
        )
    if road_name:
        raise LookupError_(
            f"'{road_name}'은 도로명입니다. 건축물대장은 지번으로만 조회되니 "
            f"'… {dong_name} 49'처럼 법정동과 번지를 적어 주세요.",
            422,
        )

    tail = rest.split(f" {dong_name} ", 1)[-1] if f" {dong_name} " in rest else ""
    jibun = re.search(r"(?:^|\s)(산\s*)?(\d{1,4})(?:\s*-\s*(\d{1,4}))?(?=\s|$)", tail or rest)
    if not jibun:
        raise LookupError_(
            f"'{dong_name}'의 번지를 찾지 못했습니다. '… {dong_name} 49' 또는 '… {dong_name} 49-2' 처럼 "
            "번지까지 적어 주세요.",
            422,
        )
    mountain, main_no, sub_no = jibun.group(1), jibun.group(2), jibun.group(3)
    bun = f"{int(main_no):04d}"
    ji = f"{int(sub_no):04d}" if sub_no else "0000"
    return {
        "sigunguCd": sigungu_cd,
        "bjdongCd": dong_cd,
        "platGbCd": "1" if mountain else "0",
        "bun": bun,
        "ji": ji,
        "sigungu_name": sigungu_name,
        "dong_name": dong_name,
        "jibun": f"{dong_name} {'산 ' if mountain else ''}{int(main_no)}"
        + (f"-{int(sub_no)}" if sub_no else ""),
        "dong_ho": (dong_ho or "").strip(),
    }


# --------------------------------------------------------------------------
# 인증키
# -----------------------------------------------------------------─────────
def api_key_path() -> Path:
    return Path(getattr(config, "LISTINGS_DATA_GO_KR_KEY_PATH", Path(config.DATA_DIR) / "data_go_kr_key"))


def api_key() -> str:
    """`DATA_GO_KR_API_KEY` 환경변수 → `{DATA_DIR}/data_go_kr_key` 파일 순서로 읽는다."""
    import os

    key = (os.environ.get("DATA_GO_KR_API_KEY") or "").strip()
    if key:
        return key
    try:
        path = api_key_path()
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        logger.warning("공공데이터 인증키 파일을 읽지 못했습니다: %s", exc)
    return ""


def _key_forms(key: str) -> list[str]:
    """활용가이드의 Encoding 키·Decoding 키 어느 쪽이 들어와도 되게 두 형태를 만든다."""
    raw = key.strip()
    decoded = unquote(raw) if "%" in raw else raw
    forms = []
    # 1) Decoding 키로 보고 그대로 URL 에 넣는다(+, /, = 가 그대로 간다).
    forms.append(decoded)
    # 2) Encoding 키로 보고 이미 인코딩된 글자를 그대로 쓴다.
    if raw != decoded:
        forms.append(raw)
    else:
        forms.append(quote(raw, safe=""))
    return list(dict.fromkeys(forms))


# --------------------------------------------------------------------------
# 호출
# --------------------------------------------------------------------------
def _http_get(url: str, timeout: float = TIMEOUT_SEC) -> tuple[int, str]:
    """실제 HTTP 호출(테스트는 이 함수를 바꿔 끼운다)."""
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        response = client.get(url)
        return response.status_code, response.text


def _parse_body(text: str) -> dict:
    """data.go.kr 응답(JSON 또는 XML) → {result_code, result_msg, items}."""
    body = (text or "").strip()
    result: dict = {"result_code": "", "result_msg": "", "items": []}
    if not body:
        result["result_msg"] = "응답이 비어 있습니다."
        return result
    if body.startswith("<"):
        import xml.etree.ElementTree as ET

        try:
            root = ET.fromstring(body)
        except ET.ParseError:
            result["result_msg"] = "응답을 해석하지 못했습니다(XML)."
            return result
        result["result_code"] = (root.findtext(".//resultCode") or "").strip()
        result["result_msg"] = (root.findtext(".//resultMsg") or "").strip()
        for item in root.findall(".//item"):
            entry: dict[str, str] = {}
            for child in list(item):
                entry[child.tag] = (child.text or "").strip()
            if entry:
                result["items"].append(entry)
        return result
    try:
        data = json.loads(body)
    except ValueError:
        result["result_msg"] = "응답을 해석하지 못했습니다(JSON 아님)."
        return result
    # 인증키·트래픽 오류는 response 가 아니라 OpenAPI_ServiceResponse 로 온다.
    if isinstance(data, dict) and isinstance(data.get("OpenAPI_ServiceResponse"), dict):
        header = data["OpenAPI_ServiceResponse"].get("cmmMsgHeader") or {}
        result["result_code"] = str(header.get("returnReasonCode") or header.get("errCode") or "").strip()
        result["result_msg"] = str(header.get("errMsg") or header.get("returnAuthMsg") or "").strip()
        return result
    response = data.get("response") if isinstance(data, dict) else None
    if not isinstance(response, dict):
        result["result_msg"] = "응답에 response 가 없습니다."
        return result
    header = response.get("header") or {}
    result["result_code"] = str(header.get("resultCode") or "").strip()
    result["result_msg"] = str(header.get("resultMsg") or "").strip()
    body_data = response.get("body") or {}
    items = body_data.get("items") if isinstance(body_data, dict) else None
    if isinstance(items, dict):
        items = items.get("item")
    if isinstance(items, dict):
        items = [items]
    if isinstance(items, list):
        result["items"] = [item for item in items if isinstance(item, dict)]
    result["total_count"] = (body_data or {}).get("totalCount") if isinstance(body_data, dict) else None
    return result


_KEY_ERROR_CODES = {"30", "31", "32", "33"}


def query(op: str, params: dict, timeout: float = TIMEOUT_SEC) -> dict:
    """건축HUB 한 오퍼레이션 호출(인증키 형식 두 가지를 차례로 시도)."""
    key = api_key()
    if not key:
        raise LookupError_(
            "공공데이터포털 인증키가 아직 설정되지 않았습니다. 서버에 DATA_GO_KR_API_KEY 환경변수를 넣거나 "
            f"{api_key_path()} 파일에 인증키를 한 줄로 저장하면 자동 조회가 켜집니다.",
            503,
        )
    operation = OPS.get(op) or op
    query_pairs = "&".join(f"{name}={quote(str(value), safe='')}" for name, value in params.items())
    last: Optional[dict] = None
    for form in _key_forms(key):
        url = f"{BASE_URL}/{operation}?serviceKey={form}&{query_pairs}"
        try:
            status, text = _http_get(url, timeout)
        except httpx.HTTPError as exc:
            logger.warning("건축HUB 호출 실패: %s (%s)", operation, exc)
            raise LookupError_(f"공공데이터 서버에 연결하지 못했습니다({exc.__class__.__name__}).", 502) from exc
        if status >= 500:
            raise LookupError_(f"공공데이터 서버가 잠시 응답하지 않습니다(HTTP {status}).", 502)
        parsed = _parse_body(text)
        last = parsed
        code = parsed["result_code"]
        if code == "00" or (not code and parsed["items"]):
            return parsed
        if code in _KEY_ERROR_CODES:
            continue  # 다른 형식(인코딩/디코딩)으로 다시
        if code == "03" or (code == "00" and not parsed["items"]):
            return parsed
        if status == 403 and not code:
            continue
        raise LookupError_(
            _friendly_api_error(code, parsed["result_msg"]),
            502,
        )
    if last is not None and last["result_code"] in _KEY_ERROR_CODES:
        raise LookupError_(
            "공공데이터포털 인증키가 건축HUB(건축물대장) 서비스에 등록돼 있지 않습니다. "
            "data.go.kr 에서 '건축물대장정보 서비스' 활용신청이 승인됐는지, 키를 복사할 때 공백이 섞이지 않았는지 확인해 주세요.",
            502,
        )
    raise LookupError_("공공데이터 조회에 실패했습니다.", 502)


def _friendly_api_error(code: str, message: str) -> str:
    mapping = {
        "10": "요청 값이 올바르지 않습니다(주소를 확인해 주세요).",
        "11": "필수 요청 값이 빠졌습니다.",
        "12": "건축HUB 서비스가 열려 있지 않습니다(활용신청 상태를 확인해 주세요).",
        "20": "이 인증키로는 건축HUB 서비스에 접근할 수 없습니다(활용신청 승인 확인).",
        "21": "인증키가 일시적으로 사용 중지되었습니다. 잠시 뒤 다시 시도해 주세요.",
        "22": "공공데이터 호출 한도를 넘었습니다. 잠시 뒤(보통 다음 날) 다시 시도해 주세요.",
        "03": "건축물대장에 해당 번지의 자료가 없습니다.",
    }
    base = mapping.get(code)
    detail = f" ({message})" if message else ""
    if base:
        return base + detail
    return f"공공데이터 조회가 실패했습니다(코드 {code or '-'}).{detail}"


# --------------------------------------------------------------------------
# 값 뽑기
# --------------------------------------------------------------------------
def _pick(item: dict, keys: tuple[str, ...]) -> str:
    for key in keys:
        value = item.get(key)
        if value not in (None, ""):
            return str(value).strip()
    return ""


def _number(value: Any) -> Optional[float]:
    text = str(value or "").strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _date_text(value: str) -> str:
    """`20150302` · `2015-03-02` → `2015-03-02`."""
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
    return str(value or "").strip()


def _floor_text(item: dict) -> str:
    above = _pick(item, ("grndFlrCnt", "totGrndFlrCnt"))
    below = _pick(item, ("ugrndFlrCnt",))
    if above and below and below not in ("0", ""):
        return f"{above} (지하 {below})"
    return above


def _parking_text(item: dict) -> str:
    total = sum(
        _number(_pick(item, (key,))) or 0
        for key in ("indrAutoUtcnt", "oudrAutoUtcnt", "indrMechUtcnt", "oudrMechUtcnt")
    )
    if total <= 0:
        # 총괄표제부는 주차대수를 한 칸(totPkngCnt)으로 준다.
        total = _number(_pick(item, ("totPkngCnt",))) or 0
    if total <= 0:
        return ""
    return f"{int(total)}대"


def _elevator_text(item: dict) -> str:
    count = _number(_pick(item, ("rideUseElvtCnt", "emgenUseElvtCnt")))
    if count is None:
        return ""
    return "있음" if count > 0 else "없음"


def _illegal_text(item: dict) -> str:
    raw = _pick(item, ("violtBuldYn", "violtBdYn", "illegalBuldYn", "violtBuldAt"))
    if raw in ("1", "Y", "y", "예", "해당"):
        return "yes"
    if raw in ("0", "N", "n", "아니오", "해당없음"):
        return "no"
    return ""


def _match_dong(items: list[dict], dong_ho: str) -> tuple[Optional[dict], list[str]]:
    """동/호수에 맞는 표제부 한 건과 안내 문구."""
    warnings: list[str] = []
    if not items:
        return None, warnings
    # "동"이 적혀 있을 때만 동 번호를 뽑는다. 빌라처럼 "301호"만 적으면 동을 고르지 않고
    # 첫 번째 표제부(동 이름이 없는 건물)로 조용히 넘어간다.
    dong_ho = (dong_ho or "").strip()
    target = re.sub(r"[^0-9]", "", dong_ho.split("동")[0]) if "동" in dong_ho else ""
    if target:
        for item in items:
            name = _pick(item, ("dongNm", "dongNmVal"))
            if re.sub(r"[^0-9]", "", name) == target:
                return item, warnings
        names = ", ".join(_pick(item, ("dongNm",)) or "이름없음" for item in items[:6])
        warnings.append(f"{target}동 자료를 찾지 못해 첫 번째 동({names})으로 조회했습니다.")
    elif len(items) > 1:
        warnings.append(f"같은 번지에 동이 {len(items)}개 있습니다. 동/호수를 적으면 그 동으로 조회합니다.")
    return items[0], warnings


def _split_areas(items: list[dict]) -> tuple[Optional[float], Optional[float]]:
    """전유공용면적 → (전용 합계, 공용 합계)."""
    exclusive = 0.0
    common = 0.0
    found_exclusive = False
    found_common = False
    for item in items:
        kind = _pick(item, ("exposPubuseGbCdNm", "exposPubuseGbCd"))
        area = _number(_pick(item, ("area", "exposPubuseArea")))
        if area is None:
            continue
        if "전유" in kind:
            exclusive += area
            found_exclusive = True
        elif "공용" in kind:
            common += area
            found_common = True
    return (
        round(exclusive, 2) if found_exclusive else None,
        round(common, 2) if found_common else None,
    )


def _zones(items: list[dict]) -> tuple[str, str, list[str]]:
    """지역지구구역 → (용도지역, 지구·구역, 전체 목록).

    건축HUB 는 `jiyukCdNm`(용도지역) · `jiguCdNm`(용도지구) · `guyukCdNm`(용도구역) 을
    따로 주기도 하고 `jijiguCdNm` 하나로 주기도 한다(둘 다 받는다).
    """
    names: list[str] = []
    for item in items:
        for key in ("jiyukCdNm", "jijiguCdNm", "jiguCdNm", "guyukCdNm"):
            name = _pick(item, (key,))
            if name and name not in names:
                names.append(name)
    zone = ""
    districts: list[str] = []
    for name in names:
        if name.endswith("지구") or name.endswith("구역"):
            districts.append(name)
        elif not zone:
            zone = name
        else:
            districts.append(name)
    return zone, " · ".join(districts), names


# --------------------------------------------------------------------------
# 전체 조회
# --------------------------------------------------------------------------
def _params(codes: dict, **extra) -> dict:
    params = {
        "sigunguCd": codes["sigunguCd"],
        "bjdongCd": codes["bjdongCd"],
        "platGbCd": codes["platGbCd"],
        "bun": codes["bun"],
        "ji": codes["ji"],
        "numOfRows": "20",
        "pageNo": "1",
        "_type": "json",
    }
    params.update({key: value for key, value in extra.items() if value not in (None, "")})
    return params


def _strip_suffix(value: str, suffix: str) -> str:
    text = str(value or "").strip()
    if text.endswith(suffix):
        text = text[: -len(suffix)].strip()
    return text


def combine_dong_ho(dong: str = "", ho: str = "") -> str:
    """동·호수 칸을 DB `dong_ho` 한 칸으로 합친다(“103”+“301” → “103동 301호”).

    이미 “동”·“호”가 붙어 있어도 중복해 붙이지 않는다.
    """
    dong_text = _strip_suffix(dong, "동")
    ho_text = _strip_suffix(ho, "호")
    parts: list[str] = []
    if dong_text:
        parts.append(f"{dong_text}동")
    if ho_text:
        parts.append(f"{ho_text}호")
    return " ".join(parts)


def lookup_address(
    address: str,
    dong_ho: str = "",
    include_recap: bool = True,
    dong: str = "",
    ho: str = "",
) -> dict:
    """주소 → 건축물대장·토지이용 요약. 실패는 `LookupError_`(한국어 메시지).

    `dong`·`ho` 를 따로 받으면 그 둘로 `dong_ho` 를 만든다(동이 없으면 호수만).
    """
    if (dong or "").strip() or (ho or "").strip():
        dong_ho = combine_dong_ho(dong, ho)
    codes = parse_address(address, dong_ho)
    warnings: list[str] = []

    title = query("title", _params(codes, dongNm=None))
    items = title.get("items") or []
    building_item, dong_warnings = _match_dong(items, codes.get("dong_ho", ""))
    warnings.extend(dong_warnings)

    recap_item: Optional[dict] = None
    if building_item is None and include_recap:
        recap = query("recap", _params(codes, dongNm="", hoNm=""))
        recap_items = recap.get("items") or []
        recap_item = recap_items[0] if recap_items else None
        if recap_item is not None:
            warnings.append("표제부 자료가 없어 총괄표제부로 조회했습니다(동별 값은 없습니다).")
    if building_item is None and recap_item is None:
        return {
            "ok": False,
            "source": SOURCE_LABEL,
            "address": str(address or "").strip(),
            "codes": {key: codes[key] for key in ("sigunguCd", "bjdongCd", "platGbCd", "bun", "ji")},
            "jibun": codes.get("jibun", ""),
            "fields": {},
            "records": {},
            "warnings": warnings + ["건축물대장에 이 번지의 자료가 없습니다. 지번·산 여부를 확인해 주세요."],
            "summary": "건축물대장 자료 없음",
        }

    base = building_item or recap_item or {}
    main_use = _pick(base, ("mainPurpsCdNm", "mainPurpsCd", "etcPurps"))
    # 건축물용도 칸에는 이름(mainPurpsCdNm)만 넣는다(코드가 들어올 때는 건너뛴다).
    building_use = _pick(base, ("mainPurpsCdNm", "etcPurps"))
    approval = _date_text(_pick(base, ("useAprDay", "pmsDay", "stcnsDay")))
    floors = _floor_text(base)
    parking = _parking_text(base)
    elevator = _elevator_text(base)
    illegal = _illegal_text(base)
    if not illegal:
        warnings.append(
            "공공데이터 건축물대장 API 는 위반건축물 여부를 주지 않아 '미확인'으로 두었습니다"
            "(건축물대장·위반건축물 현황에서 직접 확인)."
        )

    exclusive_area: Optional[float] = None
    common_area: Optional[float] = None
    if building_item is not None and codes.get("dong_ho"):
        # "103동 701호" · "103동 701" · "301호" · "301" 모두 받는다.
        # "동" 뒤의 첫 숫자를 호수로 본다.
        dong_part = codes["dong_ho"].split("동")[0].strip() if "동" in codes["dong_ho"] else ""
        ho_part = ""
        match = re.search(r"(\d+)", codes["dong_ho"].split("동")[-1])
        if match:
            ho_part = match.group(1)
        area_query = query(
            "area",
            _params(codes, dongNm=dong_part, hoNm=ho_part, numOfRows="100"),
        )
        exclusive_area, common_area = _split_areas(area_query.get("items") or [])
        if exclusive_area is None:
            warnings.append("동/호수에 맞는 전유면적을 찾지 못했습니다(동·호수 표기를 확인해 주세요).")

    zone = ""
    district = ""
    zones: list[str] = []
    try:
        jijigu = query("jijigu", _params(codes, numOfRows="50"))
        zone, district, zones = _zones(jijigu.get("items") or [])
    except LookupError_ as exc:
        warnings.append(f"토지이용(지역지구구역) 조회는 실패했습니다: {exc.message}")

    total_area = _number(_pick(base, ("totArea", "totDongTotArea")))
    # 공급면적 = 전용면적 + 공용면적. 건물 전체 연면적(totArea)은 호실 공급면적이 아니므로
    # 호수를 지정해 조회했을 때는 연면적을 공급면적으로 쓰지 않는다.
    supply_area: Optional[float] = None
    if exclusive_area:
        if common_area:
            supply_area = round(exclusive_area + common_area, 2)
        else:
            warnings.append("공용면적을 찾지 못해 공급면적은 비워 두었습니다(전용면적만 있습니다).")
    elif not codes.get("dong_ho"):
        # 호수 없는 통건물 조회에서만 연면적을 참고한다.
        supply_area = total_area

    records: dict[str, dict] = {
        "building": {
            "main_use": main_use,
            "total_floors": floors,
            "approval_date": approval,
            "exclusive_area": f"{exclusive_area:g}㎡" if exclusive_area else "",
            "common_area": f"{common_area:g}㎡" if common_area else "",
            "parking": parking,
            "elevator": elevator,
            "illegal_building": {"yes": "위반건축물", "no": "위반건축물 아님"}.get(illegal, "미확인"),
            "address": codes.get("jibun", ""),
            "note": "건축HUB 자동 조회" + ("" if building_item is not None else " (총괄표제부)"),
        },
        "land_use": {"zone": zone, "district": district, "note": " · ".join(zones) if zones else ""},
    }

    fields: dict[str, Any] = {}
    if approval:
        fields["approval_date"] = approval
    if floors:
        fields["total_floors"] = floors.split(" ")[0]
    if exclusive_area:
        fields["exclusive_area"] = exclusive_area
    if supply_area:
        fields["supply_area"] = round(supply_area, 2)
    if parking:
        fields["parking"] = parking
    if elevator:
        fields["elevator"] = elevator
    if illegal:
        fields["is_illegal_building"] = illegal
    if building_use:
        fields["building_use"] = building_use

    summary_parts = [f"주용도 {main_use}" if main_use else ""]
    if floors:
        summary_parts.append(f"지상 {floors.split(' ')[0]}층")
    if approval:
        summary_parts.append(f"사용승인 {approval}")
    if exclusive_area:
        summary_parts.append(f"전용 {exclusive_area:g}㎡")
    if parking:
        summary_parts.append(f"주차 {parking}")
    if zone:
        summary_parts.append(f"용도지역 {zone}")
    summary = " · ".join(part for part in summary_parts if part) or "건축물대장 조회 완료"

    return {
        "ok": True,
        "source": SOURCE_LABEL,
        "address": str(address or "").strip(),
        "jibun": codes.get("jibun", ""),
        "codes": {key: codes[key] for key in ("sigunguCd", "bjdongCd", "platGbCd", "bun", "ji")},
        "building": {
            "main_use": main_use,
            "building_use": building_use,
            "floors": floors,
            "approval_date": approval,
            "exclusive_area": exclusive_area,
            "common_area": common_area,
            "supply_area": supply_area,
            "parking": parking,
            "elevator": elevator,
            "illegal_building": illegal,
            "dong_nm": _pick(base, ("dongNm",)),
            "plat_area": _number(_pick(base, ("platArea",))),
            "arch_area": _number(_pick(base, ("archArea",))),
            "total_area": total_area,
        },
        "zones": zones,
        "fields": fields,
        "records": records,
        "warnings": warnings,
        "summary": summary,
    }
