"""공적장부(건축물대장·등기부등본·토지대장·토지이용계획) 보관과 자동 추출.

매물 폴더 안 `records/` 에 4종 문서(PDF·이미지·텍스트)를 종류별로 보관하고,
문서에서 글자를 뽑아(pypdf, 없으면 붙여넣은 텍스트) 매물 정보로 쓸 값을 정규식으로 찾는다.

보관 위치::

    {MEDIA_DIR}/listings/<매물번호>/records/<종류>/<파일명>

종류는 `building`(건축물대장) · `registry`(등기부등본) · `land`(토지대장) ·
`land_use`(토지이용계획) 네 가지다. pypdf 가 설치돼 있지 않으면 PDF 글자 추출만
건너뛰고(안내 문구를 돌려준다) 텍스트 붙여넣기 파싱은 그대로 동작한다.
"""
from __future__ import annotations

import io
import logging
import re
from pathlib import Path
from typing import Optional

from . import config, listing_photos

logger = logging.getLogger("auto-dialer.listing_records")

RECORD_KINDS: dict[str, str] = {
    "building": "건축물대장",
    "registry": "등기부등본",
    "land": "토지대장",
    "land_use": "토지이용계획",
}

DOC_EXTENSIONS = {".pdf", ".jpg", ".jpeg", ".png", ".txt", ".md"}
DOC_MIME = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
}
MAX_DOC_BYTES = int(getattr(config, "LISTING_RECORD_MAX_BYTES", 20 * 1024 * 1024))
MAX_DOCS_PER_KIND = 6
MAX_TEXT_CHARS = 200_000
MAX_PDF_PAGES = 20

SAFE_RECORD_NAME = re.compile(r"^[가-힣A-Za-z0-9][가-힣A-Za-z0-9_.()\[\] -]{0,99}$")

# 공적장부 요약에서 쓰는 항목(종류 → 키 순서). 화면·API 는 이 키만 주고받는다.
RECORD_FIELDS: dict[str, tuple[str, ...]] = {
    "building": (
        "main_use",
        "total_floors",
        "approval_date",
        "exclusive_area",
        "common_area",
        "parking",
        "elevator",
        "illegal_building",
        "address",
        "note",
    ),
    "registry": ("owner", "mortgage", "seizure", "read_date", "address", "note"),
    "land": ("jimok", "area", "official_price", "address", "note"),
    "land_use": ("zone", "district", "note"),
}

FIELD_LABELS: dict[str, str] = {
    "main_use": "주용도",
    "total_floors": "총층수",
    "approval_date": "사용승인일",
    "exclusive_area": "전용면적",
    "common_area": "공용면적",
    "parking": "주차",
    "elevator": "승강기",
    "illegal_building": "위반건축물",
    "address": "소재지",
    "owner": "소유자",
    "mortgage": "근저당",
    "seizure": "압류·가압류",
    "read_date": "열람일",
    "jimok": "지목",
    "area": "토지면적",
    "official_price": "공시지가",
    "zone": "용도지역",
    "district": "지구·구역",
    "note": "특이사항",
}


# --------------------------------------------------------------------------
# 보관
# --------------------------------------------------------------------------
def records_dir(listing_id: int) -> Path:
    return listing_photos.listing_dir(listing_id) / "records"


def kind_dir(listing_id: int, kind: str) -> Path:
    return records_dir(listing_id) / kind


def _url(listing_id: int, kind: str, name: str) -> str:
    from urllib.parse import quote

    return f"/api/listings/{int(listing_id)}/records/{kind}/{quote(name)}"


def _doc_item(listing_id: int, kind: str, path: Path) -> dict:
    stat = path.stat()
    return {
        "name": path.name,
        "kind": kind,
        "kind_label": RECORD_KINDS.get(kind, kind),
        "url": _url(listing_id, kind, path.name),
        "size": stat.st_size,
        "uploaded_at": __import__("time").strftime("%Y-%m-%dT%H:%M:%S", __import__("time").localtime(stat.st_mtime)),
    }


def list_documents(listing_id: int) -> dict[str, list[dict]]:
    """종류별 공적장부 문서 목록. 폴더가 없으면 빈 목록."""
    result: dict[str, list[dict]] = {kind: [] for kind in RECORD_KINDS}
    root = records_dir(listing_id)
    if not root.is_dir():
        return result
    for kind in RECORD_KINDS:
        folder = root / kind
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if path.is_file() and path.suffix.lower() in DOC_EXTENSIONS:
                try:
                    result[kind].append(_doc_item(listing_id, kind, path))
                except OSError:
                    continue
    return result


def document_count(listing_id: int) -> int:
    return sum(len(items) for items in list_documents(listing_id).values())


def safe_name(kind: str, filename: str) -> str:
    """저장할 파일 이름(한글 유지, 경로 문자 제거). 확장자는 원본을 살린다."""
    base = Path(filename or "").name.strip()
    suffix = Path(base).suffix.lower()
    if suffix not in DOC_EXTENSIONS:
        suffix = ".pdf" if "pdf" in (filename or "").lower() else ".txt"
    stem = base[: -len(Path(base).suffix)] if Path(base).suffix else base
    stem = re.sub(r"[^가-힣A-Za-z0-9_.()\[\] -]", "_", stem).strip(" ._")[:60]
    if not stem:
        stem = {"building": "건축물대장", "registry": "등기부등본", "land": "토지대장", "land_use": "토지이용계획"}.get(
            kind, "문서"
        )
    return f"{stem}{suffix}"


def save_document(listing_id: int, kind: str, filename: str, content_type: str, data: bytes) -> dict:
    """공적장부 문서 한 건 저장(같은 이름이면 뒤에 번호를 붙여 덮어쓰지 않는다)."""
    if kind not in RECORD_KINDS:
        raise ValueError("공적장부 종류는 building · registry · land · land_use 중 하나입니다.")
    if len(data) > MAX_DOC_BYTES:
        raise ValueError(f"문서 한 건은 {MAX_DOC_BYTES // (1024 * 1024)}MB 까지 올릴 수 있습니다.")
    folder = kind_dir(listing_id, kind)
    folder.mkdir(parents=True, exist_ok=True)
    if len([p for p in folder.iterdir() if p.is_file()]) >= MAX_DOCS_PER_KIND:
        raise ValueError(f"{RECORD_KINDS[kind]} 문서는 {MAX_DOCS_PER_KIND}건까지 보관할 수 있습니다.")
    name = safe_name(kind, filename)
    path = folder / name
    counter = 2
    while path.exists():
        stem = Path(name).stem
        path = folder / f"{stem}-{counter}{Path(name).suffix}"
        counter += 1
    path.write_bytes(data)
    return _doc_item(listing_id, kind, path)


def safe_doc_path(listing_id: int, kind: str, name: str) -> Optional[Path]:
    if kind not in RECORD_KINDS:
        return None
    cleaned = (name or "").strip()
    if not SAFE_RECORD_NAME.match(cleaned):
        return None
    folder = kind_dir(listing_id, kind).resolve()
    path = (folder / cleaned).resolve()
    if folder not in path.parents:
        return None
    if path.suffix.lower() not in DOC_EXTENSIONS:
        return None
    return path


def delete_document(listing_id: int, kind: str, name: str) -> bool:
    path = safe_doc_path(listing_id, kind, name)
    if path is None or not path.is_file():
        return False
    try:
        path.unlink()
    except OSError as exc:  # noqa: BLE001
        logger.warning("공적장부 문서 삭제 실패: %s (%s)", path, exc)
        return False
    return True


# --------------------------------------------------------------------------
# 글자 뽑기
# --------------------------------------------------------------------------
def text_from_pdf(data: bytes) -> tuple[str, list[str]]:
    """PDF → 글자. pypdf 가 없으면 빈 문자열과 안내를 돌려준다(예외는 던지지 않는다)."""
    try:
        from pypdf import PdfReader  # type: ignore
    except ImportError:  # pragma: no cover - 서버에 pypdf 가 없을 때
        return "", ["서버에 PDF 글자 추출 도구(pypdf)가 없습니다. 페이지 텍스트를 붙여넣어 주세요."]
    try:
        reader = PdfReader(io.BytesIO(data))
        chunks: list[str] = []
        for page in reader.pages[:MAX_PDF_PAGES]:
            try:
                chunks.append(page.extract_text() or "")
            except Exception:  # noqa: BLE001 - 페이지 하나가 깨져도 나머지는 읽는다
                continue
        text = "\n".join(chunks).strip()
        if not text:
            return "", ["PDF에서 글자를 찾지 못했습니다(스캔 이미지 PDF일 수 있습니다). 페이지 텍스트를 붙여넣어 주세요."]
        return text[:MAX_TEXT_CHARS], []
    except Exception as exc:  # noqa: BLE001
        logger.info("PDF 글자 추출 실패: %s", exc)
        return "", ["PDF를 읽지 못했습니다. 페이지 텍스트를 붙여넣어 주세요."]


def text_from_bytes(filename: str, content_type: str, data: bytes) -> tuple[str, list[str]]:
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".pdf" or (content_type or "").startswith("application/pdf"):
        return text_from_pdf(data)
    if suffix in (".txt", ".md") or (content_type or "").startswith("text/"):
        for encoding in ("utf-8", "cp949", "euc-kr"):
            try:
                return data.decode(encoding)[:MAX_TEXT_CHARS], []
            except UnicodeDecodeError:
                continue
        return "", ["텍스트 파일의 글자 인코딩을 알 수 없습니다(UTF-8 로 저장해 주세요)."]
    if suffix in (".jpg", ".jpeg", ".png"):
        return "", ["이미지 문서는 자동으로 글자를 읽지 않습니다. 문서는 보관되니, 요약 값은 직접 입력하거나 텍스트로 붙여넣어 주세요."]
    return "", ["지원하지 않는 문서 형식입니다(PDF · TXT · 이미지)."]


# --------------------------------------------------------------------------
# 파싱
# --------------------------------------------------------------------------
def normalize_text(text: str) -> str:
    cleaned = (text or "").replace("\u00a0", " ").replace("\u3000", " ")
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    return cleaned.strip()[:MAX_TEXT_CHARS]


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "")).strip(" :：|·-—").strip()


def take(text: str, patterns: list[str], limit: int = 40) -> str:
    """여러 정규식 중 처음 걸린 값을 돌려준다(각 정규식의 1번 그룹)."""
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            value = _clean(match.group(1))
            if value:
                return value[:limit]
    return ""


DATE_PATTERNS = [
    r"(?:사용\s*승인\s*일?\s*자?|사용승인일자|승인일자)\s*[:：]?\s*([0-9]{4}\s*[.\-/년]\s*[0-9]{1,2}\s*[.\-/월]\s*[0-9]{1,2}\s*일?)",
    r"(?:열람\s*일?\s*자?)\s*[:：]?\s*([0-9]{4}\s*[.\-/년]\s*[0-9]{1,2}\s*[.\-/월]\s*[0-9]{1,2}\s*일?)",
]


def to_date(text: str) -> str:
    """'2024. 03. 05' · '2024년 3월 5일' → '2024-03-05'."""
    numbers = re.findall(r"[0-9]{1,4}", text or "")
    if len(numbers) < 3:
        return _clean(text)[:20]
    year, month, day = numbers[0], numbers[1], numbers[2]
    if len(year) == 2:
        year = "20" + year
    return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"


def to_number(text: str) -> Optional[float]:
    """'1,234.56㎡' → 1234.56."""
    cleaned = (text or "").replace(",", "")
    match = re.search(r"[0-9]+(?:\.[0-9]+)?", cleaned)
    if not match:
        return None
    try:
        return float(match.group(0))
    except ValueError:
        return None


def detect_kind(text: str) -> str:
    """문서 글자만 보고 공적장부 4종 중 무엇인지 고른다(가장 많이 걸린 쪽)."""
    scores = {
        "building": len(re.findall(r"건축물\s*대장|건축물현황|표제부|주용도|사용승인", text)),
        "registry": len(re.findall(r"등기사항|등기부|부동산등기|근저당|채권최고액|소유권이전", text)),
        "land": len(re.findall(r"토지\s*대장|지\s*목|공시지가|토지면적", text)),
        "land_use": len(re.findall(r"토지이용\s*계획|용도지역|지구단위|토지이음", text)),
    }
    best = max(scores, key=lambda key: scores[key])
    return best if scores[best] > 0 else ""


def parse_building(text: str) -> dict:
    data = {
        "main_use": take(text, [r"주\s*용\s*도\s*[:：]?\s*([^\n|]{1,30})"], 30),
        "total_floors": take(
            text,
            [
                r"총\s*층\s*수\s*[:：]?\s*([^\n|]{1,20})",
                r"지상\s*층수\s*[:：]?\s*([0-9]{1,3})\s*층",
            ],
            20,
        ),
        "approval_date": to_date(take(text, DATE_PATTERNS)),
        "exclusive_area": take(text, [r"전용\s*면적\s*[:：]?\s*([0-9][0-9,.]*\s*(?:㎡|m2|제곱미터)?)"], 30),
        "common_area": take(text, [r"(?:공용|공통)\s*면적\s*[:：]?\s*([0-9][0-9,.]*\s*(?:㎡|m2|제곱미터)?)"], 30),
        "parking": take(text, [r"주\s*차\s*(?:대수|가능|장수)\s*[:：]?\s*([^\n|]{1,20})", r"주차\s*대수\s*([0-9]{1,3})"], 20),
        "elevator": take(text, [r"승\s*강\s*기?\s*(?:수|유무)?\s*[:：]?\s*([^\n|]{1,20})"], 20),
        "illegal_building": take(
            text, [r"위반\s*건축물\s*(?:여부)?\s*[:：]?\s*([^\n|]{1,20})"], 20
        ),
        "address": take(text, [r"(?:소\s*재\s*지|대지\s*위치|건물\s*주소)\s*[:：]?\s*([^\n|]{5,80})"], 80),
        "note": "",
    }
    return data


def parse_registry(text: str) -> dict:
    owner = take(text, [r"(?:소\s*유\s*자)\s*[:：]?\s*([^\n|]{1,30})"], 30)
    mortgage = take(
        text,
        [
            r"채권\s*최고액\s*[:：]?\s*([^\n|]{1,40})",
            r"근저당권\s*(?:설정)?\s*[:：]?\s*([^\n|]{1,40})",
            r"근저당\s*[:：]?\s*([^\n|]{1,40})",
        ],
        60,
    )
    seizure_parts: list[str] = []
    for word in ("가압류", "압류", "가처분", "경매개시결정"):
        if word in text:
            seizure_parts.append(word)
    if not seizure_parts and "압류" not in text and "가압류" not in text:
        seizure = take(text, [r"(?:압류|가압류)\s*[:：]?\s*(없음[^\n|]{0,10})"], 20)
        if not seizure:
            seizure = ""
    else:
        seizure = " · ".join(seizure_parts)
    if mortgage and "없" in mortgage:
        mortgage = "없음"
    return {
        "owner": owner,
        "mortgage": mortgage,
        "seizure": seizure,
        "read_date": to_date(take(text, [DATE_PATTERNS[1]])),
        "address": take(text, [r"(?:소\s*재\s*지|등기\s*목적\s*부동산)\s*[:：]?\s*([^\n|]{5,80})"], 80),
        "note": "",
    }


def parse_land(text: str) -> dict:
    return {
        "jimok": take(text, [r"지\s*목\s*[:：]?\s*([^\n|]{1,20})"], 20),
        "area": take(text, [r"(?:토지\s*)?면적\s*[:：]?\s*([0-9][0-9,.]*\s*(?:㎡|m2|제곱미터)?)"], 30),
        "official_price": take(
            text,
            [
                r"(?:개별\s*)?공시\s*지가\s*[:：]?\s*([0-9,.]+\s*(?:원)?)",
                r"공시지가\s*([0-9,]{4,})",
            ],
            30,
        ),
        "address": take(text, [r"(?:소\s*재\s*지|대지\s*위치)\s*[:：]?\s*([^\n|]{5,80})"], 80),
        "note": "",
    }


def parse_land_use(text: str) -> dict:
    return {
        "zone": take(text, [r"용도\s*지역\s*[:：]?\s*([^\n|]{1,40})"], 40),
        "district": take(text, [r"(?:지구|구역)\s*[:：]?\s*([^\n|]{1,60})"], 60),
        "note": take(text, [r"특이\s*사항\s*[:：]?\s*([^\n|]{1,80})"], 80),
    }


PARSERS = {
    "building": parse_building,
    "registry": parse_registry,
    "land": parse_land,
    "land_use": parse_land_use,
}


def apply_to_listing(records: dict) -> dict:
    """공적장부 값 → 매물 기본 정보 칸(면적·층수·사용승인일·주차·위반건축물 등)."""
    fields: dict = {}
    building = records.get("building") or {}
    if building.get("total_floors"):
        match = re.search(r"[0-9]{1,3}", building["total_floors"])
        if match:
            fields["total_floors"] = match.group(0)
    if building.get("approval_date"):
        fields["approval_date"] = building["approval_date"]
    exclusive = to_number(building.get("exclusive_area", ""))
    common = to_number(building.get("common_area", ""))
    if exclusive:
        fields["exclusive_area"] = exclusive
        if common:
            fields["supply_area"] = round(exclusive + common, 2)
    if building.get("parking"):
        fields["parking"] = building["parking"][:40]
    if building.get("elevator"):
        value = building["elevator"]
        fields["elevator"] = "없음" if re.search(r"0\s*대|없", value) else "있음"
    if building.get("illegal_building"):
        value = building["illegal_building"]
        if re.search(r"해당\s*없|없음|아니", value):
            fields["is_illegal_building"] = "no"
        elif re.search(r"해당|위반", value):
            fields["is_illegal_building"] = "yes"
    address = building.get("address") or records.get("registry", {}).get("address") or records.get("land", {}).get("address")
    if address:
        fields["address"] = address[:200]
    return fields


def parse_document(text: str, kind: str = "") -> dict:
    """글자 → 공적장부 요약. `kind` 가 비어 있으면 문서 종류를 스스로 판별한다."""
    normalized = normalize_text(text)
    if not normalized:
        return {
            "ok": False,
            "kind": kind,
            "records": {},
            "fields": {},
            "warnings": ["읽을 글자가 없습니다. 문서를 올리거나 페이지 텍스트를 붙여넣어 주세요."],
        }
    detected = kind if kind in RECORD_KINDS else detect_kind(normalized)
    warnings: list[str] = []
    if not detected:
        detected = "building"
        warnings.append("문서 종류를 알아내지 못해 건축물대장 기준으로 읽었습니다. 종류를 직접 골라 주세요.")
    record = PARSERS[detected](normalized)
    filled = {key: value for key, value in record.items() if value}
    if not filled:
        warnings.append(f"{RECORD_KINDS[detected]}에서 항목을 찾지 못했습니다. 문서 형식을 확인해 주세요.")
    fields = apply_to_listing({detected: record})
    return {
        "ok": bool(filled),
        "kind": detected,
        "kind_label": RECORD_KINDS[detected],
        "records": {detected: record},
        "fields": fields,
        "warnings": warnings,
        "text_length": len(normalized),
        "preview": normalized[:400],
    }


def empty_public_records() -> dict:
    return {kind: {key: "" for key in keys} for kind, keys in RECORD_FIELDS.items()}


def merge_public_records(current: Optional[dict], incoming: Optional[dict] = None) -> dict:
    """기존 요약에 새 값을 겹쳐 넣는다(빈 값으로 덮어쓰지 않는다)."""
    merged = empty_public_records()
    for source in (current or {}, incoming or {}):
        if not isinstance(source, dict):
            continue
        for kind, keys in RECORD_FIELDS.items():
            values = source.get(kind)
            if not isinstance(values, dict):
                continue
            for key in keys:
                if key in values and values[key] not in (None, ""):
                    merged[kind][key] = str(values[key])[:200]
    return merged
