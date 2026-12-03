"""초경량 CCTV API 테스트 (인증·메모리 중계·제어 큐)."""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import app_logs, cctv, config, db, settings_store
from app.main import app

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64 + b"\xff\xd9"


@pytest.fixture(autouse=True)
def isolate_cctv(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "MEDIA_DIR", tmp_path / "media")
    monkeypatch.setattr(config, "APK_DIR", tmp_path / "apks")
    monkeypatch.setattr(config, "MACRO_BACKUP_DIR", tmp_path / "macro_backups")
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(config, "API_KEY", "")
    monkeypatch.setattr(config, "CCTV_CONFIG_PATH", tmp_path / "cctv_config.json")
    monkeypatch.setattr(config, "APP_LOG_DIR", tmp_path / "app_logs")
    monkeypatch.setattr(config, "CCTV_SETTINGS_BACKUP_DIR", tmp_path / "cctv_settings_backups")
    monkeypatch.setattr(config, "CCTV_VIEWER_ACTIVE_SEC", 10)
    cctv.reset_state()
    app_logs.reset_state()
    db.init_db()
    yield
    cctv.reset_state()
    app_logs.reset_state()


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def _cfg() -> dict:
    return json.loads(config.CCTV_CONFIG_PATH.read_text(encoding="utf-8"))


def _login(client: TestClient) -> None:
    password = _password_from_config()
    response = client.post("/cctv/login", json={"username": "admin", "password": password})
    assert response.status_code == 200, response.text


def _password_from_config() -> str:
    """처음 만들어진 비밀번호는 해시만 남으므로, 테스트에서는 새로 지정한다."""
    cctv.load_config()
    cctv.set_viewer_password("test-pass-1234")
    return "test-pass-1234"


def _camera_headers() -> dict:
    return {"X-CCTV-Token": _cfg()["camera_token"]}


def test_config_file_is_created_with_random_secrets(tmp_path):
    data = cctv.load_config()
    path = config.CCTV_CONFIG_PATH
    assert path.is_file()
    assert data["password_hash"].startswith("pbkdf2_sha256$")
    assert len(data["camera_token"]) == 32
    assert len(data["session_secret"]) == 64
    assert not path.read_text(encoding="utf-8").count("password\"")
    mode = path.stat().st_mode & 0o777
    assert mode == 0o600


def test_viewer_page_requires_login(client):
    response = client.get("/cctv", follow_redirects=False)
    assert response.status_code == 401
    assert "비밀번호" in response.text
    assert "/api/cctv/stream" not in response.text
    assert "btnRotate" not in response.text


def test_viewer_page_has_rotation_button_and_remembers_it(client):
    """뷰어에 90도씩 회전하는 버튼이 있고, 각도를 기기별 localStorage 에 기억한다."""
    _password_from_config()
    _login(client)
    response = client.get("/cctv")
    assert response.status_code == 200
    html = response.text
    assert 'id="btnRotate"' in html
    assert "회전" in html
    assert "cctv-rotation" in html           # localStorage 키
    assert "localStorage" in html
    assert "rotateBlob" in html             # 스냅샷도 회전해서 저장
    assert "layoutVideo" in html            # 90°/270° 에서 크기 재배치
    assert "rotationFor" in html            # 기기별 각도 기억


def test_viewer_shows_device_tabs_and_grid(client):
    """여러 기기를 탭으로 골라 보고 '한눈에 보기'로 동시에 본다."""
    _password_from_config()
    _login(client)
    html = client.get("/cctv").text
    assert 'id="devTabs"' in html
    assert 'id="btnGrid"' in html
    assert 'id="grid"' in html
    assert "한눈에 보기" in html
    assert "/api/cctv/devices" in html
    assert "streamUrlFor" in html
    assert "device=" in html


def test_viewer_surfaces_errors_instead_of_hanging(client):
    """화면 스크립트가 멈췄을 때 '연결 확인 중'에서 조용히 끝나지 않고 원인을 보여 준다.

    2026-12-04: `deleteRecording()` 의 confirm 문자열에 파이썬 이스케이프가 한 번만 되어
    HTML 에 실제 줄바꿈이 들어갔고, 그래서 스크립트 전체가 구문 오류로 죽어
    `● 연결 확인 중` 에서 영원히 멈췄다. 다시는 조용히 멈추지 않게 한다.
    """
    _password_from_config()
    _login(client)
    html = client.get("/cctv").text
    # 구문 오류를 만든 문자열은 이제 한 줄이다(작은따옴표 문자열 안에 실제 줄바꿈 금지).
    for line in html.split("\n"):
        if "지울까요" in line or "되돌릴 수 없습니다" in line:
            assert line.count("'") % 2 == 0, line
    assert "window.onerror" in html          # 런타임 오류를 화면에 띄운다
    assert "showProblem" in html
    assert 'id="errBar"' in html            # 오류 문구 자리
    assert 'id="bootMsg"' in html           # 스크립트가 아예 못 도는 경우 안내
    assert "__cctvReady" in html
    assert "<noscript>" in html              # JavaScript 가 꺼진 브라우저 안내
    # 옛 브라우저에서도 돌도록 fetch/Promise 에 기대지 않는다(XHR + 콜백).
    assert "fetch(" not in html
    assert "new Promise" not in html


def test_viewer_matches_app_ui(client):
    """웹 뷰어는 폰 앱과 같은 밝은 카드 UI·같은 버튼 이름을 쓴다(2026-12-04 개편).

    폰 앱(`projects/cctv-app`)과 헷갈리지 않게 다크 테마를 걷어냈다.
    """
    _password_from_config()
    _login(client)
    html = client.get("/cctv").text
    assert "color-scheme: light" in html
    assert "#f5f7fa" in html                 # 앱과 같은 연회색 배경
    assert "#2563eb" in html                 # 앱과 같은 파랑 강조색
    assert "#dc2626" in html                 # 앱과 같은 중지(빨강)
    # 촬영 시작/중지 · 전면/후면 · 플래시 · 전체 · 회전 · 다시 연결 · 스냅샷
    assert 'id="btnShoot"' in html
    assert "촬영 중지" in html and "촬영 시작" in html
    assert "플래시" in html
    assert "스냅샷" in html
    assert "다시 연결" in html
    # 저장한 영상 · 서버·보안 설정 접이식 카드
    assert "저장한 영상" in html
    assert "서버·보안 설정" in html
    # 상태 1줄: 대기/촬영 · 연결됨/오프라인 · Nfps + 배터리
    assert 'id="shootState"' in html
    assert 'id="fpsState"' in html
    assert 'id="battery"' in html


def test_viewer_has_fps_selector(client):
    """웹 뷰어에서도 초당 프레임(1·2·3·5·8·10)을 고를 수 있다."""
    _password_from_config()
    _login(client)
    html = client.get("/cctv").text
    for fps in (1, 2, 3, 5, 8, 10):
        assert 'data-fps="%d"' % fps in html
    assert "fpsRow" in html
    assert "fpsNow" in html
    assert "'fps'" in html or '"fps"' in html


def test_viewer_reconnects_stream_when_tab_comes_back(client):
    """모바일 브라우저가 백그라운드에서 스트림을 끊어도 돌아오면 다시 붙는다."""
    _password_from_config()
    _login(client)
    html = client.get("/cctv").text
    assert "visibilitychange" in html
    assert "pageshow" in html
    assert "connectStream" in html
    assert "pauseStream" in html
    assert "/api/cctv/stream" in html        # streamUrlFor() 가 기기별 주소를 만든다
    assert "streamUrlFor" in html
    assert "frame_seq" in html            # 프레임이 멈춘 것을 상태로 확인
    assert 'id="btnCamera"' in html       # 전면/후면을 한 버튼에서 토글
    assert "전면" in html and "후면" in html
    assert 'id="btnFront"' not in html


def test_viewer_apis_require_login(client):
    for path in ("/api/cctv/status", "/api/cctv/frame"):
        response = client.get(path)
        assert response.status_code == 401, path
    response = client.post("/api/cctv/command", json={"command": "front"})
    assert response.status_code == 401
    response = client.post("/api/cctv/settings", json={"new_password": "abcdef"})
    assert response.status_code == 401


def test_login_wrong_password_then_right_password(client):
    cctv.load_config()
    cctv.set_viewer_password("right-pass-1")
    bad = client.post("/cctv/login", json={"username": "admin", "password": "wrong-pass"})
    assert bad.status_code == 401
    good = client.post("/cctv/login", json={"username": "admin", "password": "right-pass-1"})
    assert good.status_code == 200
    assert good.json()["ok"] is True
    page = client.get("/cctv")
    assert page.status_code == 200
    assert "/api/cctv/stream" in page.text
    status = client.get("/api/cctv/status")
    assert status.status_code == 200
    assert status.json()["camera_online"] is False


def test_login_form_sets_cookie_and_logout_clears_it(client):
    cctv.load_config()
    cctv.set_viewer_password("form-pass-1")
    response = client.post(
        "/cctv/login",
        data={"username": "admin", "password": "form-pass-1"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/cctv"
    assert "cctv_session" in response.headers.get("set-cookie", "")
    assert client.get("/cctv").status_code == 200
    client.post("/cctv/logout", follow_redirects=False)
    assert client.get("/cctv").status_code == 401


def test_basic_auth_works(client):
    cctv.load_config()
    cctv.set_viewer_password("basic-pass-1")
    raw = base64.b64encode(b"admin:basic-pass-1").decode()
    response = client.get("/api/cctv/status", headers={"Authorization": "Basic " + raw})
    assert response.status_code == 200
    bad = client.get(
        "/api/cctv/status",
        headers={"Authorization": "Basic " + base64.b64encode(b"admin:nope").decode()},
    )
    assert bad.status_code == 401


def test_login_lockout_after_repeated_failures(client):
    cctv.load_config()
    cctv.set_viewer_password("lock-pass-1")
    for _ in range(cctv.LOGIN_MAX_FAILS):
        assert client.post("/cctv/login", json={"password": "bad"}).status_code == 401
    blocked = client.post("/cctv/login", json={"password": "lock-pass-1"})
    assert blocked.status_code == 429


def test_camera_endpoints_need_token(client):
    cctv.load_config()
    bad = client.post("/api/cctv/camera/heartbeat", json={"battery": 50})
    assert bad.status_code == 401
    wrong = client.post(
        "/api/cctv/camera/heartbeat",
        json={"battery": 50},
        headers={"X-CCTV-Token": "nope"},
    )
    assert wrong.status_code == 401
    legacy = client.post(
        "/api/cctv/camera/heartbeat",
        json={"battery": 50},
        headers={"CCTV_CAMERA_TOKEN": _cfg()["camera_token"]},
    )
    assert legacy.status_code == 200
    ok = client.post("/api/cctv/camera/heartbeat", json={"battery": 50}, headers=_camera_headers())
    assert ok.status_code == 200


def test_heartbeat_reports_status_and_streaming_flag(client):
    _password_from_config()
    _login(client)
    first = client.post(
        "/api/cctv/camera/heartbeat",
        json={"battery": 77, "charging": True, "camera": "back", "quality": "mid", "device_name": "4.4 폰"},
        headers=_camera_headers(),
    )
    assert first.status_code == 200
    assert first.json()["streaming_wanted"] is False
    assert first.json()["commands"] == []

    status = client.get("/api/cctv/status").json()
    assert status["camera_online"] is True
    assert status["battery"] == 77
    assert status["charging"] is True
    assert status["device_name"] == "4.4 폰"

    # 뷰어가 프레임을 한 번 요청하면 그 뒤 10초 동안은 전송을 원한다
    assert client.get("/api/cctv/frame").status_code == 404
    wanted = client.post("/api/cctv/camera/heartbeat", json={}, headers=_camera_headers())
    assert wanted.json()["streaming_wanted"] is True


def test_streaming_flag_turns_off_when_viewer_leaves(client, monkeypatch):
    _password_from_config()
    _login(client)
    client.get("/api/cctv/status")
    now = cctv._now()
    monkeypatch.setattr(cctv, "_now", lambda: now + 11)
    response = client.post("/api/cctv/camera/heartbeat", json={}, headers=_camera_headers())
    assert response.json()["streaming_wanted"] is False


def test_frame_upload_and_fetch(client):
    _password_from_config()
    _login(client)
    response = client.post(
        "/api/cctv/camera/frame",
        content=JPEG,
        headers={**_camera_headers(), "Content-Type": "image/jpeg"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["bytes"] == len(JPEG)

    frame = client.get("/api/cctv/frame")
    assert frame.status_code == 200
    assert frame.content == JPEG
    assert frame.headers["content-type"] == "image/jpeg"

    status = client.get("/api/cctv/status").json()
    assert status["frame_seq"] == 1
    assert status["last_frame_sec_ago"] == 0


def test_frame_upload_multipart_and_validation(client):
    cctv.load_config()
    files = {"file": ("frame.jpg", JPEG, "image/jpeg")}
    assert client.post("/api/cctv/camera/frame", files=files, headers=_camera_headers()).status_code == 200
    not_jpeg = client.post(
        "/api/cctv/camera/frame",
        content=b"hello",
        headers={**_camera_headers(), "Content-Type": "image/jpeg"},
    )
    assert not_jpeg.status_code == 400
    empty = client.post(
        "/api/cctv/camera/frame",
        content=b"",
        headers={**_camera_headers(), "Content-Type": "image/jpeg"},
    )
    assert empty.status_code == 400


def test_frame_size_limit(client, monkeypatch):
    cctv.load_config()
    monkeypatch.setattr(config, "CCTV_MAX_FRAME_BYTES", 10)
    response = client.post(
        "/api/cctv/camera/frame",
        content=JPEG,
        headers={**_camera_headers(), "Content-Type": "image/jpeg"},
    )
    assert response.status_code == 413


def test_command_queue_is_delivered_once(client):
    _password_from_config()
    _login(client)
    assert client.post("/api/cctv/command", json={"command": "front"}).status_code == 200
    assert client.post("/api/cctv/command", json={"command": "flash_on"}).status_code == 200
    assert client.post("/api/cctv/command", json={"command": "quality_high"}).status_code == 200
    first = client.post("/api/cctv/camera/heartbeat", json={}, headers=_camera_headers()).json()
    assert first["commands"] == ["front", "flash_on", "quality_high"]
    second = client.post("/api/cctv/camera/heartbeat", json={}, headers=_camera_headers()).json()
    assert second["commands"] == []


def test_viewer_can_pause_and_resume_the_live_stream(client):
    """[촬영 중지]는 폰에 영상을 요청하지 않게 서버가 기억한다(뷰어 단위).

    상태를 계속 조회해도 폰은 streaming_wanted=false 를 받아 데이터·배터리를 아낀다.
    """
    _password_from_config()
    _login(client)
    client.post("/api/cctv/camera/heartbeat", json={"device_name": "거실 폰"}, headers=_camera_headers())
    assert client.get("/api/cctv/status").json()["viewer_paused"] is False

    paused = client.post("/api/cctv/command", json={"command": "stream_off"})
    assert paused.status_code == 200
    assert paused.json()["viewer_paused"] is True
    status = client.get("/api/cctv/status").json()
    assert status["viewer_paused"] is True
    assert status["streaming_wanted"] is False
    # 상태를 다시 조회해도(뷰어가 보고 있어도) 폰에는 전송을 요청하지 않는다
    beat = client.post("/api/cctv/camera/heartbeat", json={}, headers=_camera_headers()).json()
    assert beat["streaming_wanted"] is False
    # stream_on/off 는 폰에 보내는 명령이 아니다(대기열에 쌓이지 않는다)
    assert beat["commands"] == []

    resumed = client.post("/api/cctv/command", json={"command": "stream_on"})
    assert resumed.status_code == 200
    assert resumed.json()["viewer_paused"] is False
    beat = client.post("/api/cctv/camera/heartbeat", json={}, headers=_camera_headers()).json()
    assert beat["streaming_wanted"] is True


def test_viewer_pause_needs_a_device(client):
    _password_from_config()
    _login(client)
    assert client.post("/api/cctv/command", json={"command": "stream_off"}).status_code == 404


def test_command_rejects_unknown(client):
    _password_from_config()
    _login(client)
    response = client.post("/api/cctv/command", json={"command": "format_disk"})
    assert response.status_code == 400


def test_change_password_invalidates_old_password(client):
    cctv.load_config()
    cctv.set_viewer_password("first-pass-1")
    login = client.post("/cctv/login", json={"username": "admin", "password": "first-pass-1"})
    assert login.status_code == 200
    changed = client.post("/api/cctv/settings", json={"new_password": "second-pass-2"})
    assert changed.status_code == 200
    client.post("/cctv/logout", follow_redirects=False)
    assert client.post("/cctv/login", json={"password": "first-pass-1"}).status_code == 401
    assert client.post("/cctv/login", json={"password": "second-pass-2"}).status_code == 200


def test_change_password_requires_six_characters(client):
    _password_from_config()
    _login(client)
    assert client.post("/api/cctv/settings", json={"new_password": "12345"}).status_code == 400


def test_regenerate_camera_token(client):
    _password_from_config()
    _login(client)
    before = _cfg()["camera_token"]
    response = client.post("/api/cctv/settings", json={"regenerate_camera_token": True})
    assert response.status_code == 200
    after = response.json()["camera_token"]
    assert after != before
    old = client.post("/api/cctv/camera/heartbeat", json={}, headers={"X-CCTV-Token": before})
    assert old.status_code == 401
    new = client.post("/api/cctv/camera/heartbeat", json={}, headers={"X-CCTV-Token": after})
    assert new.status_code == 200


def test_token_hint_does_not_leak_full_token(client):
    _password_from_config()
    _login(client)
    status = client.get("/api/cctv/status").json()
    token = _cfg()["camera_token"]
    assert status["camera_token_hint"] != token
    assert token not in json.dumps(status)


def test_mjpeg_stream_sets_viewer_stream_count(client):
    _password_from_config()
    _login(client)
    client.post(
        "/api/cctv/camera/frame",
        content=JPEG,
        headers={**_camera_headers(), "Content-Type": "image/jpeg"},
    )
    with client.stream("GET", "/api/cctv/stream") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("multipart/x-mixed-replace")
        chunk = next(response.iter_bytes())
        assert b"--frame" in chunk
    status = client.get("/api/cctv/status").json()
    assert status["streaming_wanted"] is True


def test_cctv_appears_in_apps_list(client, tmp_path):
    folder = config.APK_DIR / "cctv"
    folder.mkdir(parents=True)
    (folder / "cctv-1.0.0.apk").write_bytes(b"APK")
    (folder / "latest.json").write_text(
        json.dumps(
            {
                "app_id": "cctv",
                "version_code": 1,
                "version_name": "1.0.0",
                "file_name": "cctv-1.0.0.apk",
                "sha256": "0" * 64,
                "size_bytes": 3,
                "updated_at": "2026-11-28T20:00:00",
            }
        ),
        encoding="utf-8",
    )
    response = client.get("/api/apps")
    assert response.status_code == 200
    apps = {item["app_id"]: item for item in response.json()["apps"]}
    assert apps["cctv"]["display_name"] == "초경량 CCTV"
    page = client.get("/apps")
    assert "초경량 CCTV" in page.text


# --- 진단 로그 (앱 오류·스택트레이스 서버 보관) --------------------------------
def test_camera_logs_need_camera_token(client):
    cctv.load_config()
    body = {"logs": ["hello"]}
    assert client.post("/api/cctv/camera/logs", json=body).status_code == 401
    assert client.post("/api/cctv/camera/logs", json=body, headers={"X-CCTV-Token": "nope"}).status_code == 401
    ok = client.post("/api/cctv/camera/logs", json=body, headers=_camera_headers())
    assert ok.status_code == 200
    assert ok.json()["received"] == 1


def test_viewer_logs_need_login(client):
    _password_from_config()
    assert client.get("/api/cctv/logs").status_code == 401
    _login(client)
    response = client.get("/api/cctv/logs")
    assert response.status_code == 200
    assert response.json()["logs"] == []


def test_camera_logs_are_kept_newest_thousand(client):
    cctv.load_config()
    assert cctv.LOG_MAX_LINES == 1000
    lines = ["줄 {}".format(i) for i in range(250)]
    response = client.post(
        "/api/cctv/camera/logs",
        json={"logs": lines, "device_name": "TB371FC", "app_version": "1.0.2"},
        headers=_camera_headers(),
    )
    assert response.status_code == 200
    assert response.json()["received"] == 200  # 한 번에 받는 상한
    assert response.json()["total"] == 200

    _password_from_config()
    _login(client)
    logs = client.get("/api/cctv/logs").json()["logs"]
    assert len(logs) == 200
    assert logs[-1]["line"] == "줄 199"
    assert logs[0]["line"] == "줄 0"
    assert logs[-1]["device"] == "TB371FC"
    assert logs[-1]["version"] == "1.0.2"
    assert logs[-1]["source"] == "push"
    assert logs[-1]["at"]

    # 더 보내면 오래된 것부터 밀려난다
    client.post("/api/cctv/camera/logs", json={"logs": ["새 줄"]}, headers=_camera_headers())
    logs = client.get("/api/cctv/logs").json()["logs"]
    assert len(logs) == 201
    assert logs[-1]["line"] == "새 줄"
    assert client.get("/api/cctv/logs?limit=5").json()["logs"][-1]["line"] == "새 줄"
    assert len(client.get("/api/cctv/logs?limit=5").json()["logs"]) == 5


def test_camera_logs_are_capped_at_thousand(client):
    cctv.load_config()
    for _ in range(6):
        client.post(
            "/api/cctv/camera/logs",
            json={"logs": ["줄 {}".format(i) for i in range(200)]},
            headers=_camera_headers(),
        )
    _password_from_config()
    _login(client)
    logs = client.get("/api/cctv/logs?limit=1000").json()["logs"]
    assert len(logs) == 1000


def test_heartbeat_carries_logs(client):
    _password_from_config()
    _login(client)
    stack = "java.lang.RuntimeException: Fail to connect to camera service\n\tat android.hardware.Camera.native_setup(Native Method)"
    response = client.post(
        "/api/cctv/camera/heartbeat",
        json={
            "battery": 60,
            "device_name": "TB371FC",
            "app_version": "1.0.2",
            "logs": ["[카메라 열기 실패] " + stack],
        },
        headers=_camera_headers(),
    )
    assert response.status_code == 200
    logs = client.get("/api/cctv/logs").json()["logs"]
    assert len(logs) == 1
    assert "RuntimeException" in logs[0]["line"]
    assert "\n" in logs[0]["line"]  # 스택트레이스는 한 덩어리로 보존
    assert logs[0]["source"] == "heartbeat"
    assert logs[0]["device"] == "TB371FC"
    assert client.get("/api/cctv/status").json()["log_lines"] == 1


def test_camera_logs_validate_payload_and_trim(client):
    cctv.load_config()
    assert client.post("/api/cctv/camera/logs", json=["a", "b"], headers=_camera_headers()).json()["received"] == 2
    # v1.0.15: 한 덩어리 문자열도 받아 줄 단위로 나눈다(공용 `/api/apps/<앱>/logs` 와 같은 규칙).
    text = client.post("/api/cctv/camera/logs", json={"logs": "한 줄"}, headers=_camera_headers())
    assert text.status_code == 200
    assert text.json()["received"] == 1
    assert client.post("/api/cctv/camera/logs", json={"logs": 3}, headers=_camera_headers()).status_code == 400
    empty = client.post("/api/cctv/camera/logs", json={}, headers=_camera_headers())
    assert empty.status_code == 200
    long_line = "x" * 5000
    client.post("/api/cctv/camera/logs", json={"logs": [long_line, "   "]}, headers=_camera_headers())
    _password_from_config()
    _login(client)
    logs = client.get("/api/cctv/logs").json()["logs"]
    assert len(logs) == 4  # 빈 줄은 버린다
    assert len(logs[-1]["line"]) < 5000
    assert logs[-1]["line"].endswith("(잘림)")


# --- 다중 기기 (기기별 독립 슬롯) --------------------------------------------
def _cam(device_id: str = "", device_name: str = "") -> dict:
    """프레임·로그 업로드용 헤더(이름은 ASCII 만 헤더로 보낼 수 있다)."""
    headers = dict(_camera_headers())
    if device_id:
        headers["X-CCTV-Device-Id"] = device_id
    if device_name and device_name.isascii():
        headers["X-CCTV-Device-Name"] = device_name
    return headers


def _heartbeat(client: TestClient, device_id: str = "", device_name: str = "", **extra):
    body = {"device_id": device_id, "device_name": device_name}
    body.update(extra)
    return client.post("/api/cctv/camera/heartbeat", json=body, headers=_camera_headers())


def test_device_key_is_normalized():
    assert cctv.normalize_device_key("LENOVO TB371FC") == "lenovo-tb371fc"
    assert cctv.normalize_device_key("  갤럭시 S23+ ") == "갤럭시-s23"
    assert cctv.normalize_device_key("a/b:c") == "a-b-c"
    assert cctv.normalize_device_key("") == ""


def test_two_devices_get_independent_slots(client):
    _password_from_config()
    _login(client)
    first = _heartbeat(client, "dev-a", "LENOVO TB371FC", battery=88, camera="back", quality="mid", fps=3)
    second = _heartbeat(client, "dev-b", "갤럭시 S23+", battery=42, camera="front", quality="high", fps=5)
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["device"] == "dev-a"
    assert second.json()["device"] == "dev-b"

    a = client.get("/api/cctv/status?device=dev-a").json()
    b = client.get("/api/cctv/status?device=dev-b").json()
    assert a["battery"] == 88 and a["camera"] == "back" and a["fps"] == 3
    assert b["battery"] == 42 and b["camera"] == "front" and b["fps"] == 5
    assert a["device_name"] == "LENOVO TB371FC"
    assert b["device_name"] == "갤럭시 S23+"
    assert a["device_count"] == 2


def test_device_frames_are_kept_separately(client):
    _password_from_config()
    _login(client)
    _heartbeat(client, "dev-a", "폰 A")
    _heartbeat(client, "dev-b", "폰 B")
    a_frame = JPEG + b"A"
    b_frame = JPEG + b"B"
    assert client.post(
        "/api/cctv/camera/frame",
        content=a_frame,
        headers={**_cam("dev-a", "폰 A"), "Content-Type": "image/jpeg"},
    ).status_code == 200
    assert client.post(
        "/api/cctv/camera/frame",
        content=b_frame,
        headers={**_cam("dev-b", "폰 B"), "Content-Type": "image/jpeg"},
    ).status_code == 200

    assert client.get("/api/cctv/frame?device=dev-a").content == a_frame
    assert client.get("/api/cctv/frame?device=dev-b").content == b_frame
    assert client.get("/api/cctv/status?device=dev-a").json()["frame_seq"] == 1
    assert client.get("/api/cctv/status?device=dev-b").json()["frame_seq"] == 1


def test_devices_endpoint_lists_all(client):
    _password_from_config()
    _login(client)
    _heartbeat(client, "dev-a", "LENOVO TB371FC", battery=77)
    _heartbeat(client, "dev-b", "갤럭시 S23+", battery=31)
    response = client.get("/api/cctv/devices")
    assert response.status_code == 200
    data = response.json()
    assert data["count"] == 2
    keys = [item["device"] for item in data["devices"]]
    assert set(keys) == {"dev-a", "dev-b"}
    assert all(item["online"] for item in data["devices"])
    assert data["selected"] in keys
    assert client.get("/api/cctv/devices").json()["devices"][0]["battery"] in (77, 31)


def test_devices_endpoint_requires_login(client):
    assert client.get("/api/cctv/devices").status_code == 401


def test_default_selection_is_recent_online_device(client, monkeypatch):
    _password_from_config()
    _login(client)
    start = cctv._now()
    monkeypatch.setattr(cctv, "_now", lambda: start)
    _heartbeat(client, "dev-a", "폰 A", battery=50)
    monkeypatch.setattr(cctv, "_now", lambda: start + 3)
    _heartbeat(client, "dev-b", "폰 B", battery=60)
    # 기기를 지정하지 않으면 가장 최근에 들은 기기
    assert client.get("/api/cctv/status").json()["device"] == "dev-b"
    # A 가 20초 넘게 조용해 오프라인이 되면 온라인 기기를 고른다
    monkeypatch.setattr(cctv, "_now", lambda: start + 40)
    status = client.get("/api/cctv/status").json()
    assert status["device"] in ("dev-a", "dev-b")
    assert status["camera_online"] is False


def test_viewer_activity_is_per_device(client):
    """한 기기를 보는 것이 다른 기기의 전송을 깨우지 않는다."""
    _password_from_config()
    _login(client)
    _heartbeat(client, "dev-a", "폰 A")
    _heartbeat(client, "dev-b", "폰 B")
    client.post("/api/cctv/camera/frame", content=JPEG, headers=_cam("dev-a", "폰 A"))
    assert client.get("/api/cctv/frame?device=dev-a").status_code == 200

    a = _heartbeat(client, "dev-a", "폰 A").json()
    b = _heartbeat(client, "dev-b", "폰 B").json()
    assert a["streaming_wanted"] is True
    assert b["streaming_wanted"] is False
    devices = {item["device"]: item for item in client.get("/api/cctv/devices").json()["devices"]}
    assert devices["dev-a"]["streaming_wanted"] is True
    assert devices["dev-b"]["streaming_wanted"] is False


def test_commands_go_to_the_selected_device_only(client):
    _password_from_config()
    _login(client)
    _heartbeat(client, "dev-a", "폰 A")
    _heartbeat(client, "dev-b", "폰 B")
    assert client.post("/api/cctv/command", json={"command": "flash_on", "device": "dev-a"}).status_code == 200
    assert client.post("/api/cctv/command", json={"command": "front", "device": "dev-b"}).status_code == 200
    a = _heartbeat(client, "dev-a", "폰 A").json()
    b = _heartbeat(client, "dev-b", "폰 B").json()
    assert a["commands"] == ["flash_on"]
    assert b["commands"] == ["front"]
    # 한 번 꺼내면 사라진다
    assert _heartbeat(client, "dev-a", "폰 A").json()["commands"] == []


def test_command_device_can_come_from_query(client):
    _password_from_config()
    _login(client)
    _heartbeat(client, "dev-a", "폰 A")
    _heartbeat(client, "dev-b", "폰 B")
    response = client.post("/api/cctv/command?device=dev-b", json={"command": "quality_low"})
    assert response.status_code == 200
    assert response.json()["device"] == "dev-b"
    assert _heartbeat(client, "dev-b", "폰 B").json()["commands"] == ["quality_low"]
    assert _heartbeat(client, "dev-a", "폰 A").json()["commands"] == []


def test_fps_command_queues_choice(client):
    _password_from_config()
    _login(client)
    _heartbeat(client, "dev-a", "폰 A")
    response = client.post("/api/cctv/command", json={"command": "fps", "fps": 5, "device": "dev-a"})
    assert response.status_code == 200
    assert response.json()["command"] == "fps_5"
    assert _heartbeat(client, "dev-a", "폰 A").json()["commands"] == ["fps_5"]

    # fps_8 형태도 받는다
    assert client.post("/api/cctv/command", json={"command": "fps_8", "device": "dev-a"}).status_code == 200
    assert _heartbeat(client, "dev-a", "폰 A").json()["commands"] == ["fps_8"]


def test_fps_command_rejects_unsupported_value(client):
    _password_from_config()
    _login(client)
    _heartbeat(client, "dev-a", "폰 A")
    for bad in (4, 0, 60, "fast"):
        response = client.post("/api/cctv/command", json={"command": "fps", "fps": bad, "device": "dev-a"})
        assert response.status_code == 400, bad
    assert cctv.FPS_CHOICES == (1, 2, 3, 5, 8, 10)


def test_heartbeat_reports_fps_and_fps_choices(client):
    _password_from_config()
    _login(client)
    response = _heartbeat(client, "dev-a", "폰 A", fps=8)
    assert response.json()["fps_choices"] == [1, 2, 3, 5, 8, 10]
    assert client.get("/api/cctv/status?device=dev-a").json()["fps"] == 8


def test_device_id_keeps_slot_when_name_changes(client):
    _password_from_config()
    _login(client)
    _heartbeat(client, "dev-a", "예전 이름", battery=10)
    _heartbeat(client, "dev-a", "새 이름", battery=20)
    data = client.get("/api/cctv/devices").json()
    assert data["count"] == 1
    status = client.get("/api/cctv/status?device=dev-a").json()
    assert status["device_name"] == "새 이름"
    assert status["battery"] == 20


def test_unknown_device_returns_404(client):
    _password_from_config()
    _login(client)
    _heartbeat(client, "dev-a", "폰 A")
    assert client.get("/api/cctv/frame?device=nope").status_code == 404
    assert client.get("/api/cctv/stream?device=nope").status_code == 404
    assert client.get("/api/cctv/status?device=nope").json()["camera_online"] is False


def test_logs_can_be_filtered_by_device(client):
    cctv.load_config()
    client.post(
        "/api/cctv/camera/logs",
        json={"logs": ["A 로그"], "device_id": "dev-a", "device_name": "폰 A"},
        headers=_camera_headers(),
    )
    client.post(
        "/api/cctv/camera/logs",
        json={"logs": ["B 로그"], "device_id": "dev-b", "device_name": "폰 B"},
        headers=_camera_headers(),
    )
    _password_from_config()
    _login(client)
    all_logs = client.get("/api/cctv/logs").json()["logs"]
    assert len(all_logs) == 2
    a_logs = client.get("/api/cctv/logs?device=dev-a").json()["logs"]
    assert [item["line"] for item in a_logs] == ["A 로그"]
    assert a_logs[0]["device_key"] == "dev-a"


def test_stream_selects_device(client):
    _password_from_config()
    _login(client)
    _heartbeat(client, "dev-a", "폰 A")
    _heartbeat(client, "dev-b", "폰 B")
    client.post("/api/cctv/camera/frame", content=JPEG, headers=_cam("dev-b", "폰 B"))
    with client.stream("GET", "/api/cctv/stream?device=dev-b") as response:
        assert response.status_code == 200
        chunk = next(response.iter_bytes())
        assert b"--frame" in chunk
    devices = {item["device"]: item for item in client.get("/api/cctv/devices").json()["devices"]}
    assert devices["dev-b"]["streaming_wanted"] is True
    assert devices["dev-a"]["streaming_wanted"] is False


def test_legacy_name_slot_is_merged_when_device_id_appears(client):
    """v1.0.3(이름으로만 등록) → v1.0.4(device_id) 로 올려도 같은 폰이 두 탭으로 보이지 않는다."""
    _password_from_config()
    _login(client)
    # v1.0.3: device_id 없이 이름만
    _heartbeat(client, "", "LENOVO TB371FC", battery=90)
    assert client.get("/api/cctv/devices").json()["count"] == 1
    client.post("/api/cctv/command", json={"command": "flash_on"})

    # v1.0.4: 같은 이름 + 고유 ID — 옛 자리를 합치고 명령도 넘겨받는다
    response = _heartbeat(client, "8f1c-uuid", "LENOVO TB371FC", battery=91)
    assert response.status_code == 200
    # 합치면서 옛 자리에 쌓여 있던 명령도 그 하트비트로 전달된다
    assert response.json()["commands"] == ["flash_on"]
    data = client.get("/api/cctv/devices").json()
    assert data["count"] == 1, data
    assert data["devices"][0]["device"] == "8f1c-uuid"
    assert data["devices"][0]["battery"] == 91
    assert _heartbeat(client, "8f1c-uuid", "LENOVO TB371FC").json()["commands"] == []


# ---------------------------------------------------------------------------
# 폰에 저장된 녹화(구간) — 목록·요청·업로드·재생
# ---------------------------------------------------------------------------
def _zip_of_recording(frames, audio=b"", started_at=1764402600000, duration_ms=60000) -> bytes:
    """폰이 만드는 zip 과 같은 모양(프레임 f<offset>.jpg + audio.aac + meta.json)."""
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for offset in frames:
            archive.writestr("frames/f%08d.jpg" % offset, JPEG + bytes([offset % 256]))
        if audio:
            archive.writestr("audio.aac", audio)
        archive.writestr(
            "meta.json",
            json.dumps({"started_at": started_at, "duration_ms": duration_ms, "frames": len(frames)}),
        )
    return buffer.getvalue()


def _send_index(client, recordings, device_id="rec-dev", device_name="거실 폰", **extra):
    body = {
        "device_id": device_id,
        "device_name": device_name,
        "recordings": recordings,
        "total_bytes": sum(int(item.get("bytes") or 0) for item in recordings),
        "capacity_bytes": 1024 * 1024 * 1024,
    }
    body.update(extra)
    return client.post("/api/cctv/camera/recordings/index", json=body, headers=_camera_headers())


def _entry(segment, started_at=1764402600000, frames=3, audio=True, size=3000):
    return {
        "id": segment,
        "started_at": started_at,
        "duration_ms": 60000,
        "frames": frames,
        "has_audio": audio,
        "bytes": size,
    }


def test_recording_index_is_listed_for_the_viewer(client):
    _password_from_config()
    response = _send_index(client, [_entry("seg-1", 1764402600000), _entry("seg-2", 1764402660000)])
    assert response.status_code == 200, response.text
    assert response.json()["count"] == 2

    _login(client)
    data = client.get("/api/cctv/recordings?device=rec-dev").json()
    assert data["count"] == 2
    assert [item["id"] for item in data["recordings"]] == ["seg-1", "seg-2"]
    assert data["recordings"][0]["has_audio"] is True
    assert data["recordings"][0]["cached"] is False
    assert data["total_bytes"] == 6000
    assert data["capacity_bytes"] == 1024 * 1024 * 1024


def test_recording_index_ignores_unsafe_names(client):
    cctv.load_config()
    response = _send_index(client, [_entry("../etc/passwd"), _entry("seg-good"), {"id": ""}])
    assert response.status_code == 200
    assert response.json()["count"] == 1


def test_recording_request_is_delivered_on_next_heartbeat(client):
    _password_from_config()
    _send_index(client, [_entry("seg-1")])
    _login(client)

    queued = client.post("/api/cctv/recordings/request", json={"segment": "seg-1", "device": "rec-dev"})
    assert queued.status_code == 200
    assert queued.json()["state"] == "queued"

    heartbeat = _heartbeat(client, "rec-dev", "거실 폰").json()
    assert heartbeat["recording_request"]["segment"] == "seg-1"

    # 폰이 시간 안에 올리지 못하면 요청을 버리고 오류를 남긴다
    cctv._state.devices["rec-dev"].recording_request["at"] -= 600
    assert _heartbeat(client, "rec-dev", "거실 폰").json()["recording_request"] is None
    status = client.get("/api/cctv/recordings/status?device=rec-dev&segment=seg-1").json()
    assert status["state"] == "idle"


def test_recording_request_rejects_unknown_segment(client):
    _password_from_config()
    _send_index(client, [_entry("seg-1")])
    _login(client)
    response = client.post("/api/cctv/recordings/request", json={"segment": "seg-unknown", "device": "rec-dev"})
    assert response.status_code == 404


def test_recording_upload_serves_frames_and_audio(client):
    _password_from_config()
    _send_index(client, [_entry("seg-1", frames=3)])
    _login(client)
    client.post("/api/cctv/recordings/request", json={"segment": "seg-1", "device": "rec-dev"})

    payload = _zip_of_recording([0, 333, 666], audio=b"AUDIOSTREAM")
    upload = client.post(
        "/api/cctv/camera/recordings/upload?segment=seg-1",
        content=payload,
        headers={**_camera_headers(), "X-CCTV-Device-Id": "rec-dev", "Content-Type": "application/zip"},
    )
    assert upload.status_code == 200, upload.text
    assert upload.json()["frames"] == 3
    assert upload.json()["audio"] is True

    # 업로드가 끝나면 대기 요청은 사라진다
    assert _heartbeat(client, "rec-dev", "거실 폰").json()["recording_request"] is None

    status = client.get("/api/cctv/recordings/status?device=rec-dev&segment=seg-1").json()
    assert status["state"] == "ready"
    assert status["frames"] == [0, 333, 666]
    assert status["audio"] is True
    assert status["started_at"] == 1764402600000

    frame = client.get("/api/cctv/recordings/frame?device=rec-dev&segment=seg-1&offset=333")
    assert frame.status_code == 200
    assert frame.headers["content-type"] == "image/jpeg"
    assert frame.content.startswith(b"\xff\xd8")

    # 살짝 어긋난 offset 은 가까운 프레임으로 맞춰 준다
    nearby = client.get("/api/cctv/recordings/frame?device=rec-dev&segment=seg-1&offset=340")
    assert nearby.status_code == 200
    assert nearby.content == frame.content

    audio = client.get("/api/cctv/recordings/audio?device=rec-dev&segment=seg-1")
    assert audio.status_code == 200
    assert audio.content == b"AUDIOSTREAM"
    assert audio.headers["content-type"] == "audio/aac"

    # 소리 되감기(Range)도 받아 준다
    part = client.get(
        "/api/cctv/recordings/audio?device=rec-dev&segment=seg-1",
        headers={"Range": "bytes=2-5"},
    )
    assert part.status_code == 206
    assert part.content == b"DIOS"


def test_recording_without_audio_is_reported(client):
    _password_from_config()
    _send_index(client, [_entry("seg-2", audio=False)])
    _login(client)
    client.post("/api/cctv/recordings/request", json={"segment": "seg-2", "device": "rec-dev"})
    client.post(
        "/api/cctv/camera/recordings/upload?segment=seg-2",
        content=_zip_of_recording([10, 20], audio=b""),
        headers={**_camera_headers(), "X-CCTV-Device-Id": "rec-dev"},
    )
    status = client.get("/api/cctv/recordings/status?device=rec-dev&segment=seg-2").json()
    assert status["state"] == "ready"
    assert status["audio"] is False
    assert client.get("/api/cctv/recordings/audio?device=rec-dev&segment=seg-2").status_code == 404


def test_recording_endpoints_need_login_and_token(client):
    _password_from_config()
    _send_index(client, [_entry("seg-1")])
    # 로그인하지 않은 뷰어는 목록·상태·사진·소리를 볼 수 없다
    assert client.get("/api/cctv/recordings").status_code == 401
    assert client.get("/api/cctv/recordings/status?segment=seg-1").status_code == 401
    assert client.get("/api/cctv/recordings/frame?segment=seg-1&offset=0").status_code == 401
    assert client.get("/api/cctv/recordings/audio?segment=seg-1").status_code == 401
    assert client.post("/api/cctv/recordings/request", json={"segment": "seg-1"}).status_code == 401
    # 카메라 토큰이 없으면 목록·업로드를 받지 않는다
    assert client.post("/api/cctv/camera/recordings/index", json={"recordings": []}).status_code == 401
    assert client.post("/api/cctv/camera/recordings/upload?segment=seg-1", content=b"PK").status_code == 401


def test_recording_upload_validates_segment_name_and_zip(client):
    cctv.load_config()
    bad = client.post(
        "/api/cctv/camera/recordings/upload?segment=..%2Fescape",
        content=_zip_of_recording([0]),
        headers={**_camera_headers(), "X-CCTV-Device-Id": "rec-dev"},
    )
    assert bad.status_code == 400
    not_zip = client.post(
        "/api/cctv/camera/recordings/upload?segment=seg-x",
        content=b"not a zip",
        headers={**_camera_headers(), "X-CCTV-Device-Id": "rec-dev"},
    )
    assert not_zip.status_code == 400
    empty = client.post(
        "/api/cctv/camera/recordings/upload?segment=seg-x",
        content=b"",
        headers={**_camera_headers(), "X-CCTV-Device-Id": "rec-dev"},
    )
    assert empty.status_code == 400


def test_recording_cache_limit_is_100mb_on_fallback_role(monkeypatch):
    """예비 서버(Render 512MB)는 CCTV 녹화 사본 상한이 기본 100MB 다(주 서버는 2GB)."""
    monkeypatch.delenv("CCTV_CACHE_MAX_BYTES", raising=False)
    monkeypatch.delenv("CCTV_RECORDING_CACHE_MB", raising=False)
    monkeypatch.setenv("SERVER_ROLE", "fallback")
    assert config._cctv_cache_max_bytes() == 100 * 1024 * 1024
    monkeypatch.setenv("SERVER_ROLE", "primary")
    assert config._cctv_cache_max_bytes() == 2048 * 1024 * 1024
    monkeypatch.setenv("CCTV_CACHE_MAX_BYTES", str(50 * 1024 * 1024))
    assert config._cctv_cache_max_bytes() == 50 * 1024 * 1024


def test_recording_upload_rejects_body_over_limit_while_streaming(client, monkeypatch):
    """본문을 통째로 메모리에 올리지 않고 받다가 상한을 넘으면 바로 413 으로 버린다."""
    cctv.load_config()
    monkeypatch.setenv("CCTV_UPLOAD_MAX_BYTES", "2000")
    payload = _zip_of_recording([0, 100], audio=b"x" * 5000)
    assert len(payload) > 2000
    response = client.post(
        "/api/cctv/camera/recordings/upload?segment=seg-big",
        content=payload,
        headers={**_camera_headers(), "X-CCTV-Device-Id": "rec-dev"},
    )
    assert response.status_code == 413
    # 남은 조각 파일이 디스크에 남지 않는다
    root = Path(config.CCTV_RECORDING_DIR)
    assert not list(root.rglob("*.upload.zip")) if root.exists() else True


def test_recordings_list_reports_cache_limit(client, monkeypatch):
    monkeypatch.setattr(config, "CCTV_CACHE_MAX_BYTES", 77 * 1024 * 1024)
    _password_from_config()
    _send_index(client, [_entry("seg-1")])
    _login(client)
    body = client.get("/api/cctv/recordings").json()
    assert body["cache_limit_bytes"] == 77 * 1024 * 1024
    assert body["cache_used_bytes"] == 0


def test_recording_cache_prunes_oldest_when_over_limit(client, monkeypatch):
    monkeypatch.setattr(config, "CCTV_CACHE_MAX_BYTES", 1024 * 1024)
    _password_from_config()
    _send_index(client, [_entry("seg-1"), _entry("seg-2"), _entry("seg-3")])
    _login(client)
    for segment in ("seg-1", "seg-2", "seg-3"):
        client.post("/api/cctv/recordings/request", json={"segment": segment, "device": "rec-dev"})
        # 구간마다 0.6MB 씩 → 1MB 상한을 넘으므로 오래된 것부터 지워진다
        blob = _zip_of_recording([0, 100], audio=b"x" * (600 * 1024))
        client.post(
            "/api/cctv/camera/recordings/upload?segment=" + segment,
            content=blob,
            headers={**_camera_headers(), "X-CCTV-Device-Id": "rec-dev"},
        )
    states = {
        segment: client.get("/api/cctv/recordings/status?device=rec-dev&segment=" + segment).json()["state"]
        for segment in ("seg-1", "seg-2", "seg-3")
    }
    assert states["seg-3"] == "ready"      # 가장 최근 것은 남는다
    assert states["seg-1"] != "ready"      # 상한을 넘으면 오래된 것부터 지운다
    assert states["seg-2"] != "ready"


def test_index_drops_server_copy_of_segment_deleted_on_phone(client):
    _password_from_config()
    _send_index(client, [_entry("seg-1"), _entry("seg-2")])
    _login(client)
    client.post("/api/cctv/recordings/request", json={"segment": "seg-1", "device": "rec-dev"})
    client.post(
        "/api/cctv/camera/recordings/upload?segment=seg-1",
        content=_zip_of_recording([0]),
        headers={**_camera_headers(), "X-CCTV-Device-Id": "rec-dev"},
    )
    assert client.get("/api/cctv/recordings/status?device=rec-dev&segment=seg-1").json()["state"] == "ready"

    # 폰이 순환 삭제로 seg-1 을 지웠다면 서버 사본도 사라진다
    _send_index(client, [_entry("seg-2")])
    assert client.get("/api/cctv/recordings/status?device=rec-dev&segment=seg-1").json()["state"] == "missing"


def test_status_reports_recording_state(client):
    _password_from_config()
    _login(client)
    _send_index(client, [_entry("seg-1")])
    _heartbeat(client, "rec-dev", "거실 폰", recording=True)
    status = client.get("/api/cctv/status?device=rec-dev").json()
    assert status["recording"] is True
    assert status["recorded_segments"] == 1
    assert status["recorded_bytes"] == 3000
    assert status["storage_limit_bytes"] == 1024 * 1024 * 1024


def test_viewer_page_has_recording_card(client):
    _password_from_config()
    _login(client)
    page = client.get("/cctv").text
    assert "녹화 보기" in page
    assert "/api/cctv/recordings" in page
    assert "recFrame" in page
    assert "recSeek" in page


def test_recording_audio_m4a_is_served_as_mp4(client):
    _password_from_config()
    _send_index(client, [_entry("seg-m4a")])
    _login(client)
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("frames/f00000000.jpg", JPEG)
        archive.writestr("audio.m4a", b"\x00\x00\x00\x18ftypM4A ")
        archive.writestr("meta.json", json.dumps({"started_at": 1, "duration_ms": 5000}))
    client.post(
        "/api/cctv/camera/recordings/upload?segment=seg-m4a",
        content=buffer.getvalue(),
        headers={**_camera_headers(), "X-CCTV-Device-Id": "rec-dev"},
    )
    audio = client.get("/api/cctv/recordings/audio?device=rec-dev&segment=seg-m4a")
    assert audio.status_code == 200
    assert audio.headers["content-type"] == "audio/mp4"
    assert audio.content.startswith(b"\x00\x00\x00\x18ftyp")


# ---------------------------------------------------------------------------
# v1.0.8: 저장한 영상 지우기(폰에 요청) · zip 내려받기 · 설정 백업
# ---------------------------------------------------------------------------
def test_viewer_can_delete_a_recording_on_the_phone(client):
    _password_from_config()
    _send_index(client, [_entry("seg-1"), _entry("seg-2", started_at=1764402660000)])
    _login(client)
    # 한 구간을 폰에서 받아 두면 서버 사본도 생긴다
    client.post("/api/cctv/recordings/request", json={"segment": "seg-1", "device": "rec-dev"})
    client.post(
        "/api/cctv/camera/recordings/upload?segment=seg-1",
        content=_zip_of_recording([0, 333], audio=b"AUDIO"),
        headers={**_camera_headers(), "X-CCTV-Device-Id": "rec-dev"},
    )
    assert client.get("/api/cctv/recordings/status?device=rec-dev&segment=seg-1").json()["state"] == "ready"

    response = client.post("/api/cctv/recordings/delete", json={"segments": ["seg-1"], "device": "rec-dev"})
    assert response.status_code == 200, response.text
    assert response.json()["requested"] == ["seg-1"]
    assert response.json()["on_phone"] == 1

    # 서버 목록·재생 사본에서 바로 빠진다
    data = client.get("/api/cctv/recordings?device=rec-dev").json()
    assert [item["id"] for item in data["recordings"]] == ["seg-2"]
    assert data["total_bytes"] == 3000
    assert client.get("/api/cctv/recordings/status?device=rec-dev&segment=seg-1").json()["state"] in ("missing", "idle")

    # 폰에는 다음 하트비트로 삭제 요청이 전달되고, 한 번 전달하면 비운다
    first = _heartbeat(client, "rec-dev", "거실 폰").json()
    assert first["recording_delete"]["segments"] == ["seg-1"]
    assert _heartbeat(client, "rec-dev", "거실 폰").json()["recording_delete"] is None


def test_recording_delete_needs_login_and_valid_segment(client):
    _password_from_config()
    _send_index(client, [_entry("seg-1")])
    assert client.post("/api/cctv/recordings/delete", json={"segments": ["seg-1"]}).status_code == 401
    _login(client)
    assert client.post("/api/cctv/recordings/delete", json={"segments": []}).status_code == 400
    assert client.post("/api/cctv/recordings/delete", json={"segments": ["../etc"]}).status_code == 400


def test_viewer_can_download_a_recording_as_zip(client):
    import io
    import zipfile

    _password_from_config()
    _send_index(client, [_entry("seg-1", frames=2, audio=True)])
    _login(client)
    client.post("/api/cctv/recordings/request", json={"segment": "seg-1", "device": "rec-dev"})
    client.post(
        "/api/cctv/camera/recordings/upload?segment=seg-1",
        content=_zip_of_recording([0, 500], audio=b"AUDIOSTREAM"),
        headers={**_camera_headers(), "X-CCTV-Device-Id": "rec-dev"},
    )

    download = client.get("/api/cctv/recordings/download?device=rec-dev&segment=seg-1")
    assert download.status_code == 200, download.text
    assert download.headers["content-type"] == "application/zip"
    assert "attachment" in download.headers["content-disposition"]
    assert "cctv-seg-1.zip" in download.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        names = archive.namelist()
        assert "frames/f00000000.jpg" in names
        assert "frames/f00000500.jpg" in names
        assert "audio.m4a" in names or "audio.aac" in names
        assert "meta.json" in names
        meta = json.loads(archive.read("meta.json").decode("utf-8"))
        assert meta["id"] == "seg-1"
        assert meta["frames"] == 2

    # 아직 폰에서 올라오지 않은 구간은 404 (재생부터 하라고 알려 준다)
    _send_index(client, [_entry("seg-1"), _entry("seg-9", started_at=1764402700000)])
    missing = client.get("/api/cctv/recordings/download?device=rec-dev&segment=seg-9")
    assert missing.status_code == 404
    # 로그인하지 않으면 내려받기도 안 된다
    client.cookies.clear()
    assert client.get("/api/cctv/recordings/download?device=rec-dev&segment=seg-1").status_code == 401


def test_recording_flow_works_on_fallback_role(client, monkeypatch):
    """예비 서버(Render) 역할에서도 구간 목록·재생·내려받기·지우기 요청이 모두 동작한다."""
    import io
    import zipfile

    monkeypatch.setattr(config, "SERVER_ROLE", "fallback")
    monkeypatch.setattr(config, "CCTV_CACHE_MAX_BYTES", 100 * 1024 * 1024)
    monkeypatch.delenv("CCTV_UPLOAD_MAX_BYTES", raising=False)
    assert cctv._recording_upload_max_bytes() == 80 * 1024 * 1024  # 예비 서버 업로드 상한
    _password_from_config()
    _send_index(client, [_entry("seg-1", frames=2), _entry("seg-2", started_at=1764402700000)])
    _login(client)

    listing = client.get("/api/cctv/recordings?device=rec-dev").json()
    assert listing["count"] == 2
    assert listing["cache_limit_bytes"] == 100 * 1024 * 1024

    assert client.post("/api/cctv/recordings/request", json={"segment": "seg-1", "device": "rec-dev"}).json()["state"] == "queued"
    upload = client.post(
        "/api/cctv/camera/recordings/upload?segment=seg-1",
        content=_zip_of_recording([0, 500], audio=b"AUDIOSTREAM"),
        headers={**_camera_headers(), "X-CCTV-Device-Id": "rec-dev"},
    )
    assert upload.status_code == 200, upload.text
    assert upload.json()["frames"] == 2

    status = client.get("/api/cctv/recordings/status?device=rec-dev&segment=seg-1").json()
    assert status["state"] == "ready"
    frame = client.get("/api/cctv/recordings/frame?device=rec-dev&segment=seg-1&offset=0")
    assert frame.status_code == 200
    assert frame.headers["content-type"] == "image/jpeg"
    audio = client.get("/api/cctv/recordings/audio?device=rec-dev&segment=seg-1")
    assert audio.status_code == 200

    download = client.get("/api/cctv/recordings/download?device=rec-dev&segment=seg-1")
    assert download.status_code == 200
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        assert "frames/f00000500.jpg" in archive.namelist()

    deleted = client.post("/api/cctv/recordings/delete", json={"device": "rec-dev", "segments": ["seg-1"]})
    assert deleted.status_code == 200
    assert deleted.json()["on_phone"] == 1  # 폰에 지우라고 요청이 쌓인다
    after = client.get("/api/cctv/recordings?device=rec-dev").json()
    assert [item["id"] for item in after["recordings"]] == ["seg-2"]
    assert client.get("/api/cctv/recordings/download?device=rec-dev&segment=seg-1").status_code == 404


def test_viewer_recording_time_uses_full_date_and_seconds(client):
    """구간 시각은 앱과 같은 `YYYY-MM-DD HH:MM:SS` 로 보여 준다(v1.0.10)."""
    _password_from_config()
    _login(client)
    page = client.get("/cctv").text
    assert "getFullYear()" in page
    assert "getSeconds()" in page
    # 예전 '월/일' 표기는 쓰지 않는다.
    assert "'월 ' +" not in page


def test_viewer_page_has_recording_download_and_delete(client):
    _password_from_config()
    _login(client)
    page = client.get("/cctv").text
    assert "⬇ 내려받기" in page
    assert "🗑 지우기" in page
    assert "/api/cctv/recordings/download" in page
    assert "/api/cctv/recordings/delete" in page


def _settings_payload(**extra):
    settings = {
        "server": "https://168.110.24.43.sslip.io",
        "device_name": "거실 4.4폰",
        "quality": "mid",
        "fps": 3,
        "auto_start": True,
        "auto_update": True,
        "record_enabled": True,
        "sound_enabled": True,
        "storage_gb": 2,
        "preview_enabled": True,
        "flash": False,
        "camera": "back",
    }
    settings.update(extra)
    return settings


def test_settings_backups_save_list_load_delete(client):
    _password_from_config()
    headers = _camera_headers()

    empty = client.get("/api/apps/cctv/settings-backups", headers=headers)
    assert empty.status_code == 200
    assert empty.json()["count"] == 0

    saved = client.post(
        "/api/apps/cctv/settings-backups",
        json={"name": "거실 설정", "device_name": "거실 4.4폰", "settings": _settings_payload()},
        headers=headers,
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["created"] is True
    backup_id = saved.json()["backup"]["id"]
    assert saved.json()["backup"]["keys"] == 12

    # v1.0.9: 같은 이름으로 다시 저장해도 덮어쓰지 않고 새 백업으로 남는다.
    again = client.post(
        "/api/apps/cctv/settings-backups",
        json={"name": "거실 설정", "device_name": "거실 4.4폰", "settings": _settings_payload(storage_gb=8)},
        headers=headers,
    )
    assert again.status_code == 200
    assert again.json()["created"] is True
    second_id = again.json()["backup"]["id"]
    assert second_id != backup_id

    listing = client.get("/api/apps/cctv/settings-backups", headers=headers).json()
    assert listing["count"] == 2
    assert listing["backups"][0]["name"] == "거실 설정"
    assert "settings" not in listing["backups"][0]      # 목록에는 본문을 싣지 않는다

    detail = client.get("/api/apps/cctv/settings-backups/" + backup_id, headers=headers)
    assert detail.status_code == 200
    assert detail.json()["backup"]["settings"]["storage_gb"] == 2
    assert detail.json()["backup"]["settings"]["device_name"] == "거실 4.4폰"
    newer = client.get("/api/apps/cctv/settings-backups/" + second_id, headers=headers)
    assert newer.json()["backup"]["settings"]["storage_gb"] == 8

    deleted = client.delete("/api/apps/cctv/settings-backups/" + backup_id, headers=headers)
    assert deleted.status_code == 200
    # 지운 것만 사라지고 다른 백업은 그대로 남는다.
    assert client.get("/api/apps/cctv/settings-backups", headers=headers).json()["count"] == 1
    assert client.get("/api/apps/cctv/settings-backups/" + backup_id, headers=headers).status_code == 404
    assert client.get("/api/apps/cctv/settings-backups/" + second_id, headers=headers).status_code == 200
    assert client.delete("/api/apps/cctv/settings-backups/" + backup_id, headers=headers).status_code == 404


def test_settings_backups_keep_every_save_as_its_own_file(client):
    """같은 이름을 반복해 저장해도 파일 하나씩 따로 쌓여 이력이 모두 남는다."""
    _password_from_config()
    headers = _camera_headers()
    ids = []
    for gb in (1, 2, 4):
        response = client.post(
            "/api/apps/cctv/settings-backups",
            json={"name": "같은 이름", "settings": _settings_payload(storage_gb=gb)},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()["created"] is True
        ids.append(response.json()["backup"]["id"])
    assert len(set(ids)) == 3

    folder = config.CCTV_SETTINGS_BACKUP_DIR / "cctv"
    files = sorted(path.name for path in folder.glob("*.json"))
    assert files == sorted(backup_id + ".json" for backup_id in ids)
    # 예전 한 파일 방식(backups.json)은 더 이상 만들지 않는다.
    assert not (folder / "backups.json").exists()

    listing = client.get("/api/apps/cctv/settings-backups", headers=headers).json()
    assert listing["count"] == 3
    assert all(item["name"] == "같은 이름" for item in listing["backups"])
    stored = {
        json.loads((folder / (backup_id + ".json")).read_text(encoding="utf-8"))["backup"]["settings"]["storage_gb"]
        for backup_id in ids
    }
    assert stored == {1, 2, 4}


def test_settings_backups_read_old_single_file_and_migrate_it(client):
    """예전 backups.json(목록 한 파일)은 그대로 읽히고, 별도 파일로 옮겨진다."""
    _password_from_config()
    headers = _camera_headers()
    folder = config.CCTV_SETTINGS_BACKUP_DIR / "cctv"
    folder.mkdir(parents=True, exist_ok=True)
    legacy = {
        "app_id": "cctv",
        "updated_at": "2026-11-29T10:00:00+09:00",
        "backups": [
            {
                "id": "aaaa1111bbbb",
                "name": "예전 백업",
                "device_name": "거실 폰",
                "keys": 1,
                "seq": 1,
                "created_at": "2026-11-29T10:00:00+09:00",
                "updated_at": "2026-11-29T10:00:00+09:00",
                "settings": {"quality": "high"},
            }
        ],
    }
    (folder / "backups.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")

    listing = client.get("/api/apps/cctv/settings-backups", headers=headers).json()
    assert listing["count"] == 1
    assert listing["backups"][0]["id"] == "aaaa1111bbbb"
    assert listing["backups"][0]["name"] == "예전 백업"
    detail = client.get("/api/apps/cctv/settings-backups/aaaa1111bbbb", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["backup"]["settings"]["quality"] == "high"
    # 새 파일로 옮겨지고 원본은 지우지 않고 이름만 바꿔 보관한다.
    assert (folder / "aaaa1111bbbb.json").is_file()
    assert (folder / "backups.json.migrated").is_file()
    assert not (folder / "backups.json").exists()

    # 옮긴 뒤에도 새 백업은 따로 쌓인다.
    saved = client.post(
        "/api/apps/cctv/settings-backups",
        json={"name": "예전 백업", "settings": _settings_payload()},
        headers=headers,
    )
    assert saved.status_code == 200
    assert saved.json()["backup"]["id"] != "aaaa1111bbbb"
    assert client.get("/api/apps/cctv/settings-backups", headers=headers).json()["count"] == 2


def test_settings_backups_limit_and_bad_id(client, monkeypatch):
    _password_from_config()
    headers = _camera_headers()
    monkeypatch.setattr(config, "MAX_SETTINGS_BACKUPS", 2)
    for index in range(2):
        assert client.post(
            "/api/apps/cctv/settings-backups",
            json={"name": f"백업 {index}", "settings": _settings_payload()},
            headers=headers,
        ).status_code == 200
    over = client.post(
        "/api/apps/cctv/settings-backups",
        json={"name": "넘침", "settings": _settings_payload()},
        headers=headers,
    )
    assert over.status_code == 409
    assert "2개" in over.json()["detail"]
    # 폴더를 벗어나는 ID 는 파일을 읽지도 지우지도 않는다.
    assert settings_store.get_backup("cctv", "../../etc/passwd") is None
    assert settings_store.delete_backup("cctv", "../../etc/passwd") is False
    assert client.get("/api/apps/cctv/settings-backups/aaaaaaaaaaaa", headers=headers).status_code == 404


def test_settings_backups_need_camera_token_and_valid_body(client):
    _password_from_config()
    assert client.get("/api/apps/cctv/settings-backups").status_code == 401
    assert client.post("/api/apps/cctv/settings-backups", json={"settings": {}}).status_code == 401
    headers = _camera_headers()
    assert client.post("/api/apps/cctv/settings-backups", json={"settings": "nope"}, headers=headers).status_code == 400
    # 이름을 비워도 저장 시각(초까지)으로 채워 저장한다(v1.0.9).
    auto = client.post(
        "/api/apps/cctv/settings-backups",
        json={"name": "", "settings": {"quality": "high"}},
        headers=headers,
    )
    assert auto.status_code == 200
    name = auto.json()["backup"]["name"]
    assert name.startswith("백업 ")
    assert re.match(r"^백업 \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", name), name


def test_settings_backups_are_stored_outside_the_autodial_db(client):
    """설정 백업은 /data/cctv_settings_backups 의 별도 파일에 저장된다(자동 발신 DB·매크로·녹화와 분리)."""
    _password_from_config()
    saved = client.post(
        "/api/apps/cctv/settings-backups",
        json={"name": "분리 확인", "settings": {"quality": "low"}},
        headers=_camera_headers(),
    )
    backup_id = saved.json()["backup"]["id"]
    path = config.CCTV_SETTINGS_BACKUP_DIR / "cctv" / (backup_id + ".json")
    assert path.is_file()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["app_id"] == "cctv"
    assert data["backup"]["id"] == backup_id
    assert data["backup"]["name"] == "분리 확인"
    assert data["backup"]["settings"]["quality"] == "low"
    # 자동 발신 DB·매크로 백업 폴더는 만들어지지도 건드려지지도 않는다
    assert not (config.MACRO_BACKUP_DIR / "cctv").exists()


def test_viewer_shows_charging_state_text(client):
    """v1.0.8: 뷰어도 배터리 옆에 충전중/충전완료를 구분해 보여 준다."""
    _password_from_config()
    _login(client)
    page = client.get("/cctv").text
    assert "batteryHint" in page
    assert "충전중" in page
    assert "충전완료" in page
    # 하트비트로 온 충전 상세 상태가 /api/cctv/status 에 실린다
    _heartbeat(client, "rec-dev", "거실 폰", battery=87, charging=True, charging_status=2)
    status = client.get("/api/cctv/status?device=rec-dev").json()
    assert status["charging"] is True
    assert status["charging_status"] == 2
