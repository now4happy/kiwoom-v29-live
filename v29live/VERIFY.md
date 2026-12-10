# VERIFY — kiwoom-v29-live

§1–4는 기본 커밋의 검증 기록입니다. Round 2 재검증은 §5에 있습니다.

방: 하이브리드 백테스트

## 1. 한 것 / 안 한 것

| 항목 | 상태 |
|---|---|
| 단위·통합 시험 (가짜 키움 서버·가짜 텔레그램) | 62개 통과, 1개 건너뜀(실제 데이터, 환경변수 필요) → 환경변수를 주고 따로 실행해 통과(§2) |
| 실제 475050 1분봉으로 엔진 재현 | §3 |
| 실행기 전체를 실제 475050 전체 기간에 모의 주문으로 실행 | §3 |
| Python 3.10 문법 | `ast.parse(feature_version=(3,10))` 로 19개 파일 통과. 3.10 인터프리터 실행은 **미확인**(로컬 3.12.10) |
| 실전 키움 API 호출(조회 포함)·실전 주문·모의서버 호출 | **안 함**. 가짜 서버는 `mockapi.kiwoom.com` 이 아닌 호스트 요청이 오면 실패하고, 실제로 네트워크를 열지 않음 |
| 텔레그램 실제 전송 | **안 함** (가짜 전송 함수) |
| 키 파일·비밀값 읽기 | **안 함** (시험의 키는 문자열 `APPKEY-FAKE`) |
| SSH 서버·서버 적용·커밋·push·게시 | **안 함** |
| 매직스플릿 체크아웃·프로세스·DB | 건드리지 않음 (이 작업 폴더의 kiwoom.py·run.py 등은 읽기만) |

엔진 원본 ZIP 은 워크스페이스 밖 새 폴더에 풀어 읽기만 했고 그 폴더 안에서 파이썬을 실행하지 않았습니다. 원본 1분봉 CSV 는 원본 `symbols.json` 의 공개 주소에서 받아 sha256 `53fcb1b9…e992f`(설정값과 일치)를 확인한 뒤 별도 폴더에 두고 경로만 넘겼습니다.

## 2. 시험 실행

```bash
cd <저장소>
python -X utf8 -m unittest discover -s v29live/tests -t .
# Ran 62 tests … OK (skipped=1)

V29_REPRO_CSV=<475050_1min_2024-2026_raw.csv> V29_REPRO_FILLS=<원본ZIP/out/fills_475050.csv> \
  python -X utf8 -m unittest v29live.tests.test_engine_repro
# Ran 9 tests … OK (실제 데이터 재현 포함)
```

| 파일 | 시험 | 확인하는 것 |
|---|---|---|
| `tests/test_engine_repro.py` | 9 | 엔진 파일 sha256 = 원본, 실전 Cfg 의 `f_lock=False`, 합성 데이터 5종×F 켬/끔에서 한 봉씩 진행(37봉마다 상태 저장·복원) = `Engine.run`, 실제 데이터 바이트 일치, **실행기 전체**(가짜 키움 분봉 표기 start/end 둘 다, mock 주문 / dryrun) 체결 = 엔진, 수능일·연초 개장일, 7층 뒤 병합·추매 계속·매도 뒤 재장전 |
| `tests/test_safety.py` | 34 | 부분 체결, 응답 불명(접수됨/안 됨) 재전송 없음·조회로 확정, 거부 재시도 없음, 오래된 시세 차단, 예수금 부족 차단, 매매가능수량 초과 차단, 일일 손실 한도, 다른 프로그램 보유·미체결 감지(시작 때·도중), exclude_symbols 거부, 재시작 복원(도중 재시작 결과 = 끊김 없는 실행), 재시작 불일치 중지·알림, 연결 없는 주문 중지, 락, 설정 검증(시드 없음·50만 미만·real 확인값·etf 필수·예시 설정), 시드 1,000,000원 층 크기·주수, 보유 중 시드·코어비율 변경, 설정 파일 변경의 재시작 반영, 브라우저 UA·토큰 재사용·만료 전 재발급·au10002 미호출·토큰 오류 1회 재발급, 조회 재시도 상한, 주문 타임아웃 재전송 없음, 실전 호스트 명시 허용 |
| `tests/test_telegram.py` | 19 | 하단 2x2 키보드, 전술 제어반 버튼·ON/OFF 라벨, 바벨·모드·F 문구 없음, 레이더·잔고·업데이트(호출 없음)·목록, 시드·코어비율 숫자 입력 흐름·파일 영속·기록, 맥락 없는 숫자 무시, 범위, 입력·확인 만료, 취소, 미체결 있을 때 반영 지연, 미인증 사용자·채팅 무시, 남의 확인 버튼 불가, 중복 업데이트 재적용 없음, offset 재시작 유지, 409 충돌, 종목 추가(재시작 대기), 토큰 없으면 전송 안 함 |

## 3. 실제 475050 데이터 검증 (`verify_real_data.py`)

```bash
python -X utf8 -m v29live.verify_real_data --csv <475050_1min_2024-2026_raw.csv> \
    --ref-fills <원본ZIP/out/fills_475050.csv> --out verify_out --runner
```

| 검증 | 결과 |
|---|---|
| 데이터 | `475050_1min_2024-2026_raw.csv` sha256 `53fcb1b9…e992f`(원본 symbols.json 값과 일치), 687 거래일 |
| 엔진 vs Trader 한 봉씩(F 켬, 997봉마다 상태 저장·복원) | 체결·거래·일별자산·카운터 **동일** |
| 원본 ZIP `out/fills_475050.csv` 와 바이트 비교 | **일치** (sha256 `5423a144…fa46f`) |
| 엔진 vs Trader (F 끔, 991봉마다 저장·복원) | **동일** |
| 실행기 전체, 시드 60,000,000, F 끔, 모의 주문 | 체결 691/691 **동일**, 거래 동일, 주문 978건 전송·전부 DONE, 가짜 계좌 보유 6,781주 = DB 6,781주, 중지 0 |
| 실행기 전체, 시드 1,000,000, F 끔, 모의 주문 | 체결 693/693 **동일**, 거래 동일, 주문 971건·전부 DONE, 보유 109주 = DB 109주, 중지 0 |

F 잠금 켬/끔 (같은 475050 데이터, 시드 60,000,000, 2024-01-30~2026-11-26):

| 지표 | 잠금 켬 (원본 백테스트 기준안) | **잠금 끔 (실전)** | 시드 1,000,000 · 잠금 끔 |
|---|---|---|---|
| 총수익률 | +5.74% | **+24.29%** | +22.82% |
| CAGR | +2.00% | +8.01% | +7.55% |
| MDD(일) / MDD(분) | 34.45% / 35.31% | 32.54% / 34.28% | 31.95% / 33.67% |
| 칼마(일) | 0.058 | 0.246 | 0.236 |
| 기말 총자산 | 63,442,545원 | 74,572,956원 | 1,228,236원 |
| 매수 / 매도 주문 / 매도 층 | 100 / 73 / 92 | 382 / 309 / 361 | 383 / 310 / 362 |
| 승률(층) | 94.57% | 95.57% | 95.58% |
| 병합(7층 초과) | 1 | 16 | 16 |
| 현금 투입 / 현금 부족으로 못 산 판정 | 8 / 0 | 41 / 33 | 39 / 33 |
| 잠금 거래일 | 580 | 0 | 0 |
| 기말 보유 | 4,595주 7층 | 6,781주 5층 | 109주 5층 |

원본 REPORT §0 의 값(켬 +5.74%/34.45%, 끔 +24.29%/32.54%, 끔 매수/매도 382/309)과 같습니다. 시드 1,000,000원의 첫 체결은 13주씩(8,540원 → 13주)입니다.

**처음 실행에서 찾아 고친 결함**: 첫 전체 실행에서는 체결 수는 같았지만 2026-11-19(수능일, 16:30 마감)의 15:53 매도 1건부터 달랐습니다. 실행기 루프가 설정 `market.end`(15:40)에 끝나 늦은 세션을 놓친 탓입니다. 루프 시간을 그날 세션에 맞춰 넓히도록 고쳤고(`runner.py:363-368`), 수능일·연초 시험(`test_special_sessions_csat_and_late_open`)을 추가했습니다. 위 표는 고친 뒤 결과입니다.

## 4. 세라핀 검증 항목별 근거 (파일:줄)

| 항목 | 판정 | 근거 |
|---|---|---|
| **v29 로직 일치** | 엔진 원본을 무수정 사용, 같은 입력에서 판정·체결 동일 | `engine_v29.py` sha256 = 원본(`tests/test_engine_repro.py:28`). 판정 호출은 엔진 함수 그대로 `trader.py:58-78`(`place_sell`→`place_buy`, `engine_v29.py:281-349`), 체결 반영은 `trader.py:109-153` → `engine_v29.py:375-462`. 봉 루프 분할은 `engine_v29.py:465-501` 과 대응(`trader.py:35-107`). 재현: 합성 `tests/test_engine_repro.py:52`, 실제 데이터 바이트 일치 `tests/test_engine_repro.py:60`, 실행기 전체 `tests/test_engine_repro.py:102` 및 §3 |
| **키움 API 안전성 — 실전 주문 전 확인** | 종목·수량·가격·시각·계좌(real) 로그, 시세시각·미체결·보유 대조 | `broker.py:36-60`(`[ORDER-PRE]`, 오래된 시세 `:43-46`), `broker.py:62-83`(미체결·보유·매매가능·주문가능금액), 실전 진입 조건 `config.py:78-79`, `kiwoom_client.py:81-82` |
| 키움 — 주문가능수량 | 매도 ≤ 매매가능수량·DB 수량, 매수 ≤ 100%종목주문가능금액 | `broker.py:73-83`, 시험 `tests/test_safety.py:98`, `:106` |
| 키움 — 재시도 제한 | 조회 3회, 토큰 재발급 1회, 주문·취소 재시도 없음, 연속 오류 5회 멈춤 | `kiwoom_client.py:135-156`, `:232-249`, `runner.py:370-409`, 시험 `tests/test_safety.py:397`, `:410` |
| 키움 — 응답 불명·부분 체결·재시작 | 재전송 없이 조회로 확정, 부분 체결 배분, 재시작 대조·중지 | `broker.py:102-166`, `trader.py:136-152`, `runner.py:85-121`, `broker.py:168-183`, 시험 `tests/test_safety.py:59`, `:133` |
| 키움 — 브라우저 UA·토큰 | 토큰 발급 포함 모든 호출 UA, 만료 10분 전 재발급, au10002 미호출 | `kiwoom_client.py:29-30, 101-109, 111-129`, 시험 `tests/test_safety.py` `test_browser_ua_on_every_call_and_token_reuse` |
| **F 개념 제거** | 실전 Cfg `f_lock=False`, 저장 상태에 잠금이 있으면 해제, F 알림·문구 없음 | `trader.py:18-22`, `runner.py:89-93`, 엔진 잠금 분기 `engine_v29.py:421`(꺼짐), 시험 `tests/test_engine_repro.py:33`, `:116`(7층 뒤 병합·추매 계속·매도 후 재장전), `tests/test_telegram.py:92` |
| **바벨모드 미포함** | 코어 60% + 현금 40% 고정, 모드 전환·관제보드 없음 | 자금은 엔진 `engine_v29.py:134-136`(고정 60/40), 설정에 모드 항목 없음 `config.py:15-34`, 메뉴 `telegram_bot.py:111-117`, 시험 `tests/test_telegram.py:92` |
| **텔레그램 메뉴 시안 일치** | 하단 2x2(🔫 스나이퍼 레이더·🔄 잔고 동기화·⚙️ 전술 제어반·🚀 시스템 업데이트), 전술 제어반 인라인(🔴/🟢 매매 OFF/ON 전환·💵 기준 시드머니(원) 설정·📊 코어 비율 설정·➕ 종목 추가·📋 종목 목록), 버튼 뒤 5분 숫자 입력 | `telegram_bot.py:28-30`, `:111-117`, `:209-214`, `:216-272`; 레이더·잔고·업데이트 `runner.py:237-320`; 시험 `tests/test_telegram.py:75`, `:81`, `:116`. 원작자 `tg_ui_plugin.py` 원문 대조는 **미확인**(파일 없음) |
| **설정 파일에서 시드·코어 비율 조절** | 종목별 `seed`·`core_ratio`, 재시작 때 반영, 텔레그램 변경은 파일에 영속, 최소 50만 원 | `config.example.json:43-45`, 검증 `config.py:48-73`, 재시작 반영 `runner.py:85-104`·`:124-154`, 보유 중 규칙 `trader.py:155-176`, 파일 쓰기 `config.py:125-141`, 시험 `tests/test_safety.py:280`, `:351`, `tests/test_telegram.py:116`, `:136` |


## 5. 공개 전 점검 (비밀값·개인정보)

`v29live/` 의 모든 파일(26개, `__pycache__` 제외)을 아래 패턴으로 검색했습니다(값은 출력하지 않음).

| 검사 | 결과 |
|---|---|
| IPv4 주소 | 없음 |
| 텔레그램 봇 토큰 형식(`숫자:35자`) | 없음 |
| 이메일 주소 | 없음 |
| 개인 경로(`C:\`, `/c/Users`, `/home/`, `Users/`) | 없음 |
| 사용자 이름·서버 계정·개인 이름 | 없음. 단 `engine_v29.py:2` 에 원작자 공개 저장소 이름(출처 표기, 원본 그대로) |
| 계좌번호 형식(`####-####-##`) | 없음 (시험 파일의 토큰 만료시각 `20991231000000` 만 걸림) |
| 텔레그램 그룹 채팅 id(`-100…`) | 없음 (시험의 가짜 값 `-100222` 는 7자리라 해당 없음, 실제 id 아님) |
| 키·토큰·chat_id 값 | `config.example.json` 은 모두 빈 값. 시험 파일에만 가짜 값(`TEST-TOKEN`, `tok1`, `APPKEY-FAKE`) |
| `.gitignore` | 실제 `config.json`·`*.local.json`, `*.db`/`-wal`/`-shm`, `*.log`, `*.lock`, `*.jsonl`, 키·시크릿·토큰 이름의 파일, `.env`, `__pycache__`, `*.pyc`, `*.csv`, `verify_out/` 제외 |
| systemd 유닛 | 사용자 `CHANGE_ME_USER`, 키 경로는 일반 예시 경로(`/etc/kiwoom-v29-live/…`) |

## 5. Round 2 재검증

### 환경 및 전체 시험

- Windows, Python 3.12.10. `py -3.10 --version` 결과는 `No suitable Python runtime found`였습니다. 20개 Python 파일은 `ast.parse(feature_version=(3,10))`로 파싱됐습니다.
- 주문과 텔레그램 시험의 전송은 모두 인프로세스 가짜 전송입니다. 계정 자격증명으로 키움 인증·조회·주문을 보내거나 서버에 접속·배포하지 않았습니다. 별도 mock 자격증명 또는 명시적으로 mock에 연결된 설정을 확인하지 못했습니다.
- 전체 시험에서 건너뛴 1건은 환경변수로 원본 분봉과 비교 체결 파일을 지정하는 재현 시험입니다. 원본 파일을 읽기 전용으로 지정해 별도로 통과했습니다.

```text
> py -3.12 -X utf8 -m unittest discover -s v29live/tests -t .
Ran 70 tests in 117.906s

OK (skipped=1)

> py -3.12 -X utf8 -m pytest -q
...s.............................................................. [ 94%]
....                                                                     [100%]
69 passed, 1 skipped, 6 subtests passed in 117.15s (0:01:57)
```

pytest는 임시 디렉터리에 설치하고 그 경로를 `PYTHONPATH`로 지정했습니다. 6개 하위 시험은 잘못된 매매가능수량의 별도 입력값입니다.

```powershell
$fixture = Join-Path $env:TEMP 'v29d3_check/run'
$env:V29_REPRO_CSV = Join-Path $fixture 'data/475050_1min_2024-2026_raw.csv'
$env:V29_REPRO_FILLS = Join-Path $fixture 'out/fills_475050.csv'
py -3.12 -X utf8 -m unittest -v v29live.tests.test_engine_repro.RealDataRepro
```

```text
test_475050_fills_byte_identical (v29live.tests.test_engine_repro.RealDataRepro.test_475050_fills_byte_identical) ... ok

----------------------------------------------------------------------
Ran 1 test in 19.890s

OK
```

분봉 SHA-256 `53fcb1b95928c0681ff26e8b4b073edcb26203a1190218ca1e00d7185aae992f`, 참조 체결 SHA-256 `5423a144a6494fb37bd4f2e87bd4461e5ae485c71d13e4d7990afe9ac14fa46f`.

### 고장 주입 시험

| 고장 | 시험에서 확인한 주문 차단 |
|---|---|
| 빈 주문이력 | 체결이 조회돼도 신규 전송은 0건. 원주문을 유지하고 허용 조회 횟수를 넘으면 종목을 중지합니다. |
| 체결 조회 지연 | 부분 체결이 이력과 보유에 먼저 반영돼도 신규 전송은 0건. 체결 조회가 돌아온 뒤 2주를 정확히 반영합니다. |
| 취소 응답 불명 | 미체결이 남은 여러 주기에서 신규 전송은 0건이고 취소는 처음 1회만 전송합니다. |
| 매매가능수량 누락 | 보유 5주인 매도 요청을 `BLOCKED`로 저장하고 주문을 전송하지 않습니다. |

여기에 응답 불명 HALT 후 SQLite 재시작, 늦게 드러난 주문의 체결 정리, 미접수 타임아웃, 다음 세션의 미정리 연결 보존, 다종목 1회 평가 및 재조회 시각, 부분 체결량 대조를 함께 실행했습니다.

```powershell
py -3.12 -X utf8 -m unittest -v v29live.tests.test_round2 v29live.tests.test_safety.Orders.test_timeout_before_accept_halts_symbol v29live.tests.test_safety.Orders.test_partial_fill_recorded_exactly
```

```text
test_delayed_fill_query_blocks_new_order_until_partial_fill_confirmed (v29live.tests.test_round2.Round2.test_delayed_fill_query_blocks_new_order_until_partial_fill_confirmed) ... [PARTIAL] #1 475050 2/684주 체결 @10000.00
ok
test_empty_and_malformed_tradeable_quantities_block_sell (v29live.tests.test_round2.Round2.test_empty_and_malformed_tradeable_quantities_block_sell) ... [ORDER-SKIP] 475050 S 5주 @10000: 매매가능수량(trde_able_qty) 누락 또는 형식 오류
[ORDER-SKIP] 475050 S 5주 @10000: 매매가능수량(trde_able_qty) 누락 또는 형식 오류
[ORDER-SKIP] 475050 S 5주 @10000: 매매가능수량(trde_able_qty) 누락 또는 형식 오류
[ORDER-SKIP] 475050 S 5주 @10000: 매매가능수량(trde_able_qty) 누락 또는 형식 오류
[ORDER-SKIP] 475050 S 5주 @10000: 매매가능수량(trde_able_qty) 누락 또는 형식 오류
[ORDER-SKIP] 475050 S 5주 @10000: 매매가능수량(trde_able_qty) 누락 또는 형식 오류
ok
test_empty_history_blocks_new_order_despite_fills (v29live.tests.test_round2.Round2.test_empty_history_blocks_new_order_despite_fills) ... 475050 주문 중지: 주문이력(kt00007)에 일치하는 주문 없음
ok
test_missing_tradeable_quantity_blocks_sell_at_broker (v29live.tests.test_round2.Round2.test_missing_tradeable_quantity_blocks_sell_at_broker) ... [ORDER-SKIP] 475050 S 5주 @10000: 매매가능수량(trde_able_qty) 누락 또는 형식 오류
ok
test_multisymbol_tick_isolates_pending_order_and_respects_schedule (v29live.tests.test_round2.Round2.test_multisymbol_tick_isolates_pending_order_and_respects_schedule) ... [ORDER-UNKNOWN] #1 475050: kt10000 응답 불명: TimeoutError (재전송하지 않고 조회로 확인)
ok
test_unknown_cancel_response_blocks_new_order_across_cycles (v29live.tests.test_round2.Round2.test_unknown_cancel_response_blocks_new_order_across_cycles) ... 475050 주문 중지: 취소 확인 대기 (주문번호 0001001)
ok
test_unknown_order_halt_survives_restart_and_reconciles_late_evidence (v29live.tests.test_round2.Round2.test_unknown_order_halt_survives_restart_and_reconciles_late_evidence) ... [ORDER-UNKNOWN] #1 475050: kt10000 응답 불명: TimeoutError (재전송하지 않고 조회로 확인)
475050 주문 중지: 응답 불명 주문 후보 0건, 미연결 체결 0건, 보유 0/DB 0주
[ORDER-FOUND] #1 주문번호 0001001
ok
test_unresolved_order_remains_linked_on_next_session (v29live.tests.test_round2.Round2.test_unresolved_order_remains_linked_on_next_session) ... [ORDER-UNKNOWN] #1 475050: kt10000 응답 불명: TimeoutError (재전송하지 않고 조회로 확인)
ok
test_timeout_before_accept_halts_symbol (v29live.tests.test_safety.Orders.test_timeout_before_accept_halts_symbol) ... [ORDER-UNKNOWN] #1 475050: kt10000 응답 불명: TimeoutError (재전송하지 않고 조회로 확인)
475050 주문 중지: 응답 불명 주문 후보 0건, 미연결 체결 0건, 보유 0/DB 0주
ok
test_partial_fill_recorded_exactly (v29live.tests.test_safety.Orders.test_partial_fill_recorded_exactly) ... [PARTIAL] #1 475050 100/683주 체결 @10010.00
[PARTIAL] #2 475050 100/683주 체결 @9885.00
[PARTIAL] #6 475050 100/674주 체결 @10100.00
[PARTIAL] #9 475050 100/668주 체결 @10225.00
[PARTIAL] #10 475050 100/668주 체결 @10115.00
[PARTIAL] #11 475050 100/676주 체결 @9995.00
[PARTIAL] #12 475050 100/684주 체결 @9750.00
[PARTIAL] #14 475050 100/694주 체결 @9745.00
[PARTIAL] #16 475050 100/689주 체결 @9815.00
[PARTIAL] #17 475050 100/701주 체결 @9590.00
[PARTIAL] #19 475050 100/705주 체결 @9580.00
[PARTIAL] #20 475050 100/713주 체결 @9320.00
[PARTIAL] #22 475050 100/733주 체결 @9130.00
[PARTIAL] #24 475050 100/735주 체결 @9190.00
[PARTIAL] #28 475050 100/724주 체결 @9175.00
[PARTIAL] #30 475050 100/729주 체결 @9185.00
ok

----------------------------------------------------------------------
Ran 10 tests in 22.010s

OK
```

### Muse에게 묻는 질문

1. 서버 원본 `src/v29.py`에 `sha256sum`을 실행해 로컬 대조값 `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`과 비교해 주시겠습니까?
2. GCP의 Python 3.10 인터프리터에서 위 unittest 명령을 실행해 주시겠습니까? Hanam PC에서는 3.12.10 실행과 3.10 문법 파싱까지 확인했습니다.
3. 별도 모의 자격증명 및 `env == "mock"`으로 `mockapi.kiwoom.com`의 취소 후 이력 잔량, 체결 조회 지연·날짜 범위 및 보유를 대조해 주시겠습니까? Hanam PC에는 확인된 모의 자격증명이 없었습니다.

## 6. Round 2 GCP confirmation and KST token expiry

- Muse confirmed that the GCP engine source and the local extract match SHA-256 `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`. The checked-out `v29live/engine_v29.py` has the same hash.
- Muse's baseline report from the UTC GCP host (Python 3.10.12) listed 70 tests, 69 passed, 1 failure in `test_browser_ua_on_every_call_and_token_reuse`, and 1 skipped. Those outcome counts sum to 71, so the exact baseline pass count is unconfirmed.
- Kiwoom's `expires_dt` is KST wall time. The previous parser interpreted it in the host's timezone, putting expiry 32,400 seconds late on UTC hosts. The client now attaches UTC+09:00 before converting to epoch seconds. The fake server formats the expiry in KST even when its injected clock is UTC.
- The UTC simulation checks the exact expiry epoch, reuse one second before the ten-minute refresh threshold, refresh at the threshold, and reuse of the replacement token. With the base client it failed with `1748941200.0 != 1748908800.0`. The audit of datetime conversions in `v29live/` found no further host-timezone bugs. All 20 Python files parsed with `ast.parse(feature_version=(3, 10))`.
- Hanam PC has no GCP SSH key for this host, so the fixed commit still needs Muse's Python 3.10.12 run on GCP. Run the focused client tests and full suite there with the fake transport.

```sh
python3.10 -X utf8 -m unittest -v v29live.tests.test_safety.Client_
python3.10 -X utf8 -m unittest discover -s v29live/tests -t .
```

### Local verification on Windows, Python 3.12.10

The skipped test requires the original minute-data and reference fills files.

```text
> python -X utf8 -m unittest -v v29live.tests.test_safety.Client_
Ran 7 tests in 0.007s

OK

> python -X utf8 -m unittest discover -s v29live/tests -t .
Ran 71 tests in 91.647s

OK (skipped=1)

> python -X utf8 -m pytest -q
...s.............................................................. [ 92%]
.....                                                                    [100%]
70 passed, 1 skipped, 6 subtests passed in 96.35s (0:01:36)
```

`detect-secrets` 1.5.0 scanned all 29 tracked files. Its sole alert was a SHA-256 fixture checksum in `v29live/tests/test_engine_repro.py`.
