# DEPLOY — kiwoom-v29-live 배포 준비 자료 (item 75, item 76·77 정정, item 79·80 권한 분리·예시 동기화)

이 문서는 **배포 준비 자료**다. item 78·79 에서 서버 코드(`/opt/kiwoom-v29-live`, `root:root` 읽기·실행 전용), 전용 사용자(`kiwoom-v29`),
설정·키 분리(`/etc/kiwoom-v29-live`, `root:kiwoom-v29`), 쓰기 경로(`/var/lib/kiwoom-v29-live`, `0750`), 강화된 systemd 유닛 3개는 설치됐으나,
**서비스 start·enable·실전 주문·토큰 발급·실제 DB 복사는 아직 하지 않았다.** 배포 및 시작은 승인을 받은 사람이 이 문서와 `DEPLOY_CHECKLIST.md`(A~E 표)를
한 줄씩 대조하며 한다. 칸이 하나라도 비거나 "결정 필요"가 남아 있으면 실전(`mode=real`)으로 시작하지 않는다.

계좌번호·토큰·키·웹훅 주소·채팅 ID 는 이 문서나 저장소에 적지 않는다. 아래 표의 "채울 값" 칸은 서버의 설정 파일에만 채우고,
대조 기록은 비공개 장소에 남긴다.

표기: **[실행 확인]** = item 75 에서 이 저장소(Python 3.10.12, 임시 폴더의 가짜 DB·가짜 설정)로 실제로 돌려 본 명령.
**[미실행]** = 서버·systemd·외부 서비스·실계좌가 필요해 돌리지 않은 명령. 명령 문자열은 코드(`__main__.py`, `legacy_check.py`,
`watchdog.py` 의 argparse)와 `--help` 출력으로 맞춰 봤다.

모든 `python3 -m v29live…` 명령은 **저장소 루트(= `v29live/` 폴더가 들어 있는 폴더, 유닛의 `WorkingDirectory=/opt/kiwoom-v29-live`)**
에서 실행한다. 다른 폴더에서 실행하면 `No module named v29live` 로 실패한다 [실행 확인].

---

## 1. 고정 커밋과 엔진 해시

| 항목 | 값 |
|---|---|
| 코드 기준 커밋 | `6a1ef2b40508cab04792310d0531da126263f355` (item 74 교차 검증 통과, `.py` 및 `config.example.json` 기준; item 75~79 는 문서만 추가, item 80 은 `v29live/systemd/*` 예시 동기화 + 문서 갱신) |
| 배포할 커밋 | item 80 교차 검증 뒤 보고되는 최종 커밋 (`git diff --stat 6a1ef2b40508cab04792310d0531da126263f355 HEAD -- v29live/*.py v29live/config.example.json` 출력 없음으로 코드·설정 템플릿 무변경 확인) |
| 엔진 파일 | `v29live/engine_v29.py` sha256 `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3` (원본 `src/v29.py` 무수정 사본, REPORT §0·§13) |
| 프로그램 버전 문자열 | `kiwoom-v29-live v1` (`runner.py` `VERSION`). 텔레그램 🚀 버튼이 엔진 sha256 앞 12자리 `b8397fecc095` 를 보여 준다 |
| Python | 서버 3.10 (이 저장소 시험은 3.10.12). 외부 패키지 없음 (`requirements.txt`) |

### 1.1 배포본 대조 명령 (배포 경로에서, 읽기 전용)

```bash
cd /opt/kiwoom-v29-live                       # 유닛의 WorkingDirectory (root:root, 비특권 사용자 읽기·실행 전용)
git rev-parse HEAD                            # = 보고된 최종 커밋 (글자 하나까지)
git status --porcelain --ignored              # 출력 없음 (__pycache__ 포함 무시 파일도 없음)
git merge-base --is-ancestor 6a1ef2b40508cab04792310d0531da126263f355 HEAD && echo ancestor-ok
git diff --stat 6a1ef2b40508cab04792310d0531da126263f355 HEAD -- v29live/*.py v29live/config.example.json   # 출력 없음 = 코드·설정 템플릿 무변경
sha256sum v29live/engine_v29.py               # 위 엔진 해시와 같음
sha256sum v29live/*.py v29live/config.example.json v29live/systemd/*   # 아래 1.2 표와 비교
```

[실행 확인] 기준 커밋(`6a1ef2b` 이후 `.py`·`config.example.json` 무변경)에서 `sha256sum` 결과가 아래 1.2 표와 같음.
git 이 없는 배포본(압축 파일 등)이면 1.2 표의 sha256 만으로 대조한다. (item 79 에서 `/opt/kiwoom-v29-live` 는 `root:root` 디렉터리 `0755`·파일 `0644` 로 잠겨 `kiwoom-v29` 사용자는 읽기·실행만 가능하며, 유닛·점검 명령에 `PYTHONDONTWRITEBYTECODE=1` 을 지정한다.)

### 1.2 코드·템플릿·예시 유닛 sha256 (코드·설정 템플릿은 6a1ef2b 기준 무변경, systemd 예시는 item 80 에서 item 79 실배포 유닛과 동기화)

| 파일 | sha256 |
|---|---|
| `v29live/__init__.py` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| `v29live/__main__.py` | `04337fd7af5c38a125326d831fd637604ebcc1702b8e23f9f5d625b1c548856b` |
| `v29live/alerts.py` | `0ae9734f2aa4fccabd0495daccae18f01f8e39aa021a31bc8c2afa29c484b9fb` |
| `v29live/broker.py` | `a33c060dd60a44438e5f6beb6bf1a34adb4f05a3b5397218357ac7d0212b035c` |
| `v29live/config.example.json` | `9bf4137986042efc2734f34294647c5742ff86e893fc0d9509b864ae7710a0fd` |
| `v29live/config.py` | `1bd192d7fd06e306377e3326304a63402e8112d871fb2cabf38afb53ca692139` |
| `v29live/engine_v29.py` | `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3` |
| `v29live/kiwoom_client.py` | `3119711106cccc3afd80472e83bae24b5d89350c5a059ddd846ebfafe015de8c` |
| `v29live/legacy_check.py` | `029d3521329562b9e70eb84dfaf3004e7efb4fb680feb216d03e76fecf6c016d` |
| `v29live/lock.py` | `9aafeb7cb2e1183c9b4b13956a046373f85c9d9be8e2df1aa605584dce6b2111` |
| `v29live/measure_db_lock.py` | `1af75cb7e292e895bcfb29d01bd18740ce2a8a79b01aebdf4adc48945225573a` |
| `v29live/replay.py` | `95ab1c70d405e05ff30a09db6998858bcba5e9049b5412dea3c2ea461a67059b` |
| `v29live/runner.py` | `68a70353a3b079fcdca206d2c0a569bb97aa13e4c9db6e945dbf5314dfe35d8b` |
| `v29live/store.py` | `8aa2ee023f07c421f7f538d08bdf0925b290075f9a9540ebcc6dc247674b96d3` |
| `v29live/telegram_bot.py` | `4e0c2c2a912d0687862e1db10599d951fc6e39b4a70e851e11623a55d6e41728` |
| `v29live/trader.py` | `2fd03ae46325ef86ecfb2d69e5b0d885974ac730a84153ced965e6b269256c02` |
| `v29live/verify_real_data.py` | `47cfb32eb082b4abafde159769a32d360611db6d871f4100dfc90bfa636bb651` |
| `v29live/watchdog.py` | `84c2cd6da6530a27403c0b357bac6f4c2d418f67bf98184f09dbb0516cb42d45` |
| `v29live/watcher.py` | `d7173f51812caf6cb1f3af60d8406d0c35a7bffa889e906f8b66338a5c54a052` |
| `v29live/systemd/kiwoom-v29-live.service` | `f5c3da38e462365b5f80fd2e23d6d517673b52ed53f884d3cce29b2f9d994d5f` |
| `v29live/systemd/kiwoom-v29-live-watchdog.service` | `6536ed51e19e16b413eb582b4a2b6f490fde8d0f3cde451eb9d2636f788c8552` |
| `v29live/systemd/kiwoom-v29-live-alert@.service` | `44f7a509e380e459a60f099cccb9413838ca220f492ab68fd60d56e7cb11a987` |

item 79 에서 서버 `/etc/systemd/system/kiwoom-v29-live*.service` 가 전용 사용자(`User=kiwoom-v29`, `Group=kiwoom-v29`)·`ProtectSystem=strict`·`ProtectHome=true`·`StateDirectory=kiwoom-v29-live`·`StateDirectoryMode=0750`·`ReadWritePaths=/var/lib/kiwoom-v29-live`·`Environment=PYTHONDONTWRITEBYTECODE=1` 로 hardened 적용됐고, item 80 에서 저장소 `v29live/systemd/*` 도 동일한 내용으로 동기화됐다. 다른 서버 환경으로 옮겨 설치해 `User=`·경로 줄을 바꾼 경우에만 `diff` 로 바꾼 줄을 대조한다 (`DEPLOY_CHECKLIST.md` A4).

### 1.3 시험

```bash
python3 -X utf8 -m unittest discover -s v29live/tests -t .
```
서버 Python 3.10 에서 다시 실행해 실패 0 을 확인한다 (`DEPLOY_CHECKLIST.md` A3). item 75 실행 결과는 `VERIFY.md` item 75 절.

---

## 2. 설정 대조표

설정 파일은 `config.example.json` 을 복사해 만든다(유닛 기본 경로 `/etc/kiwoom-v29-live/config.json`, item 79 기준 폴더 `root:kiwoom-v29 0750`, 파일 `root:kiwoom-v29 0640`). 빠진 키는 `config.py`
`DEFAULTS` 값으로 채워진다. 설정을 바꾼 뒤에는 반드시 전용 서비스 사용자(`kiwoom-v29`)로 점검한다:

```bash
cd /opt/kiwoom-v29-live
sudo -u kiwoom-v29 env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 \
    python3 -X utf8 -m v29live --config /etc/kiwoom-v29-live/config.json --check
```
종료 코드: 0 = 통과(`WARNING:` 줄은 하나씩 읽고 의도인지 기록), 1 = `BLOCKED:` 줄 있음(실전 시작 거부 사유), 2 = `설정 오류:`(검증 실패).
`--check` 는 네트워크·키 파일·DB 를 쓰지 않는다 [실행 확인: 예시 설정 그대로 → 0 과 WARNING 4줄, 아래 2.2 의 실패 사례].
**주의**: `--check` 가 종료 코드 0 으로 성공해도 **실제 계좌 일치 여부나 알림의 사람 수신을 확인하지 못하므로**, 2.1 표와 7절·`DEPLOY_CHECKLIST.md`(B1~B13)로 **설정값을 별도로 대조**해야 한다.

### 2.1 항목별 의미와 실전 값

"템플릿 값" = `config.example.json` 값. "검증" = `config.py validate()`/`real_start_blockers()` 가 실제로 막는지.
**"채울 값" 칸은 문서에 쓰지 않는다**: `[서버에서]` 는 서버 설정 파일에만 채우는 칸이라는 표시다.

| 키 | 템플릿 값 | 의미 | 실전(`mode=real`) 필수값·확인 | 검증 |
|---|---|---|---|---|
| `mode` | `"dryrun"` | `dryrun`(주문 없음)/`mock`(모의 계좌)/`real` | 단계: dryrun → mock → real | 셋 밖이면 설정 오류 |
| `real_confirm` | `""` | 실전 확인 문구 | 정확히 `"REAL-ORDERS-ON"` | real 인데 다르면 설정 오류 [실행 확인] |
| `quote_env` | `"mock"` | 시세 서버 `mock`/`real` | 실전 계획대로. `mode=mock` 이면 반드시 `mock` | mock+real 조합 거부 |
| `account_label` | `""` | 로그·주문 전 로그에 쓰는 계좌 별칭(번호 아님) | `[서버에서]` 번호가 아닌 별칭 | 없음 |
| `account_no` | `""` | 10자리 계좌번호(`-` 허용) | **필수** `[서버에서]`. 키움 앱/영웅문과 눈으로 대조 | real 인데 비면 설정 오류 [실행 확인], 형식 오류 거부 |
| `kiwoom.appkey_file` / `secretkey_file` | `""` | 키 파일 경로. 비면 환경변수 `KIWOOM_APPKEY_FILE`/`KIWOOM_SECRETKEY_FILE` (매매 유닛이 `/etc/kiwoom-v29-live/appkey.txt`·`secretkey.txt` 로 지정) | item 79 기준 `/etc/kiwoom-v29-live/{appkey,secretkey}.txt`, `root:kiwoom-v29 0440`(서비스 사용자 읽기 전용, 쓰기 불가) 또는 서비스 사용자 전용 `0600`. 매직스플릿 키 경로와 분리. **내용 출력 금지** | `--check` 는 읽지 않음. 실행 때 비거나 없으면 오류 |
| `kiwoom.timeout_s`·`query_retries`·`call_gap_s`·`token_refresh_before_s` | 10·3·0.4·600 | 키움 호출 타임아웃·조회 재시도·호출 간격·토큰 재발급 여유 | 템플릿 값 유지 (주문·취소는 재시도 없음) | 없음 |
| `db_path` | `/var/lib/kiwoom-v29-live/v29live.db` | v29 전용 상태 DB (`/var/lib/kiwoom-v29-live` `kiwoom-v29:kiwoom-v29 0750`, 유닛 `StateDirectoryMode=0750`·`ReadWritePaths=/var/lib/kiwoom-v29-live`) | v29 전용 `.db`. 매직스플릿 `orders.db`·`R<숫자>….db` 이름 금지 | 이름 규칙 위반 거부 |
| `db_synchronous` | `"FULL"` | sqlite synchronous | `FULL` 유지 | 없음 |
| `lock_path` | `/var/lib/kiwoom-v29-live/v29live.lock` | 중복 실행 방지 락 (`lock.py` flock). **DB 복사 때 `--lock` 에 이 값을 그대로 쓴다** | db·log 와 다른 파일 | `db_path`·`lock_path`·`log_path` 가 같으면 설정 오류 [실행 확인] |
| `log_path` | `/var/lib/kiwoom-v29-live/v29live.log` | 매매 로그 파일 | 위와 다른 파일 | 위와 같음 |
| `heartbeat_path` | `/var/lib/kiwoom-v29-live/v29live.heartbeat.json` | 생존 신호 파일. 비우면 `<db_path>.heartbeat.json`. 감시견 상태 `<heartbeat>.watchdog.json`, 수신 확인 `<heartbeat>.fallback_receipt.json` 이 옆에 생김 | 위 셋과 다름 | 셋 중 하나와 같으면 거부 |
| `market.start`·`end` | `08:58`·`15:40` | 매매 루프 시간 | 유지 | 없음 |
| `market.bar_label` | `"auto"` | 분봉 시각 표기(봉 시작/끝) | `auto`. 모의에서 첫 봉 시각 확인 뒤 고정 가능 (REPORT §8, 미확인) | auto/start/end 밖 거부 |
| `market.bar_settle_s`·`max_quote_age_s` | 3·75 | 봉 확정 대기·시세 최대 나이 | 유지 | 없음 |
| `market.special_sessions` | `{"2027-01-04": ["10:00","15:30"]}` | 특별 장 시간 | 배포 시점 연간 일정과 대조 | 없음 |
| `risk.daily_loss_limit_pct` / `_krw` | `5.0` / `null` | 일일 손실 한도 (**새 주문을 멈추는 조건이지 실제 손실 최대치 보장 아님**, 5절) | 승인된 값 | 둘 다 null 이면 거부 |
| `risk.max_consecutive_errors` | 5 | 연속 오류 시 새 주문 멈춤 | 유지 | 없음 |
| `risk.min_cash_reserve_krw` | 0 | 매수 뒤 남길 예수금 (`broker.py`: 필요금액+이 값 > 주문가능금액이면 매수 안 함) | **결정 필요** (5절) | 없음 |
| `risk.unknown_order_grace_bars`·`cancel_wait_bars` | 3·3 | 응답 불명·취소 대기 봉 수 | 유지 | 없음 |
| `risk.unknown_order_link` | `"halt"` | 응답 불명 주문 처리 | **정확히 `"halt"`** (2026-12-11 결정) | `sole_candidate`/`halt` 만 허용. **`sole_candidate` 도 `--check` 를 통과한다** [실행 확인] → 눈으로 대조 필수 |
| `risk.watch_interval_s`·`order_cancel_after_s`·`quote_error_cancel_after_s`·`unknown_order_timeout_s`·`cancel_wait_timeout_s`·`query_failure_alert_s` | 15·180·60·180·180·60 | 독립 감시 주기·기한 (item 68) | 유지 | 양수 아니면 거부 |
| `risk.alert_retry_interval_s`·`alert_failure_escalate_count` | 30·3 | 알림 재시도·대체 경로 전환 횟수 | 유지 | 재시도 간격은 음수만 거부(**0 은 통과** [실행 확인]), 전환 횟수는 1 미만 거부 [실행 확인] |
| `risk.alert_fallback_webhook` | `""` | 대체 알림 웹훅 (텔레그램 장애·프로세스 중단 시) | **비어 있지 않음** `[서버에서]`, http/https | real 에서 비면 `BLOCKED` (종료 1), 시작 거부(종료 2) [실행 확인] |
| `risk.allow_real_without_fallback_webhook` | `false` | 빈 웹훅 우회 | **`false` 확인**. `true` 면 빈 웹훅으로도 `--check` 0 (WARNING 만) [실행 확인] | bool 아니면 거부 |
| `risk.alert_fallback_log_path` | `""` | 대체 알림 JSONL 파일 | 권장: 다른 경로와 겹치지 않는 파일 | 겹치면 거부. 비면 WARNING |
| `risk.heartbeat_interval_s`·`heartbeat_stale_s` | 5·30 | 생존 신호 주기·오래됨 기준 | 유지 | 양수 |
| `risk.watchdog_poll_s`·`watchdog_alert_cooldown_s` | 10·120 | 감시견 점검 주기·경보 간격 (유닛 `WatchdogSec=60` 은 poll 10초 기준) | 유지 | 양수/0 이상 |
| `risk.db_unavailable_alert_s`·`db_fail_recent_s` | 30·60 | DB 장애 경보 기준 (item 72·73) | 유지 | 양수 |
| `risk.watchdog_ping_url` | `""` | 감시견 dead-man ping (외부 서비스) | **채움** `[서버에서]`. 외부 서비스에서 끊김 알림이 사람에게 가는지 확인 | 비면 WARNING, 형식 오류 거부 |
| `risk.watchdog_ping_interval_s`·`watchdog_stale_s` | 60·120 | ping 주기·감시견 오래됨 기준 | 유지 | 양수 |
| `risk.expect_watchdog` | `null` | 매매 프로세스가 감시견 생존 확인. null = real 만 true | `null` 또는 `true` | bool/null 외 거부 |
| `risk.fallback_probe_interval_s`·`fallback_receipt_max_age_h` | 21600·168 | 대체 채널 PROBE 주기·수신 확인 유효 기간 (0=끔) | 유지 (0 금지 권장) | 음수 거부 |
| `exclude_symbols` | `[]` | 다른 프로그램(매직스플릿 등)이 다루는 종목 | **결정 필요** `[서버에서]` (5절) | `symbols` 와 겹치면 거부 |
| `telegram.token_file` | `""` | v29 **전용** 봇 토큰 파일 | `[서버에서]` `/etc/kiwoom-v29-live/` 아래 `root:kiwoom-v29 0440` 또는 서비스 사용자 전용 `0600`. 내용 출력 금지 | 없음 |
| `telegram.token` | (템플릿에 없음, `DEFAULTS` 에만 `""`) | 토큰 직접 기재 | **쓰지 않는다** (비밀값이 설정에 남음). `token_file` 만 쓴다 | 없음 |
| `telegram.chat_id` | `""` | 알림·메뉴 방 | `[서버에서]` v29 전용 방 | 없음 |
| `telegram.allowed_user_ids` | `[]` | 메뉴 조작 허용 사용자 | `[서버에서]` | 정수 변환 |
| `telegram.input_timeout_s`·`confirm_timeout_s`·`poll` | 300·120·true | 숫자 입력 대기·확인 버튼 유효·메뉴 수신 | 유지 | 없음 |
| `symbols[*]` | 475050, name, seed 1,000,000, core_ratio 0.19, KOSPI, etf true, enabled true | 종목·이름·시드·코어비율·시장·ETF 여부·사용 | 승인된 목록 | 코드 6자리, 중복 거부, seed 50만~10억 원 정수, ratio 0.05~0.40(없으면 0.19), market KOSPI/KOSDAQ, etf bool 필수 |

`--check` 가 성공(종료 0)해도 확인하지 못하는 것: **실제 계좌번호와 일치하는지**, **알림(텔레그램·웹훅·ping)이 사람에게 실제로 도착하는지**, `unknown_order_link=halt` 인지, `allow_real_without_fallback_webhook=false` 인지, 키·토큰 파일 내용·권한, `exclude_symbols` 가 완전한지, `min_cash_reserve_krw` 결정 여부. 따라서 `--check` 통과와 별개로 2.1 표·7절 체크리스트·`DEPLOY_CHECKLIST.md` 로 설정값을 직접 대조한다.

### 2.2 `--check` 로 확인한 실패 사례 [실행 확인, 임시 폴더의 가짜 설정]

| 설정 | 결과 |
|---|---|
| 예시 설정 그대로 | 종료 0, WARNING 4줄 (웹훅·대체 로그·알림 채널 없음·ping) |
| real + `real_confirm` 빈 값 | 종료 2 `mode=real 은 real_confirm="REAL-ORDERS-ON" 를 함께 적어야 합니다` |
| real + `account_no` 빈 값 | 종료 2 `mode=real 은 account_no(10자리 계좌번호)를 반드시 설정해야 합니다` |
| real + 가짜 10자리 계좌 + 웹훅 빈 값 | 종료 1 `BLOCKED: mode=real 인데 risk.alert_fallback_webhook 이 비어 있습니다…` |
| 위 + `allow_real_without_fallback_webhook=true` | 종료 0, BLOCKED 없음 (WARNING 만) → **우회가 켜져 있으면 `--check` 로는 막히지 않는다** |
| real + 웹훅·ping 채움 (`example.invalid`) | 종료 0, WARNING 1줄 (대체 로그) |
| `lock_path` = `db_path` | 종료 2 `db_path·lock_path·log_path 는 서로 다른 파일이어야 합니다` |
| real + `unknown_order_link="sole_candidate"` | 종료 0 (경고 없음) → **눈으로 `halt` 확인 필수** |

---

## 3. DB 백업 계획

### 3.1 원칙

- 백업은 `legacy_check copy` 하나로만 만든다. `cp`, `sqlite3 <db> ".backup …"`, `-wal` 삭제·이동은 쓰지 않는다
  (`DEPLOY_CHECKLIST.md` C1 「WAL 작업 사본」).
- **매매 서비스를 멈춘 상태에서** 한다. `--lock` 에는 **실제 서비스 설정 파일의 `lock_path` 값을 그대로** 준다 (4절).
- **성공 판정**: 종료 코드 0 **이고** 두 줄이 출력돼야 성공한 백업이다:
  `작업 사본을 만들었습니다: <dst> (원본·WAL 은 열지도 바꾸지도 않음)` 와
  `원본 sha256=<64자>  WAL=<없음 | N바이트 sha256=<64자>>  사본 sha256=<64자>`.
  **종료 코드 0 과 sha256 출력이 모두 없으면 성공한 백업으로 간주하지 않는다.** `copy` 는 임시 폴더(`.v29-legacy-stage-*`)에서
  복사와 무결성·원본 해시 검사를 마친 뒤 마지막에 `_publish`(`os.link`/`os.rename`)로 `--dst` 를 내보낸다. 내보내기 전 단계에서
  비정상 종료되면 `--dst` 가 생기지 않지만, **검사 완료 후 `--dst` 를 내보낸 직후부터 해시 출력·종료 직전 사이 경계에서 강제
  종료(`SIGKILL`·전원 단절 등)되면 `--dst` 파일이 이미 남아 있을 수 있다** (`legacy_check.py` `_make_copy_locked`·`_publish`).
  따라서 실패·중단 뒤에는 반드시 사본 폴더에 `--dst` 파일이 생겼는지와 `.v29-legacy-stage-*` 임시 폴더·파일이 남았는지를
  직접 확인하고(남아 있으면 성공한 백업으로 쓰지 말고 정리 뒤 다시 실행), 정상 종료 뒤에만 `sha256sum <dst>` 를 대조한다.
- 출력된 원본·WAL·사본 sha256 을 비공개 기록에 남기고, 끝난 뒤 `sha256sum <dst>` 가 출력의 사본 sha256 과 같은지 본다.
- **기존 백업 DB 는 보존한다**: 이전 백업 폴더·파일을 지우거나 덮지 않는다. `--dst` 는 매번 새 파일 이름
  (예: `<백업폴더>/v29live-<YYYYMMDD-HHMM>.db`). 같은 이름이 있으면 `copy` 가 덮지 않고 거부한다(종료 2) [실행 확인].
- 백업 폴더는 저장소·드라이브에 올리지 않는다 (`.gitignore` 가 `*.db*` 를 뺀다).

### 3.2 rename 대체 경로를 쓰지 않기 (세라핀 권고)

`copy` 는 검사를 마친 사본을 **하드 링크(`os.link`)** 로 `--dst` 에 내보낸다(이미 있으면 원자적으로 거부). 하드 링크를 못 쓰는 파일
시스템에서만 "존재 확인 뒤 `os.rename`" 대체 경로를 타는데, 그 사이 경합에서 덮어쓸 수 있다(VERIFY.md item 74 잔여 위험).
**출력에는 어느 경로를 탔는지 표시되지 않는다.** 그래서:

- `--dst` 폴더는 서버 로컬 ext4/xfs 처럼 하드 링크를 지원하는 파일 시스템에 둔다. vfat/exFAT·일부 네트워크·FUSE 마운트(드라이브 동기화
  폴더 등)는 쓰지 않는다.
- 확인 명령 (읽기 전용): `stat -f -c %T <백업폴더>` → `ext2/ext3`(ext4 도 이렇게 나옴) 또는 `xfs` [실행 확인: 이 서버 `/var/lib` = `ext2/ext3`].
- 확실히 하려면 복사 전에 그 폴더에서 빈 시험 파일로 `ln` 이 되는지 본다 (`touch <폴더>/.lt && ln <폴더>/.lt <폴더>/.lt2 && rm <폴더>/.lt <폴더>/.lt2`) [미실행: 서버 폴더 미정].
- 사본 임시 폴더는 `--dst` 와 같은 폴더에 만들어지므로 `--dst` 폴더 하나만 확인하면 된다.

### 3.3 백업 명령 (서버, 사람이) [미실행: 실제 DB]

```bash
# 0) 정지 확인
systemctl status kiwoom-v29-live          # inactive (dead)
# 1) DB·락 경로를 실행할 설정에서 그대로 읽는다 (기억·추측 금지). 서비스 WorkingDirectory 에서, 서비스와 같은 규칙
#    (config.load: 빠진 키는 DEFAULTS, 상대 경로는 WorkingDirectory 기준)으로 절대 경로를 낸다
cd /opt/kiwoom-v29-live
sudo -u kiwoom-v29 PYTHONDONTWRITEBYTECODE=1 python3 -X utf8 -c "import os;from v29live import config as C;c=C.load('/etc/kiwoom-v29-live/config.json');print('db_path  ',os.path.abspath(c['db_path']));print('lock_path',os.path.abspath(c['lock_path']))"
# 2) 전용 서비스 사용자(kiwoom-v29)로 복사 (락 파일은 0600·kiwoom-v29 소유라 kiwoom-v29 나 root 만 열 수 있다). --src·--lock 에 1) 의 값을 그대로
sudo -u kiwoom-v29 PYTHONDONTWRITEBYTECODE=1 python3 -X utf8 -m v29live.legacy_check copy \
    --src /var/lib/kiwoom-v29-live/v29live.db \
    --dst <백업폴더>/v29live-<YYYYMMDD-HHMM>.db \
    --lock /var/lib/kiwoom-v29-live/v29live.lock
echo "exit=$?"                             # 0 이 아니거나 sha256 출력이 없으면 성공한 백업으로 간주 금지 (--dst·임시 파일 확인)
sha256sum <백업폴더>/v29live-<YYYYMMDD-HHMM>.db   # 출력의 '사본 sha256' 과 같음
```

경로는 템플릿 기본값 예시다. 서버 설정이 다르면 1) 이 출력한 값을 쓴다 (1) 의 한 줄 명령은 item 75 교차 검증에서 가짜 설정으로 실행 확인). 이어서 `report` 로 사본을 점검한다(`DEPLOY_CHECKLIST.md` C5):
`python3 -X utf8 -m v29live.legacy_check report --db <백업 사본>` → 0/1/2/3 의미는 C5 절차.

### 3.4 임시 폴더 가짜 DB 로 확인한 동작 [실행 확인]

`v29live.store.Store` 로 임시 폴더에 가짜 DB 를 만들고 같은 CLI 를 돌렸다 (실제 DB·서비스 아님).

| # | 경우 | 종료 코드·출력 |
|---|---|---|
| 1 | `--lock` 경로에 파일 없음 | 2 `--lock 락 파일이 없음 (경로 오타일 수 있음, …거부)` |
| 2 | `--lock`/`--no-lock` 둘 다 없음 | 2 `--lock <매매 락 파일> 이 필요함 …` |
| 3 | 다른 프로세스가 `SingleInstance` 로 락 보유 | 2 `매매 프로세스 락이 잡혀 있음 (실행 중): 서비스를 멈춘 뒤 다시 하세요` |
| 4 | 락 비어 있음, WAL 없음 | 0, 사본 생성, `WAL=없음`, sha256 두 개 출력 |
| 5 | 같은 `--dst` 로 다시 | 2 `작업 사본 경로가 이미 있음 (덮어쓰지 않음)` |
| 6 | 체크포인트 없이 죽은 프로세스가 남긴 `-wal`·`-shm` 있는 원본을 `report` 로 직접 | 2 `-wal 가 있음: 원본이거나 copy 로 만들지 않은 사본…` |
| 7 | 같은 원본을 `copy` | 0, `WAL=<N>바이트 sha256=…` 출력 (작성 실행 4152바이트, 교차 검증 실행 103032바이트: 가짜 DB 마다 다름). 사본 `report` 가 WAL 에만 있던 HALT 행을 보여 줌(종료 1). 원본 `.db`·`-wal`·`-shm` sha256 전후 같음 |

---

## 4. 락 경로와 다른 쓰기 주체 통제

- 매매 프로세스는 시작 때 `lock_path` 를 `flock` 으로 잡는다(`lock.py`). 이미 잡혀 있으면 `이미 실행 중입니다 (락: …)` 와 종료 코드 3,
  매매 유닛은 `RestartPreventExitStatus=2 3` 이라 이 경우 재시작하지 않는다.
- `copy --lock <lock_path>` 는 락이 비어 있으면 **같은 락을 잡아 복사가 끝날 때까지 쥔다**. 그래서 복사 중 락은 **반드시 실제 서비스가
  쓰는 것과 같은 락 파일**이어야 한다. 다른 파일(오타·다른 설정·심볼릭 링크로 다른 곳)을 주면 서비스 시작을 막지 못한다.
  - 경로는 실행할 설정 파일의 `lock_path` 를 그대로 옮긴다. 상대 경로면 서비스 `WorkingDirectory` 기준 절대 경로로 바꾼다.
  - 파일이 없으면 `copy` 가 거부한다(한 번이라도 실행된 서비스면 락 파일이 남아 있다. 처음 배포라 DB 도 없으면 백업할 것이 없다).
- `--clear-halt` 도 같은 락을 잡는다: 서비스가 실행 중이면 종료 코드 3 으로 거부된다 [실행 확인]. 즉 `--clear-halt` 는 서비스를 멈춘
  상태에서만 된다.
- 감시견(`kiwoom-v29-live-watchdog`)은 DB 를 읽기 전용으로 연다. 락은 **점검마다 아주 잠깐 잡았다 바로 놓는다**
  (`watchdog.py:66-95` `_default_lock_held`: 비차단 `flock` 으로 잡히면 "매매 프로세스 없음"으로 보고 바로 푼다) [코드 확인, 교차 검증].
  그래서 감시견을 켜 둔 채 `copy --lock`·`--clear-halt` 를 하면, 드물게 그 순간과 겹쳐 "락이 잡혀 있음"(종료 2)·"이미 실행 중"(종료 3)으로
  거부될 수 있다. 안전 쪽 거부이므로 `systemctl status` 로 매매 서비스 정지를 다시 확인하고 다시 실행한다
  [교차 검증: 임시 폴더에서 감시견 점검 함수를 쉬지 않고 돌리는 동안 `SingleInstance` 획득이 2초에 6503회 중 970회 `AlreadyRunning`
  → 겹침 자체는 재현. 실제 점검 주기(10초)에서의 빈도와 실제 운영 유닛은 미재현].
  복사 중에는 감시견이 복사 도구의 락 보유를 보고 매매 프로세스가 실행 중이라 볼 수 있다(하트비트가 오래되면 경보 가능).
- 복사·`--clear-halt` 중 누가 매매 서비스를 시작하거나, **감시견의 짧은 락 점검(`_default_lock_held`)과 매매 서비스 시작이 겹치면**,
  매매 프로세스는 `SingleInstance` (`lock.py:14-30`)에서 `AlreadyRunning` 으로 거부되어 `__main__.py:67-71` 에서 종료 코드 3 으로 끝나고
  `kiwoom-v29-live.service` 의 `RestartPreventExitStatus=2 3` (`kiwoom-v29-live.service:25`) 때문에 **자동으로 재시작하지 않는다**.
  유닛은 failed 상태가 되어 `OnFailure` 알림(`kiwoom-v29-live-alert@%n.service`)이 갈 수 있다 [유닛·코드 분석, 임시 환경 락 경합 재현, 실제 운영 유닛 미검증].
  따라서 **매매 서비스를 시작(또는 재시작)한 직후에는 반드시 사람이 아래 두 상태를 함께 확인**한다:
  1. `systemctl status kiwoom-v29-live` → `active (running)` 인지 확인 (failed/exit-code 3 이면 로그로 다른 매매 프로세스가 실행 중이 아님을 확인한 뒤 사람이 다시 시작하고 재확인).
  2. `systemctl status kiwoom-v29-live-watchdog` 및 `python3 -X utf8 -m v29live --config <설정> --watchdog-status` → 감시견 정상 동작·`process.state=RUNNING` 함께 확인.
- **감시견 먼저 시작·점검 (item 77 정정, D3)**: 매매 서비스 시작 전에 `kiwoom-v29-live-watchdog` 을 먼저 시작하고 `systemctl status kiwoom-v29-live-watchdog` 가 `active (running)` 인 것을 확인한 뒤, 읽기 전용 `python3 -X utf8 -m v29live --config <설정> --watchdog-status` 로 `process.state=NOT_STARTED`(이전 정상 종료 heartbeat 가 남은 교체 배포면 `STOPPED_CLEAN`), `healthy=true`, `incidents=[]`, `watchdog_self.seq>=1`, `fallback_receipt.ok=true`, `deploy_warnings=[]`(종료 코드 0)을 확인한다. **상주 감시견 실행 중에는 `--watchdog-once` 를 쓰지 않는다** (`--watchdog-once` 는 같은 상태 파일 `<heartbeat>.watchdog.json` 을 덮어쓰고 알림·probe 를 보낼 수 있으며, 기본 출력에 `NOT_STARTED` 도 표시하지 않는다).
- **다른 쓰기 주체 통제 조건** (복사·복원·`--clear-halt` 동안):
  1. 배포 담당자 한 사람만 작업한다. 다른 세션·타이머·자동 업데이터가 매매 유닛을 시작하지 않는다(텔레그램 🚀 버튼은 재시작하지
     않는다: `runner.py` `system_info`).
  2. 같은 DB 를 다른 설정 파일(다른 `lock_path`)로 여는 두 번째 실행 경로가 없다. 서버에 v29 설정 파일이 하나뿐인지 본다.
  3. 매직스플릿 등 다른 프로그램은 v29 DB·락을 열지 않는다(이름 규칙으로 `orders.db` 를 막음). 반대로 v29 도 그쪽 파일을 열지 않는다.
  4. `--no-lock` 은 쓰지 않는다 (해시 검사는 변경 발견 보조일 뿐 정지를 보장하지 않는다. CLI 도 경고를 낸다).

---

## 5. 결정 필요 항목 (현재 안전한 동작을 기본값으로 둠)

| 항목 | 현재 동작(기본값) | 결정 필요 |
|---|---|---|
| 🚀 시스템 업데이트 버튼 | 버전·엔진 sha256 앞 12자리·모드·종목·상태만 보여 준다. **코드 실행·다운로드·배포·재시작 없음** (`telegram_bot.py` → `runner.py` `system_info`). 업데이트는 서버에서 사람이 배포·재시작 | 원작자처럼 git pull·재시작을 하게 할지, 한다면 승인 절차 (REPORT §12 질문 2). 결정 전까지 현재 동작 유지 |
| 텔레그램 설정 변경 (시드·코어비율·종목 추가) | **운영 규칙 확정(item 79·80): `/etc`가 읽기 전용(`ProtectSystem=strict` + `/etc/kiwoom-v29-live` `root:kiwoom-v29` 소유·`0750`/`0640`)이라 텔레그램에서 시드·코어비율·종목 변경(`FILE_ERROR`)이 차단된다.** 초기·운영 중 모두 텔레그램 설정 변경을 사용하지 않고, 승인된 사람이 `/etc/kiwoom-v29-live/config.json` 을 직접 수정한 뒤 `kiwoom-v29` 사용자로 `--check`·재시작 (`telegram_bot.py` → `runner.py` `request`/`add_symbol` → `config.py` `write_symbol_value`/`add_symbol` 은 `FILE_ERROR` 로 실패하고 설정을 바꾸지 않음, 7절 R12) | 현재 설계상 의도된 차단 유지 (추후 텔레그램 변경 기능을 켜려면 별도 쓰기 경로·권한 설계 및 **실제 시스템 유닛 별도 검증 필요**, 9절 질문 1). 코드·유닛은 바꾸지 않음 |
| 일일 손실 한도 기준 | 그날 그 종목 첫 점검 봉 시가 기준 엔진 자산 대비 손실(실현 + 평가 포함)의 합계가 `min(daily_loss_limit_krw, 시드 합계 × daily_loss_limit_pct%)` 를 넘으면 그날 **새 주문만** 멈춤, 알림. 취소·체결 대조는 계속. 날짜 키(`day_halt`)라 다음 날 자동으로 풀림. 템플릿: 5%, krw null (`runner.py` `check_daily_loss`). **새 주문을 멈추는 조건이지 실제 손실 최대치를 보장하지 않는다** | 실현 손실만으로 할지, 값 (REPORT §12 질문 5). 기존 보유 포지션 추가 손실·가격 갭으로 한도를 넘는 손실 가능 (REPORT §13) |
| 예수금 공유 값 | `min_cash_reserve_krw=0`: 같은 계좌 예수금을 매직스플릿과 나눠 쓰고, v29 는 주문가능금액(`100stk_ord_alow_amt`)이 필요금액 이상이면 매수한다. 시드는 가상 장부라 예수금을 떼어 두지 않는다 | 실전 전 **`min_cash_reserve_krw`**(남길 금액)와 **`exclude_symbols`**(다른 프로그램 종목 목록) 결정 필요 (REPORT §12 질문 7). **정해질 때까지 실전 시작 안 함** (7절 R7·R8) |
| 체결 규칙 기대치 | 엔진·백테스트는 "다음 봉 시가가 지정가 이내일 때만 체결"(open). 실전은 60초 지정가라 봉 안에서 도달하면 체결 기회가 있어 체결이 더 많을 수 있다. 코드는 실제 체결 수량·가격을 그대로 엔진에 반영한다 | 백테스트 open/reach 중 무엇을 실전 기대치로 볼지 (REPORT §12 질문 9). 기대치와의 비교는 실전 기록으로만 가능 |

---

## 6. 롤백 절차와 수동 대응

### 6.1 롤백 (코드)

1. 매매 서비스 정지 → `systemctl status kiwoom-v29-live` 가 inactive. 감시견은 둬도 된다.
2. 3절대로 현재 DB 를 백업한다(성공 출력 확인).
   같은 (지금) 코드로 그 사본에 `legacy_check report` 를 돌려 결과를 기록한다. 이전 커밋의 `legacy_check` 에는 item 73·74 의
   WAL 사본·`--lock` 유지 동작이 없을 수 있으므로 **백업·점검은 되돌리기 전에** 한다.
3. 배포 경로를 이전 커밋으로 되돌린다 (`git checkout <이전 커밋>`. 손으로 파일을 고치지 않는다). `git rev-parse HEAD` 가 그 이전 커밋인지,
   `git status --porcelain` 이 비었는지 본다. 1.2 표는 이 커밋의 해시이므로 이전 커밋 대조에는 쓰지 않는다(그 커밋 배포 때 기록한 해시와 비교).
   감시견도 같은 코드로 돌도록 감시견 유닛을 재시작한다 (감시견만 따로 새 코드로 남지 않게).
4. **스키마 주의**: 새 코드는 `orders`·`alerts` 에 열을 무손실 추가한다. 이전 코드가 새 열이 있는 DB 를 그대로 여는지는 시험하지 않았다
   [미검증]. DB 를 이전 상태로 되돌려야 하면 `DEPLOY_CHECKLIST.md` 「수동 복원 절차」(묶음째 이동·보관, `-wal` 삭제 금지)로만 한다.
   복원 명령은 도구에 없다(사람이, 승인 뒤). 그 절차의 `legacy_check copy --lock`·`report` 점검은 이전 커밋 코드에 없거나 다를 수
   있으므로, 지금 커밋의 코드(되돌리기 전, 또는 지금 커밋을 따로 받아 둔 폴더)로 돌린다.
5. 이전 코드로 `--check` → 2단계 `report` 결과로 계좌 대조 → 시작. HALT 는 그대로 둔다.

### 6.2 HALT 해제(`--clear-halt`) 전 확인 목록

`sudo -u kiwoom-v29 PYTHONDONTWRITEBYTECODE=1 python3 -X utf8 -m v29live --config <설정> --clear-halt <종목코드>` (저장소 루트에서) 는 DB `kv` 의 `halts` 에서 그 종목 하나만 지운다
(`해제: <코드> <사유>` 출력, 없으면 `(중지 아님)`, 종료 0) [실행 확인, 가짜 DB]. 서비스가 실행 중이면 락 때문에 종료 3 [실행 확인].
**주문 행(`orders`, 상태 `HALT` 포함)과 일일 손실 중지(`day_halt`)는 바꾸지 않는다.** 실전 시작 차단 검사(`real_start_blockers`)도
`--clear-halt` 에는 적용되지 않는다.

**서비스 사용자로 실행한다** (root·다른 사용자 금지): `--clear-halt` 는 매매 실행과 같은 경로로 `log_path` 를 열고(없으면 만듦)
`lock_path` 를 만들어 잡고, DB 를 `Store` 로 열어 WAL 모드 설정·빠진 열 추가를 한다 [실행 확인, 교차 검증: 가짜 폴더에 lock·log 파일이
새로 생김]. 다른 사용자로 하면 이 파일들이 그 사용자 소유로 생겨 서비스가 열지 못할 수 있다.

해제 전에 모두 확인하고 비공개 기록에 남긴다:

1. 매매 서비스 정지 (`systemctl status` inactive).
2. 3절로 DB 사본을 만들고 `legacy_check report` 로 그 종목의 미정리 주문(`SENDING·ACCEPTED·UNKNOWN·CANCELING·HALT`)·미반영 체결·
   엔진 연결 불일치를 본다. 종료 3(판단 불가)이면 해제하지 않는다.
3. HALT 사유(텔레그램·로그·`report` 의 `HALT:` 줄)를 읽고 원인을 안다. 원인을 모르면 해제하지 않는다.
4. 계좌 대조(영웅문/앱 또는 읽기 전용 조회, 주문·취소를 새로 내지 않음): 그 종목 **미체결 0**, 체결·주문이력이 DB 주문 행과 맞음,
   **보유수량 = DB 엔진 보유수량**. 미체결이 남아 있으면 해제하지 않는다 (사람이 직접 취소할지 결정하고 확인 뒤 처음부터).
5. 같은 종목을 다른 프로그램·수동으로 거래하지 않았는지 (관리 종목 공유 금지, 6.5).
6. 해제 뒤 시작하면 시작 대조가 다시 불일치를 찾으면 다시 HALT 한다(정상). 시작 직후 `--watchdog-status` 와 텔레그램으로 확인.

### 6.3 응답 불명 주문 수동 대조 순서

응답 불명(`OrderUnknown`, 타임아웃 등)은 재전송하지 않는다. `unknown_order_link=halt` 에서는 같은 조건 후보가 1건이어도 연결·취소하지
않고 그 종목을 HALT 한다(REPORT "정책 결정 2개"). 사람이 대조한다:

1. 텔레그램 HALT 알림·로그에서 종목·방향·수량·지정가·제출 시각(`[ORDER-PRE]`/주문 기록장 `created_at`)을 적는다.
2. 미체결(ka10075, 앱 미체결 화면): 같은 종목·방향·수량·가격, 제출 시각 −1~+10초의 주문이 있는가. **있으면 새 코드 시작·해제 금지**,
   사람이 직접 취소할지 결정.
3. 주문이력(kt00007): 그 시각 주문 접수 여부·원주문·잔량·취소 여부. 거래소 KRX·REST 채널인지.
4. 체결(ka10076): 체결 수량·평균가.
5. 잔고(kt00018): 보유수량 = DB 엔진 보유 ± 위 체결.
6. 다른 프로그램·수동 주문과 구별되지 않으면(같은 조건 외부 주문) 연결하지 않고 HALT 유지, 사람이 판단.
7. 결과(주문번호·계좌번호 제외)를 비공개 기록에 남긴 뒤 6.2 로 해제 여부를 정한다.

### 6.4 취소 의도 기록 뒤 종료: 자동 재취소 없음

취소 의도(`cancel_at`, `cancel_pending=1`)를 기록한 뒤 `kt10003` 전송 전·응답 전에 프로세스가 죽으면, 재시작한 프로그램은 전송 여부를
알 수 없으므로 **다시 취소하지 않고** 그 종목을 HALT 하고 알린다 (2026-12-11 결정, 시험 `test_round3_items134`
`test_default_cancel_intent_before_post_halts_without_recancel`, `test_cancel_watcher`
`test_kill_after_cancel_intent_before_post_never_recancels_and_halts`). 이때 주문은 키움에 살아 있을 수 있다:

1. 계좌 미체결에서 그 주문이 남았는지 본다. 남았으면 사람이 영웅문/앱에서 직접 취소할지 결정한다(프로그램은 취소하지 않는다).
2. 취소·체결 결과를 6.3 의 3~5 로 대조한다.
3. 대조 뒤에만 6.2 로 해제한다. 이전 버전 DB 의 CANCELING 행은 `DEPLOY_CHECKLIST.md` C5 절차를 따른다.

### 6.5 관리 종목 공유 금지

v29 가 다루는 종목(`symbols`)은 같은 계좌에서 다른 프로그램(매직스플릿 등)이나 수동으로 거래하지 않는다. v29 는 DB 수량만 팔고 매 주문 전
계좌 보유 = DB 수량을 확인하며, 다르면 그 종목을 멈춘다. 다른 프로그램 종목은 `exclude_symbols` 에 적는다(겹치면 설정 오류).

---

## 7. 실전 가동 전 체크리스트

하나라도 비면 `mode=real` 로 시작하지 않는다. 각 줄의 결과(값 제외)를 비공개 기록에 남긴다. `DEPLOY_CHECKLIST.md` A~E 를 함께 한다.

| # | 항목 | 확인 방법 | 상태 (item 80 시점) |
|---|---|---|---|
| R1 | 배포 커밋·해시 | 1.1 명령, 시험 실패 0 (서버) | item 79 에서 `6af86701`(`/opt/kiwoom-v29-live` `root:root` 잠금) 대조 완료. item 80 커밋 반영 시 재대조 필요 |
| R2 | 설정 검증·설정값 대조 | `--check` 종료 0, BLOCKED 없음, WARNING 기록. **`--check` 성공해도 계좌 일치·사람 수신은 못 보므로** 2.1 표·B2~B13 별도 대조 (`unknown_order_link=halt`, `allow_real_without_fallback_webhook=false`, 세 경로 서로 다름, `account_no` 눈 대조) | item 79 에서 `kiwoom-v29` 사용자로 dryrun `--check` 종료 0 (WARNING 4줄). **실전 설정(`account_no`·웹훅·ping·텔레그램) 미채움** |
| R3 | **외부 알림 사람 수신** | `sudo -u kiwoom-v29 PYTHONDONTWRITEBYTECODE=1 python3 -X utf8 -m v29live --config <설정> --fallback-test` → 사람이 받은 코드를 `--fallback-confirm <코드>` (`fallback_receipt.json` 생성 때문에 `kiwoom-v29` 사용자로 실행) → `--watchdog-status` 의 `fallback_receipt.ok=true`. 텔레그램 "v29 시작" 수신. dead-man ping 끊김 알림이 사람에게 가는지 외부 서비스에서 시험 | **여전히 미검증** |
| R4 | **실제 키움 주문 수명주기** | `mode=mock` 모의 계좌로 접수·부분체결·취소·취소 확인·정리(`settled_at`·`applied_at`·`filled_qty`)를 확인 | **여전히 미검증** (모의 자격증명 없음, 가짜 서버로만 시험) |
| R5 | **systemd 유닛 설치·Restart·시작 직후 상태 확인** | 유닛 3개(`User=kiwoom-v29`, `Group=kiwoom-v29`, `ProtectSystem=strict`, `ProtectHome=true`, `StateDirectory=kiwoom-v29-live`, `StateDirectoryMode=0750`, `ReadWritePaths=/var/lib/kiwoom-v29-live`, `PYTHONDONTWRITEBYTECODE=1`) 설치·`systemd-analyze verify`, 감시견 먼저 시작 후 `systemctl status kiwoom-v29-live-watchdog`·`--watchdog-status` 로 `NOT_STARTED`(또는 `STOPPED_CLEAN`)·`healthy=true`·`watchdog_self.seq>=1` 확인(상주 감시견 실행 중 `--watchdog-once` 금지, D3), 매매 시작 직후 `systemctl status kiwoom-v29-live`·`kiwoom-v29-live-watchdog`·`--watchdog-status` 함께 확인(종료 3 락 경합 시 자동 재시작 안 됨), `Restart=`·`WatchdogSec`·`OnFailure`·`ExecStopPost` 동작을 시스템 매니저에서 확인 (D1~D9) | item 79 에서 유닛 3개 설치·`systemd-analyze verify` 통과(inactive/disabled). **실제 start·기동·Restart·WatchdogSec·OnFailure 는 여전히 미검증** |
| R6 | 텔레그램 전용 봇·방 | v29 전용 봇 토큰(`token_file`, 다른 봇과 공유 금지: 409 충돌), 전용 `chat_id`, `allowed_user_ids` 확정 | 결정 필요 |
| R7 | `min_cash_reserve_krw` | 5절 결정값을 설정에 반영 (실전 전 결정 필수) | 결정 필요 |
| R8 | `exclude_symbols` | 매직스플릿 등 같은 계좌 다른 프로그램 종목 목록 확정·반영 (실전 전 결정 필수) | 결정 필요 |
| R9 | 관리 종목 공유 금지 | v29 종목을 다른 프로그램·수동으로 거래하지 않는다는 운영 합의 (6.5) | 결정 필요 |
| R10 | 5절 나머지 | 🚀 버튼 동작, 일일 손실 한도 기준(새 주문만 멈추며 실제 손실 최대치 보장 아님), 체결 기대치 결정 (결정 전에는 현재 동작) | 결정 필요 |
| R11 | DB 백업 | 3절 종료 코드 0·sha256 출력 확인·기록(없으면 `--dst`·임시 파일 확인, 백업 간주 금지), 기존 백업 보존, `report` 결과 대조 | 미실행 (실제 DB 아직 없음) |
| R12 | 설정 파일 쓰기·텔레그램 변경 차단 (운영 규칙) | 아래 운영 규칙: **`/etc` 읽기 전용(`ProtectSystem=strict` + `root` 소유)으로 텔레그램 설정 변경(`FILE_ERROR`) 차단 — 초기·운영 중 설정 변경은 승인된 사람이 `/etc/kiwoom-v29-live/config.json` 직접 수정 뒤 `--check`·재시작**. 실제 시스템 유닛 기동 상태 동작은 별도 확인 | **운영 규칙 확정** / 실제 유닛 기동은 **미검증** |

**R12 운영 규칙 및 알려진 제한: `/etc`가 읽기 전용(`ProtectSystem=strict` + `root` 소유)이라 텔레그램에서 시드·코어비율·종목 변경(`FILE_ERROR`)이 차단된다** (item 75·76 확인, item 79 권한 분리 적용, item 80 운영 규칙 확정):

- **확인 (유닛·권한·문서)**: 매매 유닛(`v29live/systemd/kiwoom-v29-live.service` 및 `/etc/systemd/system/kiwoom-v29-live.service`)은
  `ProtectSystem=strict`, `ProtectHome=true`, `ReadWritePaths=/var/lib/kiwoom-v29-live`, `User=kiwoom-v29`, `Group=kiwoom-v29` 이다.
  `/etc` 전체가 읽기 전용으로 마운트되고(`ReadWritePaths` 에 `/etc` 없음), `/etc/kiwoom-v29-live` 디렉터리 자체도 `root:kiwoom-v29 0750`,
  `config.json` 은 `root:kiwoom-v29 0640` 으로 서비스 사용자(`kiwoom-v29`)에게 쓰기 권한이 없다(item 79 검증).
- **확인 (코드)**: 텔레그램으로 시드·코어비율을 바꾸거나 종목을 추가하면(`telegram_bot.py:334-357` `on_confirm`) `runner.py:340-348` (`request`)·
  `runner.py:368-377` (`add_symbol`) 이 `config.write_symbol_value` (`config.py:296-312`)·`config.add_symbol` (`config.py:329-335`) 을 부르고,
  설정 파일 폴더(`/etc/kiwoom-v29-live/`)에 `tempfile.mkstemp` 로 임시 파일을 만든 뒤 `os.replace` 한다(`_atomic_write`, `config.py:315-326`).
  읽기 전용·권한 부족 시 `runner.py` `request`·`add_symbol` 은 `OSError` 를 잡아 값을 바꾸지 않고 "설정 파일에 쓰지 못해 바꾸지 않았습니다/추가하지 않았습니다" 를 답하고
  `settings_log` 에 `FILE_ERROR` 로 남긴다.
- **확인 (실행, 시스템 무변경)**: `unshare -rm`(사용자·마운트 이름공간) 안에서 가짜 설정 폴더를 읽기 전용 bind mount 로 만들고 가짜 서버
  Runner 로 `request`(시드 변경)·`add_symbol` 을 불렀다 → 둘 다 `[Errno 30] Read-only file system`, `FILE_ERROR` 2행, 설정 파일 바이트
  그대로, `.cfg-*` 임시 파일 없음, 메모리 시드 그대로. 같은 시험을 쓰기 가능 폴더에서 하면 `QUEUED`/`APPLIED`/`SAVED` 로 바뀜(대조군).
- **별도 검증 필요**: 실제 systemd 시스템 매니저로 서비스를 기동한 상태에서 `ProtectSystem=strict`·`ProtectHome=true`·`StateDirectoryMode=0750` 적용 결과 확인(서비스 시작 금지라 미확인).
- **운영 규칙 (item 79·80)**: **초기 및 운영 중 모든 설정 변경(시드·코어비율 변경·종목 추가 등)은 텔레그램 메뉴를 사용하지 않는다.**
  텔레그램에서 변경을 시도해도 `/etc` 읽기 전용 및 `root` 소유권으로 인해 `FILE_ERROR` 로 차단되므로, **설정 변경은 승인된 사람이 서버에서 `/etc/kiwoom-v29-live/config.json` 을 직접 수정한 뒤 `kiwoom-v29` 사용자로 `--check` 를 통과시키고 서비스를 재시작하는 절차로만 수행한다**
  (시작 때 설정 값이 저장 상태와 다르면 반영 대기열에 넣는다: `runner.py` `_start`). 추후 텔레그램 변경 기능을 굳이 허용하려면
  별도 쓰기 경로·권한 설계 및 **실제 시스템 유닛에서의 별도 검증**이 필요하다(9절 질문 1).

## 8. 미검증으로 남는 것

- **실제 외부 경보(텔레그램·대체 웹훅·dead-man ping)의 사람 수신**: 여전히 **미검증**. 가짜 transport·loopback 으로만 시험.
- **실제 키움 주문 수명주기(접수·부분체결·취소·취소 확인)**(모의·실전): 여전히 **미검증**. 가짜 서버 시험으로 대체하지 않는다.
- **운영 systemd 동작**(시스템 매니저에서의 실제 기동·`Restart=`·`RestartPreventExitStatus=2 3`·`WatchdogSec`·`OnFailure`·`ProtectSystem=strict`·`ProtectHome=true`·`StateDirectoryMode=0750`·감시견 락 경합): 여전히 **미검증** (파일 문법·사전 설치·사용자 매니저 격리 실측·`unshare -rm` 읽기 전용 mount 모의 실행만).
- **Windows**(`msvcrt` 락 경로 포함): 실행하지 않음.
- 이전 코드가 새 열이 붙은 DB 를 여는지(롤백): 미검증.
- 감시견의 짧은 락 점검과 복사·`--clear-halt`·서비스 시작이 겹치는 경합: 겹침 자체는 임시 폴더에서 재현, 실제 주기·실제 운영 유닛에서는 미재현 (4절).

## 9. Muse에게 묻는 질문 (item 75~80 정리, 코드 미수정)

1. **텔레그램 설정 변경과 `/etc` 읽기 전용 운영 규칙** (5절·7절 R12): item 79 에서 `/etc/kiwoom-v29-live` 가 `root:kiwoom-v29 0750`/`0640` 으로 잠기고 유닛이 `ProtectSystem=strict` 로 강화돼, 텔레그램 설정 변경은 초기·운영 중 모두 `FILE_ERROR` 로 차단되며 승인된 사람이 `/etc/kiwoom-v29-live/config.json` 을 직접 수정하는 운영 규칙을 문서화했다. 향후에도 이 차단 규칙(사람 수정 전용)을 계속 유지할지, 아니면 추후 텔레그램 변경 기능을 켜기 위해 쓰기 가능한 경로(예: `StateDirectory`) 설계와 **실제 시스템 유닛에서의 별도 검증**을 진행할지 여부.
2. **감시견의 짧은 락 점검** (4절): 감시견이 점검마다 매매 락을 비차단으로 잠깐 잡는다. 그 순간 매매 서비스가 시작되면 종료 3 으로 끝나고 `RestartPreventExitStatus=2 3` 때문에 다시 시작하지 않는다(락 겹침은 임시 폴더에서 재현, 실제 운영 유닛 동작은 분석만). 시작 직후 매매 유닛 상태(`systemctl status kiwoom-v29-live`)와 감시견 상태(`systemctl status kiwoom-v29-live-watchdog`·`--watchdog-status`)를 함께 확인하는 절차로 두고, 추후 락 확인을 잡지 않는 방식(예: 락 파일의 pid 와 `/proc` 확인)으로 바꿀지 여부.
