"""매물장(매물 CRUD·표시광고 점검·사진·공적장부·홍보 문구) 서버 테스트.

실행:  cd projects/auto-dial-server-repo && .venv/bin/python -m pytest tests/test_listings.py -v
"""
from __future__ import annotations

import json
import re
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from app import config, db, listing_lookup, listings_auth
from app.main import app

# 테스트 전용 비밀번호(실제 매물장 비밀번호가 아니다 — 테스트는 이 값을 스스로 정해 쓴다).
TEST_PASSWORD = "test-pass-2601"
TEST_PASSWORD_NEW = "test-pass-2602"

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
    """매 테스트마다 빈 DB·빈 미디어 폴더·빈 비밀번호 파일을 쓴다(실데이터·실서버 접근 없음)."""
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "MEDIA_DIR", tmp_path / "media")
    monkeypatch.setattr(config, "LISTING_PHOTO_DIR", tmp_path / "media" / "listings")
    monkeypatch.setattr(config, "LISTINGS_AUTH_PATH", tmp_path / "listings_auth.json")
    # 공공데이터 인증키는 테스트에서 늘 직접 넣고 뺀다(실서버 키를 건드리지 않는다).
    monkeypatch.setattr(config, "LISTINGS_DATA_GO_KR_KEY_PATH", tmp_path / "data_go_kr_key")
    monkeypatch.delenv("DATA_GO_KR_API_KEY", raising=False)
    listing_lookup.reset_caches()
    # 테스트에서는 PBKDF2 반복을 줄여 빠르게 돈다(실서버는 260,000회).
    monkeypatch.setattr(config, "LISTINGS_AUTH_ITERATIONS", 1000)
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(config, "GMAIL_OTP_ENABLED", False)
    monkeypatch.setattr(config, "API_KEY", "")
    # 테스트가 실제 인터넷(지오코딩)에 나가지 않도록 끈다.
    monkeypatch.setattr(config, "LISTING_GEOCODE_ENABLED", False)
    listings_auth.reset_runtime_state()
    db.init_db()
    listings_auth.set_password(TEST_PASSWORD)
    yield
    listings_auth.reset_runtime_state()


@pytest.fixture()
def client():
    """비밀번호로 로그인한 브라우저(세션 쿠키가 붙은 TestClient)."""
    with TestClient(app) as test_client:
        response = test_client.post("/api/listings/auth/login", json={"password": TEST_PASSWORD})
        assert response.status_code == 200, response.text
        yield test_client


@pytest.fixture()
def anon_client():
    """로그인하지 않은 브라우저/도구(잠금 확인용)."""
    with TestClient(app) as test_client:
        yield test_client


def login_header(password: str = TEST_PASSWORD) -> dict:
    """확장프로그램처럼 헤더로 비밀번호를 보내는 요청."""
    return {"X-Listings-Password": password}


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


# --------------------------------------------------------------------------
# 비밀번호 잠금 · 로그인 · 변경 · 텔레그램 초기화
# --------------------------------------------------------------------------
def _set_telegram(token: str = "bot-token", chat_id: str = "123456789") -> None:
    conn = db.connect()
    try:
        db.set_setting(conn, "telegram_bot_token", token)
        db.set_setting(conn, "telegram_chat_id", chat_id)
    finally:
        conn.close()


def _fake_telegram(monkeypatch, sent: dict, ok: bool = True, error=None) -> None:
    def fake_send(token, chat_id, text, timeout=10.0):
        sent["token"] = token
        sent["chat_id"] = chat_id
        sent["text"] = text
        return ok, error

    monkeypatch.setattr(listings_auth.telegram_client, "send_message", fake_send)


def test_auth_file_keeps_initial_password_as_hash(tmp_path, monkeypatch):
    """설정 파일이 없으면 처음 비밀번호의 '해시'로 만들고, 파일은 600 이다(평문 없음)."""
    path = tmp_path / "fresh-listings-auth.json"
    monkeypatch.setattr(config, "LISTINGS_AUTH_PATH", path)
    listings_auth.reset_runtime_state()

    data = listings_auth.load_config()

    assert data["password_hash"] == listings_auth.INITIAL_PASSWORD_HASH
    assert data["password_hash"].startswith("pbkdf2_sha256$")
    assert data["session_secret"]
    saved = path.read_text(encoding="utf-8")
    assert "pbkdf2_sha256$" in saved
    assert oct(path.stat().st_mode)[-3:] == "600"
    assert listings_auth.is_initial_password() is True


def test_api_is_locked_without_password(anon_client: TestClient):
    response = anon_client.get("/api/listings")
    assert response.status_code == 401
    assert "비밀번호" in response.json()["detail"]


def test_other_dashboard_apis_are_not_locked(anon_client: TestClient):
    """매물장만 잠근다 — 대시보드·기기·스케줄·앱 배포 API 는 그대로 열려 있어야 한다."""
    assert anon_client.get("/api/health").status_code == 200
    assert anon_client.get("/api/apps").status_code == 200
    from app.main import app as _app

    paths = {path for path in _app.openapi()["paths"] if path.startswith("/api/listings")}
    assert "/api/listings" in paths


def test_login_page_when_locked_and_listings_when_logged_in(anon_client: TestClient, client: TestClient):
    locked = anon_client.get("/listings")
    assert locked.status_code == 200
    assert 'id="pw"' in locked.text
    assert "비밀번호를 잊으셨나요" in locked.text

    opened = client.get("/listings")
    assert opened.status_code == 200
    assert "미래부동산 매물장" in opened.text
    assert "🔑 비밀번호 변경" in opened.text


def test_login_success_and_failure(anon_client: TestClient):
    wrong = anon_client.post("/api/listings/auth/login", json={"password": "wrong-password"})
    assert wrong.status_code == 401
    assert anon_client.get("/api/listings").status_code == 401

    right = anon_client.post("/api/listings/auth/login", json={"password": TEST_PASSWORD})
    assert right.status_code == 200
    body = right.json()
    assert body["ok"] is True and body["token"]
    cookie = right.headers.get("set-cookie", "")
    assert "listings_session=" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie.lower().replace("samesite=lax", "SameSite=lax")
    assert anon_client.get("/api/listings").status_code == 200


def test_password_header_authenticates(anon_client: TestClient):
    assert anon_client.get("/api/listings", headers=login_header()).status_code == 200
    assert anon_client.get("/api/listings", headers=login_header("nope")).status_code == 401


def test_bearer_token_authenticates(anon_client: TestClient):
    token = anon_client.post("/api/listings/auth/login", json={"password": TEST_PASSWORD}).json()["token"]
    with TestClient(app) as fresh:
        assert fresh.get("/api/listings").status_code == 401
        assert fresh.get("/api/listings", headers={"Authorization": f"Bearer {token}"}).status_code == 200
        assert fresh.get("/api/listings", headers={"Authorization": "Bearer v1.1.deadbeef"}).status_code == 401


def test_auth_status_reports_lock_and_telegram(anon_client: TestClient):
    body = anon_client.get("/api/listings/auth/status").json()
    assert body["locked"] is True
    assert body["authenticated"] is False
    assert body["telegram_configured"] is False
    assert body["initial_password"] is False  # 테스트는 처음 비밀번호를 바꿔 쓴다

    anon_client.post("/api/listings/auth/login", json={"password": TEST_PASSWORD})
    assert anon_client.get("/api/listings/auth/status").json()["authenticated"] is True


def test_change_password_flow(anon_client: TestClient):
    old_token = anon_client.post("/api/listings/auth/login", json={"password": TEST_PASSWORD}).json()["token"]

    wrong = anon_client.post(
        "/api/listings/auth/change-password",
        json={"current_password": "not-current", "new_password": TEST_PASSWORD_NEW},
    )
    assert wrong.status_code == 400
    short = anon_client.post(
        "/api/listings/auth/change-password",
        json={"current_password": TEST_PASSWORD, "new_password": "123"},
    )
    assert short.status_code == 422

    changed = anon_client.post(
        "/api/listings/auth/change-password",
        json={"current_password": TEST_PASSWORD, "new_password": TEST_PASSWORD_NEW},
    )
    assert changed.status_code == 200
    assert changed.json()["ok"] is True

    with TestClient(app) as fresh:
        # 비밀번호를 바꾸면 이전에 받은 토큰(다른 기기 세션)은 무효가 된다.
        assert fresh.get("/api/listings", headers={"Authorization": f"Bearer {old_token}"}).status_code == 401
        # 옛 비밀번호는 더 이상 통하지 않고, 새 비밀번호로는 들어간다.
        assert fresh.post("/api/listings/auth/login", json={"password": TEST_PASSWORD}).status_code == 401
        assert fresh.post("/api/listings/auth/login", json={"password": TEST_PASSWORD_NEW}).status_code == 200


def test_change_password_requires_login(anon_client: TestClient):
    response = anon_client.post(
        "/api/listings/auth/change-password",
        json={"current_password": TEST_PASSWORD, "new_password": TEST_PASSWORD_NEW},
    )
    assert response.status_code == 401


def test_logout_clears_cookie(anon_client: TestClient):
    anon_client.post("/api/listings/auth/login", json={"password": TEST_PASSWORD})
    assert anon_client.get("/api/listings").status_code == 200
    response = anon_client.post("/api/listings/auth/logout")
    assert response.status_code == 200
    assert anon_client.get("/api/listings").status_code == 401


def test_reset_request_without_telegram_gives_ssh_hint(anon_client: TestClient):
    body = anon_client.post("/api/listings/auth/reset/request").json()
    assert body["ok"] is False
    assert body["configured"] is False
    assert "systemctl restart auto-dial-server" in body["message"]
    assert "sudo rm -f" in body["message"]


def test_reset_code_sent_and_password_reset(anon_client: TestClient, monkeypatch):
    sent: dict = {}
    _fake_telegram(monkeypatch, sent)
    _set_telegram(chat_id="987654321")

    requested = anon_client.post("/api/listings/auth/reset/request")
    assert requested.status_code == 200
    body = requested.json()
    assert body["ok"] is True and body["configured"] is True
    assert body["expires_in"] == 300
    assert sent["chat_id"] == "987654321"
    code = re.search(r"인증번호: (\d{6})", sent["text"]).group(1)

    wrong_code = "000000" if code != "000000" else "111111"
    bad = anon_client.post(
        "/api/listings/auth/reset/confirm",
        json={"code": wrong_code, "new_password": TEST_PASSWORD_NEW},
    )
    assert bad.status_code == 400

    short = anon_client.post(
        "/api/listings/auth/reset/confirm",
        json={"code": code, "new_password": "123"},
    )
    assert short.status_code == 422

    done = anon_client.post(
        "/api/listings/auth/reset/confirm",
        json={"code": code, "new_password": TEST_PASSWORD_NEW},
    )
    assert done.status_code == 200
    assert done.json()["token"]

    with TestClient(app) as fresh:
        assert fresh.post("/api/listings/auth/login", json={"password": TEST_PASSWORD_NEW}).status_code == 200
        assert fresh.post("/api/listings/auth/login", json={"password": TEST_PASSWORD}).status_code == 401
    # 한 번 쓴 인증번호는 다시 쓸 수 없다.
    again = anon_client.post(
        "/api/listings/auth/reset/confirm",
        json={"code": code, "new_password": TEST_PASSWORD},
    )
    assert again.status_code == 400


def test_reset_request_cooldown(anon_client: TestClient, monkeypatch):
    sent: dict = {}
    _fake_telegram(monkeypatch, sent)
    _set_telegram()
    assert anon_client.post("/api/listings/auth/reset/request").status_code == 200
    second = anon_client.post("/api/listings/auth/reset/request")
    assert second.status_code == 429
    assert "Retry-After" in second.headers or "retry-after" in {key.lower() for key in second.headers}


def test_reset_code_expires(anon_client: TestClient, monkeypatch):
    sent: dict = {}
    _fake_telegram(monkeypatch, sent)
    _set_telegram()
    anon_client.post("/api/listings/auth/reset/request")
    code = re.search(r"인증번호: (\d{6})", sent["text"]).group(1)
    listings_auth._reset_state["expires_at"] = time.time() - 1
    expired = anon_client.post(
        "/api/listings/auth/reset/confirm",
        json={"code": code, "new_password": TEST_PASSWORD_NEW},
    )
    assert expired.status_code == 400
    assert "만료" in expired.json()["detail"]


def test_reset_send_failure_returns_502(anon_client: TestClient, monkeypatch):
    _fake_telegram(monkeypatch, {}, ok=False, error="HTTP 401: Unauthorized")
    _set_telegram()
    response = anon_client.post("/api/listings/auth/reset/request")
    assert response.status_code == 502
    assert "텔레그램" in response.json()["detail"]


def test_photo_url_signature_allows_img_without_login(client: TestClient, anon_client: TestClient):
    listing = make_listing(client)
    uploaded = client.post(
        f"/api/listings/{listing['id']}/photos",
        files=[("files", ("a.png", PNG_1PX, "image/png"))],
    )
    assert uploaded.status_code == 200, uploaded.text
    photo = uploaded.json()["photos"][0]
    assert "k=" in photo["url"]

    assert anon_client.get(photo["url"]).status_code == 200
    plain = f"/api/listings/{listing['id']}/photos/{photo['name']}"
    assert anon_client.get(plain).status_code == 401
    assert anon_client.get(photo["url"].replace("k=", "k=0")).status_code == 401
    # 비밀번호를 바꾸면 예전 사진 주소(서명)는 무효가 된다.
    client.post(
        "/api/listings/auth/change-password",
        json={"current_password": TEST_PASSWORD, "new_password": TEST_PASSWORD_NEW},
    )
    assert anon_client.get(photo["url"]).status_code == 401


def test_login_page_javascript_is_valid(anon_client: TestClient):
    """잠금 화면(로그인·초기화) 스크립트도 문법 오류 없이 뜨는지."""
    esprima = pytest.importorskip("esprima")
    html = anon_client.get("/listings").text
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    assert scripts
    for script in scripts:
        esprima.parseScript(script)
    assert "auth/reset/request" in html
    assert "auth/reset/confirm" in html

def test_change_password_keeps_current_session(anon_client: TestClient):
    """비밀번호를 바꾼 브라우저는 새 쿠키를 받아 그대로 이어서 쓸 수 있어야 한다."""
    anon_client.post("/api/listings/auth/login", json={"password": TEST_PASSWORD})
    changed = anon_client.post(
        "/api/listings/auth/change-password",
        json={"current_password": TEST_PASSWORD, "new_password": TEST_PASSWORD_NEW},
    )
    assert changed.status_code == 200
    assert anon_client.get("/api/listings").status_code == 200
    assert anon_client.get("/api/listings/auth/status").json()["authenticated"] is True


# --------------------------------------------------------------------------
# 주소 → 건축HUB 건축물대장·지역지구구역 자동 조회 (`/api/listings/lookup-address`)
# --------------------------------------------------------------------------
TITLE_ITEM = {
    "sigunguCd": "11200",
    "bjdongCd": "10600",
    "platGbCd": "0",
    "bun": "0049",
    "ji": "0000",
    "dongNm": "103동",
    "mainPurpsCdNm": "제2종근린생활시설",
    "grndFlrCnt": "5",
    "ugrndFlrCnt": "1",
    "useAprDay": "20150302",
    "platArea": "182.4",
    "archArea": "95.2",
    "totArea": "420.5",
    "rideUseElvtCnt": "1",
    "emgenUseElvtCnt": "0",
    "indrAutoUtcnt": "0",
    "oudrAutoUtcnt": "1",
    "indrMechUtcnt": "0",
    "oudrMechUtcnt": "0",
    "violtBuldYn": "N",
}
AREA_ITEMS = [
    {"exposPubuseGbCdNm": "전유", "area": "39.6", "dongNm": "103", "hoNm": "701", "flrNo": "7"},
    {"exposPubuseGbCdNm": "공용", "area": "12.7", "dongNm": "103", "hoNm": "701", "flrNo": "7"},
]
JIJIGU_ITEMS = [{"jijiguCdNm": "제2종일반주거지역"}, {"jijiguCdNm": "지구단위계획구역"}]


def _fake_buildhub(monkeypatch, *, title=None, recap=None, area=None, jijigu=None, codes=None, key="test-key"):
    """건축HUB 응답을 흉내 낸다(실제 인터넷으로 나가지 않는다)."""
    monkeypatch.setenv("DATA_GO_KR_API_KEY", key)
    calls: list[str] = []
    code_list = list(codes or ["00"])

    def fake_get(url, timeout=8.0):
        calls.append(url)
        result_code = code_list.pop(0) if len(code_list) > 1 else code_list[0]
        items: list = []
        if result_code == "00":
            if "getBrTitleInfo" in url:
                items = list(title or [])
            elif "getBrRecapTitleInfo" in url:
                items = list(recap or [])
            elif "getBrExposPubuseAreaInfo" in url:
                items = list(area or [])
            elif "getBrJijiguInfo" in url:
                items = list(jijigu or [])
        body = {
            "response": {
                "header": {
                    "resultCode": result_code,
                    "resultMsg": "NORMAL SERVICE." if result_code == "00" else "SERVICE_KEY_IS_NOT_REGISTERED_ERROR",
                },
                "body": {"items": {"item": items} if items else "", "totalCount": len(items)},
            }
        }
        return 200, json.dumps(body)

    monkeypatch.setattr(listing_lookup, "_http_get", fake_get)
    return calls


def test_address_parser_reads_jibun():
    parsed = listing_lookup.parse_address("서울 성동구 사근동 49")
    assert parsed["sigunguCd"] == "11200"
    assert parsed["bjdongCd"] == "10600"  # 사근동
    assert (parsed["bun"], parsed["ji"], parsed["platGbCd"]) == ("0049", "0000", "0")

    mountain = listing_lookup.parse_address("경기도 포천시 가산면 마산리 산 12-3")
    assert mountain["sigunguCd"] == "41650"
    assert mountain["platGbCd"] == "1"
    assert (mountain["bun"], mountain["ji"]) == ("0012", "0003")


def test_address_parser_rejects_road_name_and_missing_jibun():
    with pytest.raises(listing_lookup.LookupError_) as road:
        listing_lookup.parse_address("서울 성동구 사근동길 49")
    assert "도로명" in road.value.message

    with pytest.raises(listing_lookup.LookupError_) as no_bun:
        listing_lookup.parse_address("서울 강남구 역삼동")
    assert "번지" in no_bun.value.message


def test_lookup_requires_password(anon_client: TestClient):
    response = anon_client.post(
        "/api/listings/lookup-address", json={"address": "서울 성동구 사근동 49"}
    )
    assert response.status_code == 401


def test_lookup_without_api_key_explains_how_to_set(client: TestClient):
    response = client.post("/api/listings/lookup-address", json={"address": "서울 성동구 사근동 49"})
    assert response.status_code == 503
    detail = response.json()["detail"]
    assert "DATA_GO_KR_API_KEY" in detail
    assert "data_go_kr_key" in detail


def test_lookup_returns_fields_and_records(client: TestClient, monkeypatch):
    calls = _fake_buildhub(
        monkeypatch, title=[TITLE_ITEM], area=AREA_ITEMS, jijigu=JIJIGU_ITEMS
    )
    response = client.post(
        "/api/listings/lookup-address",
        json={"address": "서울 성동구 사근동 49", "dong_ho": "103동 701호"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["jibun"] == "사근동 49"
    assert body["codes"] == {
        "sigunguCd": "11200",
        "bjdongCd": "10600",
        "platGbCd": "0",
        "bun": "0049",
        "ji": "0000",
    }
    fields = body["fields"]
    assert fields["approval_date"] == "2015-03-02"
    assert fields["total_floors"] == "5"
    assert fields["exclusive_area"] == 39.6
    # 공급면적 = 전용 39.6 + 공용 12.7 (건물 연면적 420.5가 아니라 호실 기준)
    assert fields["supply_area"] == 52.3
    assert body["building"]["supply_area"] == 52.3
    assert body["building"]["total_area"] == 420.5
    assert fields["parking"] == "1대"
    assert fields["elevator"] == "있음"
    assert fields["is_illegal_building"] == "no"
    records = body["records"]
    assert records["building"]["main_use"] == "제2종근린생활시설"
    assert records["building"]["exclusive_area"] == "39.6㎡"
    assert records["building"]["common_area"] == "12.7㎡"
    assert records["land_use"]["zone"] == "제2종일반주거지역"
    assert records["land_use"]["district"] == "지구단위계획구역"
    assert "제2종근린생활시설" in body["summary"]
    # 주소가 법정동코드로 바뀌어 실제 건축HUB 주소로 호출됐는지
    assert any("sigunguCd=11200" in url and "bjdongCd=10600" in url for url in calls)
    assert any("getBrExposPubuseAreaInfo" in url and "hoNm=701" in url for url in calls)


def test_lookup_supply_area_is_exclusive_plus_common(client: TestClient, monkeypatch):
    """호실 조회의 공급면적은 전용+공용(14.36+4.67=19.03)이어야 하고, 건물 연면적(527.28)이면 안 된다."""
    title = dict(TITLE_ITEM, bun="0180", ji="0003", dongNm="", totArea="527.28")
    area = [
        {"exposPubuseGbCdNm": "전유", "area": "14.36", "hoNm": "301", "flrNo": "3"},
        {"exposPubuseGbCdNm": "공용", "area": "4.67", "hoNm": "301", "flrNo": "3"},
    ]
    _fake_buildhub(monkeypatch, title=[title], area=area, jijigu=JIJIGU_ITEMS)
    body = client.post(
        "/api/listings/lookup-address", json={"address": "서울 성동구 사근동 180-3", "ho": "301"}
    ).json()
    assert body["ok"] is True, body
    assert body["fields"]["exclusive_area"] == 14.36
    assert body["fields"]["supply_area"] == 19.03
    assert body["building"]["supply_area"] == 19.03
    assert body["building"]["common_area"] == 4.67
    # 건물 연면적은 total_area 로만 남는다.
    assert body["building"]["total_area"] == 527.28


def test_lookup_supply_area_left_blank_when_common_missing(client: TestClient, monkeypatch):
    """공용면적이 없으면 공급면적을 비우고, 건물 연면적을 공급면적으로 채우지 않는다."""
    title = dict(TITLE_ITEM, bun="0180", ji="0003", dongNm="", totArea="527.28")
    area = [{"exposPubuseGbCdNm": "전유", "area": "14.36", "hoNm": "301", "flrNo": "3"}]
    _fake_buildhub(monkeypatch, title=[title], area=area, jijigu=JIJIGU_ITEMS)
    body = client.post(
        "/api/listings/lookup-address", json={"address": "서울 성동구 사근동 180-3", "ho": "301"}
    ).json()
    assert body["ok"] is True, body
    assert body["fields"]["exclusive_area"] == 14.36
    assert "supply_area" not in body["fields"]
    assert body["building"]["total_area"] == 527.28
    assert any("공용면적을 찾지 못해" in warning for warning in body["warnings"]), body["warnings"]


def test_lookup_without_ho_keeps_total_area_as_supply_area(client: TestClient, monkeypatch):
    """호수 없는 통건물 조회에서는 연면적을 그대로 쓴다(기존 동작 유지)."""
    _fake_buildhub(monkeypatch, title=[TITLE_ITEM], jijigu=JIJIGU_ITEMS)
    body = client.post(
        "/api/listings/lookup-address", json={"address": "서울 성동구 사근동 49"}
    ).json()
    assert body["ok"] is True, body
    assert body["fields"]["supply_area"] == 420.5


def test_lookup_villa_ho_only_does_not_warn_about_missing_dong(client: TestClient, monkeypatch):
    """빌라처럼 동 없이 '301호'만 적어도 '301동 자료를 찾지 못해' 경고가 뜨지 않아야 한다."""
    calls = _fake_buildhub(monkeypatch, title=[TITLE_ITEM], area=AREA_ITEMS, jijigu=JIJIGU_ITEMS)
    response = client.post(
        "/api/listings/lookup-address",
        json={"address": "서울 성동구 사근동 180-3", "dong_ho": "301호"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert not any("동 자료를 찾지 못해" in warning for warning in body["warnings"])
    assert not any("301동" in warning for warning in body["warnings"])
    assert body["fields"]["exclusive_area"] == 39.6
    # 동을 고르지 않고 호수만으로 전유면적을 조회한다.
    area_calls = [url for url in calls if "getBrExposPubuseAreaInfo" in url]
    assert area_calls
    assert "hoNm=301" in area_calls[0]
    assert "dongNm=" not in area_calls[0]


@pytest.mark.parametrize(
    "dong_ho, expected_dong, expected_ho",
    [
        ("301호", None, "301"),
        ("301", None, "301"),
        ("103동 701", "103", "701"),
        ("103동 701호", "103", "701"),
    ],
)
def test_lookup_reads_ho_number_without_ho_letter(
    client: TestClient, monkeypatch, dong_ho: str, expected_dong: Optional[str], expected_ho: str
):
    """'호'를 빼고 숫자만 적어도('301' · '103동 701') 호수를 인식해 전유면적을 조회한다."""
    calls = _fake_buildhub(monkeypatch, title=[TITLE_ITEM], area=AREA_ITEMS, jijigu=JIJIGU_ITEMS)
    response = client.post(
        "/api/listings/lookup-address",
        json={"address": "서울 성동구 사근동 180-3", "dong_ho": dong_ho},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    area_calls = [url for url in calls if "getBrExposPubuseAreaInfo" in url]
    assert area_calls, dong_ho
    assert f"hoNm={expected_ho}" in area_calls[0], area_calls[0]
    if expected_dong:
        assert f"dongNm={expected_dong}" in area_calls[0], area_calls[0]
    else:
        assert "dongNm=" not in area_calls[0], area_calls[0]
    # 호수를 인식했으니 "전유면적을 찾지 못했습니다" 경고도 없어야 한다.
    assert not any("전유면적을 찾지 못했습니다" in warning for warning in body["warnings"])
    assert body["fields"]["exclusive_area"] == 39.6


def test_listings_page_splits_dong_and_ho_inputs(client: TestClient):
    """동과 호수를 따로 받는 두 칸(동·호수)을 쓴다 — 예전 한 칸(dong_ho)은 없어진다."""
    client.post("/api/listings/auth/login", json={"password": TEST_PASSWORD})
    page = client.get("/listings")
    assert page.status_code == 200
    assert 'id="dong_name"' in page.text
    assert 'id="ho_name"' in page.text
    assert 'placeholder="없으면 비움"' in page.text
    assert 'placeholder="예: 301"' in page.text
    assert 'id="dong_ho"' not in page.text
    # 저장·조회 때는 두 칸을 하나로 합쳐 보낸다(DB dong_ho 컬럼·확장프로그램 호환).
    assert "joinDongHo" in page.text
    assert "splitDongHo" in page.text
    # 비우기를 누르면 지난 조회 결과 안내도 같이 지운다.
    assert "$('lookupInfo').textContent = '';" in page.text


def test_combine_dong_ho_makes_one_string():
    """'103' + '301' → '103동 301호'. 동이 없으면 '301호', 이미 붙은 말은 중복하지 않는다."""
    assert listing_lookup.combine_dong_ho("103", "301") == "103동 301호"
    assert listing_lookup.combine_dong_ho("103동", "301호") == "103동 301호"
    assert listing_lookup.combine_dong_ho("", "301") == "301호"
    assert listing_lookup.combine_dong_ho("", "301호") == "301호"
    assert listing_lookup.combine_dong_ho("103", "") == "103동"
    assert listing_lookup.combine_dong_ho("", "") == ""
    assert listing_lookup.combine_dong_ho(" 103 ", " 301 ") == "103동 301호"


@pytest.mark.parametrize(
    "payload, expected_dong, expected_ho",
    [
        ({"dong": "103", "ho": "701"}, "103", "701"),
        ({"dong": "103동", "ho": "701호"}, "103", "701"),
        ({"ho": "301"}, None, "301"),
        ({"ho": "301호"}, None, "301"),
        ({"dong": "", "ho": "301"}, None, "301"),
        ({"dong": "103", "ho": ""}, "103", ""),
    ],
)
def test_lookup_accepts_separate_dong_and_ho(
    client: TestClient, monkeypatch, payload: dict, expected_dong: Optional[str], expected_ho: str
):
    """동·호수를 따로 보내면 그대로 조회에 쓰고, '301'·'301호' 모두 호수 301로 읽는다."""
    calls = _fake_buildhub(monkeypatch, title=[TITLE_ITEM], area=AREA_ITEMS, jijigu=JIJIGU_ITEMS)
    response = client.post(
        "/api/listings/lookup-address",
        json={"address": "서울 성동구 사근동 180-3", **payload},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    # 동을 비우면 동을 찾지 못했다는 오인 경고가 뜨지 않는다.
    assert not any("동 자료를 찾지 못해" in warning for warning in body["warnings"]), body["warnings"]
    area_calls = [url for url in calls if "getBrExposPubuseAreaInfo" in url]
    if expected_dong:
        assert area_calls, payload
        assert f"dongNm={expected_dong}" in area_calls[0], area_calls[0]
    if expected_ho:
        assert area_calls, payload
        assert f"hoNm={expected_ho}" in area_calls[0], area_calls[0]
        assert not any("전유면적을 찾지 못했습니다" in warning for warning in body["warnings"])
        assert body["fields"]["exclusive_area"] == 39.6
    else:
        assert area_calls, payload
        assert "hoNm=" not in area_calls[0], area_calls[0]


def test_lookup_falls_back_to_recap_title(client: TestClient, monkeypatch):
    recap = dict(TITLE_ITEM)
    recap.pop("dongNm")
    _fake_buildhub(monkeypatch, title=[], recap=[recap], jijigu=[])
    response = client.post("/api/listings/lookup-address", json={"address": "서울 성동구 사근동 49"})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert any("총괄표제부" in warning for warning in body["warnings"])


def test_lookup_without_data_says_so(client: TestClient, monkeypatch):
    _fake_buildhub(monkeypatch, title=[], recap=[], jijigu=[])
    response = client.post("/api/listings/lookup-address", json={"address": "서울 성동구 사근동 999"})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["summary"] == "건축물대장 자료 없음"


def test_lookup_reports_unregistered_key(client: TestClient, monkeypatch):
    _fake_buildhub(monkeypatch, codes=["30"])
    response = client.post("/api/listings/lookup-address", json={"address": "서울 성동구 사근동 49"})
    assert response.status_code == 502
    assert "등록돼 있지 않습니다" in response.json()["detail"]


def test_lookup_retries_encoded_key(client: TestClient, monkeypatch):
    # 활용가이드의 'Encoding' 키(이미 %로 인코딩된 값)를 그대로 붙여 넣은 경우
    calls = _fake_buildhub(
        monkeypatch, title=[TITLE_ITEM], codes=["30", "00"], jijigu=[], key="abc%2Bdef%3D%3D"
    )
    response = client.post("/api/listings/lookup-address", json={"address": "서울 성동구 사근동 49"})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    # 인증키 두 형식(디코딩/인코딩)을 차례로 시도한다.
    assert len(calls) >= 2
    assert calls[0].split("serviceKey=")[1].split("&")[0] != calls[1].split("serviceKey=")[1].split("&")[0]


def test_lookup_uses_key_file_when_env_missing(client: TestClient, monkeypatch):
    path = config.LISTINGS_DATA_GO_KR_KEY_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("file-key-value\n", encoding="utf-8")
    calls = _fake_buildhub(monkeypatch, title=[TITLE_ITEM], jijigu=[], key="")
    monkeypatch.delenv("DATA_GO_KR_API_KEY", raising=False)
    response = client.post("/api/listings/lookup-address", json={"address": "서울 성동구 사근동 49"})
    assert response.status_code == 200
    assert any("serviceKey=file-key-value" in url for url in calls)


def test_lookup_reads_zones_from_jiyuk_and_jigu(client: TestClient, monkeypatch):
    """건축HUB 지역지구구역은 jiyukCdNm(용도지역)·jiguCdNm(용도지구)로 따로 온다."""
    jijigu = [{"jiyukCdNm": "제2종일반주거지역"}, {"jiguCdNm": "지구단위계획구역"}]
    _fake_buildhub(monkeypatch, title=[TITLE_ITEM], jijigu=jijigu)
    body = client.post(
        "/api/listings/lookup-address", json={"address": "서울 성동구 사근동 49"}
    ).json()
    assert body["records"]["land_use"]["zone"] == "제2종일반주거지역"
    assert body["records"]["land_use"]["district"] == "지구단위계획구역"


def test_lookup_reads_parking_from_recap(client: TestClient, monkeypatch):
    recap = {
        "mainPurpsCdNm": "공동주택",
        "grndFlrCnt": "15",
        "totPkngCnt": "120",
        "useAprDay": "20050101",
        "totArea": "12000.5",
    }
    _fake_buildhub(monkeypatch, title=[], recap=[recap], jijigu=[])
    body = client.post(
        "/api/listings/lookup-address", json={"address": "서울 성동구 사근동 49"}
    ).json()
    assert body["fields"]["parking"] == "120대"
    assert body["fields"]["approval_date"] == "2005-01-01"


def test_lookup_handles_openapi_service_response_error(client: TestClient, monkeypatch):
    """인증키 오류는 response 대신 OpenAPI_ServiceResponse(cmmMsgHeader) 로 온다."""
    monkeypatch.setenv("DATA_GO_KR_API_KEY", "bad-key")

    def fake_get(url, timeout=8.0):
        return 200, json.dumps(
            {
                "OpenAPI_ServiceResponse": {
                    "cmmMsgHeader": {
                        "errMsg": "SERVICE_KEY_IS_NOT_REGISTERED_ERROR",
                        "returnAuthMsg": "등록되지 않은 서비스키",
                        "returnReasonCode": "30",
                    }
                }
            }
        )

    monkeypatch.setattr(listing_lookup, "_http_get", fake_get)
    response = client.post("/api/listings/lookup-address", json={"address": "서울 성동구 사근동 49"})
    assert response.status_code == 502
    assert "등록돼 있지 않습니다" in response.json()["detail"]


# --------------------------------------------------------------------------
# 한방 매물등록 화면 기준 개편
# --------------------------------------------------------------------------
def test_meta_has_hangbang_lists_and_types(client: TestClient):
    meta = client.get("/api/listings/meta").json()
    for kind in ("다가구", "단독주택", "다세대"):
        assert kind in meta["listing_types"]
        assert kind in client.get("/listings").text
    assert meta["rental_types"] == ["전체 임대", "부분 임대"]
    assert "개별난방" in meta["heating_methods"]
    assert "도시가스" in meta["heating_fuels"]
    assert meta["duplex_options"] == ["단층", "복층"]
    assert "단독주택" in meta["building_uses"]
    assert meta["feature_summary_max"] == 40
    assert meta["memo_max"] == 1500


def test_hangbang_fields_create_get_update(client: TestClient):
    listing = make_listing(
        client,
        listing_type="다가구",
        internal_no="4",
        rental_type="부분 임대",
        move_in_immediate=True,
        building_name="한양빌라",
        building_location="사근동 183-6",
        loan_amount=3000,
        loan_ratio="30% 미만",
        heating_method="개별난방",
        heating_fuel="도시가스",
        household_parking=0.5,
        duplex="복층",
        building_use="단독주택",
        feature_summary="한양대역 3분 역세권, 깨끗한 투룸",
        show_on_map=True,
        floor_as_tier=True,
    )
    assert listing["internal_no"] == "4"
    assert listing["listing_type"] == "다가구"
    assert listing["rental_type"] == "부분 임대"
    assert listing["move_in_immediate"] is True
    assert listing["building_name"] == "한양빌라"
    assert listing["building_location"] == "사근동 183-6"
    assert listing["loan_amount"] == 3000
    assert listing["loan_ratio"] == "30% 미만"
    assert listing["heating_method"] == "개별난방"
    assert listing["heating_fuel"] == "도시가스"
    assert listing["household_parking"] == 0.5
    assert listing["duplex"] == "복층"
    assert listing["building_use"] == "단독주택"
    assert listing["feature_summary"] == "한양대역 3분 역세권, 깨끗한 투룸"
    assert listing["show_on_map"] is True
    assert listing["floor_as_tier"] is True

    # 일부만 고쳐도 나머지 한방 항목은 그대로 남는다.
    updated = client.put(f"/api/listings/{listing['id']}", json={"loan_ratio": "융자금 없음"}).json()["listing"]
    assert updated["loan_ratio"] == "융자금 없음"
    assert updated["building_name"] == "한양빌라"
    assert updated["heating_method"] == "개별난방"
    assert updated["feature_summary"].startswith("한양대역")

    fetched = client.get(f"/api/listings/{listing['id']}").json()["listing"]
    assert fetched["internal_no"] == "4"
    assert fetched["duplex"] == "복층"
    assert fetched["show_on_map"] is True
    assert fetched["floor_as_tier"] is True


def test_hangbang_field_limits(client: TestClient):
    over_feature = client.post("/api/listings", json={"feature_summary": "가" * 41})
    assert over_feature.status_code == 422
    assert "40자" in over_feature.json()["detail"]
    ok_feature = client.post("/api/listings", json={"feature_summary": "가" * 40})
    assert ok_feature.status_code == 200
    assert ok_feature.json()["listing"]["feature_summary"] == "가" * 40

    over_memo = client.post("/api/listings", json={"memo": "나" * 1501})
    assert over_memo.status_code == 422
    assert "1,500자" in over_memo.json()["detail"]
    ok_memo = client.post("/api/listings", json={"memo": "나" * 1500})
    assert ok_memo.status_code == 200

    negative = client.post("/api/listings", json={"loan_amount": -1})
    assert negative.status_code == 422
    negative_parking = client.post("/api/listings", json={"household_parking": -0.5})
    assert negative_parking.status_code == 422


def test_move_in_immediate_satisfies_ad_check(client: TestClient):
    listing = make_listing(
        client,
        move_in_date="",
        move_in_immediate=True,
        description="미래공인중개사사무소 제11200-2026-00094호 010-8899-2164",
    )
    check = client.get(f"/api/listings/{listing['id']}/ad-check").json()
    assert check["errors"] == 0, check
    item = next(entry for entry in check["items"] if entry["key"] == "move_in_date")
    assert item["status"] == "ok" and item["message"] == "즉시입주"


def test_old_listings_table_migrates_without_loss(tmp_path, monkeypatch):
    """예전 스키마(한방 항목 칸 없음) DB 에 칸만 안전하게 더하고 기존 매물은 그대로 둔다."""
    from app import listings as listings_mod

    old_db = tmp_path / "old.db"
    conn = sqlite3.connect(old_db)
    conn.executescript(
        """
        CREATE TABLE listings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL DEFAULT '',
            listing_type TEXT NOT NULL DEFAULT '',
            trade_type TEXT NOT NULL DEFAULT '월세',
            address TEXT NOT NULL DEFAULT '',
            dong_ho TEXT NOT NULL DEFAULT '',
            floor TEXT NOT NULL DEFAULT '',
            total_floors TEXT NOT NULL DEFAULT '',
            exclusive_area REAL, supply_area REAL, deposit INTEGER, monthly_rent INTEGER,
            mgmt_fee INTEGER, mgmt_is_fixed INTEGER NOT NULL DEFAULT 1, mgmt_items TEXT NOT NULL DEFAULT '[]',
            rooms INTEGER, bathrooms INTEGER, direction TEXT NOT NULL DEFAULT '',
            direction_basis TEXT NOT NULL DEFAULT '', approval_date TEXT NOT NULL DEFAULT '',
            parking TEXT NOT NULL DEFAULT '', elevator TEXT NOT NULL DEFAULT '',
            move_in_date TEXT NOT NULL DEFAULT '', is_illegal_building TEXT NOT NULL DEFAULT '',
            options TEXT NOT NULL DEFAULT '[]', description TEXT NOT NULL DEFAULT '',
            memo TEXT NOT NULL DEFAULT '', public_records TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        INSERT INTO listings(title, address, deposit, created_at, updated_at)
        VALUES ('기존 매물', '서울 성동구 사근동 49', 1000, '2026-12-01T00:00:00', '2026-12-01T00:00:00');
        """
    )
    conn.commit()
    conn.close()

    # 새 경로라 스키마 준비 캐시가 비어 있는 상태를 만든다.
    listings_mod._ready_paths.discard(str(old_db))
    monkeypatch.setattr(config, "DB_PATH", old_db)
    fresh = db.connect()
    try:
        listings_mod.ensure_schema(fresh)
        columns = {row[1] for row in fresh.execute("PRAGMA table_info(listings)").fetchall()}
        assert {"feature_summary", "internal_no", "rental_type", "move_in_immediate", "building_name", "building_location",
                "loan_ratio", "heating_method", "heating_fuel", "duplex", "building_use", "show_on_map", "floor_as_tier",
                "loan_amount", "household_parking"} <= columns
        row = fresh.execute("SELECT * FROM listings WHERE id = 1").fetchone()
        data = listings_mod.listing_dict(row, [])
        assert data["title"] == "기존 매물"
        assert data["deposit"] == 1000
        assert data["feature_summary"] == ""
        assert data["move_in_immediate"] is False
        assert data["show_on_map"] is False
    finally:
        fresh.close()


def test_lookup_fills_building_use_from_main_purpose(client: TestClient, monkeypatch):
    _fake_buildhub(monkeypatch, title=[TITLE_ITEM], area=AREA_ITEMS, jijigu=JIJIGU_ITEMS)
    body = client.post(
        "/api/listings/lookup-address",
        json={"address": "서울 성동구 사근동 49", "dong_ho": "103동 701호"},
    ).json()
    assert body["ok"] is True
    assert body["fields"]["building_use"] == "제2종근린생활시설"
    assert body["building"]["building_use"] == "제2종근린생활시설"


def test_generate_ad_reflects_new_fields(client: TestClient):
    listing = make_listing(
        client,
        building_name="한양빌라",
        loan_amount=3000,
        loan_ratio="30% 미만",
        heating_method="개별난방",
        heating_fuel="도시가스",
        household_parking=0.5,
        duplex="복층",
        building_use="단독주택",
        feature_summary="한양대역 3분 역세권, 깨끗한 투룸",
        move_in_immediate=True,
    )
    body = client.post(
        "/api/listings/generate-ad", json={"address": listing["address"], "listing_id": listing["id"]}
    ).json()
    text = body["text"]
    assert "[매물특징] 한양대역 3분 역세권, 깨끗한 투룸" in text
    assert "건물 한양빌라" in text
    assert "융자금 3,000만원" in text
    assert "개별난방(도시가스)" in text
    assert "가구당 주차 0.5대" in text
    assert "복층" in text
    assert "건축물용도 단독주택" in text
    assert "즉시입주" in text
    assert len(text) <= 1000


def test_listings_page_table_layout_guards(client: TestClient):
    """매물 목록 표가 카드 폭에 눌려 1글자 폭으로 찌그러지지 않게 하는 장치들.

    (실제로 겪은 문제: 제목 칸이 1글자 폭으로 좁아져 한 행이 386px 로 늘어났다.)
    """
    client.post("/api/listings/auth/login", json={"password": TEST_PASSWORD})
    html = client.get("/listings").text
    # 표에 최소폭을 두고, 제목 2줄·주소 1줄 자르기
    assert "#tbl{min-width:560px" in html
    assert "-webkit-line-clamp:2" in html
    assert "-webkit-line-clamp:1" in html
    # 가격·면적은 ' / ' 로 나눠 두 줄로 그린다
    assert "function twoLine" in html
    assert 'class="num c-price"' in html and 'class="num c-area"' in html
    # 표 최소폭이 옆 폼 카드를 밀어내지 않게
    assert ".grid2 > .card{min-width:0}" in html


def test_listings_page_has_hangbang_form_fields(client: TestClient):
    page = client.get("/listings").text
    for needle in (
        'id="internal_no"', 'id="rental_type"', 'id="move_in_immediate"', 'id="building_name"',
        'id="building_location"', 'id="loan_amount"', 'id="loan_ratio"', 'id="heating_method"',
        'id="heating_fuel"', 'id="household_parking"', 'id="duplex"', 'id="building_use"',
        'id="feature_summary"', 'id="show_on_map"', 'id="floor_as_tier"', 'id="featCount"',
        'id="memoCount"', 'maxlength="40"', 'maxlength="1500"', 'list="loanRatioList"',
        'list="buildingUseList"', 'datalist id="buildingUseList"',
    ):
        assert needle in page, needle
    assert "매물특징" in page and "공개 옵션" in page
    # 한방 화면 흐름 순서: 기본·상태 → 주소 → 기본정보 → 금액 → 면적 → 기타 → 특징·설명·메모 → 공개 옵션
    order = ["기본 · 상태", "소재지 주소", "기본정보", "금액정보", "면적정보", "기타정보",
             "매물특징 · 설명 · 메모", "공개 옵션"]
    positions = [page.index(label) for label in order]
    assert positions == sorted(positions)
    assert page.index("공적장부 4종", positions[-1]) > positions[-1]


def test_listings_page_sort_controls(client: TestClient):
    """매물 목록 정렬: 카드 상단 드롭다운과 표 헤더 클릭 정렬(▲/▼)이 들어 있는지 확인한다."""
    client.post("/api/listings/auth/login", json={"password": TEST_PASSWORD})
    html = client.get("/listings").text

    # 1) 정렬 선택 드롭다운 — 기본값 최근 수정 순 + 요청한 기준 전체
    assert 'id="sortBy"' in html
    for value, label in (
        ("recent", "최근 수정 순"),
        ("name-asc", "매물명 · 호수 순"),
        ("name-desc", "매물명 · 호수 역순"),
        ("deposit-asc", "보증금 낮은 순"),
        ("deposit-desc", "보증금 높은 순"),
        ("rent-asc", "월세 낮은 순"),
        ("rent-desc", "월세 높은 순"),
        ("area-desc", "전용면적 넓은 순"),
        ("area-asc", "전용면적 좁은 순"),
        ("floor-desc", "층 높은 순"),
        ("floor-asc", "층 낮은 순"),
    ):
        assert f'<option value="{value}">{label}</option>' in html, (value, label)

    # 2) 표 헤더(매물·가격·면적·층) 클릭 정렬용 표시와 토글 함수
    for col in ("name", "deposit", "area", "floor"):
        assert f'data-sort="{col}"' in html, col
    assert html.count('class="sortable"') == 4
    assert html.count('class="arrow"') == 4
    assert "function toggleSort" in html
    assert "▲" in html and "▼" in html

    # 3) 자연 숫자 정렬(201호 → 202호 → 505호)과 값 없는 매물 맨 뒤로 보내기
    assert "localeCompare" in html and "numeric: true" in html
    assert "function sortedListings" in html
    assert "function floorNumber" in html
    assert "if (av === null) return 1;" in html
    # 헤더 클릭과 드롭다운이 같은 정렬 상태를 쓴다
    assert "$('sortBy').addEventListener('change'" in html
