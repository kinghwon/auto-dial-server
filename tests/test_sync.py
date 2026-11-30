"""예비 서버(Render) 동기화 자동 검증 테스트.

실행:  cd projects/auto-dial-server-repo && .venv/bin/python -m pytest tests/test_sync.py -v
"""
from __future__ import annotations

import io
import json
import sqlite3
import tarfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, db, github_release, sync
from app import main as main_module
from app.main import app


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    """모든 데이터 경로를 임시 폴더로 돌리고, 동기화 관련 설정을 초기화한다."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "DB_PATH", data_dir / "autodialer.db")
    monkeypatch.setattr(config, "MEDIA_DIR", data_dir / "media")
    monkeypatch.setattr(config, "APK_DIR", data_dir / "apks")
    monkeypatch.setattr(config, "MACRO_BACKUP_DIR", data_dir / "macro_backups")
    monkeypatch.setattr(config, "CCTV_CONFIG_PATH", data_dir / "cctv_config.json")
    monkeypatch.setattr(config, "CCTV_SETTINGS_BACKUP_DIR", data_dir / "cctv_settings_backups")
    monkeypatch.setattr(config, "COUPON_SETTINGS_BACKUP_DIR", data_dir / "coupon_settings_backups")
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(config, "API_KEY", "")
    monkeypatch.setattr(config, "SYNC_API_KEY", "")
    monkeypatch.setattr(config, "SYNC_SOURCE_URL", "")
    monkeypatch.setattr(config, "SYNC_INTERVAL_SEC", 0)
    monkeypatch.setattr(config, "SERVER_ROLE", "primary")
    # GitHub Release 대체 배포는 기본으로 끈다(테스트가 실제 인터넷에 나가지 않도록).
    monkeypatch.setattr(config, "APK_GITHUB_BASE_URL", "")
    monkeypatch.setattr(config, "APK_GITHUB_MANIFEST_URL", "")
    monkeypatch.setattr(config, "GITHUB_APPS_TOKEN", "")
    main_module._github_manifest_state["at"] = 0.0
    main_module._github_manifest_state["apps"] = {}
    db.init_db()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def _make_schedule(client: TestClient):
    response = client.post(
        "/api/schedules",
        json={
            "name": "동기화 테스트",
            "type": "call",
            "numbers": ["010-1111-0001"],
            "repeat_count": 1,
            "start_at": "2027-01-05T09:00",
            "recurrence": "once",
            "max_call_duration_sec": 15,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["schedule"]


def _read_manifest(payload: bytes) -> dict:
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tar:
        member = tar.extractfile("manifest.json")
        assert member is not None
        return json.loads(member.read().decode("utf-8"))


# --------------------------------------------------------------------------
# 1. 잠금 / 키 검사
# --------------------------------------------------------------------------
def test_export_locked_when_key_not_configured(client):
    response = client.get("/api/sync/export")
    assert response.status_code == 403
    assert "SYNC_API_KEY" in response.text


def test_export_requires_correct_key(client, monkeypatch):
    monkeypatch.setattr(config, "SYNC_API_KEY", "unit-test-sync-key")
    assert client.get("/api/sync/export").status_code == 401
    assert client.get("/api/sync/export", headers={"X-Sync-Key": "wrong"}).status_code == 401
    ok = client.get("/api/sync/export", headers={"X-Sync-Key": "unit-test-sync-key"})
    assert ok.status_code == 200
    assert ok.headers["content-type"] == sync.EXPORT_MEDIA_TYPE
    assert ok.content[:2] == b"\x1f\x8b"  # gzip


def test_status_hides_secrets_and_reports_counts(client, monkeypatch):
    monkeypatch.setattr(config, "SYNC_API_KEY", "unit-test-sync-key")
    monkeypatch.setattr(config, "SYNC_SOURCE_URL", "https://primary.example")
    monkeypatch.setattr(config, "SERVER_ROLE", "fallback")
    _make_schedule(client)
    body = client.get("/api/sync/status", headers={"X-Sync-Key": "unit-test-sync-key"}).json()
    assert body["role"] == "fallback"
    assert body["sync_enabled"] is True
    assert body["source_url"] == "https://primary.example"
    assert body["db"]["schedules"] == 1
    assert "unit-test-sync-key" not in json.dumps(body)


# --------------------------------------------------------------------------
# 2. 내보내기 내용
# --------------------------------------------------------------------------
def test_export_contains_db_and_app_backups(client, monkeypatch):
    monkeypatch.setattr(config, "SYNC_API_KEY", "unit-test-sync-key")
    monkeypatch.setattr(config, "SERVER_ROLE", "primary")
    _make_schedule(client)
    # CCTV 설정 백업·매크로 백업·CCTV 설정 파일을 만들어 둔다
    folder = Path(config.CCTV_SETTINGS_BACKUP_DIR) / "cctv"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "abcd1234efgh.json").write_text(
        json.dumps({"app_id": "cctv", "backup": {"id": "abcd1234efgh", "name": "거실", "settings": {"quality": "mid"}}}),
        encoding="utf-8",
    )
    macro = Path(config.MACRO_BACKUP_DIR) / "auto-touch"
    macro.mkdir(parents=True, exist_ok=True)
    (macro / "backups.json").write_text(
        json.dumps({"app_id": "auto-touch", "backups": [{"id": "aaaabbbbcccc", "name": "매크로1", "macros": []}]}),
        encoding="utf-8",
    )
    Path(config.CCTV_CONFIG_PATH).write_text(json.dumps({"password_hash": "x"}), encoding="utf-8")
    apk = Path(config.APK_DIR) / "auto-touch"
    apk.mkdir(parents=True, exist_ok=True)
    (apk / "latest.json").write_text(json.dumps({"version_name": "1.0.17", "file_name": "a.apk"}), encoding="utf-8")

    payload = client.get("/api/sync/export", headers={"X-Sync-Key": "unit-test-sync-key"}).content
    manifest = _read_manifest(payload)
    assert manifest["format"] == sync.SYNC_FORMAT
    assert manifest["db"]["included"] is True
    assert manifest["counts"]["schedules"] == 1
    names = {item["name"] for item in manifest["files"]}
    assert "data/autodialer.db" in names
    assert "data/cctv_config.json" in names
    assert "data/cctv_settings_backups/cctv/abcd1234efgh.json" in names
    assert "data/macro_backups/auto-touch/backups.json" in names
    assert "data/apks/auto-touch/latest.json" in names


# --------------------------------------------------------------------------
# 3. 복원(다른 서버로 옮기는 상황)
# --------------------------------------------------------------------------
def test_restore_roundtrip_moves_data_to_fallback(client, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "SYNC_API_KEY", "unit-test-sync-key")
    _make_schedule(client)
    payload = sync.build_archive()

    # 예비 서버의 빈 데이터 폴더로 경로를 바꾼다
    other = tmp_path / "fallback-data"
    other.mkdir()
    monkeypatch.setattr(config, "DB_PATH", other / "autodialer.db")
    monkeypatch.setattr(config, "CCTV_CONFIG_PATH", other / "cctv_config.json")

    summary = sync.restore_archive(payload)
    assert summary["db_replaced"] is True
    conn = sqlite3.connect(other / "autodialer.db")
    try:
        assert conn.execute("SELECT COUNT(*) FROM schedules").fetchone()[0] == 1
    finally:
        conn.close()


def test_restore_keeps_old_db_as_pre_sync(client, monkeypatch):
    monkeypatch.setattr(config, "SYNC_API_KEY", "unit-test-sync-key")
    _make_schedule(client)
    payload = sync.build_archive()
    # 한 번 더 복원하면 기존 DB 는 pre-sync 사본으로 남는다
    summary = sync.restore_archive(payload)
    assert summary["db_replaced"] is True
    assert (Path(config.DB_PATH).with_name(sync.DB_PRE_SYNC_NAME)).is_file()


def test_restore_never_deletes_local_backups(client, monkeypatch):
    monkeypatch.setattr(config, "SYNC_API_KEY", "unit-test-sync-key")
    payload = sync.build_archive()
    folder = Path(config.COUPON_SETTINGS_BACKUP_DIR) / "coupon"
    folder.mkdir(parents=True, exist_ok=True)
    local = folder / "ffff00001111.json"
    local.write_text(json.dumps({"app_id": "coupon", "backup": {"id": "ffff00001111", "name": "로컬"}}), encoding="utf-8")
    sync.restore_archive(payload)
    assert local.is_file()


# --------------------------------------------------------------------------
# 4. 나쁜 압축은 받지 않는다
# --------------------------------------------------------------------------
def _tar(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_restore_rejects_path_traversal():
    payload = _tar(
        {
            "manifest.json": json.dumps({"format": sync.SYNC_FORMAT, "version": 1}).encode(),
            "data/../../evil.txt": b"nope",
        }
    )
    with pytest.raises(ValueError):
        sync.restore_archive(payload)


def test_restore_rejects_wrong_format():
    payload = _tar({"manifest.json": json.dumps({"format": "something-else"}).encode()})
    with pytest.raises(ValueError):
        sync.restore_archive(payload)


def test_restore_rejects_corrupt_db(client, monkeypatch):
    monkeypatch.setattr(config, "SYNC_API_KEY", "unit-test-sync-key")
    payload = sync.build_archive()
    manifest = _read_manifest(payload)
    manifest["db"]["sha256"] = "0" * 64
    tampered = _tar(
        {
            "manifest.json": json.dumps(manifest).encode(),
            "data/autodialer.db": b"not a database",
        }
    )
    with pytest.raises(ValueError):
        sync.restore_archive(tampered)


# --------------------------------------------------------------------------
# 5. 주 서버에서 받아 오기(pull)
# --------------------------------------------------------------------------
def test_pull_from_source_restores(client, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "SYNC_API_KEY", "unit-test-sync-key")
    _make_schedule(client)
    payload = sync.build_archive()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/sync/export"
        assert request.headers["X-Sync-Key"] == "unit-test-sync-key"
        return httpx.Response(200, content=payload, headers={"content-type": sync.EXPORT_MEDIA_TYPE})

    other = tmp_path / "fallback-2"
    other.mkdir()
    monkeypatch.setattr(config, "DB_PATH", other / "autodialer.db")
    monkeypatch.setattr(config, "CCTV_CONFIG_PATH", other / "cctv_config.json")
    monkeypatch.setattr(config, "SYNC_SOURCE_URL", "https://primary.example")

    result = sync.pull_from_source(transport=httpx.MockTransport(handler))
    assert result["ok"] is True
    assert result["summary"]["db_replaced"] is True
    assert sync.status()["last_success_at"]
    assert sync.status()["pull_count"] == 1


def test_pull_reports_primary_error(monkeypatch):
    monkeypatch.setattr(config, "SYNC_API_KEY", "unit-test-sync-key")
    monkeypatch.setattr(config, "SYNC_SOURCE_URL", "https://primary.example")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, content=b"down")

    with pytest.raises(ValueError):
        sync.pull_from_source(transport=httpx.MockTransport(handler))
    assert sync.status()["last_error"]


def test_pull_needs_source_and_key(client, monkeypatch):
    monkeypatch.setattr(config, "SYNC_API_KEY", "unit-test-sync-key")
    body = client.post("/api/sync/pull", headers={"X-Sync-Key": "unit-test-sync-key"})
    assert body.status_code == 400  # SYNC_SOURCE_URL 없음


# --------------------------------------------------------------------------
# 6. 예비 서버의 APK 내려받기 → GitHub Release(1순위) · 주 서버(2순위)
# --------------------------------------------------------------------------
def _write_apk_meta(app_id: str = "auto-touch", **extra) -> None:
    folder = Path(config.APK_DIR) / app_id
    folder.mkdir(parents=True, exist_ok=True)
    meta = {"app_id": app_id, "version_name": "1.0.17", "version_code": 18, "file_name": f"{app_id}-1.0.17.apk"}
    meta.update(extra)
    (folder / "latest.json").write_text(json.dumps(meta), encoding="utf-8")


def _use_github(monkeypatch, base: str = "https://github.com/o/r/releases/download/apps-latest") -> None:
    monkeypatch.setattr(config, "APK_GITHUB_BASE_URL", base)
    monkeypatch.setattr(config, "APK_GITHUB_MANIFEST_URL", base + "/apps.json")


def test_apk_download_redirects_to_primary_nonlocal(client, monkeypatch):
    monkeypatch.setattr(config, "SYNC_SOURCE_URL", "https://primary.example")
    _write_apk_meta("auto-touch")
    response = client.get("/api/apps/auto-touch/download", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "https://primary.example/api/apps/auto-touch/download"
    assert response.headers["x-apk-fallback"] == "primary"


def test_apk_download_redirects_to_github_release(client, monkeypatch):
    """주 서버가 죽었어도 예비 서버는 GitHub Release 로 넘겨 APK 를 받게 한다."""
    _use_github(monkeypatch)
    monkeypatch.setattr(config, "SYNC_SOURCE_URL", "https://primary.example")
    monkeypatch.setattr(
        main_module,
        "_github_manifest_apps",
        lambda force=False: {"auto-touch": {"asset_names": ["auto-touch.apk"], "size_bytes": 5054701}},
    )
    _write_apk_meta("auto-touch")
    response = client.get("/api/apps/auto-touch/download", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "https://github.com/o/r/releases/download/apps-latest/auto-touch.apk"
    assert response.headers["x-apk-fallback"] == "github"


class _FakeStream:
    def __init__(self, chunks, status: int = 200) -> None:
        self._chunks = chunks
        self.status_code = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_bytes(self, size: int = 65536):
        yield from self._chunks


class _FakeClient:
    def __init__(self, mapping: dict) -> None:
        self.mapping = mapping
        self.seen: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def stream(self, method: str, url: str, headers=None):
        self.seen.append(url)
        return _FakeStream(self.mapping[url])


def test_apk_download_streams_split_github_parts(client, monkeypatch):
    """100MB 를 넘어 조각으로 올린 APK 는 순서대로 이어 붙여 원본 하나로 내려준다."""
    base = "https://github.com/o/r/releases/download/apps-latest"
    _use_github(monkeypatch, base)
    parts = [b"PK\x03\x04first-half", b"second-half"]
    monkeypatch.setattr(
        main_module,
        "_github_manifest_apps",
        lambda force=False: {
            "video-downloader": {
                "asset_names": ["video-downloader.apk.part1", "video-downloader.apk.part2"],
                "size_bytes": sum(len(part) for part in parts),
            }
        },
    )
    _write_apk_meta(
        "video-downloader",
        version_name="1.0.0",
        version_code=1,
        file_name="video-downloader-1.0.0.apk",
        size_bytes=sum(len(part) for part in parts),
    )
    fake = _FakeClient(
        {
            f"{base}/video-downloader.apk.part1": [parts[0]],
            f"{base}/video-downloader.apk.part2": [parts[1]],
        }
    )
    monkeypatch.setattr(main_module.httpx, "Client", lambda **kwargs: fake)

    response = client.get("/api/apps/video-downloader/download")
    assert response.status_code == 200
    assert response.content == b"".join(parts)
    assert response.headers["x-apk-fallback"] == "github-parts"
    assert response.headers["content-length"] == str(sum(len(part) for part in parts))
    assert fake.seen == [f"{base}/video-downloader.apk.part1", f"{base}/video-downloader.apk.part2"]


def test_apk_list_marks_available_via_primary(client, monkeypatch):
    _write_apk_meta("auto-touch")
    body = client.get("/api/apps").json()
    assert body["apps"][0]["available"] is False  # 주 서버 없음 → 받을 수 없음
    monkeypatch.setattr(config, "SYNC_SOURCE_URL", "https://primary.example")
    body = client.get("/api/apps").json()
    assert body["apps"][0]["available"] is True  # 예비 서버 → 주 서버가 내려 줌


def test_apk_list_marks_available_via_github(client, monkeypatch):
    _use_github(monkeypatch)
    monkeypatch.setattr(main_module, "_github_manifest_apps", lambda force=False: {"auto-touch": {"asset_names": ["auto-touch.apk"]}})
    _write_apk_meta("auto-touch")
    body = client.get("/api/apps").json()
    assert body["apps"][0]["available"] is True


def test_github_manifest_is_read_and_cached(monkeypatch):
    _use_github(monkeypatch)
    calls: list[str] = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return httpx.Response(
            200,
            json={"apps": [{"app_id": "cctv", "asset_names": ["cctv.apk"], "size_bytes": 134419}]},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(main_module.httpx, "get", fake_get)
    main_module._github_manifest_state["at"] = 0.0
    main_module._github_manifest_state["apps"] = {}
    assert main_module._github_manifest_apps()["cctv"]["asset_names"] == ["cctv.apk"]
    assert main_module._github_manifest_apps()["cctv"]["asset_names"] == ["cctv.apk"]
    assert len(calls) == 1  # 두 번째는 5분 캐시


def test_apk_download_404_when_no_local_and_no_fallback(client):
    _write_apk_meta("cctv")
    response = client.get("/api/apps/cctv/download")
    assert response.status_code == 404


def test_cold_start_without_latest_json_uses_github_manifest(client, monkeypatch):
    """예비 서버가 막 깨어나 동기화 전(latest.json 없음)이어도 GitHub 목록으로 앱·버전·다운로드가 보인다."""
    _use_github(monkeypatch)
    manifest = {
        "auto-touch": {
            "version_name": "1.0.17",
            "version_code": 18,
            "asset_names": ["auto-touch.apk"],
            "sha256": "27626bc5",
            "size_bytes": 5054701,
            "updated_at": "2026-11-29T08:59:03+09:00",
        },
        "video-downloader": {
            "version_name": "1.0.0",
            "version_code": 1,
            "asset_names": ["video-downloader.apk.part1", "video-downloader.apk.part2"],
            "sha256": "67eedd27",
            "size_bytes": 102620110,
            "updated_at": "2026-11-27T09:21:09+09:00",
        },
    }
    monkeypatch.setattr(main_module, "_github_manifest_apps", lambda force=False: manifest)
    assert not (Path(config.APK_DIR) / "auto-touch").exists()  # 동기화 전

    body = client.get("/api/apps").json()
    listed = {item["app_id"]: item for item in body["apps"]}
    assert set(listed) == {"auto-touch", "video-downloader"}
    assert listed["auto-touch"]["version_name"] == "1.0.17"
    assert listed["auto-touch"]["available"] is True

    latest = client.get("/api/apps/auto-touch/latest")
    assert latest.status_code == 200
    assert latest.json()["version_code"] == 18
    assert latest.json()["download_url"].endswith("/api/apps/auto-touch/download")

    download = client.get("/api/apps/auto-touch/download", follow_redirects=False)
    assert download.status_code == 307
    assert download.headers["location"] == "https://github.com/o/r/releases/download/apps-latest/auto-touch.apk"


# --------------------------------------------------------------------------
# 7. 문자 첨부(media/) 동기화 — 예비 서버에서도 사진을 볼 수 있다
# --------------------------------------------------------------------------
def test_export_includes_small_sms_media(client, monkeypatch):
    monkeypatch.setattr(config, "SYNC_API_KEY", "unit-test-sync-key")
    monkeypatch.setattr(config, "MEDIA_SYNC_MAX_FILE_BYTES", 1024)
    monkeypatch.setattr(config, "MEDIA_SYNC_MAX_TOTAL_BYTES", 4096)
    sms_dir = Path(config.MEDIA_DIR) / "sms"
    sms_dir.mkdir(parents=True, exist_ok=True)
    (sms_dir / "7_0.jpg").write_bytes(b"x" * 500)
    (sms_dir / "8_0.jpg").write_bytes(b"x" * 5000)  # 파일 상한 초과 → 담지 않는다

    payload = client.get("/api/sync/export", headers={"X-Sync-Key": "unit-test-sync-key"}).content
    manifest = _read_manifest(payload)
    names = {item["name"] for item in manifest["files"]}
    assert "data/media/sms/7_0.jpg" in names
    assert "data/media/sms/8_0.jpg" not in names
    assert manifest["media"]["included"] == 1
    assert manifest["media"]["skipped"] == 1
    assert manifest["data_dir"] == str(config.DATA_DIR)


def test_restore_copies_media_and_fixes_attachment_paths(client, monkeypatch, tmp_path):
    """DB 안 첨부 경로가 다른 DATA_DIR 을 가리키면 이 서버 경로로 고쳐 사진이 보이게 한다."""
    monkeypatch.setattr(config, "SYNC_API_KEY", "unit-test-sync-key")
    response = client.post(
        "/api/sms/incoming",
        json={
            "device_id": "010-5656-3939",
            "sender": "010-1111-2222",
            "body": "사진 문자",
            "attachments": [
                {"filename": "a.jpg", "content_type": "image/jpeg", "data_base64": "aGVsbG8="}
            ],
        },
    )
    assert response.status_code == 200, response.text
    payload = sync.build_archive()

    other = tmp_path / "fallback-data"
    other.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", other)
    monkeypatch.setattr(config, "DB_PATH", other / "autodialer.db")
    monkeypatch.setattr(config, "MEDIA_DIR", other / "media")
    monkeypatch.setattr(config, "CCTV_CONFIG_PATH", other / "cctv_config.json")

    summary = sync.restore_archive(payload)
    assert summary["media_added"] == 1
    copied = list((other / "media").rglob("*.jpg"))
    assert len(copied) == 1
    assert copied[0].read_bytes() == b"hello"

    conn = sqlite3.connect(other / "autodialer.db")
    try:
        raw = conn.execute("SELECT attachment_paths FROM sms_inbox").fetchone()[0]
    finally:
        conn.close()
    stored = json.loads(raw)[0]["path"]
    assert stored.startswith(str(other / "media"))
