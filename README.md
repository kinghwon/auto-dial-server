# 자동 발신 서버 (auto-dial-server)

여러 대의 안드로이드 폰을 한 곳에서 관리하며 예약 전화·문자를 보내고, 수신 문자를 텔레그램으로 전달하는 FastAPI + SQLite 서버입니다.
이 저장소는 **서버 코드**와 앱 APK 배포 API(`/api/apps`)·CCTV·쿠폰 관리 지원을 함께 담고 있습니다.

```
[안드로이드 폰들] ──┐
                    ├─→ 주 서버(오라클, Tokyo)  ←── 웹 대시보드
[웹 대시보드/앱]  ──┘        │  기동·5분마다 데이터 내려줌
                             └─→ 예비 서버(Render, Singapore)  ← 주 서버가 죽어도 조회·다운로드 계속
```

## 1. 서버 주소

| 역할 | 주소 | 특징 |
|---|---|---|
| **주 서버 (원본)** | `https://168.110.24.43.sslip.io` | 오라클 Always Free (Tokyo). 스케줄러 켜짐 — 전화·문자를 실제로 보내는 곳 |
| **예비 서버 (사본)** | `https://auto-dial-server-fallback.onrender.com` | Render 무료 Web Service (Singapore). 스케줄러 **꺼짐**, 데이터만 주 서버에서 받아 옴 |
| (예전) Railway | `https://auto-dial-server-production.up.railway.app` | 2026-12 말 무료 체험 종료 예정, 더 이상 쓰지 않음 |

## 2. 로컬 실행

```bash
cd projects/auto-dial-server-repo
./run.sh                 # 첫 실행 시 .venv 생성 + 패키지 설치 후 0.0.0.0:8000
```

테스트:

```bash
.venv/bin/python -m pytest        # 516개 (2026-12-17 기준, 날짜 의존 test_end_date_created_and_returned 1건 제외)
```

## 3. 예비 서버(Render) 이중화 구조

### 3-1. 왜 필요한가

Render 무료 인스턴스는 ① 15분 미사용 시 절전(첫 요청 50초~1분), ② 재시작·재배포 때 로컬 디스크(`/data`)가 비워집니다.
그래서 예비 서버는 **켜질 때마다 주 서버에서 필수 데이터를 받아 복원**하고, 5분마다 다시 확인합니다.

### 3-2. 동기화 API (`app/sync.py`)

| 엔드포인트 | 하는 일 |
|---|---|
| `GET /api/sync/export` | 지금 데이터를 `tar.gz` 한 덩어리로 내려 줌 (약 25KB) |
| `POST /api/sync/pull` | 이 서버가 `SYNC_SOURCE_URL` 에서 즉시 받아 옴 |
| `GET /api/sync/status` | 역할·마지막 성공/실패 시각·데이터 개수(비밀 값 없음) |

모두 `X-Sync-Key: <SYNC_API_KEY>` 헤더가 필요하고, **`SYNC_API_KEY` 가 비어 있으면 403 으로 아예 잠깁니다**(실수로 데이터가 공개되지 않도록).

담는 것:

* `autodialer.db` — SQLite **온라인 백업**으로 일관된 사본 (기기·스케줄·대기열·수신문자·설정)
* `cctv_config.json` — CCTV 카메라 토큰·세션 키
* `cctv_settings_backups/` · `coupon_settings_backups/` · `macro_backups/` — 앱 설정·매크로 백업
* `coupon_sync/` — **쿠폰 관리 쿠폰·사진**(쿠폰 하나에 JSON 하나 + `images/<id>.jpg`) — 예비 서버에서도 같은 쿠폰을 보고 쓸 수 있음
* `apks/{app_id}/latest.json` — 앱 최신 버전 정보 (APK 본체는 용량이 커서 담지 않음)
* `media/…` — **문자 첨부(사진)** 중 작은 파일 (파일 하나 20MB·전체 40MB 상한, `MEDIA_SYNC_MAX_*`) — 예비 서버에서도 받은 문자 사진을 볼 수 있음

담지 않는 것: APK 본체(수백 MB, 아래 3-5 의 GitHub Release 가 담당), CCTV 녹화, 상한을 넘는 큰 첨부, 휘발성 로그.

### 3-3. 복원 안전장치

* 압축을 **임시 폴더에서 먼저 검사** — 경로 탈출(`..`)·링크 거부, `manifest.json` 확인, DB `sha256` 일치, `PRAGMA integrity_check` 통과, 필수 표 존재.
* 기존 DB 는 `autodialer.db.pre-sync` 로 한 벌 남기고 **원자적 교체**(임시 파일 → `os.replace`).
* 설정·매크로 백업·문자 첨부는 **더하기만 함** — 예비 서버에 이미 있는 백업·사진은 지우지 않음(매크로는 이름 기준, 최신 `updated_at` 우선).
* DB 안의 첨부 절대경로가 다른 `DATA_DIR` 을 가리키면 이 서버의 경로로 고친 뒤 넘김(`attachment_paths_fixed`).
* 실패해도 서버는 뜨고, 기존 데이터로 동작하며 `/api/sync/status` 의 `last_error` 에 남음.

### 3-4. 예비 서버 환경변수 (Render 대시보드 → Environment)

| 키 | 값 | 설명 |
|---|---|---|
| `SERVER_ROLE` | `fallback` | `/api/sync/status` 에 역할 표시 |
| `SCHEDULER_ENABLED` | `0` | **필수** — 켜면 주 서버와 전화·문자를 두 번 보냄 |
| `SYNC_SOURCE_URL` | `https://168.110.24.43.sslip.io` | 데이터 원본(주 서버) |
| `SYNC_API_KEY` | (비밀) | 주 서버와 **같은 값**. 작업 공간 `projects/auto-dialer/render-sync-key.txt` 에 보관 |
| `SYNC_INTERVAL_SEC` | `300` | 다시 받아 오는 주기(초) |
| `APP_TZ` | `Asia/Seoul` | 시간대 |

주 서버(오라클) 쪽에는 `SYNC_API_KEY` 만 있습니다: `/etc/auto-dial-server.env`(root 600) + systemd drop-in `/etc/systemd/system/auto-dial-server.service.d/sync.conf`(`EnvironmentFile=...`).

### 3-5. 예비 서버에서의 APK 내려받기 (GitHub Release + 주 서버)

APK 본체는 동기화하지 않으므로, 예비 서버의 `/api/apps/{app}/download` 는 파일이 없으면 **GitHub Release 로 307 리다이렉트**합니다.
릴리스: `https://github.com/kinghwon/auto-dial-server/releases/tag/apps-latest` (자산 이름은 `<앱ID>.apk` 로 고정, 목록은 `apps.json`).
**주 서버가 죽어 있어도 APK 다운로드가 됩니다**(GitHub 가 내려 주므로). GitHub 도 없을 때만 주 서버(`SYNC_SOURCE_URL`)로 넘깁니다.

* 95MB 를 넘는 APK(예: `video-downloader`, 102MB)는 `<앱ID>.apk.part1`, `.part2` 로 나눠 올리고, 서버가 **순서대로 이어 붙여 하나의 APK 로 흘려보냅니다**(메모리에 통째로 올리지 않음, `Content-Length`·`X-APK-SHA256` 동봉).
* APK 를 새로 올릴 때 GitHub Release 도 갱신: `scripts/publish_apps_release.sh` (권장, `gh` 로그인만 있으면 됨)
  또는 서버에 `GITHUB_APPS_TOKEN`(contents: write)을 두면 `/api/apps/<app>/upload` 뒤 자동 갱신.
* 응답 헤더 `X-APK-Fallback: github` / `github-parts` / `primary` 로 어디서 왔는지 확인할 수 있습니다.

### 3-6. 무료 플랜 제약

* 15분 미사용 시 절전 → **첫 요청이 50초~1분** 걸릴 수 있음(그 뒤로는 정상 속도).
* 512MB RAM / 0.1 CPU, **영구 디스크 없음** → 재시작마다 `/data` 초기화(위 동기화로 복구).
* 그래서 예비 서버는 **CCTV 녹화 사본 캐시 상한을 100MB**(`CCTV_CACHE_MAX_BYTES` 기본값, 주 서버는 2GB)로 두고,
  녹화 zip 업로드도 **80MB 까지**(`CCTV_UPLOAD_MAX_BYTES`)로 제한하며, 본문을 메모리에 통째로 올리지 않고 디스크로 흘려 씁니다.
  `/api/cctv/recordings` 응답의 `cache_limit_bytes`·`cache_used_bytes`, `/api/health` 의 `cctv_cache_max_bytes` 로 확인할 수 있습니다.
* 월 750 인스턴스 시간 무료.
* SSH·스케일링·one-off job 없음.

## 3-7. 쿠폰 관리 쿠폰·이미지 동기화 API (`app/coupon_sync.py`)

'쿠폰 관리' 앱(v1.0.1+)이 **여러 기기에서 같은 쿠폰을 함께 관리**할 때 쓰는 API 입니다.
자동 발신 DB·매크로 백업·CCTV 와 **완전히 분리된 폴더**에 둡니다: `{DATA_DIR}/coupon_sync/coupons/<id>.json`, `{DATA_DIR}/coupon_sync/images/<id>.jpg`.

| 엔드포인트 | 하는 일 |
|---|---|
| `POST /api/coupon-sync/sync` | 기기가 바꾼 쿠폰을 올리고(`push`·`deletes`), `since` 이후 바뀐 쿠폰을 내려 줌 |
| `GET /api/coupon-sync/coupons?since=` | 쿠폰 목록(읽기 전용 — 예비 서버에서도 조회) |
| `GET /api/coupon-sync/coupons/{id}` | 쿠폰 하나 |
| `DELETE /api/coupon-sync/coupons/{id}` | 삭제(기록은 `deleted: true` 무덤 표시로 남김) |
| `PUT /api/coupon-sync/coupons/{id}/image` | 쿠폰 사진 업로드(본문 JPEG, 최대 8MB) |
| `GET /api/coupon-sync/coupons/{id}/image` | 쿠폰 사진 내려받기 |
| `GET /api/coupon-sync/status` | 쿠폰·사진 수, 마지막 변경 시각 |

* 같은 쿠폰은 `updated_at`(기기 시각, ms)이 **더 큰 쪽**이 이깁니다. 앱은 마지막으로 맞춘 시각(`since`) 이후 것만 받아 갑니다.
* 삭제는 파일을 지우지 않고 `deleted: true` 로 남겨 **다른 기기가 그 삭제를 받아 갈 수 있게** 합니다(사진만 지움).
* 비밀 값은 담지 않습니다(쿠폰 이름·유효기간·사용 기록·바코드 번호뿐). 앱은 키 없이 호출합니다.
* 예비 서버(Render)에서도 같은 API 가 돌고, `coupon_sync/` 는 `/api/sync/export` 에도 담겨 사본이 복원됩니다(더 새로운 쪽 우선).

## 3-8. 앱 로그 서버 저장 API (`app/app_logs.py`)

모든 앱(초경량 CCTV·자동 매크로·쿠폰 관리 등)이 **최근 진단 로그를 서버에 남기는** 공용 API 입니다.
공용 안드로이드 모듈(`projects/shared-android` `LogUploader`)이 이 주소로 올립니다.

| 엔드포인트 | 하는 일 |
|---|---|
| `POST /api/apps/{app_id}/logs` | 앱이 최근 로그를 올린다(`device_id`, `device_name`, `app_version`, `source`, `logs` — 줄 배열 또는 문자열) |
| `GET /api/apps/{app_id}/logs?device=&limit=&format=json\|text` | 저장된 로그를 읽는다(뷰어 로그인 또는 `X-API-Key`) |

* 저장 위치: `{DATA_DIR}/app_logs/<app_id>/<기기키>.log` — **앱별·기기별 파일 하나**, 최근 **500줄/200KB**(오래된 것부터 버린다). 서버를 다시 켜도 남는다.
* 제한: 앱 하나에 기기 20대(가장 오래 안 쓴 기기부터 삭제), 한 요청 200줄, 한 줄 4,000자, 앱 ID는 `^[a-z0-9][a-z0-9._-]{0,63}$`.
* 옛 CCTV 주소 `POST /api/cctv/camera/logs`·`POST /api/cctv/logs`(`X-CCTV-Token`)도 같은 저장소에 쌓이고, `GET /api/cctv/logs` 는 메모리 로그와 함께 `stored_devices` 목록을 돌려준다.
* 자동 발신 DB·매크로 백업·CCTV 녹화/설정과 **완전히 분리된 폴더**다.

## 3-9. 부재중 전화 텔레그램 알림 API (v1.4.0)

`자동 발신` 앱이 **벨이 울렸지만 받지 않고 끊긴 전화**를 올리면 저장하고 텔레그램으로 알립니다.
접근성 서비스 없이 폰의 `PHONE_STATE` 방송 + 최근 통화 기록으로 판정합니다.

| 엔드포인트 | 하는 일 |
|---|---|
| `POST /api/devices/missed-call` | 부재중 한 건 보고 `{device_id, caller_number, caller_name?, ring_seconds, ringing_at?/ringing_ts?, receiver_number?, status?}`. 응답 `{ok, id, duplicate, telegram_status, sms_id, missed}` |
| `GET /api/devices/missed-calls?limit=50&device_id=` | 최근 부재중 목록(최신순) |

* 저장: 기존 DB(`autodialer.db`)의 **`missed_calls`** 테이블(기기·수신번호·발신번호·이름·벨 시간·시각·텔레그램 상태).
* **발신번호는 하이픈 표기**로 저장·표시한다 — `01012345678` → `010-1234-5678`, `021234567` → `02-123-4567`,
  `15881234` → `1588-1234`. 이미 하이픈이 있어도 숫자만 다시 모아 한 가지 표기로 맞추고(`app/phoneutil.py` `format_phone`),
  `발신번호 표시제한` 처럼 번호로 읽을 수 없는 값은 들어온 그대로 둔다.
* **같은 알림을 `수/발신 문자` 탭의 발신 메시지로도 남긴다** — 텔레그램으로 보낸 본문 그대로
  `sms_inbox` 에 `direction='outbound'` 로 저장하고 `missed_calls.sms_id` 로 서로 연결한다.
  텔레그램 결과(sent·failed·skipped)도 두 행에 같이 기록된다. 텔레그램이 꺼져 있어도 발신 메시지는 남는다.
* 텔레그램(설정이 켜져 있을 때):
```
📞 [부재중 전화] {기기명} ({수신번호})
• 발신번호: {발신번호} ({이름})
• 시각: {YYYY-MM-DD HH:MM:SS}
• 상태: 벨 울림 미응답 (약 {N}초)
```
* 설정: `missed_call_forward_enabled`(기본 `1`, 대시보드 **기기 관리 → 원격 기기 제어 설정 → 부재중 전화 알림**). `heartbeat`·`tasks/poll` 의 `config` 블록으로 폰에도 내려가 앱이 스스로 끕니다.
* **중복 방지**: 같은 기기·같은 번호의 보고가 **60초 안**에 다시 오면 새 행을 만들지 않고 기존 행을 돌려준다(앱 재시도·예비 서버 재전송 대비). 알림도 한 번만 간다.
* 앱 로그·기기 등록과 마찬가지로 `SERVER_API_KEY` 가 비어 있으면 인증 없이 열린다.
* 자동 발신 **앱 설정 백업**(공통 표준 7번): `GET|POST|DELETE /api/apps/auto-dialer/settings-backups` — `/data/auto_dialer_settings_backups/auto-dialer/<id>.json`.

## 3-10. 수/발신 문자 API — 수신 문자와 발신 메시지를 한 목록에서

웹 대시보드의 **`수/발신 문자`** 탭(2026-12-13 개편, 예전 `수신 문자`)이 쓰는 API 입니다.
`sms_inbox` 한 표에 `direction` 칸을 두어 **폰이 받은 문자(inbound)** 와 **서버가 보낸 메시지(outbound)** 를 함께 담습니다.

| 엔드포인트 | 하는 일 |
|---|---|
| `GET /api/sms?limit=50&direction=all\|inbound\|outbound&device_id=` | 목록(최신순). 응답 `{messages, count, total, direction, counts:{all,inbound,outbound}}`. `total`·`counts` 는 필터와 무관하게 삭제되지 않은 전체 건수 |
| `POST /api/sms/{id}/resend` | 텔레그램 다시 전송. 발신 메시지면 부재중 알림이면 원래 알림 본문을, 그 밖에는 저장된 본문을 보낸다 |
| `DELETE /api/sms/{id}` · `POST /api/sms/delete` | 소프트 삭제(삭제 보관함). 수신·발신 모두 같은 방식 |
| `GET /api/archive?kind=sms` | 삭제한 문자 보관함(항목에 `direction`·`direction_text` 포함) |

* `sms_inbox.direction` — `inbound`(기본) / `outbound`. **예전 DB는 기동 시 자동으로 칸이 생기고 기존 문자는 모두 `inbound`** 로 채워진다(`app/db.py` `_migrate`).
* 지금 `outbound` 로 쌓는 것은 **부재중 전화 알림**(텔레그램 본문 그대로)이다. 스케줄로 보낸 문자는 지금까지처럼 `tasks`(대기열·보낸 회수)에 남는다.
* 대시보드 통계의 `오늘 수신 문자`·`전달 미완료`는 `inbound` 만 센다(`/api/stats` 의 `sms.today`, `sms.outbound_today`, `sms.telegram_issue`).
* 웹 화면: 탭 이름 `수/발신 문자`, 안쪽 `전체 / 📥 수신 / 📤 발신` 필터, 표에 `구분` 칸(수신·발신 배지), 시각 칸 이름은 필터에 따라 `시각`·`수신 시각`·`발신 시각`.

## 4. 배포 절차

### 4-1. 코드 수정 → GitHub → 주 서버(오라클)

```bash
# 1) 저장소에 푸시
git -C projects/auto-dial-server-repo push origin main

# 2) 오라클에 반영 (ssh 바이너리 대신 paramiko 사용, 예: 변경된 app/*.py 업로드)
#    /opt/auto-dial-server/app/ 에 파일 올린 뒤
sudo systemctl restart auto-dial-server
# 3) 확인
curl -s https://168.110.24.43.sslip.io/api/health
```

### 4-2. 예비 서버(Render) 재배포

이 서비스는 **공개 Git 저장소 URL 로 만든 서비스**라 자동 배포(auto-deploy)가 없습니다. 코드를 바꿨을 때는 대시보드에서
`Manual Deploy → Deploy latest commit` 을 누르거나, 서비스 Settings 의 Deploy Hook URL 로 `POST` 합니다.
(`render.yaml` 은 같은 설정을 문서로 남겨 둔 것으로, 지금 서비스는 대시보드에서 만든 것이라 이 파일과 연결되어 있지 않습니다. 자동 배포를 원하면 Render 계정에 GitHub 를 연결해야 합니다 — 그 경우 Render 가 저장소 접근 권한을 갖게 됩니다.)

## 5. 주요 환경변수 (서버 공통)

| 키 | 기본값 | 설명 |
|---|---|---|
| `DATA_DIR` / `DB_PATH` | `./data` / `./data/autodialer.db` | 데이터 위치 |
| `SERVER_API_KEY` | (빈 값) | 대시보드/앱 공통 키. 비면 인증 없음 |
| `PUBLIC_BASE_URL` | (요청 주소) | APK `download_url` 에 쓸 공개 주소 |
| `SCHEDULER_ENABLED` | `1` | 스케줄러 on/off |
| `CCTV_CACHE_MAX_BYTES` | 주 2GB · 예비 100MB | CCTV 녹화 사본 캐시 상한(바이트). `SERVER_ROLE=fallback` 이면 기본 100MB |
| `CCTV_UPLOAD_MAX_BYTES` | 주 400MB · 예비 80MB | 폰이 올리는 녹화 zip 한 건 상한 |
| `MEDIA_SYNC_MAX_FILE_BYTES` / `MEDIA_SYNC_MAX_TOTAL_BYTES` | 20MB / 40MB | 동기화에 담는 문자 첨부 상한 |
| `APK_GITHUB_BASE_URL` | `…/releases/download/apps-latest` | 예비 서버가 넘길 GitHub Release 자산 주소 앞부분 |
| `GITHUB_APPS_TOKEN` | (빈 값) | 있으면 APK 업로드 때 GitHub Release 도 자동 갱신 |
| `SYNC_*` | 위 3-4 표 | 예비 서버 동기화 |
| `GMAIL_OTP_APP_PASSWORD` | (없음) | Gmail 앱 비밀번호. **저장소·API 에 두지 않는다** — 서버 전용 환경변수나 `/data/gmail_otp_config.json`(600)에만 |
| `GMAIL_OTP_USERNAME` | `gmail_otp_config.json` 값 | 감시할 Gmail 주소 |
| `GMAIL_OTP_INTERVAL_SEC` | `18` | 확인 주기(초) |
| `GMAIL_OTP_ENABLED` | `1` | 감시 on/off |
| `GMAIL_OTP_MAX_AGE_MIN` | `30` | 이보다 오래된 메일은 보내지 않고 UID 만 진행 |
| `LISTINGS_AUTH_PATH` | `/data/listings_auth.json` | 매물장 비밀번호 해시·세션 서명 키 파일(권한 600). 평문 비밀번호는 저장하지 않는다 |
| `LISTINGS_SESSION_DAYS` | `30` | 매물장 로그인 쿠키 유지 기간(일) |
| `LISTINGS_AUTH_ITERATIONS` | `260000` | PBKDF2 반복 횟수(새 비밀번호를 만들 때) |
| `LISTINGS_INITIAL_PASSWORD_HASH` | (내장 해시) | 처음 비밀번호 해시를 바꿔 끼울 때(평문 아님) |
| `DATA_GO_KR_API_KEY` | (빈 값) | 공공데이터포털 인증키(건축HUB 건축물대장). 없으면 `{DATA_DIR}/data_go_kr_key` 파일을 읽는다 |
| `LISTINGS_DATA_GO_KR_KEY_PATH` | `/data/data_go_kr_key` | 인증키 파일 경로(한 줄) |
| `LISTINGS_LOOKUP_TIMEOUT_SEC` | `8` | 건축물대장 조회 응답 대기(초) |

## 5-1. 매물장 비밀번호 잠금 (`app/listings_auth.py`, 2026-12-17)

`/listings` 페이지와 `/api/listings*` API 만 비밀번호로 잠근다. 대시보드(`/`)·기기·스케줄·문자·CCTV·쿠폰·앱 배포 API 는
예전 똑같이 열려 있다.

- **저장**: `/data/listings_auth.json`(600) 에 PBKDF2-HMAC-SHA256 해시 + 세션 서명 키만 둔다. 파일이 없을 때만 처음 비밀번호의
  **해시**(`listings_auth.INITIAL_PASSWORD_HASH` — 평문 아님)로 만든다.
- **세션**: 로그인하면 `listings_session` 쿠키(HttpOnly · SameSite=Lax · HTTPS 면 Secure, 30일). 서버에 세션을 저장하지 않고
  `v1.<만료>.<HMAC>` 토큰으로 검증하며, 비밀번호를 바꾸면 서명 키를 새로 만들어 **이전 쿠키·토큰·사진 주소가 모두 무효**가 된다.
- **API 인증 3가지**: 세션 쿠키 / `X-Listings-Password: <비밀번호>` / `Authorization: Bearer <토큰>` (브라우저 확장프로그램은 헤더 사용).
- **사진·문서 원본**: `<img>` 는 헤더를 못 보내므로 주소에 `?k=<서명>`을 붙여 내려준다(서명 키를 모르면 만들 수 없음).
- **비밀번호 변경**: 로그인한 화면 상단 `🔑 비밀번호 변경` → 현재·새·확인 → 해시 교체(6자 이상).
- **분실 초기화**: 로그인 화면 `비밀번호를 잊으셨나요? (텔레그램으로 초기화)` → 6자리 인증번호(5분 · 30초에 한 번 · 5회 제한)를
  텔레그램으로 보내고, 코드 + 새 비밀번호로 재설정. 텔레그램이 없으면 SSH 안내(`/data/listings_auth.json` 삭제 후 서비스 재시작)를 보여 준다.

```bash
# 잠금 확인 (미인증 → 401)
curl -s -o /dev/null -w '%{http_code}\n' https://168.110.24.43.sslip.io/api/listings
# 헤더로 인증
curl -s -o /dev/null -w '%{http_code}\n' https://168.110.24.43.sslip.io/api/listings -H "X-Listings-Password: <비밀번호>"
```

## 5-2. 주소 → 건축물대장 자동 조회 (`app/listing_lookup.py`, 2026-12-17)

매물장에서 주소를 적고 **`🔍 건축물·토지 조회` 버튼을 눌렀을 때만** 공공데이터를 부른다
(저장할 때 자동으로 부르지 않아 호출 한도를 아낀다).

- `POST /api/listings/lookup-address` `{"address": "서울 성동구 사근동 49", "dong_ho": "103동 701호"}`
- 주소 → 법정동코드는 행정안전부 **법정동코드 전체자료**(2026-11-25 판)를 `app/data/legal_dong_codes.json.gz`(151KB)로
  담아 두고 네트워크 없이 찾는다(전국 시군구 269 · 동·리 20,276).
- 부르는 오퍼레이션: `getBrTitleInfo`(표제부) · `getBrRecapTitleInfo`(총괄표제부, 표제부가 빌 때) ·
  `getBrExposPubuseAreaInfo`(전유·공용면적, 동/호수 있을 때) · `getBrJijiguInfo`(용도지역·지구·구역).
- 돌러주는 값: `fields`(매물의 빈 칸 — 사용승인일·총층수·전용/공급면적·주차·엘리베이터·위반건축물),
  `records`(공적장부 4종 중 건축물대장·토지이용계획 요약), `summary`, `warnings`.
- 인증키: `DATA_GO_KR_API_KEY` 환경변수 또는 `{DATA_DIR}/data_go_kr_key`(한 줄). 없으면 503 + 넣는 방법 안내.
  활용가이드의 **Encoding/Decoding 키** 어느 쪽이든 동작(두 형식을 차례로 시도).
- 도로명 주소(`사근동길 49`)는 지번을 알 수 없어 422 + "지번으로 적어 주세요" 안내.

```bash
# 인증키 넣기(서비스 사용자 ubuntu 로 — root 로 만들면 서비스가 읽지 못한다)
printf '%s\n' '<공공데이터포털 인증키>' > /data/data_go_kr_key && chmod 600 /data/data_go_kr_key
sudo systemctl restart auto-dial-server
```

## 5-3. 한방 매물등록 화면 기준 개편 (`app/listings.py`, 2026-12-18)

한방 매물등록·수정 화면(스크린샷)의 항목·순서에 맞춰 매물장 등록 화면과 DB 칸을 넓혔다.
기존 DB 에는 `ensure_schema()` 가 `ALTER TABLE listings ADD COLUMN` 으로 빠진 칸만 더한다(기존 데이터 무손실).

- 매물종류 `LISTING_TYPES` 에 `다세대` · `다가구` · `단독주택` 추가
- 더한 항목: `internal_no`(내매물번호) · `rental_type`(전체/부분 임대) · `move_in_immediate`(즉시입주) ·
  `building_name`(건물명) · `building_location`(건물위치) · `loan_amount`(융자금, 만원) · `loan_ratio`(융자금비율) ·
  `heating_method`(개별/중앙/지역난방) · `heating_fuel`(도시가스/LPG/전기/기름) · `household_parking`(가구당 주차) ·
  `duplex`(단층/복층) · `building_use`(건축물용도) · `feature_summary`(매물특징 40자 이내) ·
  `show_on_map`(지도에 표시) · `floor_as_tier`(층 저·중·고 표시). `memo` 는 1,500자 이내.
- 주소 조회(`lookup-address`)가 건축HUB `mainPurpsCdNm`(주용도)을 `fields.building_use` 로도 돌려준다.
- 홍보 문구(`listing_ad.py`)에 건물명·융자금·난방·가구당 주차·복층·건축물용도·매물특징이 반영된다.
- `/api/listings/meta` 에 새 선택 목록과 글자 상한(`feature_summary_max` 40, `memo_max` 1500)이 함께 온다.

## 6. Gmail 인증번호(OTP) → 텔레그램

`app/gmail_otp.py` 가 Gmail IMAP 을 15~20초(기본 18초) 간격으로 확인해, 인증번호 메일이 오면
보낸 곳·인증번호·제목만 짧게 기존 텔레그램 봇(`/api/settings` 의 봇 토큰·`chat_id`)으로 보냅니다.

```
🔐 [이메일 인증번호]
보낸 곳: 네이버
인증번호: 123456
제목: 네이버 인증번호 안내
수신: 2026-11-30 23:20:11
```

· **주 서버(오라클)에서만 폴링**합니다. 예비 서버(Render)는 `SCHEDULER_ENABLED=0`/`SERVER_ROLE=fallback` 이라
  같은 메일을 두 번 보내지 않습니다.
· 최초 실행에는 INBOX 의 최신 UID 를 기준점으로 저장만 하고 과거 메일은 보내지 않습니다.
  처리한 UID 는 `/data/gmail_otp_state.json` 에 남겨 재시작해도 중복 발송하지 않습니다(UIDVALIDITY 변경 시 기준점 재설정).
· 메일은 `BODY.PEEK[]` 로 읽어 '읽음'으로 바꾸지 않고, 512KB 넘는 메일은 헤더만 확인합니다(1GB RAM 보호).
· 판별은 한국어·영어 인증 키워드 + 4~8자리 코드(예: `G-123456`)이며, 날짜·금액·전화번호·운송장·영수증은 걸러 냅니다.

설정(서버 로컬 파일, 권한 600 — 저장소에 올리지 않는다):

```bash
cat > /data/gmail_otp_config.json <<'JSON'
{"username":"kinghwon@gmail.com","app_password":"앱비밀번호16자리",
 "imap_host":"imap.gmail.com","imap_port":993,"mailbox":"INBOX",
 "interval_sec":18,"enabled":true,"max_age_min":30}
JSON
chmod 600 /data/gmail_otp_config.json
```

점검:

```bash
curl -s https://168.110.24.43.sslip.io/api/gmail-otp/status   # 비밀번호는 나오지 않는다
curl -s -X POST https://168.110.24.43.sslip.io/api/gmail-otp/check
journalctl -u auto-dial-server -n 50 | grep -i otp
```

