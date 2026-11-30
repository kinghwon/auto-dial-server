"""GitHub Release(예비 서버 APK 배포) 자동 갱신 테스트.

실행:  cd projects/auto-dial-server-repo && .venv/bin/python -m pytest tests/test_github_release.py -v
"""
from __future__ import annotations

from pathlib import Path

from app import config, github_release


def test_publish_is_skipped_without_token(tmp_path, monkeypatch):
    """토큰이 없으면 아무 것도 하지 않는다(APK 업로드 자체를 막지 않는다)."""
    monkeypatch.setattr(config, "GITHUB_APPS_TOKEN", "")
    apk = tmp_path / "auto-touch-1.0.17.apk"
    apk.write_bytes(b"PK\x03\x04dummy")
    result = github_release.publish_apk("auto-touch", apk, {"version_name": "1.0.17", "version_code": 18})
    assert result["ok"] is False
    assert "GITHUB_APPS_TOKEN" in result["skipped"]
    assert apk.is_file()  # 원본은 그대로


def test_publish_reports_missing_file(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GITHUB_APPS_TOKEN", "dummy-token")
    result = github_release.publish_apk("auto-touch", Path(tmp_path / "none.apk"), {})
    assert result["ok"] is False
    assert "없습니다" in result["error"]


def test_enabled_follows_token(monkeypatch):
    monkeypatch.setattr(config, "GITHUB_APPS_TOKEN", "")
    assert github_release.enabled() is False
    monkeypatch.setattr(config, "GITHUB_APPS_TOKEN", "dummy-token")
    assert github_release.enabled() is True
