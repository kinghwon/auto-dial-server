"""매물장(매물 CRUD·표시광고 점검·사진·공적장부·홍보 문구) 서버 테스트.

실행:  cd projects/auto-dial-server-repo && .venv/bin/python -m pytest tests/test_listings.py -v
"""
from __future__ import annotations

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import config, db
from app.main import app

PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082"
)

BUILDING_TEXT = """건축물대장
소재지 서울특별시 성동구 사근동길 49
주용도 제2종근린생활시설
총 층수 5층
사용승인일자 2015. 03. 02
전용면적 39.60 ㎡
공용면적 12.70 ㎡
주차대수 1
승강기수 1
위반건축물 여부 해당없음
"""

REGISTRY_TEXT = """등기사항전부증명서
소재지 서울특별시 성동구 사근동길 49
소유자 김형원
채권최고액 1억 2,000만원
열람일자 2026. 12. 10.
"""

LAND_TEXT = """토지대장
소재지 서울특별시 성동구 사근동길 49
지목 대
면적 182.4 ㎡
개별공시지가 5,120,000원
"""

LAND_USE_TEXT = """토지이용계획확인서
용도지역 제2종일반주거지역
지구 지구단위계획구역
"""


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    """매 테스트마다 빈 DB·빈 미디어 폴더를 쓴다(실데이터·실서버 접근 없음)."""
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "MEDIA_DIR", tmp_path / "media")
    monkeypatch.setattr(config, "LISTING_PHOTO_DIR", tmp_path / "media" / "listings")
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(config, "GMAIL_OTP_ENABLED", False)
    monkeypatch.setattr(config, "API_KEY", "")
    # 테스트가 실제 인터넷(지오코딩)에 나가지 않도록 끈다.
    monkeypatch.setattr(config, "LISTING_GEOCODE_ENABLED", False)
    db.init_db()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def make_listing(client: TestClient, **overrides) -> dict:
    payload = {
        "title": "",
        "listing_type": "투룸",
        "trade_type": "월세",
        "address": "서울특별시 성동구 사근동길 49",
        "dong_ho": "103동 701호",
        "floor": "3",
        "total_floors": "5",
        "exclusive_area": 39.6,
        "supply_area": 52.3,
        "deposit": 1000,
        "monthly_rent": 50,
        "mgmt_fee": 8,
        "mgmt_is_fixed": True,
        "mgmt_items": [{"name": "청소비", "amount": 3}],
        "rooms": 2,
        "bathrooms": 1,
        "direction": "남향",
        "direction_basis": "거실",
        "approval_date": "2015-03-02",
        "parking": "1대",
        "elevator": "있음",
        "move_in_date": "즉시입주",
        "is_illegal_building": "no",
        "options": ["에어컨", "세탁기"],
        "description": "",
        "memo": "비번 1234",
    }
    payload.update(overrides)
    response = client.post("/api/listings", json=payload)
    assert response.status_code == 200, response.text
    return response.json()["listing"]


# --------------------------------------------------------------------------
# 기본 CRUD
# --------------------------------------------------------------------------
def test_empty_list_starts_clean(client: TestClient):
    response = client.get("/api/listings")
    assert response.status_code == 200
    assert response.json() == {"listings": [], "count": 0, "total": 0}


def test_create_listing_fills_title_and_check(client: TestClient):
    data = client.post(
        "/api/listings",
        json={
            "address": "서울 성동구 사근동길 49",
            "listing_type": "투룸",
            "trade_type": "월세",
            "deposit": 1000,
            "monthly_rent": 50,
        },
    )
    assert data.status_code == 200
    body = data.json()
    listing = body["listing"]
    assert listing["id"] >= 1
    assert "사근동길 49" in listing["title"]
    assert listing["price_text"] == "1,000만원 / 월세 50만원"
    # 전용면적·관리비·방향이 비어 있으므로 필수 누락(error)이 잡힌다.
    assert body["check"]["errors"] >= 1
    keys = {item["key"] for item in body["check"]["items"] if item["status"] == "error"}
    assert {"exclusive_area", "direction", "direction_basis"} <= keys


def test_full_listing_passes_ad_check(client: TestClient):
    listing = make_listing(
        client,
        description=(
            "한양대역 도보 5분 남향 투룸입니다. "
            "미래공인중개사사무소 등록번호 제11200-2026-00094호 010-8899-2164"
        ),
    )
    check = client.get(f"/api/listings/{listing['id']}/ad-check").json()
    assert check["errors"] == 0, check
    assert check["ok"] is True


def test_get_update_delete(client: TestClient):
    listing = make_listing(client)
    listing_id = listing["id"]

    fetched = client.get(f"/api/listings/{listing_id}")
    assert fetched.status_code == 200
    assert fetched.json()["listing"]["memo"] == "비번 1234"

    updated = client.put(f"/api/listings/{listing_id}", json={"monthly_rent": 45})
    assert updated.status_code == 200
    body = updated.json()["listing"]
    assert body["monthly_rent"] == 45
    # 보내지 않은 값은 그대로 남는다.
    assert body["deposit"] == 1000
    assert body["mgmt_items"][0]["name"] == "청소비"

    deleted = client.delete(f"/api/listings/{listing_id}")
    assert deleted.status_code == 200
    assert client.get(f"/api/listings/{listing_id}").status_code == 404


def test_search_and_filters(client: TestClient):
    make_listing(client, address="서울 성동구 사근동길 49", listing_type="투룸")
    make_listing(client, address="서울 성동구 행당동 100", listing_type="원룸", trade_type="전세")
    assert client.get("/api/listings?q=사근동").json()["total"] == 1
    assert client.get("/api/listings?q=행당").json()["total"] == 1
    assert client.get("/api/listings?listing_type=원룸").json()["total"] == 1
    assert client.get("/api/listings?trade_type=전세").json()["total"] == 1
    # 목록에는 점검 배지용 건수가 함께 온다.
    item = client.get("/api/listings").json()["listings"][0]
    assert "check_errors" in item and "check_summary" in item


def test_validation_rules(client: TestClient):
    too_long = client.post("/api/listings", json={"description": "가" * 1001})
    assert too_long.status_code == 422
    bad_trade = client.post("/api/listings", json={"trade_type": "반전세"})
    assert bad_trade.status_code == 422
    bad_illegal = client.post("/api/listings", json={"is_illegal_building": "maybe"})
    assert bad_illegal.status_code == 422
    negative = client.post("/api/listings", json={"deposit": -5})
    assert negative.status_code == 422


def test_mgmt_fee_over_100k_requires_items(client: TestClient):
    listing = make_listing(
        client,
        mgmt_fee=15,
        mgmt_items=[],
        description="미래공인중개사사무소 제11200-2026-00094호 010-8899-2164",
    )
    check = client.get(f"/api/listings/{listing['id']}/ad-check").json()
    keys = {item["key"] for item in check["items"] if item["status"] == "error"}
    assert "mgmt_items" in keys

    fixed = make_listing(
        client,
        mgmt_fee=15,
        mgmt_items=[{"name": "청소비", "amount": 5}, {"name": "수도", "amount": 10}],
        description="미래공인중개사사무소 제11200-2026-00094호 010-8899-2164",
    )
    check2 = client.get(f"/api/listings/{fixed['id']}/ad-check").json()
    assert "mgmt_items" not in {item["key"] for item in check2["items"] if item["status"] == "error"}


def test_draft_ad_check_does_not_create_listing(client: TestClient):
    response = client.post("/api/listings/ad-check", json={"address": "서울 성동구 사근동길 49"})
    assert response.status_code == 200
    assert response.json()["draft"] is True
    assert client.get("/api/listings").json()["total"] == 0


def test_meta_and_page(client: TestClient):
    meta = client.get("/api/listings/meta")
    assert meta.status_code == 200
    assert meta.json()["office"]["name"] == "미래공인중개사사무소"
    page = client.get("/listings")
    assert page.status_code == 200
    assert "미래부동산 매물장" in page.text
    assert "공적장부 4종" in page.text
    assert "__OFFICE_NAME__" not in page.text


def test_page_javascript_is_valid(client: TestClient):
    """페이지 스크립트가 문법 오류로 통째로 죽지 않는지 확인한다(실제로 겪은 문제)."""
    import re

    esprima = pytest.importorskip("esprima")
    html = client.get("/listings").text
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    assert scripts
    for script in scripts:
        esprima.parseScript(script)


def test_cors_for_extension_origin(client: TestClient):
    response = client.get("/api/listings", headers={"Origin": "chrome-extension://abcdefgh"})
    assert response.headers.get("access-control-allow-origin") == "*"


def test_existing_tables_untouched(client: TestClient):
    """매물 테이블을 더해도 자동 발신 DB 의 기존 테이블·설정은 그대로다."""
    conn = db.connect()
    try:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"devices", "schedules", "tasks", "sms_inbox", "settings", "listings"} <= names
        assert db.get_settings(conn)["poll_interval_sec"] == "5"
    finally:
        conn.close()


# --------------------------------------------------------------------------
# 매물 사진
# --------------------------------------------------------------------------
def test_photo_upload_list_serve_delete(client: TestClient):
    listing = make_listing(client)
    listing_id = listing["id"]

    response = client.post(
        f"/api/listings/{listing_id}/photos",
        files=[
            ("files", ("거실.png", PNG_1PX, "image/png")),
            ("files", ("주방.jpg", PNG_1PX, "image/jpeg")),
        ],
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["added"] == 2
    assert len(body["photos"]) == 2
    name = body["photos"][0]["name"]

    served = client.get(f"/api/listings/{listing_id}/photos/{name}")
    assert served.status_code == 200
    assert served.headers["content-type"].startswith("image/")
    assert served.content == PNG_1PX

    detail = client.get(f"/api/listings/{listing_id}").json()["listing"]
    assert detail["photo_count"] == 2
    assert detail["photos"][0]["url"].startswith(f"/api/listings/{listing_id}/photos/")

    removed = client.delete(f"/api/listings/{listing_id}/photos/{name}")
    assert removed.status_code == 200
    assert removed.json()["count"] == 1
    assert client.get(f"/api/listings/{listing_id}/photos/{name}").status_code == 404


def test_photo_rejects_non_image_and_path_tricks(client: TestClient):
    listing = make_listing(client)
    listing_id = listing["id"]
    bad = client.post(
        f"/api/listings/{listing_id}/photos",
        files=[("files", ("note.txt", b"hello", "text/plain"))],
    )
    assert bad.status_code == 200
    assert bad.json()["added"] == 0
    assert bad.json()["skipped"][0]["name"] == "note.txt"

    blocked = client.get(f"/api/listings/{listing_id}/photos/..%2F..%2Ftest.db")
    assert blocked.status_code == 404


def test_photo_limit(client: TestClient, monkeypatch):
    monkeypatch.setattr(config, "LISTING_MAX_PHOTOS", 1)
    listing = make_listing(client)
    listing_id = listing["id"]
    assert client.post(
        f"/api/listings/{listing_id}/photos",
        files=[("files", ("a.png", PNG_1PX, "image/png"))],
    ).json()["added"] == 1
    too_many = client.post(
        f"/api/listings/{listing_id}/photos",
        files=[("files", ("b.png", PNG_1PX, "image/png"))],
    )
    assert too_many.status_code == 409


def test_delete_listing_removes_photo_folder(client: TestClient):
    listing = make_listing(client)
    listing_id = listing["id"]
    client.post(
        f"/api/listings/{listing_id}/photos",
        files=[("files", ("a.png", PNG_1PX, "image/png"))],
    )
    folder = config.LISTING_PHOTO_DIR / str(listing_id)
    assert folder.is_dir()
    client.delete(f"/api/listings/{listing_id}")
    assert not folder.exists()


# --------------------------------------------------------------------------
# 공적장부 4종
# --------------------------------------------------------------------------
@pytest.mark.parametrize(
    "text,kind,expected",
    [
        (BUILDING_TEXT, "building", {"main_use": "제2종근린생활시설", "total_floors": "5층", "approval_date": "2015-03-02"}),
        (REGISTRY_TEXT, "registry", {"owner": "김형원", "read_date": "2026-12-10"}),
        (LAND_TEXT, "land", {"jimok": "대", "area": "182.4 ㎡"}),
        (LAND_USE_TEXT, "land_use", {"zone": "제2종일반주거지역", "district": "지구단위계획구역"}),
    ],
)
def test_parse_record_by_text(client: TestClient, text, kind, expected):
    response = client.post("/api/listings/parse-record", json={"text": text})
    assert response.status_code == 200
    body = response.json()
    assert body["kind"] == kind
    for key, value in expected.items():
        assert body["records"][kind][key] == value, body["records"][kind]


def test_parse_record_fills_listing_and_summary(client: TestClient):
    listing = client.post("/api/listings", json={"address": "서울특별시 성동구 사근동길 49"}).json()["listing"]
    listing_id = listing["id"]
    body = client.post(
        "/api/listings/parse-record",
        json={"text": BUILDING_TEXT, "listing_id": listing_id},
    ).json()
    assert body["kind"] == "building"
    applied = set(body["applied"])
    assert {"total_floors", "approval_date", "exclusive_area", "supply_area", "parking"} <= applied

    detail = client.get(f"/api/listings/{listing_id}").json()["listing"]
    assert detail["total_floors"] == "5"
    assert detail["approval_date"] == "2015-03-02"
    assert detail["exclusive_area"] == pytest.approx(39.6)
    assert detail["supply_area"] == pytest.approx(52.3)
    assert detail["is_illegal_building"] == "no"
    assert detail["public_records"]["building"]["main_use"] == "제2종근린생활시설"


def test_parse_record_does_not_overwrite_typed_values(client: TestClient):
    listing = make_listing(client, floor="9", total_floors="12")
    body = client.post(
        "/api/listings/parse-record",
        json={"text": BUILDING_TEXT, "listing_id": listing["id"]},
    ).json()
    assert "total_floors" not in body["applied"]
    detail = client.get(f"/api/listings/{listing['id']}").json()["listing"]
    assert detail["total_floors"] == "12"


def test_record_document_upload_list_serve_delete(client: TestClient):
    listing = make_listing(client)
    listing_id = listing["id"]
    response = client.post(
        f"/api/listings/{listing_id}/records",
        files={"file": ("등기부등본.txt", REGISTRY_TEXT.encode("utf-8"), "text/plain")},
        data={"kind": "registry"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["document"]["kind"] == "registry"
    assert body["documents"]["registry"][0]["name"] == "등기부등본.txt"
    assert body["listing"]["public_records"]["registry"]["owner"] == "김형원"

    listing_state = client.get(f"/api/listings/{listing_id}/records")
    assert listing_state.status_code == 200
    assert listing_state.json()["count"] == 1
    assert listing_state.json()["kinds"]["registry"] == "등기부등본"

    url = body["document"]["url"]
    served = client.get(url)
    assert served.status_code == 200
    assert "김형원" in served.content.decode("utf-8")

    deleted = client.delete(url)
    assert deleted.status_code == 200
    assert client.get(url).status_code == 404


def test_record_upload_parses_pdf_text(client: TestClient):
    """pypdf 가 있으면 PDF 글자도 읽는다(없는 환경에서는 텍스트 안내로 대체)."""
    try:
        from pypdf import PdfWriter  # noqa: F401
    except ImportError:  # pragma: no cover
        pytest.skip("pypdf 없음")
    from pypdf import PdfWriter
    import io

    # 글자가 들어간 최소 PDF 대신, pypdf 로 빈 페이지를 만들어 '글자 없음' 경로를 확인한다.
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    listing = make_listing(client)
    response = client.post(
        f"/api/listings/{listing['id']}/records",
        files={"file": ("건축물대장.pdf", buffer.getvalue(), "application/pdf")},
        data={"kind": "building"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["document"]["name"] == "건축물대장.pdf"
    assert any("글자를 찾지 못" in warning for warning in body["warnings"])


def test_record_upload_rejects_unknown_kind_and_bad_name(client: TestClient):
    listing = make_listing(client)
    bad_kind = client.post(
        f"/api/listings/{listing['id']}/records",
        files={"file": ("x.txt", b"hello", "text/plain")},
        data={"kind": "hacked"},
    )
    assert bad_kind.status_code == 422
    assert "공적장부 종류" in bad_kind.json()["detail"]

    served = client.get(f"/api/listings/{listing['id']}/records/building/..%2F..%2Ftest.db")
    assert served.status_code == 404


def test_public_records_saved_through_listing_update(client: TestClient):
    listing = make_listing(client)
    body = client.put(
        f"/api/listings/{listing['id']}",
        json={"public_records": {"land": {"jimok": "대", "area": "182.4 ㎡"}}},
    ).json()["listing"]
    assert body["public_records"]["land"]["jimok"] == "대"
    # 다른 종류는 빈 값으로 채워져 있다(빈 값으로 덮어쓰지 않는다).
    again = client.put(
        f"/api/listings/{listing['id']}",
        json={"public_records": {"land": {"official_price": "5,120,000원"}}},
    ).json()["listing"]
    assert again["public_records"]["land"]["jimok"] == "대"
    assert again["public_records"]["land"]["official_price"] == "5,120,000원"


# --------------------------------------------------------------------------
# 주소 기반 홍보 문구
# --------------------------------------------------------------------------
def test_generate_ad_uses_address_landmarks(client: TestClient):
    response = client.post(
        "/api/listings/generate-ad",
        json={
            "address": "서울특별시 성동구 사근동길 49",
            "listing_type": "투룸",
            "trade_type": "월세",
            "deposit": 1000,
            "monthly_rent": 50,
            "exclusive_area": 39.6,
            "floor": "3",
            "total_floors": "5",
            "direction": "남향",
            "direction_basis": "거실",
            "mgmt_fee": 8,
            "options": ["에어컨"],
            "move_in_date": "즉시입주",
            "target": "대학생·직장인",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    text = body["text"]
    assert len(text) <= 1000
    assert body["length"] == len(text)
    for section in ("[제목]", "[교통·입지]", "[매물 정보]", "[추천 대상]", "[문의]"):
        assert section in text
    # 주소 키워드(사근동)로 좌표를 잡아 한양대역이 문구에 들어간다.
    assert "사근동길 49" in text
    assert "한양대역" in text
    assert "미래공인중개사사무소" in text and "010-8899-2164" in text
    assert "남향" in text and "39.6㎡" in text


def test_generate_ad_without_known_address_still_works(client: TestClient):
    body = client.post(
        "/api/listings/generate-ad",
        json={"address": "제주특별자치도 서귀포시 어딘가 1", "trade_type": "전세", "deposit": 5000},
    ).json()
    assert body["ok"] is True
    assert 0 < body["length"] <= 1000
    assert "[매물 정보]" in body["text"]
    assert body["geo"]["source"] == "none"


def test_generate_ad_respects_1000_char_limit(client: TestClient):
    long_options = [f"옵션{i}" for i in range(40)]
    body = client.post(
        "/api/listings/generate-ad",
        json={
            "address": "서울특별시 성동구 사근동길 49 " + "가" * 100,
            "listing_type": "쓰리룸",
            "trade_type": "월세",
            "deposit": 5000,
            "monthly_rent": 120,
            "exclusive_area": 84.9,
            "supply_area": 112.3,
            "floor": "12",
            "total_floors": "20",
            "direction": "남서향",
            "direction_basis": "주실",
            "mgmt_fee": 18,
            "mgmt_items": [{"name": f"비목{i}", "amount": 1} for i in range(12)],
            "options": long_options,
            "move_in_date": "협의",
            "parking": "2대",
        },
    ).json()
    assert len(body["text"]) <= 1000
    assert body["ok"] is True


def test_generate_ad_can_use_saved_listing(client: TestClient):
    listing = make_listing(client)
    body = client.post(
        "/api/listings/generate-ad",
        json={"listing_id": listing["id"], "target": "신혼부부"},
    ).json()
    assert body["ok"] is True
    assert "신혼부부" in body["text"]
    assert listing["address"] in body["text"]


def test_geocode_keyword_fallback_is_offline():
    """주소 키워드로 내장 좌표를 찾는 경로(네트워크 없이)."""
    from app import listing_ad

    point = listing_ad._keyword_point("서울특별시 성동구 사근동길 49")
    assert point is not None
    assert point[2].startswith("keyword:")
    landmarks = listing_ad.nearby_landmarks(point[0], point[1])
    stations = [item for item in landmarks if item["category"] == "station"]
    assert stations, "가까운 역이 하나는 잡혀야 한다"
    assert stations[0]["walk_min"] >= 1
    assert stations[0]["distance_m"] < 2000
