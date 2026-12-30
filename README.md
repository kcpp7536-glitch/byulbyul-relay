# 🔁 별별딜리버리 서울용산본부 (팀브로) — 콜 중계 허브 (BYEOLBYEOL DELIVERY RELAY HUB)

상점(주문채널)과 배달대행사(협력사)를 하나로 잇는 **배달·퀵서비스 콜 자동 중계 허브**입니다.
Flask + SQLite/PostgreSQL(`DATABASE_URL`) + 표준 REST API(`/api/v1`) + 어댑터/HMAC 웹훅 + PWA(모바일 앱 설치 가능)로 구성되어 있습니다.
**PC 버전 · 모바일 버전 · PWA(안드로이드 앱 패키징 대비)** 를 모두 지원합니다.

| 역할 | 경로 | 설명 |
|---|---|---|
| 공개 포털 | `/` | 서비스 소개 · 실시간 현황 · 바로가기 |
| 관리자 센터 | `/admin` | 상점·협력사 관리, 라우팅 규칙, 실시간 관제 보드, 배달플랫폼 연동, 정산·수수료, 웹훅 로그, 설정 |
| 상점 포털 | `/store` | 배달 접수, 주문 현황(실시간), 취소·재접수, API 키·연동 |
| 협력사 포털 | `/agency` | 배차 요청 수락·거절(다음 협력사 자동 전환)·픽업·배달완료·취소, 웹훅·API 키 관리 |
| API 문서 | `/api-docs` (`/docs` 리다이렉트) | 표준 REST API · 플랫폼 웹훅 · 아웃바운드 웹훅 문서 |
| 개인정보처리방침 | `/privacy` | 별별딜리버리 (대표 전현철, 120-26-01787) 운영자 정보 |
| 상태 확인 | `/health` (`/healthz`) | 헬스체크 JSON |

- **라이브 서비스**: https://byulbyul-relay.onrender.com (Render Free 플랜, `$0 / month`)
- **저장소**: https://github.com/kcpp7536-glitch/byulbyul-relay
- **PWA**: `/manifest.json` · `/sw.js` · `/.well-known/assetlinks.json` (PWABuilder `.aab` 서명 후 지문 등록 위치)
- **사업자**: 별별딜리버리 · 대표 전현철 · 사업자등록번호 120-26-01787 · 서울특별시 서대문구 · 010-7536-5943 · kcpp7536@gmail.com
- **기본 권역**: 서울 용산구 · 마포구 · 서대문구 · 중구

---

## 1. 데모 계정 (최초 DB 생성 시 자동 시드)

| 역할 | 아이디 | 비밀번호 |
|---|---|---|
| 관리자 | `admin` | `Admin!2345` |
| 상점 | `store1` | `Store!2345` |
| 협력사 | `agency1` | `Agency!2345` (자체라이더(별별딜리버리) · 연동됨) |

> ⚠️ 데모 계정 비밀번호는 소스에 기본값으로 들어 있습니다. 실제 운영 전 반드시 환경변수(`RELAY_ADMIN_PASSWORD`, `RELAY_STORE_PASSWORD`, `RELAY_AGENCY_PASSWORD`)로 교체하세요.
> 환경변수가 하나라도 설정되면 **기존 DB(재시작/재배포)의 해당 계정 해시도 자동으로 새 비밀번호로 회전**되고(멱등), 기존 로그인 세션이 무효화되며, 로그인 화면의 데모 비밀번호 안내가 자동으로 숨겨집니다. 한 번 회전된 DB는 나중에 환경변수를 지워도 데모 안내가 다시 나타나지 않습니다.

시드 데이터:
- 상점 3곳: `store1` 별별분식 서대문점(서대문구), `store2` 마포 골목식당(마포구), `store3` 용산 치킨랩(용산구)
- 협력사 5곳: `bbdl` 자체라이더(별별딜리버리·내부 어댑터·연동됨), `barogo` 바로고(고릴라 규격·테스트/미연동), `saenggakdaero` 생각대로(표준 Webhook·테스트/미연동), `burung` 부릉(표준 Webhook·테스트/미연동), `delion` 딜리온(표준 Webhook·테스트/미연동)
- 라우팅 규칙 9개(상점별 주·예비 협력사)
- 배달플랫폼 연동 4개(배민·쿠팡이츠·요기요·땡겨요 → store1 매핑, 모두 `테스트/미연동`)

---

## 2. 핵심 기능

### 자동 라우팅 · 폴백
- 주문 접수 → 상점 라우팅 규칙(우선순위) 순서로 1순위 협력사에 **배차요청(OFFERED)**.
- 규칙에 **권역 필터**(예: 서대문구 전용)와 **최소 배달료** 조건을 둘 수 있고, 일치하지 않으면 다음 규칙으로 넘어갑니다. 규칙이 없으면 상점 정책(`priority` 매핑 우선순위 / `min_fee` 최소 배달료 우선 / `district_first` 권역 일치 우선)으로 자동 후보를 만듭니다.
- 협력사가 **거절(REJECTED)** 하거나 **응답 시간 초과**(`fallback_timeout_seconds`, 기본 90초) 시 다음 후보 협력사로 **자동 전환**합니다. 모든 후보가 소진되면 `FAILED`.
- 관리자 관제 보드에서 **수동 재라우팅**(특정 협력사 지정 / 다음 협력사로)이 가능합니다.

주문 상태: `RECEIVED(접수) → OFFERED(배차요청) → ACCEPTED(배차완료) → PICKED_UP(픽업) → COMPLETED(완료)` / `CANCELED(취소)` / `FAILED(실패)`

### 배달플랫폼 연동 (배달의민족 · 쿠팡이츠 · 요기요 · 땡겨요)
| 플랫폼 | 인바운드 웹훅 | 채널 코드 |
|---|---|---|
| 배달의민족 | `POST /api/v1/webhooks/baemin` | `baemin` |
| 쿠팡이츠 | `POST /api/v1/webhooks/coupangeats` | `coupangeats` |
| 요기요 | `POST /api/v1/webhooks/yogiyo` | `yogiyo` |
| 땡겨요 | `POST /api/v1/webhooks/ddangyo` | `ddangyo` |

- **정규화**: 플랫폼마다 다른 필드명(중첩/평탄, snake_case/camelCase, `orderId`·`order_id`·`orderNo`·`orderCode` 등)을 공통 주문 스키마로 변환하고, 주문번호를 `orderAgencyOrderId = "{platform}:{orderId}"` 멱등성 키로 사용합니다. 중복 수신 시 새 주문 없이 200(`idempotentReplay: true`)을 반환합니다.
- **인증**: `X-Platform-Signature: sha256=HMAC-SHA256(요청 본문 원문, 웹훅 시크릿)` 또는 `X-API-Key` / `Authorization: Bearer <시크릿>`. 실패 시 401, 비활성 매핑 403, 매장 ID 불일치 403.
- **관리자 센터 → 배달플랫폼 연동**: 4개 플랫폼 카드에서 상태(`테스트/미연동 (공식 제휴 API 키 필요)` ↔ `연동됨`), 웹훅 URL 복사, 상점↔플랫폼 매장 ID 매핑, 시크릿 재발급(1회 표시), 공식 API 키 등록, 사용/중지, 그리고 **테스트 주문 수신** 버튼으로 `배달앱 주문 → 정규화 → 중계 허브 → 자동 라우팅 → 대행사 배차 → 상태 콜백` 전체 흐름을 즉시 검증할 수 있습니다.
- **보안 저장**: 웹훅 시크릿은 SHA-256 해시 + 내부 시크릿 기반 XOR 난독화로 저장, 화면에는 마스킹(`bbr_wh_xxxx…xxxx`)만 표시하며 발급/재발급 시 1회만 전체 값을 보여줍니다.
- **정직한 한계**: 4개 플랫폼의 실제 운영 주문 자동 수신은 각 플랫폼의 **공식 제휴 API 계약(파트너 키 승인)** 후 가능합니다. 그 전까지는 `테스트/미연동 (공식 제휴 API 키 필요)`로 표시됩니다.

### 표준 중계 REST API (`/api/v1`)
| 메서드 | 경로 | 인증 | 설명 |
|---|---|---|---|
| POST | `/api/v1/delivery-possible` | 상점 API 키 | 권역 가능 여부 · 예상 배달료 · 배차 가능 협력사 |
| POST | `/api/v1/orders` | 상점 API 키 | 중계 주문 접수 (`orderAgencyOrderId` 멱등성) |
| GET | `/api/v1/orders` | 상점·협력사 키 | 주문 목록 (`?status=`) |
| GET | `/api/v1/orders/{order_id}` | 상점·협력사 키 | 주문 단건(타임라인·시도·웹훅 포함). 공개 주문번호/내부 ID/상점 주문번호로 조회 |
| POST | `/api/v1/orders/{order_id}/cancel` | 상점 키 | 주문 취소 |
| POST | `/api/v1/orders/{order_id}/events` | 협력사 키 또는 `X-Relay-Signature` | 상태 콜백: `DISPATCHED` · `PICKED_UP` · `COMPLETED` · `CANCELED` · `REJECTED` |
| POST | `/api/v1/adapters/{agency_code}/simulate` | 관리자 세션 또는 해당 협력사 키 | 샌드박스 시뮬레이터 (event 생략 시 다음 단계 자동) |
| POST | `/api/v1/webhooks/{baemin\|coupangeats\|yogiyo\|ddangyo}` | 플랫폼 서명/시크릿 | 배달플랫폼 인바운드 주문 웹훅 |
| GET | `/api/v1/openapi.json` | - | 간단 OpenAPI 스펙 |

- API 키 형식: 상점 `bbr_sk_…`, 협력사 `bbr_ak_…`. 서버에는 SHA-256 해시만 저장하며 **발급/재발급 시 한 번만** 전체 키를 표시합니다.
- 아웃바운드 웹훅(협력사 수신 URL)에는 `X-Relay-Signature: sha256=HMAC-SHA256(본문, 웹훅 시크릿)`, `X-Relay-Event`, `X-Relay-Order-Id`, `X-Relay-Timestamp` 헤더가 붙습니다. 웹훅 URL이 없는 협력사(미연동)는 `skipped`(미연동)로 로그만 남기고, 관리자 **웹훅 로그**에서 재시도할 수 있습니다.

### 관리자 센터 (`/admin`)
- 대시보드 KPI: 오늘 접수 / 전체 진행 중 / 오늘 완료 / 오늘 중계 수수료
- **관제 보드**: 상태·채널·상점·협력사·검색 필터, 4초 자동 갱신, 주문 상세(타임라인·배차 시도 이력·웹훅 기록), 수동 재라우팅, 취소, 샌드박스 시뮬레이터 버튼
- **상점 관리**: 등록/수정/일시정지, 사업자번호·권역·기본 채널·라우팅 정책, API 키 발급/재발급(1회 표시)
- **협력사 관리**: 등록/수정, 어댑터(자체 라이더·고릴라 규격·표준 Webhook), 권역·최소 배달료, 외부 API Base URL + API Key 입력 시 `연동됨` 전환, 웹훅 URL, API 키 발급
- **라우팅 규칙**: 상점별 우선순위·권역 필터·최소 배달료, 추가/수정/삭제
- **배달플랫폼 연동**: 위 4개 플랫폼 카드
- **정산·수수료**: 기간 조회, 협력사별·채널별·상점별 완료 건수/총 배달료/중계 수수료/수락률
- **웹훅 로그**: 전달 상태(delivered/failed/skipped), HTTP 코드, 서명 여부, 재시도
- **설정**: 중계 수수료율, 미수락 자동 전환 시간, 기본 배달료·포함 거리·추가 거리 요금, 예상 픽업 시간, 서비스 권역

### 상점 포털 (`/store`) · 협력사 포털 (`/agency`)
- 상점: 채널(배민/쿠팡이츠/요기요/땡겨요/전화/자체) 선택 접수, 거리 입력 시 예상 배달료 자동 계산, 실시간 상태·담당 협력사·예상 픽업 시간, 진행 중 취소, 취소·실패 건 다시 접수, API 키 목록·예제
- 협력사: 배차 요청(응답 카운트다운), 수락/거절(자동 전환)/픽업/완료/취소, 완료·이력, 웹훅 URL·시크릿 발급, 협력사 API 키 발급/폐기, 수신 페이로드·콜백 예시

---

## 3. PC · 모바일 · PWA(앱) 지원

- **PC(1440px+)**: 넓은 대시보드·테이블 레이아웃, 라이트/다크 테마(🌙 토글).
- **모바일(390px~)**: 반응형 카드/목록, 터치 친화 버튼, 하단 고정 내비게이션(`포털·관리자·상점·협력사·API`), 가로 넘침 없음.
- **PWA**:
  - `/manifest.json` — `name`: `별별딜리버리 서울용산본부 (팀브로)`, `short_name`: `별별용산 중계`, `start_url`: `/`, `display`: `standalone`, 192×192·512×512 PNG 아이콘, 바로가기 3종
  - `/sw.js` — 서비스 워커(앱 셸 캐시 + 네트워크 우선), `Service-Worker-Allowed: /`, 모든 페이지에서 자동 등록
  - `/.well-known/assetlinks.json` — `assetlinks.json` 파일을 그대로 서빙 (`kr.byulbyul.relay` · PWABuilder 서명 SHA-256 지문 `59:1D:6A:3D:FA:63:93:DB:29:BD:F4:16:C0:50:C7:42:AA:80:43:F6:52:A6:35:8F:77:B9:99:B4:EB:08:72:B0` 등록 완료)
  - `apple-touch-icon`, `favicon.png`, `theme-color`

### 안드로이드 `.aab` 패키징 (완료)
1. https://byulbyul-relay.onrender.com/manifest.json · `/sw.js` · `/health` 정상 확인
2. PWABuilder → `https://byulbyul-relay.onrender.com` 입력 → Google Play 패키지 생성 완료: 패키지 ID `kr.byulbyul.relay`, 앱 이름 `별별딜리버리 서울용산본부 팀브로`(특수문자 불가로 괄호 제외), short name `별별용산 중계`
3. 산출물 `assetlinks.json`을 이 폴더에 커밋 — 앱이 `/.well-known/assetlinks.json`에서 그대로 서빙 (`Cache-Control: no-cache`)
```json
[{
  "relation": ["delegate_permission/common.handle_all_urls"],
  "target": {
    "namespace": "android_app",
    "package_name": "kr.byulbyul.relay",
    "sha256_cert_fingerprints": ["59:1D:6A:3D:FA:63:93:DB:29:BD:F4:16:C0:50:C7:42:AA:80:43:F6:52:A6:35:8F:77:B9:99:B4:EB:08:72:B0"]
  }
}]
```
4. Play App Signing을 켜면 Play Console의 앱 서명 키 SHA-256 지문을 `sha256_cert_fingerprints` 배열에 추가한다.
5. `https://byulbyul-relay.onrender.com/.well-known/assetlinks.json` 응답 확인 (파일이 있으면 그대로 서빙, 없으면 `[]`)

---

## 4. 보안

- 비밀번호: Werkzeug **scrypt** 해시 (`generate_password_hash(..., method="scrypt")`)
- 세션: 난수 토큰(DB에는 SHA-256 해시 저장), **HttpOnly · SameSite=Lax · Secure(HTTPS 시)** 쿠키 12시간 만료
- CSRF: 세션 상태 변경 요청에 `X-CSRF-Token` 필수 + `Origin` 검증
- API 키: SHA-256 해시 저장, 발급·재발급 시 1회 표시, 소유 범위(상점/협력사) 검증(교차 사용 시 403)
- 웹훅 서명: HMAC-SHA256 `X-Relay-Signature` (아웃바운드 · 인바운드 이벤트 · 플랫폼 웹훅), `hmac.compare_digest` 상수시간 비교
- 플랫폼 시크릿: 해시 + 내부 시크릿 기반 XOR 난독화 저장, 응답은 마스크만
- 로그인 브루트포스 제한(계정 5회/10분, IP 30회/10분 → 429)
- 보안 헤더: CSP(`script-src 'self'`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`, `Permissions-Policy`, `Cross-Origin-Opener-Policy`, HTTPS 시 HSTS
- SQLite 트랜잭션: `BEGIN IMMEDIATE` + 파라미터 바인딩, 입력 길이·형식 검증 / PostgreSQL(`DATABASE_URL`)도 동일한 트랜잭션 경계(`BEGIN`~`COMMIT`)로 동작
- 개인정보처리방침 `/privacy`: 별별딜리버리(대표 전현철·120-26-01787·010-7536-5943·kcpp7536@gmail.com·서울특별시 서대문구) — 상세 주소(도로명·호수)는 노출하지 않음

---

## 5. 로컬 실행 · 테스트

```bash
cd exports/byulbyul-relay
pip install -r requirements.txt   # flask, gunicorn
python3 app.py                    # http://localhost:5000 (SQLite: data/relay.db)
# 또는
gunicorn --workers 1 --threads 8 --timeout 120 app:app
```

```bash
python3 tests/test_app.py         # 187개 자동 테스트 (unittest, 약 80초)
```
테스트 범위: 공개 페이지·PWA·보안 헤더(26), 인증·RBAC·CSRF·rate limit(20), 관리자 상점·협력사·라우팅·설정·API키(23), 표준 API v1·이벤트·시뮬레이터(40), 자동 라우팅·폴백·타임아웃·포털 흐름(31), 아웃바운드 HMAC 웹훅·재시도(10), 배달플랫폼 웹훅 4종·정규화·멱등성·테스트 주문(31), PostgreSQL 변환·비밀번호 회전(4)

### 환경변수
| 변수 | 기본값 | 설명 |
|---|---|---|
| `DATABASE_URL` | (없음) | **PostgreSQL 접속 URL** (`postgres://` 또는 `postgresql://`). 설정하면 SQLite 대신 PostgreSQL을 사용하고 스키마·시드·마이그레이션을 자동 적용합니다. 비어 있으면 아래 SQLite로 동작합니다. |
| `RELAY_DB_PATH` | `data/relay.db` | SQLite 경로 (`DATABASE_URL` 미설정 시. Render 무료는 임시 디스크) |
| `RELAY_ADMIN_PASSWORD` / `RELAY_STORE_PASSWORD` / `RELAY_AGENCY_PASSWORD` | `Admin!2345` / `Store!2345` / `Agency!2345` | 해당 계정의 운영 비밀번호. 새 DB 시드에 쓰이고, **이미 운영 중인 DB에서도** 값이 다르면 재시작 시 해시를 교체(회전)하고 기존 세션을 무효화합니다. |
| `RELAY_HIDE_DEMO_HINTS` | `0` | `1`이면 로그인 화면·포털의 데모 계정 안내를 숨깁니다(`RELAY_*_PASSWORD`가 하나라도 설정돼 있으면 자동 숨김). |
| `RELAY_COOKIE_SECURE` | 자동(HTTPS 시 1) | 세션 쿠키 Secure 속성 강제 |
| `PORT` | `5000` | 로컬 실행 포트 |

### PostgreSQL 전환 방법
1. Render(또는 Neon·Supabase)에서 PostgreSQL 인스턴스를 만들고 접속 URL을 복사합니다.
2. Render 서비스 `byulbyul-relay` → Environment에 `DATABASE_URL`을 추가하고 저장(자동 재배포)합니다.
3. 첫 기동 시 스키마·기본 설정·데모 시드가 자동 생성됩니다. 이후 `/health`의 `dbBackend`가 `"postgres"`이면 전환이 완료된 것입니다.
4. 이전 SQLite 데이터는 Render 무료 플랜에서 재시작 시 초기화되므로 이전할 데이터가 없습니다(자체 서버에서 SQLite 파일을 쓰고 있었다면 별도 이전 필요).

> 참고: Render Free PostgreSQL은 워크스페이스당 1개·1GB·**생성 30일 후 만료**(만료 후 14일 유료 업그레이드 유예, 이후 삭제, 백업 없음). 계속 무료로 장기 운영하려면 Neon(무료: 기한 없음·카드 불필요, 100 프로젝트, 프로젝트당 1GB 저장·100 CU-hours/월, 유휴 시 스케일 투 제로) 또는 Supabase(무료: 500MB, 1주 비활동 시 일시정지)를 고려하세요. 위 코드 세 곳 모두 같은 `DATABASE_URL`로 동작합니다.

---

## 6. 파일 구조

```
byulbyul-relay/
├─ app.py                 # Flask 백엔드 (라우팅·API·웹훅·관리자·PWA 라우트)
├─ dbcompat.py            # DB 호환 레이어 (SQLite 기본 / DATABASE_URL 시 PostgreSQL)
├─ requirements.txt       # flask, gunicorn, psycopg[binary]
├─ Procfile / render.yaml # Render 무료 배포 설정
├─ templates/             # base, portal, admin, store, agency, api_docs, privacy, not_found
├─ static/
│  ├─ css/app.css         # 라이트/다크 디자인 시스템 · PC/모바일 반응형
│  ├─ js/                 # theme, common, portal, admin, store, agency
│  ├─ sw.js               # PWA 서비스 워커
│  └─ img/                # logo.png(1024), logo-192/512, favicon, apple-touch-icon
└─ tests/test_app.py      # 자동 테스트 187개
```

---

## 7. 정직한 한계 · 운영 전 확인 사항

1. **Render 무료 플랜의 임시(ephemeral) SQLite**: 재배포·재시작 시 DB가 초기 시드 상태로 되돌아갑니다. `DATABASE_URL`(PostgreSQL)을 설정하면 영구 저장소로 바로 전환됩니다. Render Free PostgreSQL은 30일 만료 제한이 있으므로 장기 운영은 Neon·Supabase 무료 티어 또는 유료 업그레이드를 검토하세요.
2. **외부 협력사 연동**: 바로고(고릴라 규격)·생각대로·부릉·딜리온은 실제 제휴 API 주소·키를 관리자 센터에서 입력하기 전까지 **테스트/미연동** 상태입니다. 실제 상용 연동에는 각 대행사와의 공식 계약·API 규격 확인이 필요합니다.
3. **배달플랫폼 4사 연동**: 배달의민족·쿠팡이츠·요기요·땡겨요는 공식 제휴 API 계약·파트너 키 승인 전까지 **테스트/미연동 (공식 제휴 API 키 필요)** 상태입니다. 인바운드 웹훅 규격·정규화·서명 검증·샌드박스 테스트 주문은 구현되어 있습니다.
4. **데모 비밀번호**: 기본 계정 비밀번호는 문서에 공개된 데모 값입니다. 운영 전 반드시 교체하세요. `RELAY_*_PASSWORD` 환경변수를 설정하면 재시작 시 기존 DB 계정도 자동 회전되며(세션 무효화·데모 안내 숨김), 새 DB 시드에도 적용됩니다.
5. **플랫폼 시크릿 보관**: DB에 XOR 난독화 + 해시로 저장하며, KMS 수준의 키 관리가 필요하면 운영 환경에서 별도 시크릿 매니저로 이전하세요.
6. **푸시 알림·실시간 소켓**: 현재 관제 보드는 4~5초 폴링 자동 갱신 방식입니다. 웹소켓/SSE·모바일 푸시는 추후 확장 항목입니다.
