"""매물 사진 보관소 — `{MEDIA_DIR}/listings/<매물번호>/<파일명>`.

매물 하나에 폴더 하나를 두고, 올린 사진을 그 안에 저장한다. 문자 첨부(`media/sms/`)·
CCTV 녹화·자동 발신 DB 와는 완전히 분리돼 있어서, 매물을 지우면 그 매물 폴더만 지운다.

파일 이름은 올린 사람이 붙인 이름을 그대로 쓰지 않고 서버가 만든 안전한 이름
(`<밀리초타임스탬프>_<임의8자>.<확장자>`)으로 바꿔 저장한다(경로 조작·중복·한글 깨짐 방지).
사진 목록·서빙 경로는 `/api/listings/<매물번호>/photos/<파일명>` 이다.
"""
from __future__ import annotations

import logging
import re
import secrets
import shutil
import time
from pathlib import Path

from . import config

logger = logging.getLogger("auto-dialer.listing_photos")

ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,119}$")


def photo_root() -> Path:
    return Path(config.LISTING_PHOTO_DIR)


def listing_dir(listing_id: int) -> Path:
    return photo_root() / str(int(listing_id))


def _url(listing_id: int, name: str) -> str:
    return f"/api/listings/{int(listing_id)}/photos/{name}"


def photo_list(listing_id: int) -> list[dict]:
    """매물 사진 목록(최근에 올린 것부터). 폴더가 없으면 빈 목록."""
    folder = listing_dir(listing_id)
    if not folder.is_dir():
        return []
    items: list[dict] = []
    for path in folder.iterdir():
        if not path.is_file() or path.suffix.lower() not in ALLOWED_EXTENSIONS:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        items.append(
            {
                "name": path.name,
                "url": _url(listing_id, path.name),
                "size": stat.st_size,
                "uploaded_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(stat.st_mtime)),
            }
        )
    items.sort(key=lambda item: item["uploaded_at"], reverse=True)
    return items


def photo_count(listing_id: int) -> int:
    return len(photo_list(listing_id))


def photo_map() -> dict[int, list[dict]]:
    """모든 매물의 사진을 한 번의 폴더 순회로 모은다(목록 응답용)."""
    root = photo_root()
    result: dict[int, list[dict]] = {}
    if not root.is_dir():
        return result
    for folder in root.iterdir():
        if not folder.is_dir() or not folder.name.isdigit():
            continue
        items = photo_list(int(folder.name))
        if items:
            result[int(folder.name)] = items
    return result


def extension_for(filename: str, content_type: str = "") -> str:
    """저장할 확장자. 파일명 확장자 → Content-Type 순서로 정하고, 아니면 빈 문자열."""
    suffix = Path(filename or "").suffix.lower()
    if suffix in ALLOWED_EXTENSIONS:
        return ".jpg" if suffix == ".jpeg" else suffix
    base = (content_type or "").split(";")[0].strip().lower()
    for ext, mime in MIME_TYPES.items():
        if base == mime:
            return ".jpg" if ext == ".jpeg" else ext
    return ""


def save_photo(listing_id: int, filename: str, content_type: str, data: bytes) -> dict:
    """사진 한 장을 저장하고 목록 항목을 돌려준다(확장자는 호출 전에 검증)."""
    ext = extension_for(filename, content_type)
    if not ext:
        raise ValueError("지원하지 않는 이미지 형식입니다( JPG · PNG · WEBP · GIF ).")
    folder = listing_dir(listing_id)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{int(time.time() * 1000)}_{secrets.token_hex(4)}{ext}"
    path = folder / name
    path.write_bytes(data)
    return {
        "name": name,
        "url": _url(listing_id, name),
        "size": len(data),
        "uploaded_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def safe_path(listing_id: int, name: str) -> Path | None:
    """경로 조작 없이 그 매물 폴더 안의 파일만 돌려준다(아니면 None)."""
    cleaned = (name or "").strip()
    if not SAFE_NAME.match(cleaned):
        return None
    folder = listing_dir(listing_id).resolve()
    path = (folder / cleaned).resolve()
    if folder not in path.parents:
        return None
    if path.suffix.lower() not in ALLOWED_EXTENSIONS:
        return None
    return path


def delete_photo(listing_id: int, name: str) -> bool:
    path = safe_path(listing_id, name)
    if path is None or not path.is_file():
        return False
    try:
        path.unlink()
    except OSError as exc:  # noqa: BLE001
        logger.warning("매물 사진 삭제 실패: %s (%s)", path, exc)
        return False
    return True


def remove_listing_photos(listing_id: int) -> None:
    """매물을 지울 때 그 매물 폴더만 통째로 지운다(다른 매물 사진은 그대로)."""
    folder = listing_dir(listing_id)
    if not folder.is_dir():
        return
    try:
        shutil.rmtree(folder, ignore_errors=True)
    except OSError as exc:  # noqa: BLE001
        logger.warning("매물 사진 폴더 삭제 실패: %s (%s)", folder, exc)
