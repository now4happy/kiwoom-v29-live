# 배포 대조 체크리스트 (item 70, item 72·73 보완, item 76·77 정정, item 79·80 권한 분리·예시 동기화)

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
| A4 | 유닛 파일이 저장소 것과 같음 | `diff v29live/systemd/<유닛> /etc/systemd/system/<유닛>` | item 79 적용 서버(`/etc/systemd/system/kiwoom-v29-live*.service`)와 저장소 예시 3개 모두 일치 (환경별 변경 시 바뀐 줄만 차이) |

## B. 설정 (`/etc/kiwoom-v29-live/config.json` 등 배포 경로)

| # | 항목 | 대조 방법 | 기준 |
|---|---|---|---|
| B1 | 설정 검증 | `python3 -X utf8 -m v29live --config <설정> --check` | 종료 코드 0, `BLOCKED:` 줄 없음. `WARNING:` 줄은 하나씩 읽고 의도한 것인지 기록. **`--check` 가 성공해도 실제 계좌 일치나 알림의 사람 수신, `unknown_order_link=halt` 여부 등은 확인하지 못하므로 B2~B13 설정값을 별도로 대조** |
| B2 | 모드 | 설정의 `mode`, `quote_env` | 단계별 계획과 같음 (dryrun → mock → real). real 이면 `real_confirm` 문구 정확 |
| B3 | **계좌** | 설정의 `account_no` 를 키움 앱/영웅문의 해당 계좌와 눈으로 대조 | 10자리 일치. 매직스플릿 등 다른 프로그램 계좌와 겹치는지 확인 (같은 계좌면 `exclude_symbols` 로 종목 분리) |
| B4 | **`risk.unknown_order_link`** | 설정 값 | 정확히 `"halt"` (2026-12-11 결정. `sole_candidate` 금지) |
| B5 | **DB 경로** | `db_path`, `lock_path`, `log_path`, `heartbeat_path` | v29 전용 `.db` (매직스플릿 `orders.db`·계좌번호형 DB 이름 금지, 설정 검증이 거부함). 네 경로가 서로 다르고 서비스 사용자에게 쓰기 권한 |
| B6 | 종목·시드·예수금 유보 | `symbols[*].code/seed/core_ratio/etf`, `exclude_symbols`, `risk.min_cash_reserve_krw` | 승인된 목록과 같음. **실전 전 `min_cash_reserve_krw`(매수 뒤 남길 예수금)와 `exclude_symbols`(다른 프로그램 종목) 결정·반영 필수** |
| B7 | 손실 한도 | `risk.daily_loss_limit_pct` / `_krw` | 승인된 값. **일일 손실 한도는 새 주문을 멈추는 조건이지 실제 손실 최대치를 보장하지 않음** (보유 포지션 추가 하락·가격 갭으로 초과 손실 가능) |
| B8 | 대체 알림 웹훅 | `risk.alert_fallback_webhook` | 비어 있지 않음 (실전은 비어 있으면 시작 거부). `allow_real_without_fallback_webhook` 은 `false` |
| B9 | 대체 알림 **수신 확인** | `python3 -X utf8 -m v29live --config <설정> --fallback-test` → 대체 채널(사람 폰 등)에서 받은 코드를 `--fallback-confirm <코드>` | `--watchdog-status` 의 `fallback_receipt.ok=true`. "보냄"은 확인이 아니다: 사람이 받은 코드를 넣어야 한다. 웹훅 주소를 바꾸면 다시 |
| B10 | 감시견 dead-man ping | `risk.watchdog_ping_url` | 외부 서비스(healthchecks 류)에 등록되어 있고, ping 끊김 알림이 사람에게 가는지 외부 서비스 쪽에서 시험 |
| B11 | 감시견 상호 확인 | `risk.expect_watchdog` | 실전은 `null`(=true) 또는 `true` |
| B12 | 키 파일 | `KIWOOM_APPKEY_FILE`/`KIWOOM_SECRETKEY_FILE`, 텔레그램 `token_file` | 파일이 있고 `/etc/kiwoom-v29-live/` 아래 `root:kiwoom-v29 0440`(또는 서비스 사용자 전용 `0600`), 매직스플릿 키와 분리. **내용은 출력하지 않는다** |
| B13 | 텔레그램 설정 변경 차단 (item 79·80) | 유닛 `ProtectSystem=strict`·`/etc/kiwoom-v29-live` `root:kiwoom-v29` 소유(`0750`/`0640`) | **운영 규칙: 초기·운영 중 모두 텔레그램 설정 변경(시드·코어비율·종목 추가, `FILE_ERROR` 로 차단됨)을 사용하지 않고 승인된 사람이 `/etc/kiwoom-v29-live/config.json` 을 직접 수정한 뒤 `kiwoom-v29` 사용자로 `--check`·재시작** |

## C. 기존 자료 보존 (백업)

| # | 항목 | 대조 방법 | 기준 |
|---|---|---|---|
| C1 | 기존 v29 DB 백업 (item 73 수정) | 배포 전 **서비스 정지** 상태에서 `python3 -X utf8 -m v29live.legacy_check copy --src <db> --dst <백업경로> --lock <lock_path>` (sqlite3 CLI 가 없어도 됨). 원본 옆에 `-wal` 이 남아 있어도 이 명령 하나로 된다(아래 「WAL 작업 사본」). 출력의 원본·WAL·사본 sha256 을 기록. `sqlite3 <db> ".backup …"` 은 원본을 sqlite 로 열어 원본 옆 파일을 바꿀 수 있으므로 쓰지 않는다 | 백업 해시 기록. **원본·`-wal`·`-shm` 은 지우거나 덮거나 옮기지 않는다** |
| C2 | 기존 백업 보존 | 이전 백업 디렉터리 목록·해시 | 배포 뒤에도 그대로 남아 있음 (덮어쓰기·정리 금지) |
| C3 | 매직스플릿 원장·기록장 | 해시만 대조 | v29 배포 전후 해시 같음 (v29 는 이 파일들을 열지 않음) |
| C4 | 스키마 마이그레이션 | 새 코드는 `orders`·`alerts` 열을 무손실 추가 | 백업(C1) 뒤에만 새 코드로 시작 |
| C5 | **이전 버전 미정리 주문** (item 72, item 73 수정) | 아래 「C5 절차」: 작업 사본에서 `legacy_check report` → 계좌와 대조 | 종료 코드 0, 또는 1 이면 남은 행마다 계좌 대조 결과를 비공개 기록에 남김. **3(판단 불가)이면 시작하지 않고 계좌 전체 대조 뒤 사람이 결정**. 대조 전에는 새 코드로 시작하지 않는다 |

### WAL 작업 사본 (item 73) — C1·C5 공통

**고치기 전 절차는 쓰지 않는다.** item 72 의 C5 2단계는 "정지 뒤에도 `-wal` 이 남으면 원본 `.db` 와 `-wal` 을 다른 폴더로 `cp`
해서 그 복사본을 `--src` 로 쓰라"고 했지만, 그때의 `copy` 는 입력 옆에 `-wal` 이 있으면 거부했으므로 그 안내대로 하면 다시
거부됐다(모순). 또 `-wal` 을 떼고(지우거나 빼고) `.db` 만 immutable 로 열면 체크포인트되지 않은 최신 변경(마지막 주문·취소
기록)을 놓친다. 그래서:

- `-wal` 을 **지우지 않는다**. 원본 `.db`·`-wal`·`-shm` 을 옮기거나 이름을 바꾸지 않는다. 손으로 `cp` 하지 않는다.
- `copy` 가 하는 일: (1) `--lock` 이 잡혀 있으면(매매 프로세스 실행 중) 거부. `--lock` 경로에 파일이 없거나(오타)·폴더이거나·열 수
  없으면 실행 여부를 확인할 수 없으므로 거부한다(item 73 교차 검증. 매매 프로세스는 락 파일을 종료 뒤에도 남긴다). 설정의
  `lock_path` 를 그대로 쓴다. **item 74: 락이 비어 있으면 `copy` 가 그 락을 잡아 복사가 끝날 때까지(사본 마무리·전후 해시
  검사 포함) 쥔다.** 그동안 매매 서비스가 (재)시작되면 `SingleInstance` 가 "이미 실행 중"으로 거부한다(종료 코드 3).
  **예시 매매 유닛(`kiwoom-v29-live.service`)은 `RestartPreventExitStatus=2 3` 이므로 종료 코드 3 에서는 자동으로
  재시작되지 않는다**(유닛이 failed 상태가 되어 `OnFailure` 알림이 불릴 수 있음). 복사·점검이 끝난 뒤 사람이 서비스를
  다시 시작하고 유닛 상태를 확인해야 한다. 락 파일을 새로 만들거나 내용(pid)을 고치지 않는다. 복사 중에는
  감시견이 락 보유를 보고 매매 프로세스가 실행 중인 것으로 볼 수 있다(하트비트가 오래되면 경보가 날 수 있음).
  `--lock` 도 `--no-lock` 도 없으면 **거부한다(종료 코드 2)**. `--no-lock` 은 락 없이 복사 전후 해시만 보며 경고를 낸다: 해시
  검사는 변경을 발견하는 보조일 뿐 서비스 정지를 보장하지 않으므로 **절차에서는 쓰지 않는다**, (2) 원본 `.db` 와 `-wal` 을 sqlite 로 열지 않고
  바이트 그대로 사본 폴더 안의 임시 폴더로 복사(`-shm` 은 복사하지 않음), (3) 복사 전후 원본·`-wal` 해시가 다르면(누가 쓰는
  중) 거부하고 만든 것을 지움, (4) 임시 복사본을 sqlite 로 열어 WAL 을 반영(체크포인트 안 된 행 포함)·`quick_check`, (5) 백업 API
  로 임시 폴더 안에 rollback 저널 모드 사본(옆에 `-wal` 없음)을 만들고, 마지막 원본 해시 검사를 통과한 뒤에만 `--dst` 로
  내보낸 다음(이미 있으면 덮어쓰지 않고 거부) 임시 폴더를 지움. 원본 옆에는 아무 파일도 생기지 않는다.
  **item 74·76 정정**: `copy` 는 임시 폴더(`.v29-legacy-stage-*`)에서 복사·검사를 마친 뒤 마지막에 `_publish`(`os.link`/`os.rename`)로
  `--dst` 를 내보낸다. 내보내기 전 단계에서 비정상 종료되면 `--dst` 는 생기지 않지만, **검사 완료 후 `--dst` 를 내보낸 직후부터
  해시 출력·종료 직전 사이 경계에서 강제 종료(`SIGKILL`·전원 등)되면 `--dst` 파일이 이미 생겨 있을 수 있다**(
  `legacy_check.py` `_make_copy_locked`·`_publish`). 따라서 **종료 코드 0 과 sha256 출력이 모두 없으면 성공한 백업으로 간주하지
  말고, 사본 폴더에 `--dst` 파일과 `.v29-legacy-stage-*` 임시 폴더·파일이 남았는지 직접 확인**한다(락은 OS 가 프로세스 종료 때 푼다).
- **복사 전후 확인 (item 74, item 76 정정)**: (a) `--lock` 에 줄 경로는 실행할 설정 파일의 `lock_path` 값을 그대로 옮긴다(기억·추측 금지,
  상대 경로면 서비스 작업 폴더 기준으로 절대 경로로 바꾼다). 그 파일이 있어야 한다(없으면 `copy` 가 거부). (b) 서비스 정지
  확인: `systemctl status <매매 유닛>` 이 inactive 이고, `copy` 가 "락이 잡혀 있음"으로 거부하지 않는다. (c) 복사가 끝날 때까지
  다시 켜지지 않게 통제: 배포 담당자 외에 아무도 서비스를 시작하지 않는다(타이머·다른 세션 포함). 그래도 복사 중 시작은 (1)의
  락 유지로 막힌다(종료 코드 3, 자동 재시작 안 됨). (d) `copy` 가 종료 코드 0 으로 끝난 뒤 sha256 출력을 확인한 경우에만 다음
  단계로 간다. (e) 복사·점검 뒤 매매 서비스를 시작할 때는 감시견의 짧은 락 점검(`_default_lock_held`)과 겹쳐도 종료 코드 3 으로
  끝나고 자동 재시작되지 않을 수 있으므로, **시작 직후 `systemctl status kiwoom-v29-live`, `systemctl status kiwoom-v29-live-watchdog`,
  `--watchdog-status` 를 함께 확인**한다.
- 시험: `tests/test_item74.py` `TestCopyHoldsLock` — 복사 각 단계(바이트 복사·해시 계산)에서 별도 프로세스의 `SingleInstance`
  시작 시도가 모두 막힘, 끝나면 풀림, 거부 뒤에도 풀림, 락 파일 내용 불변, `--lock`/`--no-lock` 없으면 거부.
  `tests/test_item74_edges.py` — `copy` CLI 를 별도 프로세스로 돌려 바이트 복사·사본 해시·백업·최종 해시 단계마다 멈춘 채 다른
  프로세스의 시작이 막힘, 예외·SIGKILL 뒤 풀림, 죽은 뒤 `--dst` 없음, 심볼릭 링크·끊긴 링크·폴더 링크, 락 파일 내용·inode·mtime 불변.
- 시험: `tests/test_item73.py` `TestLegacyCopyWithWal` — 비정상 종료로 체크포인트되지 않은 WAL 이 남은 격리 DB 에서 원본·WAL·`-shm`
  해시 불변, immutable 로 원본만 열면 최신 행 0건(위험 시연), 사본에는 최신 행 있음, 사본을 새 코드 `Store` 가 그대로 열 수 있음.
- **복원(서비스 DB 를 보관본·사본으로 바꾸기)은 이 도구가 하지 않는다** (복원 명령 없음, Muse 결정 2026-12-13). 아래 수동 절차로만
  하고, 승인 뒤 사람이 한다. 각 단계의 sha256 을 비공개 기록에 남긴다.

#### 수동 복원 절차 (item 73)
원칙: `.db`·`-wal`·`-shm` 은 **한 묶음**이다. 묶음째 보관하고 묶음째 되돌린다. 어느 단계에서도 `-wal`·`-shm` 을 지우지 않는다
(옮겨 보관할 뿐이다). 서로 다른 묶음의 파일을 섞지 않는다: 복원한 `.db` 옆에 다른 묶음의 `-wal` 이 남으면 sqlite 가 그 WAL 을
엉뚱한 DB 에 적용해 손상시킬 수 있다.

1. 매매 서비스를 멈추고 락이 풀렸는지 확인한다 (`legacy_check copy --lock <lock_path>` 가 거부하지 않는 상태).
2. **복원 전 지금 파일 백업**: 지금 DB 경로의 `<db>`·`<db>-wal`·`<db>-shm`(있는 것 모두)을 새 보관 폴더
   (`<보관>/before-restore-<시각>/`)로 **함께 옮긴다**(복사 뒤 삭제가 아니라 이동, 이름 유지). 옮기기 전후 각 파일 sha256 을 기록한다.
   옮긴 뒤 DB 경로에 `<db>`·`-wal`·`-shm`·`-journal` 이 하나도 남지 않았는지 확인한다.
3. **복원할 묶음을 그대로 둔다**:
   - 보관해 둔 원본 묶음(`.db`+`-wal`(+`-shm`))으로 되돌릴 때: 그 묶음의 파일을 **모두 함께** DB 경로로 복사한다(이름 그대로).
     `.db` 만 복사하고 `-wal` 을 빼지 않는다.
   - `legacy_check copy` 로 만든 사본으로 바꿀 때: 사본은 `-wal` 이 없는 한 파일짜리다. 그 한 파일만 `<db>` 이름으로 복사한다
     (2단계로 옛 `-wal`·`-shm` 이 이미 옮겨졌으므로 섞이지 않는다).
   복사 뒤 DB 경로 파일의 sha256 이 복원할 묶음의 기록과 같은지 확인한다.
4. **복원 뒤 무결성 확인** (서비스를 켜기 전, 복원한 파일을 sqlite 로 직접 열지 않는다):
   `python3 -X utf8 -m v29live.legacy_check copy --src <db> --dst <작업폴더>/restore-check.db --lock <lock_path>`
   (`copy` 가 임시 복사본에 WAL 을 반영해 `quick_check` 를 돌린다. `quick_check` 가 ok 가 아니면 거부한다),
   이어서 `python3 -X utf8 -m v29live.legacy_check report --db <작업폴더>/restore-check.db`.
   `copy` 가 거부하거나(종료 코드 2) `report` 가 3 이면 복원 실패로 보고, 2단계 보관본을 3단계와 같은 방법으로 되돌린 뒤
   사람이 판단한다. `report` 1 이면 C5 5단계대로 계좌와 대조한다. 확인 뒤 DB 경로 파일의 sha256 이 3단계와 같은지(점검이 원본을
   바꾸지 않았는지) 다시 본다.
5. 서비스를 켜기 전 HALT 는 그대로 둔다. 복원은 HALT 를 풀지 않는다 (`--clear-halt` 는 계좌 대조 뒤 사람이 종목별로).

### C5 절차 — 이전 버전에서 CANCELING 이던 행 (item 72)

**왜 필요한가.** item 71 에서 `orders.cancel_pending` 열이 생겼다. 새 코드는 처음 열 때 이 열을 기본값 0 으로 붙인다.
그런데 0 은 "취소 결과(정상·거부)가 기록됨"이라는 뜻이라, 이전 버전에서 이미 CANCELING 이던 행(취소 결과를 기록하지 않던
때의 행)도 "취소 결과 확인됨"으로 보인다. 그래서 새 코드는 이런 행을 '취소 상태 불명'으로 보지 않는다:
미체결이 남아 있어도 첫 감시에서 즉시 HALT 하지 않고, 보통의 취소 확인 대기로 다루다가 기한(`cancel_wait_timeout_s`)에
HALT 한다. 감시견 `CANCEL_UNCONFIRMED` 경보도 나가지 않는다(`cancel_pending=1` 만 본다).
**즉시 경보를 전제하지 말고**, 배포 전에 사람이 대조한다. 기존 DB 는 자동으로 고치지 않는다
(`cancel_pending` 을 1 로 바꾸는 등의 수정 금지. 도구도 고치는 기능이 없다).

1. 매매 서비스를 멈춘다(배포 절차의 정지 단계). 감시견은 그대로 둬도 된다(읽기만 함).
2. C1 로 원본을 백업하고 해시를 기록한다. 원본 옆에 `<db>-wal`/`<db>-shm` 이 남아 있어도 `-wal` 을 지우거나 손으로 복사하지
   않는다 (item 72 의 "`cp` 한 복사본을 `--src` 로" 안내는 **폐기**: 위 「WAL 작업 사본」).
3. 작업 사본을 만든다 (원본·`-wal` 은 sqlite 로 열지 않고 바이트 복사만, 원본 옆에 파일을 만들지 않음, 사본이 이미 있으면 거부):
   `python3 -X utf8 -m v29live.legacy_check copy --src <원본.db> --dst <작업폴더>/v29-work.db --lock <lock_path>`
4. 사본에서 미정리 주문을 본다 (사본도 immutable 로 열어 바꾸지 않음):
   `python3 -X utf8 -m v29live.legacy_check report --db <작업폴더>/v29-work.db`
   종료 코드 (item 73):
   - 0 = 이 사본에 미정리 주문·미반영 체결·HALT·엔진 연결 불일치·필수 스키마 누락·알 수 없는 주문 상태가 **없다**는 뜻뿐이다.
     **안전 점검 완료가 아니다**: 계좌(미체결·체결·잔고), 매매·감시견 프로세스, 설정은 보지 않는다. 0 이어도 B·D·E 를 그대로 한다.
   - 1 = 대조할 것 있음 (미정리 주문·미반영 체결·HALT·엔진 연결/HALT 불일치 `LINK_MISSING_ORDER`·`LINK_CODE_MISMATCH`·
     `LINK_BAD_VALUE`·`UNLINKED_OPEN`·`HALT_ORDER_WITHOUT_KV_HALT`).
   - 2 = 거부/열 수 없음 (사본 옆에 `-wal`/`-shm` 이 있는 등).
   - 3 = **판단 불가**: 필수 스키마 누락(`kv` 표, `orders` 의 `id·code·side·qty·price·state·ord_no·created_at·filled_qty·
     settled_at·applied_at` 열), 알 수 없는 주문 상태(`SENDING·ACCEPTED·UNKNOWN·CANCELING·HALT·DONE·BLOCKED·REJECTED` 밖,
     `NULL` 포함), `cancel_pending` 이 0·1 이 아닌 행(`NULL`·문자열·2·-1, 분류 `CANCEL_PENDING_UNKNOWN`), `kv` 손상, 그 밖에
     판정 중 예상 못 한 오류, (item 74) `DONE` 인데 `settled_at` 이 없거나 빈 행(**정리 시각 없는 DONE**: 새 코드의 원장 반영
     대상 조건에 안 걸려 반영됐는지 DB 만으로 알 수 없음. `applied_at` 도 없으면 "applied_at 도 없음", 있으면 그 값을 따로
     표시), `filled_qty` 가 `NULL`·정수 아님·음수·`qty` 초과이거나 `qty` 가 양의 정수가 아닌 행(**비정상 filled_qty**).
     이 경우 그 판정을 건너뛰고 0 을 내지 않는다. 새 코드로 시작하지 않고 계좌 전체를 대조한다.
   분류: `LEGACY_NO_COLUMN`(열 없는 이전 DB 의 CANCELING), `CANCELING_PENDING_0`(열은 있고 0: 결과 기록됨 또는
   이전 버전에서 넘어온 행, DB 만으로 구분 불가), `CANCEL_UNCONFIRMED`(1: 결과 미기록), `OPEN`(그 밖의 미정리 주문).
   미반영 체결(`DONE` 이고 `settled_at` 은 있는데 `applied_at` 없음, 종료 코드 1)·HALT·엔진 연결(`link:<종목>`)도 같이 나온다.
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
| D3 | 감시견 먼저 (item 77 정정) | 감시견 유닛(`kiwoom-v29-live-watchdog`)을 먼저 시작해 `systemctl status kiwoom-v29-live-watchdog` 가 `active (running)` 인 것을 확인한 뒤, 읽기 전용 `python3 -X utf8 -m v29live --config <설정> --watchdog-status` 로 `process.state=NOT_STARTED`(이전 정상 종료 heartbeat 가 남은 교체 배포면 `STOPPED_CLEAN`), `healthy=true`, `incidents=[]`, `watchdog_self.seq>=1`, `fallback_receipt.ok=true`, `deploy_warnings=[]`(종료 코드 0)을 확인하고 매매 유닛을 시작한다 (**상주 감시견 실행 중 `--watchdog-once` 금지**) |
| D4 | 전용 사용자·권한 분리 (item 79·80) | 유닛 3개 모두 `User=kiwoom-v29`, `Group=kiwoom-v29`, `WorkingDirectory=/opt/kiwoom-v29-live` (`root:root`), `StateDirectory=kiwoom-v29-live`, `StateDirectoryMode=0750`, `ReadWritePaths=/var/lib/kiwoom-v29-live`, `ProtectSystem=strict`, `ProtectHome=true`, `PYTHONDONTWRITEBYTECODE=1` |
| D5 | 다른 유닛과 관계 | 서버에 이미 있는 다른 매매 유닛(매직스플릿 등)과 이름·종목·계좌·DB 가 겹치지 않음 |
| D6 | OnFailure 동작 | item 71 격리 실측(systemd 249, 사용자 매니저): `Restart=` 자동 재시작(WatchdogSec 타임아웃·SIGKILL)에서는 OnFailure 가 **불리지 않음**, 곧바로 failed 가 되는 유닛에서는 불림. 감시견 자신의 중단은 유닛의 `ExecStopPost=… --notify-unit-stop %n` 이 알린다. 설치 뒤 시스템 유닛으로 같은 결과인지 확인 (시스템 매니저로는 미측정) |
| D7 | WatchdogSec | 감시견이 멈추면 systemd 가 재시작하는지: 설치 뒤 `kill -STOP <감시견 pid>` 로 시험 (승인 필요) |
| D8 | 시작 직후 상태·락 경합 확인 (item 76) | 매매 유닛 시작 직후 `systemctl status kiwoom-v29-live`, `systemctl status kiwoom-v29-live-watchdog`, `--watchdog-status` 를 **함께 확인**한다. 감시견의 짧은 락 점검(`_default_lock_held`)이나 직전 작업과 겹쳐 종료 코드 3 이 나면 `RestartPreventExitStatus=2 3` 때문에 자동 재시작되지 않는다(임시 환경 재현, 운영 유닛 미검증). 다른 매매 프로세스가 실행 중이 아님을 확인한 뒤 사람이 다시 시작하고 `active (running)` 을 재확인한다 |
| D9 | 텔레그램 설정 변경 차단 (item 79·80) | 유닛 `ProtectSystem=strict` 와 `/etc/kiwoom-v29-live` `root` 소유(`0750`/`0640`)로 인해 텔레그램 시드·코어비율 변경·종목 추가는 `FILE_ERROR` 로 차단된다. **초기·운영 중 모두 텔레그램 설정 변경을 사용하지 않고 승인된 사람이 `/etc/kiwoom-v29-live/config.json` 을 직접 수정한 뒤 `kiwoom-v29` 사용자로 `--check`·재시작**하는 운영 규칙을 따른다 |

## E. 첫 실행 뒤 확인

| # | 항목 | 기준 |
|---|---|---|
| E1 | 유닛·감시견 점검 | `systemctl status kiwoom-v29-live`·`systemctl status kiwoom-v29-live-watchdog` 둘 다 `active (running)` 확인 후 `--watchdog-status` (읽기 전용): `process.state=RUNNING`, `incidents=[]`, `fallback_receipt.ok=true`, `deploy_warnings=[]` |
| E2 | 시작 알림 | 텔레그램 "v29 시작" 수신, 감시견 PROBE 가 대체 채널에 도착 |
| E3 | 시작 대조 | HALT 종목 없음 (있으면 사유 확인 전 해제 금지) |
| E5 | DB 장애 경보 (item 72, item 73 보완) | `DB_UNAVAILABLE` 은 감시견이 DB 를 못 읽거나(배타 잠금 `db_unavailable_alert_s`=30초 이상·손상·권한·파일 없음) 매매 프로세스가 DB 쓰기 실패·쓰기 잠금 확인 실패(heartbeat 주기마다 0.2초 `BEGIN IMMEDIATE`→`ROLLBACK`, 데이터 변경 없음)를 30초 넘게 보고할 때, 또는 매매 프로세스가 시작 중 DB 오류로 죽었을 때(heartbeat `phase=start_failed`, 바로) 나간다. 이 동안 감시견은 주문 상태를 볼 수 없다. 받으면 계좌에서 미체결을 직접 확인. item 73: 실패 한 번 뒤 그 종류의 시도가 없는 상태(장외·idle, 마지막 실패가 `db_fail_recent_s`=60초보다 오래되고 쓰기는 그 뒤 잠금 확인 성공)는 새 경보를 내지 않는다(오탐 방지). 이미 난 경보는 잠금 확인 성공만으로 풀지 않고 실제 쓰기 성공(heartbeat 가 kv `db_write_check` 한 행을 씀)으로만 푼다. `RECOVERED:DB_UNAVAILABLE` 에는 근거(실제 쓰기 성공 / 잠금 확인뿐 / 감시견 읽기 정상뿐)와 "계좌 대조는 이 알림으로 확정되지 않음"이 붙는다 |
| E6 | DB 확인 불가 주문 (item 73) | `ORDER_UNVERIFIED` 는 매매 프로세스가 DB 오류(읽기 포함)로 주문 상태를 확인하지 못했다고 heartbeat(`db.order_unverified`)로 보고한 것이 `db_unavailable_alert_s`(30초) 넘게 이어질 때 나간다. 그 동안 그 종목 신규 주문은 DB 를 읽지 않고(메모리) 막히고, 기한이 지나면 마지막으로 읽은 주문 행으로 HALT 한다(취소는 보내지 않음). DB 잠금 해제·감시견 읽기 정상만으로는 풀리지 않고, 매매 프로세스가 그 주문을 DB 오류 없이 키움 조회로 다시 대조해야 풀린다(`RECOVERED:ORDER_UNVERIFIED` 에 근거 표기). 매매 프로세스가 재시작되면 메모리 목록이 사라지므로 재가동 알림에 "해제(복구 아님)"로 나온다: 시작 대조·HALT 를 직접 확인 |
| E4 | 재시작 알림 의미 | `PROCESS_RESTARTED`·`RECOVERED:*`·`CLEARED:*` 알림은 **주문 정합성을 확정하지 않는다**. 받으면 미정리 주문·HALT·잔고를 직접 대조 |

상주 감시견이 도는 동안에는 `--watchdog-once` 를 쓰지 않는다 (같은 상태 파일 `<heartbeat>.watchdog.json` 을 덮어쓰고 알림·probe 를 보낼 수 있으며, 기본 출력은 `NOT_STARTED` 도 표시하지 않는다). 상주 감시견 실행 중 수동 점검은 항상 읽기 전용 `--watchdog-status` 만 쓴다 (`--watchdog-once` 는 상주 감시견 유닛이 정지된 상태에서의 단독 점검용).

## 미검증으로 남는 것 (배포 전에 알고 있어야 함)

- **실제 키움(모의·실전) 주문 접수·부분체결·취소·취소 확인 수명주기**: 여전히 **미검증** (모의 자격증명 없음, 가짜 키움으로만 시험).
- 키움 응답 필드명·오류 코드: 문서 기준, 서버 미확인 (REPORT §8).
- **실제 외부 경보(텔레그램·대체 웹훅·dead-man ping)의 사람 수신**: 여전히 **미검증** (가짜 transport 와 127.0.0.1 loopback 으로만 시험). B9·B10 으로 사람이 직접 확인 필요.
- **운영 systemd 동작**(시스템 매니저에서의 실제 기동·`Restart=`·`RestartPreventExitStatus=`·`WatchdogSec`·`OnFailure`·`ProtectSystem=strict`·`ProtectHome=true`·`StateDirectoryMode=0750`·감시견 락 경합): 여전히 **미검증** (파일 문법 `systemd-analyze verify`·사용자 매니저 격리 실측만).
