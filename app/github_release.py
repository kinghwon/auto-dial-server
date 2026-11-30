"""APK 를 GitHub Release(`apps-latest`)에도 함께 올려 두는 선택 기능.

왜 필요한가
-----------
주 서버(오라클)가 내려가면 예비 서버(Render)에는 APK 본체가 없다(동기화는 latest.json 만 받는다).
그래서 같은 APK 를 GitHub Release 에도 올려 두고, 예비 서버는 파일이 없을 때 그 자산으로 넘긴다.
이 릴리스가 낡으면 예전 APK 가 배포되므로, APK 를 올릴 때 함께 갱신할 수 있게 해 둔다.

두 가지 방법
------------
1) 작업 환경에서 `scripts/publish_apps_release.sh` — `gh` 로그인 상태면 토큰 없이 바로 올린다(권장).
2) 이 서버에서 `/api/apps/<app>/upload` 뒤 자동 갱신 — `GITHUB_APPS_TOKEN`(contents: write)이
   설정돼 있을 때만 동작한다. 토큰이 없으면 조용히 건너뛰고 APK 업로드 자체는 그대로 성공한다.

자산 이름은 앱 ID 로 고정한다(`video-downloader.apk`). 100MB 를 넘는 APK 는 올릴 수 없어
`<앱ID>.apk.part1`, `.part2` … 로 나눠 올리고 `apps.json` 의 `asset_names` 에 순서대로 적는다
(예비 서버는 순서대로 이어 붙여 원본 하나로 내려준다).
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Optional

import httpx

from . import config

logger = logging.getLogger("auto-dialer.github-release")

API_ROOT = "https://api.github.com"
UPLOAD_ROOT = "https://uploads.github.com"
MANIFEST_ASSET = "apps.json"
# GitHub Release 자산 한 개의 최대 크기(넘으면 조각으로 나눠 올린다)
SINGLE_ASSET_MAX_BYTES = 95 * 1024 * 1024


def enabled() -> bool:
    """이 서버에서 자동 갱신을 할 수 있는지(토큰이 설정돼 있는지)."""
    return bool((getattr(config, "GITHUB_APPS_TOKEN", "") or "").strip())


def _api_headers() -> dict:
    return {
        "Authorization": f"Bearer {config.GITHUB_APPS_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "auto-dial-server-apk/1",
    }


def _repo() -> str:
    return (getattr(config, "GITHUB_APPS_REPO", "") or "").strip()


def _tag() -> str:
    return (getattr(config, "GITHUB_APPS_RELEASE_TAG", "") or "apps-latest").strip()


def _timeout() -> httpx.Timeout:
    return httpx.Timeout(connect=10.0, read=300.0, write=300.0, pool=10.0)


def _get_release(client: httpx.Client) -> Optional[dict]:
    response = client.get(f"{API_ROOT}/repos/{_repo()}/releases/tags/{_tag()}", headers=_api_headers())
    if response.status_code == 200:
        return response.json()
    if response.status_code == 404:
        return None
    logger.warning("GitHub 릴리스를 읽지 못했습니다: HTTP %s", response.status_code)
    return None


def _create_release(client: httpx.Client) -> Optional[dict]:
    payload = {
        "tag_name": _tag(),
        "name": "앱 APK 최신본 (예비 배포용)",
        "body": "주 서버 장애 시에도 폰에서 앱을 내려받을 수 있게 두는 최신 APK 모음입니다.",
        "draft": False,
        "prerelease": False,
        "generate_release_notes": False,
    }
    response = client.post(f"{API_ROOT}/repos/{_repo()}/releases", headers=_api_headers(), json=payload)
    if response.status_code in (200, 201):
        return response.json()
    logger.warning("GitHub 릴리스를 만들지 못했습니다: HTTP %s %s", response.status_code, response.text[:200])
    return None


def _delete_asset(client: httpx.Client, release: dict, name: str) -> None:
    for asset in release.get("assets") or []:
        if str(asset.get("name") or "") == name:
            client.delete(f"{API_ROOT}/repos/{_repo()}/releases/assets/{asset.get('id')}", headers=_api_headers())


def _upload_asset(client: httpx.Client, release: dict, name: str, path: Path) -> bool:
    upload_url = str(release.get("upload_url") or "").split("{", 1)[0]
    if not upload_url:
        upload_url = f"{UPLOAD_ROOT}/repos/{_repo()}/releases/{release.get('id')}/assets"
    headers = _api_headers()
    headers["Content-Type"] = "application/octet-stream"
    with path.open("rb") as handle:
        response = client.post(f"{upload_url}?name={name}", headers=headers, content=handle)
    if response.status_code in (200, 201):
        return True
    logger.warning("GitHub 자산 업로드 실패(%s): HTTP %s %s", name, response.status_code, response.text[:200])
    return False


def _read_manifest(client: httpx.Client) -> dict:
    """릴리스에 이미 올라간 apps.json 을 읽는다(없으면 빈 틀)."""
    entry = {
        "generated_at": "",
        "source": "서버 자동 갱신",
        "note": "asset_names 는 이 릴리스의 자산 이름(순서대로 이어 붙이면 원본 APK)",
        "apps": [],
    }
    response = client.get(
        f"{API_ROOT}/repos/{_repo()}/releases/tags/{_tag()}",
        headers={**_api_headers(), "Accept": "application/vnd.github+json"},
    )
    if response.status_code != 200:
        return entry
    for asset in response.json().get("assets") or []:
        if str(asset.get("name") or "") != MANIFEST_ASSET:
            continue
        try:
            text = client.get(str(asset.get("browser_download_url")), follow_redirects=True).text
            data = json.loads(text)
            if isinstance(data, dict) and isinstance(data.get("apps"), list):
                entry = data
        except (httpx.HTTPError, ValueError):
            pass
        break
    return entry


def publish_apk(app_id: str, apk_path: Path, meta: dict) -> dict:
    """APK 하나와 apps.json 을 GitHub Release 에 반영한다(실패해도 예외를 올리지 않는다)."""
    if not enabled():
        return {"ok": False, "skipped": "GITHUB_APPS_TOKEN 없음"}
    app_id = (app_id or "").strip()
    apk_path = Path(apk_path)
    if not app_id or not apk_path.is_file():
        return {"ok": False, "error": "APK 파일이 없습니다."}
    try:
        with httpx.Client(timeout=_timeout(), follow_redirects=True) as client:
            release = _get_release(client) or _create_release(client)
            if not release:
                return {"ok": False, "error": "릴리스를 준비하지 못했습니다."}
            asset_name = f"{app_id}.apk"
            size = apk_path.stat().st_size
            if size > SINGLE_ASSET_MAX_BYTES:
                logger.warning(
                    "APK 가 %s 바이트로 커서 자동 갱신을 건너뜁니다(%s). scripts/publish_apps_release.sh 로 조각 업로드하세요.",
                    size,
                    app_id,
                )
                return {"ok": False, "error": "너무 큰 APK — 조각 업로드 스크립트를 쓰세요."}
            _delete_asset(client, release, asset_name)
            if not _upload_asset(client, release, asset_name, apk_path):
                return {"ok": False, "error": "자산 업로드 실패"}

            manifest = _read_manifest(client)
            apps = [item for item in manifest.get("apps") or [] if isinstance(item, dict)]
            apps = [item for item in apps if str(item.get("app_id") or "") != app_id]
            apps.append(
                {
                    "app_id": app_id,
                    "version_name": str(meta.get("version_name") or ""),
                    "version_code": int(meta.get("version_code") or 0),
                    "asset_names": [asset_name],
                    "sha256": str(meta.get("sha256") or ""),
                    "size_bytes": size,
                    "updated_at": str(meta.get("updated_at") or ""),
                }
            )
            manifest["apps"] = apps
            manifest["generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            tmp = apk_path.with_name(MANIFEST_ASSET)
            tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                _delete_asset(client, release, MANIFEST_ASSET)
                _upload_asset(client, release, MANIFEST_ASSET, tmp)
            finally:
                try:
                    tmp.unlink()
                except OSError:
                    pass
        logger.info("GitHub Release 앱 목록 갱신: %s", app_id)
        return {"ok": True, "app_id": app_id}
    except (httpx.HTTPError, OSError, ValueError) as exc:
        logger.warning("GitHub Release 갱신 실패(%s): %s", app_id, exc)
        return {"ok": False, "error": type(exc).__name__}
