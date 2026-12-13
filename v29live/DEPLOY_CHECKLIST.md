# 배포 대조 체크리스트 (item 70, item 72 에서 C1·C5·E5 보완)

이 문서는 **배포 준비용**이다. 이 문서를 만든 작업에서는 서버 적용·systemd 설치·enable·start·실전 주문을 하지 않았다.
배포는 사람이 승인을 받은 뒤 한 줄씩 대조하며 진행한다. 칸이 하나라도 비면 배포하지 않는다.

> **주문 수명주기는 실제 키움에서 검증되지 않았다.** 실제 키움 서버(모의 포함)에서 주문 접수·부분체결·취소·취소 확인을
> 한 번도 확인하지 않았다 (모의 자격증명 없음). 모든 시험은 가짜 키움(`tests/fake_kiwoom.py`)으로만 했다.
> 실전 첫 주문 전에 모의 계좌(`mode=mock`)로 이 수명주기를 확인해야 한다 (REPORT §16, §8).

계좌번호·토큰·키 내용은 이 문서나 저장소에 적지 않는다. 아래 "값"은 서버에서 눈으로 대조하고, 기록은 비공개 장소에 남긴다.

## A. 코드 (최종 커밋)

| # | 항목 | 대조 방법 (읽기 전용) | 기준 |
|---|---|---|---|
| A1 | 배포할 커밋 | 배포 경로에서 `git rev-parse HEAD` | 교차 검증을 통과했다고 보고된 커밋 해시와 **글자 하나까지** 같음 |
| A2 | 작업 트리 깨끗함 | `git status --porcelain` | 출력 없음 (서버에서 손으로 고친 파일 없음) |
| A3 | 시험 통과 | `python3 -X utf8 -m unittest discover -s v29live/tests -t .` | 실패 0 (서버 Python 3.10 에서 다시 실행) |
| A4 | 유닛 파일이 저장소 것과 같음 | `diff v29live/systemd/<유닛> /etc/systemd/system/<유닛>` (경로·사용자 줄만 다름) | 매매·감시견·알림 유닛 3개 모두 |

## B. 설정 (`/etc/kiwoom-v29-live/config.json` 등 배포 경로)

| # | 항목 | 대조 방법 | 기준 |
|---|---|---|---|
| B1 | 설정 검증 | `python3 -X utf8 -m v29live --config <설정> --check` | 종료 코드 0, `BLOCKED:` 줄 없음. `WARNING:` 줄은 하나씩 읽고 의도한 것인지 기록 |
| B2 | 모드 | 설정의 `mode`, `quote_env` | 단계별 계획과 같음 (dryrun → mock → real). real 이면 `real_confirm` 문구 정확 |
| B3 | **계좌** | 설정의 `account_no` 를 키움 앱/영웅문의 해당 계좌와 눈으로 대조 | 10자리 일치. 매직스플릿 등 다른 프로그램 계좌와 겹치는지 확인 (같은 계좌면 `exclude_symbols` 로 종목 분리) |
| B4 | **`risk.unknown_order_link`** | 설정 값 | 정확히 `"halt"` (2026-12-11 결정. `sole_candidate` 금지) |
| B5 | **DB 경로** | `db_path`, `lock_path`, `log_path`, `heartbeat_path` | v29 전용 `.db` (매직스플릿 `orders.db`·계좌번호형 DB 이름 금지, 설정 검증이 거부함). 네 경로가 서로 다르고 서비스 사용자에게 쓰기 권한 |
| B6 | 종목·시드 | `symbols[*].code/seed/core_ratio/etf` | 승인된 목록과 같음. `exclude_symbols` 에 다른 프로그램 종목 |
| B7 | 손실 한도 | `risk.daily_loss_limit_pct` / `_krw` | 승인된 값 |
| B8 | 대체 알림 웹훅 | `risk.alert_fallback_webhook` | 비어 있지 않음 (실전은 비어 있으면 시작 거부). `allow_real_without_fallback_webhook` 은 `false` |
| B9 | 대체 알림 **수신 확인** | `python3 -X utf8 -m v29live --config <설정> --fallback-test` → 대체 채널(사람 폰 등)에서 받은 코드를 `--fallback-confirm <코드>` | `--watchdog-status` 의 `fallback_receipt.ok=true`. "보냄"은 확인이 아니다: 사람이 받은 코드를 넣어야 한다. 웹훅 주소를 바꾸면 다시 |
| B10 | 감시견 dead-man ping | `risk.watchdog_ping_url` | 외부 서비스(healthchecks 류)에 등록되어 있고, ping 끊김 알림이 사람에게 가는지 외부 서비스 쪽에서 시험 |
| B11 | 감시견 상호 확인 | `risk.expect_watchdog` | 실전은 `null`(=true) 또는 `true` |
| B12 | 키 파일 | `KIWOOM_APPKEY_FILE`/`KIWOOM_SECRETKEY_FILE`, 텔레그램 `token_file` | 파일이 있고 권한 600, 소유자 = 서비스 사용자. **내용은 출력하지 않는다** |

## C. 기존 자료 보존 (백업)

| # | 항목 | 대조 방법 | 기준 |
|---|---|---|---|
| C1 | 기존 v29 DB 백업 | 배포 전 서비스 정지 상태에서 `python3 -X utf8 -m v29live.legacy_check copy --src <db> --dst <백업경로>` (sqlite3 CLI 가 없어도 됨) 또는 `sqlite3 <db> ".backup <백업경로>"`, `sha256sum` 기록 | 백업 해시 기록. **원본은 지우거나 덮지 않는다** |
| C2 | 기존 백업 보존 | 이전 백업 디렉터리 목록·해시 | 배포 뒤에도 그대로 남아 있음 (덮어쓰기·정리 금지) |
| C3 | 매직스플릿 원장·기록장 | 해시만 대조 | v29 배포 전후 해시 같음 (v29 는 이 파일들을 열지 않음) |
| C4 | 스키마 마이그레이션 | 새 코드는 `orders`·`alerts` 열을 무손실 추가 | 백업(C1) 뒤에만 새 코드로 시작 |
| C5 | **이전 버전 미정리 주문** (item 72) | 아래 「C5 절차」: 작업 사본에서 `legacy_check report` → 계좌와 대조 | 미정리 주문 0건, 또는 남은 행마다 계좌 대조 결과를 비공개 기록에 남김. 대조 전에는 새 코드로 시작하지 않는다 |

### C5 절차 — 이전 버전에서 CANCELING 이던 행 (item 72)

**왜 필요한가.** item 71 에서 `orders.cancel_pending` 열이 생겼다. 새 코드는 처음 열 때 이 열을 기본값 0 으로 붙인다.
그런데 0 은 "취소 결과(정상·거부)가 기록됨"이라는 뜻이라, 이전 버전에서 이미 CANCELING 이던 행(취소 결과를 기록하지 않던
때의 행)도 "취소 결과 확인됨"으로 보인다. 그래서 새 코드는 이런 행을 '취소 상태 불명'으로 보지 않는다:
미체결이 남아 있어도 첫 감시에서 즉시 HALT 하지 않고, 보통의 취소 확인 대기로 다루다가 기한(`cancel_wait_timeout_s`)에
HALT 한다. 감시견 `CANCEL_UNCONFIRMED` 경보도 나가지 않는다(`cancel_pending=1` 만 본다).
**즉시 경보를 전제하지 말고**, 배포 전에 사람이 대조한다. 기존 DB 는 자동으로 고치지 않는다
(`cancel_pending` 을 1 로 바꾸는 등의 수정 금지. 도구도 고치는 기능이 없다).

1. 매매 서비스를 멈춘다(배포 절차의 정지 단계). 감시견은 그대로 둬도 된다(읽기만 함).
2. C1 로 원본을 백업하고 해시를 기록한다. 원본 옆에 `<db>-wal`/`<db>-shm` 이 남아 있으면 `copy` 가 거부한다:
   정지가 끝났는지 확인하고, 그래도 남아 있으면 원본 `.db` 와 `-wal` 을 함께 다른 폴더로 `cp` 한 뒤 그 복사본을 `--src` 로 쓴다
   (원본을 sqlite 로 열지 않는다).
3. 작업 사본을 만든다 (원본은 immutable 읽기 전용으로만 열림, 원본 옆에 파일을 만들지 않음, 사본이 이미 있으면 거부):
   `python3 -X utf8 -m v29live.legacy_check copy --src <원본.db> --dst <작업폴더>/v29-work.db`
4. 사본에서 미정리 주문을 본다 (사본도 immutable 로 열어 바꾸지 않음):
   `python3 -X utf8 -m v29live.legacy_check report --db <작업폴더>/v29-work.db`
   종료 코드 0 = 미정리 주문·미반영 체결 없음 → 5단계 생략. 1 = 대조할 행 있음. 2 = 거부/열 수 없음.
   분류: `LEGACY_NO_COLUMN`(열 없는 이전 DB 의 CANCELING), `CANCELING_PENDING_0`(열은 있고 0: 결과 기록됨 또는
   이전 버전에서 넘어온 행, DB 만으로 구분 불가), `CANCEL_UNCONFIRMED`(1: 결과 미기록), `OPEN`(그 밖의 미정리 주문).
   미반영 체결(`DONE` 인데 `applied_at` 없음)·HALT·엔진 연결(`link:<종목>`)도 같이 나온다.
5. 행마다 실제 계좌와 대조한다 (키움 영웅문/앱 화면 또는 읽기 전용 조회. 주문·취소를 새로 내지 않는다):
   - 미체결(ka10075): 그 주문번호가 아직 미체결인가. **미체결이면 새 코드를 시작하지 않는다.** 사람이 영웅문/앱에서
     직접 취소할지 결정하고, 취소 확인 뒤 다시 1단계부터.
   - 체결(ka10076)·주문이력(kt00007): 체결 수량·평균가, 잔량 0, 취소 접수 여부.
   - 잔고(kt00018): 종목 보유수량 = DB 엔진 보유수량 ± 위 체결.
   - 결과는 비공개 기록에 남긴다(계좌번호·주문번호는 저장소에 적지 않는다).
6. 판단:
   - 계좌에 미체결이 없고 체결·잔고가 맞으면: 새 코드로 시작한다. 새 코드의 감시가 그 행을 키움 조회로 대조해 DONE 으로
     정리하고 체결을 원장에 1회 반영한다(시험: item 71 `TestCancelRecordLostByProcessExit` 의 정리 경로).
     단, 이것은 그 행이 엔진 연결(`link:<종목>`)과 같은 주문일 때다. 엔진과 연결되지 않은 미정리 행이면 시작 대조가
     그 종목을 HALT 한다("DB에 엔진과 연결되지 않은 미정리 주문"). 시작 직후 `--watchdog-status` 와 텔레그램으로
     정리·HALT 여부를 확인한다.
   - 맞지 않으면(보유 불일치·다른 주문 섞임): 시작하지 않는다. 시작하면 시작 대조가 그 종목을 HALT 한다(정상 동작).
     원인을 확인하기 전 `--clear-halt` 금지.
7. 작업 사본은 비공개 장소에 보관하거나 지운다. 저장소·드라이브에 올리지 않는다.

## D. 서비스 (설치는 승인 뒤 사람이)

| # | 항목 | 기준 |
|---|---|---|
| D1 | 유닛 3개 | `kiwoom-v29-live.service`(매매), `kiwoom-v29-live-watchdog.service`(감시견), `kiwoom-v29-live-alert@.service`(실패 알림) |
| D2 | 감시견 독립 | 감시견 유닛에 매매 유닛을 향한 `Requires/BindsTo/PartOf` 없음 (시험 `TestSystemdUnitFiles`) |
| D3 | 감시견 먼저 | 감시견을 먼저 시작하고 `--watchdog-once` 가 `NOT_STARTED`/정상으로 보이는지 확인한 뒤 매매 유닛 시작 |
| D4 | `CHANGE_ME_USER`·경로 | 유닛의 사용자·`WorkingDirectory`·설정 경로를 서버에 맞게 바꿈 |
| D5 | 다른 유닛과 관계 | 서버에 이미 있는 다른 매매 유닛(매직스플릿 등)과 이름·종목·계좌·DB 가 겹치지 않음 |
| D6 | OnFailure 동작 | item 71 격리 실측(systemd 249, 사용자 매니저): `Restart=` 자동 재시작(WatchdogSec 타임아웃·SIGKILL)에서는 OnFailure 가 **불리지 않음**, 곧바로 failed 가 되는 유닛에서는 불림. 감시견 자신의 중단은 유닛의 `ExecStopPost=… --notify-unit-stop %n` 이 알린다. 설치 뒤 시스템 유닛으로 같은 결과인지 확인 (시스템 매니저로는 미측정) |
| D7 | WatchdogSec | 감시견이 멈추면 systemd 가 재시작하는지: 설치 뒤 `kill -STOP <감시견 pid>` 로 시험 (승인 필요) |

## E. 첫 실행 뒤 확인

| # | 항목 | 기준 |
|---|---|---|
| E1 | 감시견 점검 | `--watchdog-status` (읽기 전용): `process.state=RUNNING`, `incidents=[]`, `fallback_receipt.ok=true`, `deploy_warnings=[]` |
| E2 | 시작 알림 | 텔레그램 "v29 시작" 수신, 감시견 PROBE 가 대체 채널에 도착 |
| E3 | 시작 대조 | HALT 종목 없음 (있으면 사유 확인 전 해제 금지) |
| E5 | DB 장애 경보 (item 72) | `DB_UNAVAILABLE` 은 감시견이 DB 를 못 읽거나(배타 잠금 `db_unavailable_alert_s`=30초 이상·손상·권한·파일 없음) 매매 프로세스가 DB 쓰기 실패·쓰기 잠금 확인 실패(heartbeat 주기마다 0.2초 `BEGIN IMMEDIATE`→`ROLLBACK`, 데이터 변경 없음)를 30초 넘게 보고할 때, 또는 매매 프로세스가 시작 중 DB 오류로 죽었을 때(heartbeat `phase=start_failed`, 바로) 나간다. 이 동안 감시견은 주문 상태를 볼 수 없다. 받으면 계좌에서 미체결을 직접 확인 |
| E4 | 재시작 알림 의미 | `PROCESS_RESTARTED`·`RECOVERED:*`·`CLEARED:*` 알림은 **주문 정합성을 확정하지 않는다**. 받으면 미정리 주문·HALT·잔고를 직접 대조 |

상주 감시견이 도는 동안에는 `--watchdog-once` 를 쓰지 않는다 (같은 상태 파일을 쓰고 알림을 보냄). 수동 점검은 `--watchdog-status`.

## 미검증으로 남는 것 (배포 전에 알고 있어야 함)

- 실제 키움(모의·실전) 주문 접수·부분체결·취소·취소 확인 수명주기: **미검증**.
- 키움 응답 필드명·오류 코드: 문서 기준, 서버 미확인 (REPORT §8).
- 텔레그램·대체 웹훅의 실제 외부 전달: 가짜 transport 와 127.0.0.1 loopback 으로만 시험. 실제 수신은 B9 로 사람이 확인.
- systemd 실제 설치·`WatchdogSec`·`OnFailure` 동작: 파일 문법만 `systemd-analyze verify` 로 확인, 설치 안 함.
