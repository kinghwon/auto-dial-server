#!/usr/bin/env bash
# 앱 APK 를 GitHub Release(apps-latest)에 최신 상태로 올린다(예비 서버 배포용).
#
#   ./scripts/publish_apps_release.sh                      # 주 서버에서 받아 전부 갱신
#   ./scripts/publish_apps_release.sh https://...  auto-touch cctv   # 주소·앱 지정
#   APPS="cctv" ./scripts/publish_apps_release.sh          # 일부만
#
# 하는 일
#   1) <주소>/api/apps 목록을 읽는다(없으면 서버 없이 로컬 APK 폴더를 쓴다: APK_SRC=폴더).
#   2) 앱마다 APK 를 받아 SHA-256 을 확인한다.
#   3) 90MB 를 넘는 APK 는 <앱ID>.apk.part1, .part2 … 로 나눈다(둘을 이어 붙이면 원본과 같은 지문).
#   4) 릴리스에 자산과 apps.json 을 올린다(같은 이름은 교체).
#
# 준비: `gh` 가 `kinghwon/auto-dial-server` 에 쓸 수 있게 로그인돼 있어야 한다(gh auth status).
set -euo pipefail

REPO="${REPO:-kinghwon/auto-dial-server}"
TAG="${TAG:-apps-latest}"
SOURCE="${1:-${SOURCE:-https://168.110.24.43.sslip.io}}"
shift || true
APPS="${*:-${APPS:-}}"
PART_BYTES="${PART_BYTES:-51310555}"   # 조각 크기(약 51MB) — 업로드 경로 상한(약 60~95MB) 아래

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

if ! command -v gh >/dev/null 2>&1; then
  echo "gh CLI 가 필요합니다." >&2
  exit 1
fi

python3 - "$SOURCE" "$WORK" "$APPS" "$PART_BYTES" <<'PY'
import hashlib, json, os, subprocess, sys, time, urllib.request

source, work, only, part_bytes = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
only = {name.strip() for name in only.replace(",", " ").split() if name.strip()}


def get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=300) as response:
        return response.read()


apps = []
if os.environ.get("APK_SRC"):
    root = os.environ["APK_SRC"]
    for name in sorted(os.listdir(root)):
        if name.endswith(".apk"):
            apps.append({"app_id": name[:-4], "path": os.path.join(root, name), "local": True})
else:
    listing = json.loads(get(f"{source}/api/apps"))
    for item in listing.get("apps", []):
        apps.append(
            {
                "app_id": item["app_id"],
                "version_name": item.get("version_name", ""),
                "version_code": item.get("version_code", 0),
                "updated_at": item.get("updated_at", ""),
                "sha256": item.get("sha256", ""),
                "size_bytes": item.get("size_bytes", 0),
                "url": f"{source}/api/apps/{item['app_id']}/download",
            }
        )

manifest = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "source": source,
            "note": "asset_names 는 이 릴리스의 자산 이름(순서대로 이어 붙이면 원본 APK)", "apps": []}
assets = []
for item in apps:
    app_id = item["app_id"]
    if only and app_id not in only:
        continue
    path = os.path.join(work, f"{app_id}.apk")
    if item.get("local"):
        with open(item["path"], "rb") as src, open(path, "wb") as dst:
            dst.write(src.read())
        version_name, version_code, updated_at, expected = "", 0, "", ""
    else:
        sys.stderr.write(f"· {app_id} 내려받는 중…\n")
        with open(path, "wb") as handle:
            handle.write(get(item["url"]))
        version_name, version_code = item["version_name"], item["version_code"]
        updated_at, expected = item["updated_at"], item["sha256"]
    size = os.path.getsize(path)
    digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
    if expected and digest != expected:
        raise SystemExit(f"{app_id}: 받은 파일의 지문이 서버 정보와 다릅니다({digest} != {expected})")
    names = []
    if size > part_bytes:
        with open(path, "rb") as handle:
            index = 1
            while True:
                chunk = handle.read(part_bytes)
                if not chunk:
                    break
                name = f"{app_id}.apk.part{index}"
                with open(os.path.join(work, name), "wb") as part:
                    part.write(chunk)
                names.append(name)
                assets.append(name)
                index += 1
        # 이어 붙인 결과가 원본과 같은지 확인
        joined = b"".join(open(os.path.join(work, name), "rb").read() for name in names)
        if hashlib.sha256(joined).hexdigest() != digest:
            raise SystemExit(f"{app_id}: 조각을 이어 붙인 지문이 원본과 다릅니다.")
        print(f"  {app_id} {size:,}B → 조각 {len(names)}개")
    else:
        assets.append(f"{app_id}.apk")
        os.replace(path, os.path.join(work, f"{app_id}.apk"))
        print(f"  {app_id} {size:,}B")
    manifest["apps"].append({
        "app_id": app_id, "version_name": version_name, "version_code": version_code,
        "asset_names": names or [f"{app_id}.apk"], "sha256": digest, "size_bytes": size,
        "updated_at": updated_at,
    })

if not manifest["apps"]:
    raise SystemExit("올릴 앱이 없습니다.")

# 이미 릴리스에 있는 apps.json 을 읽어, 이번에 올리지 않은 앱은 그대로 둔다.
previous_path = os.path.join(work, "apps.json")
previous = {}
subprocess.run(
    ["gh", "release", "download", os.environ.get("TAG", "apps-latest"), "--pattern", "apps.json",
     "--dir", work, "--clobber", "--repo", os.environ.get("REPO", "kinghwon/auto-dial-server")],
    capture_output=True, text=True,
)
if os.path.isfile(previous_path):
    try:
        previous = json.load(open(previous_path, encoding="utf-8"))
    except (OSError, ValueError):
        previous = {}
published = {item["app_id"] for item in manifest["apps"]}
for item in (previous.get("apps") or []) if isinstance(previous, dict) else []:
    if isinstance(item, dict) and item.get("app_id") not in published:
        manifest["apps"].append(item)

with open(os.path.join(work, "apps.json"), "w", encoding="utf-8") as handle:
    json.dump(manifest, handle, ensure_ascii=False, indent=2)

# 릴리스가 없으면 만든다.
existing = subprocess.run(["gh", "release", "view", os.environ.get("TAG", "apps-latest"),
                           "--repo", os.environ.get("REPO", "kinghwon/auto-dial-server")],
                          capture_output=True, text=True)
if existing.returncode != 0:
    subprocess.run(["gh", "release", "create", os.environ.get("TAG", "apps-latest"),
                    "--repo", os.environ.get("REPO", "kinghwon/auto-dial-server"),
                    "--title", "앱 APK 최신본 (예비 배포용)",
                    "--notes", "주 서버 장애 시에도 폰에서 앱을 내려받을 수 있게 두는 최신 APK 모음입니다.",
                    "--latest=false", "apps.json"], cwd=work, check=True)

files = ["apps.json"] + assets
subprocess.run(["gh", "release", "upload", os.environ.get("TAG", "apps-latest"), *files,
                "--clobber", "--repo", os.environ.get("REPO", "kinghwon/auto-dial-server")],
               cwd=work, check=True)
print("완료:", ", ".join(item["app_id"] for item in manifest["apps"]))
PY
