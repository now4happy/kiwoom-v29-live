# VERIFY — kiwoom-v29-live

**읽는 법.** 각 절의 시험 건수와 시간은 해당 커밋 기준이다. 「item 72 — 전체 실행 기록」은 item 72 당시의 결과다.
[item 80 최종 교차검증 결과](#item80)는 item 80의 §1에서 CLI 실행과 실전 설정의 오프라인 replay를 비교하고,
§3에서 문법·유닛 검증과 Python 3.10 테스트 결과를 확인할 수 있다. 검증 범위의 한계는 같은 절의 「미검증 유지」에 정리했다.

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

**item 80과의 비교.** 두 검증은 같은 CSV(해시 동일)를 2024-01-30부터 읽었다.
이 절의 `verify_real_data.py`는 `END = "2026-11-26"`으로 제한해 687거래일을 사용했다.
item 80은 `replay.py`의 기본 종료일(`9999-12-31`)을 사용해 2026-11-27과 2026-11-30까지 총 689거래일을 포함했다.

아래 수익률 표에는 `cfg()`의 분배금(2025-04-29 주당 5원, 2026-04-29 주당 60원)이 반영됐다.
위 실행기 대조의 기준 엔진과 item 80의 CLI 실행은 무배당이다. item 80 §1의 2)에서는 F 잠금을 끄고 무배당과 동일 분배금 적용 결과를 모두 기록했다.
시드 1,000,000원·코어 19%·F 잠금 끔 기준으로 아래 +22.82%와 분배금 조건이 같은 값은 item 80의 +27.18%다. 무배당 결과는 +26.65%다.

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

## 7. 실전 API 읽기 전용 검증

**실전 주문 없음, 읽기 전용 조회만 수행**

2026-12-10 KST 장 종료 후 실전 REST API를 확인했다. 전송 단계에서 토큰 발급과 아래 조회 API만 허용하고 두 번째 토큰 발급 요청을 차단하도록 설정했다. 실제 전송은 토큰 발급 1회와 조회 7회(분봉 2회 및 나머지 5종 각 1회)였다. 주문·취소·토큰 폐기 호출은 각각 0회였다.

1. **토큰 (`au10001`)**. `expires_dt`는 14자리 숫자 문자열 `YYYYMMDDHHMMSS`였다. `20261211151658`을 `timezone(timedelta(hours=9))`로 해석한 만료 시각은 2026-12-11 15:16:58 KST였다. 수신 시각 2026-12-10 18:58:50 KST 기준 남은 시간은 **20시간 18분 8초(73,088초)**였다. `token_dt` 키가 없어 서버 발급 시각부터의 총 수명과 실제 만료 시점의 동작은 확인하지 못했다. 동일 토큰으로 이후 조회가 모두 성공했다.
2. **보유 (`kt00018`)**. `acnt_evlt_remn_indv_tot` 27행에 `475050`은 없었고, `022100`, `005490`, `0148J0`은 있었다. 27행 모두 `trde_able_qty`가 존재했고 빈 문자열은 0건이었다. `trde_able_qty`와 `rmnd_qty`는 각각 부호 없이 왼쪽을 0으로 채운 15자리 숫자 문자열이었다. 클라이언트는 각 필드를 독립적으로 정수 파싱했고 27종목 모두 매매가능수량을 반환했다.
3. **미체결 (`ka10075`)**. 최상위 키는 `return_code`(정수 0), `return_msg`(문자열), `oso`(빈 배열)였다. 실제 행 타입과 패딩은 행이 없어 관측하지 못했다. 공식 명세의 `oso` 행은 식별 필드 `acnt_no`, `ord_no`, `mang_empno`, `stk_cd`, `stk_nm`, `orig_ord_no`, `cntr_no`, 상태·거래 필드 `tsk_tp`, `ord_stt`, `io_tp_nm`, `trde_tp`, `tm`, `ind_invsr`, `stex_tp`, `stex_tp_txt`, `sor_yn`, 수량·가격·금액 필드 `ord_qty`, `ord_pric`, `oso_qty`, `cntr_tot_amt`, `cntr_pric`, `cntr_qty`, `cur_prc`, `sel_bid`, `buy_bid`, `unit_cntr_pric`, `unit_cntr_qty`, `tdy_trde_cmsn`, `tdy_trde_tax`, `stop_pric`를 열거한다. 명세상 주문번호는 7자리 숫자이고 주문 시각은 `HHmmss`이며, 클라이언트는 주문번호와 원주문번호를 문자열로 보존한다. [키움 미체결 응답 명세](https://openapi.kiwoom.com/m/guide/apiguide/08/ka10075)
4. **주문이력 (`kt00007`)**. 최상위 `return_code`(정수 0), `return_msg`(문자열), `acnt_ord_cntr_prps_dtl`(배열)에 당일 기존 주문 1행(`022100` 현금매도·시장가)이 있었다. `005490`, `0148J0`의 당일 이력은 이 응답에 없었다. `ord_no`는 왼쪽을 0으로 채운 7자리 숫자 문자열(마스킹 `0******`)이었다. `ord_qty`, `cntr_qty`, `cntr_uv`, `ord_remnq`, `ord_uv`는 부호 없는 10자리 숫자 문자열로 왼쪽을 0으로 채웠다. 파싱 결과 체결수량·체결단가는 양수였고, 잔량과 시장가 주문단가는 0이었다. 원주문 필드는 `ori_ord`였고 값은 7자리 전체 0이었다. 클라이언트는 `ori_ord`를 읽고 브로커는 전체 0을 원주문 없음으로 해석한다. 관측된 필드 매핑은 기존 코드와 일치했다.
5. **체결 (`ka10076`)**. 최상위 `return_code`(정수 0), `return_msg`(문자열), `cntr`(배열)에 `022100` 기존 체결 1행이 있었다. 행 필드는 모두 문자열이었다. `ord_no`는 왼쪽을 0으로 채운 7자리 숫자 문자열(`0******`)이고, `orig_ord_no`는 7자리 전체 0이었다. `cntr_qty`는 2자리, `cntr_pric`는 5자리였고 둘 다 부호와 왼쪽 패딩이 없었다. `cntr_uv` 키는 없었다. 클라이언트는 `cntr_qty`와 `cntr_pric`를 양수로 파싱했다. 나머지 행 필드는 `stk_cd`, `stk_nm`, `ord_qty`, `ord_pric`, `ord_stt`, `ord_tm`, `oso_qty`, `io_tp_nm`, `trde_tp`, `stex_tp`, `stex_tp_txt`, `sor_yn`, `stop_pric`, `tdy_trde_cmsn`, `tdy_trde_tax`였다.
6. **1분봉 (`ka10080`)**. `475050`의 첫 페이지에서 900개 봉을 파싱했고 그중 당일 334개를 확인했다. `cntr_tm`은 14자리 KST 문자열 `YYYYMMDDHHMMSS`였다. 당일 첫 봉 `20261210090000`으로 `bar_label="start"`가 확인됐다. 08:00–08:50은 0개였고 15:30 초과–20:00에는 마지막 봉 `20261210153500` 1개만 있었다. 이 표본에는 NXT 연장 세션에 걸친 봉이 없었고, 15:35 봉의 거래소는 응답으로 확인할 수 없었다. 이 결과는 해당 종목과 조회일에 한정된다.
7. **주문가능 현금 (`kt00001`, `qry_tp="3"`)**. `100stk_ord_alow_amt`는 원 단위의 부호 없는 15자리 숫자 문자열로 왼쪽이 0으로 채워졌다. 응답 값이 비어 있지 않았고 `orderable_cash()`는 양수로 파싱했다. 현금 조회 및 파싱 조건을 충족했다. 개별 주문의 필요 금액이나 주문 접수 가능 여부는 시험하지 않았다.
8. **실전 시세를 이용한 `dryrun`**. `mode="dryrun"`, `quote_env="real"`, `475050`, 시드 1,000,000원으로 `Runner.start()`와 `Runner.tick()`을 한 차례씩 실행했다. 장 종료 후 조회했으므로 러너 시계에 같은 날 15:39:30 KST를 주입해 장중 폴링 경로를 실행했다. 동일 토큰으로 분봉을 다시 받아 자동 표기를 `start`로 판정했고, 엔진 세션 필터를 통과한 333개 봉에서 판단 7회와 무신호 326회를 기록했다. 로그에는 모의 체결 3건이 남았다. 처리 오류 0건, 주문 원장 0행, 주문 전송 0회였다. 데이터베이스·락·로그는 임시 디렉터리에서 사용했다.

관측한 실전 응답에서 파싱 수정이 필요한 필드 불일치는 발견되지 않았다. 오프라인 검증은 Windows Python 3.12에서 `py -3.12 -X utf8 -m unittest discover -s v29live/tests -t .`로 실행했다. 총 71개 중 70개 통과, 원본 시세·체결 파일이 필요한 테스트 1개 건너뜀.


## Round 3 복구와 주문 응답 검증

`FakeKiwoom`과 SQLite 재시작 시험에서 전송 직전과 접수 직후 강제 중단, 주문 응답 유실, 부분 체결 직후 중단, 접수된 취소 응답 유실, 동일 조건의 수동 및 외부 REST 주문 중첩을 주입했습니다. 복구 중 신규 전송은 모든 시나리오에서 0건이었으며, 정상 복구 후 원장 수량을 브로커 보유수량과 대조했습니다. 미체결 중복과 시각·계좌·거래소 불일치는 주문번호를 연결하거나 취소하지 않고 HALT를 유지했으며, 이 시험들에서도 보유수량과 원장 수량이 일치했습니다. 취소 응답 유실 후 취소 전송 총수는 1건이었습니다.

주문 응답 시험은 400/401/403/404/422의 명시된 사전 라우팅·입력 검증·인증 거부 코드만 `OrderRejected`로 분류하고, 408/409/429, 일반·불명 JSON, 상충하는 주문번호 및 5xx를 `OrderUnknown`으로 분류하는지 확인했습니다. 2xx의 범용 오류·유효하지 않은 주문번호 역시 불명으로 분류합니다. 모든 장애 응답에서 주문 요청은 1회만 송신됐습니다. 키움의 코드가 빠진 HTTP 상태만으로는 중계 계층 오류와 브로커의 주문 거부를 구분할 근거가 부족합니다. [키움 REST API 명세와 오류코드](https://github.com/Kiwoom-Securities/Kiwoom-REST-API/blob/main/kiwoom/_data/kiwoom_api_spec.json), [RFC 9110](https://www.rfc-editor.org/rfc/rfc9110.html), [RFC 6585](https://www.rfc-editor.org/rfc/rfc6585.html)

## 2026-12-11 장중 실전 시세 dryrun

`475050`, 시드 1,000,000원, `mode="dryrun"`, `quote_env="real"`, `telegram.poll=False`로 실시간 KST 시계에서 09:20~09:26의 7개 연속 분에 폴링을 시도했습니다. 전송 허용 목록을 토큰 발급 1회와 읽기 TR로 제한했습니다. 주문·취소·토큰 폐기 전송은 0회였고 임시 SQLite의 `orders`는 0행이었습니다. 읽기 전용 대조에서 `kt00018`, `ka10075`, `kt00007`, `ka10076`의 호출과 파싱은 각각 1회 성공했습니다.

당일 첫 봉은 `20261211090000`이고 러너 판정은 `bar_label="start"`였습니다. 표에서 시각은 KST입니다. 관측 지연은 봉 종료부터 해당 봉을 처음으로 **종료 후** 응답에서 확인하기까지 걸린 시간입니다. 진행 중에 먼저 나타난 봉의 시각도 함께 표시했습니다.

| 봉 타임스탬프 | 첫 응답 관측 | 첫 종료 후 관측 | 종료 후 지연 |
|---|---|---|---:|
| `20261211091900` | 09:20:49.553 | 09:20:49.553 | 49.553초 |
| `20261211092000` | 09:20:49.553 | 09:21:03.263 | 3.263초 |
| `20261211092100` | 09:21:03.263 | 09:22:03.925 | 3.925초 |
| `20261211092200` | 09:24:03.221 | 09:24:03.221 | 63.221초 |
| `20261211092300` | 09:24:03.221 | 09:24:03.221 | 3.221초 |
| `20261211092400` | 09:24:03.221 | 09:25:03.315 | 3.315초 |
| `20261211092500` | 09:26:03.430 | 09:26:03.430 | 3.430초 |

09:23 폴링은 조회 3회 시도가 모두 실패했으며 마지막 오류는 `RemoteDisconnected`였습니다. 이 폴링 결측으로 09:22 봉은 09:24 응답에서 뒤늦게 관측됐으며 서버가 봉을 최초 제공한 시점은 알 수 없습니다. 총 7회 폴링 중 6회가 성공했고, 분봉 전송 시도는 총 9회였습니다. 첫 성공 응답부터 마지막 성공 응답까지 5분 13.877초가 경과했습니다. 최초 폴링은 09:20:49부터 시작했으므로 09:19 봉 지연은 초기 관측 간격을 포함합니다. 최종 응답에는 09:00~09:26 시작 시각이 모두 있었고, 각 성공 응답 내 중복 타임스탬프는 0개였습니다. 누적 조회의 이전 봉은 다음 폴링에도 나타났습니다.

`au10001` 전송과 발급은 각각 1회였습니다. `expires_dt=20261212062807`(2026-12-12 06:28:07 KST)였으며 같은 토큰으로 분봉과 네 가지 계좌 대조를 수행했습니다. 장중 만료는 관측 범위 밖이었습니다. 사전 갱신 경계, 만료 임박 시 재사용 중단 및 조회의 토큰 오류 후 1회 갱신은 오프라인 시험에 포함됩니다.


## Round 3 오프라인 검증과 공개 전 검사

- `python -X utf8 -m unittest discover -q`와 `python -X utf8 -m pytest -q`에서 각각 74개 시험을 통과했습니다. 기본 실행에서 건너뛴 실제 데이터 재현 시험 1개는 로컬 CSV와 기준 체결 CSV를 지정해 별도로 실행했고 통과했습니다.
- 추적 Python 파일 21개를 `ast.parse(..., feature_version=(3, 10))`로 검사했습니다. 전체 추적 파일에 대한 `detect-secrets` 결과는 0건이었습니다. 엔진 회귀 시험의 기존 SHA-256 체크섬은 고정 공개 체크섬으로 확인해 해당 줄에만 예외를 표시했습니다.

## GCP Python 3.10.12 재실행 (커밋 `826ca281`)

§6에 남아 있던 GCP Python 3.10.12 재실행 대기 항목은 아래 결과로 해소됐습니다. §6의 기존 기준 수치는 당시 기록이므로 그대로 둡니다.

- 호스트·환경: Muse가 Muse VM SSH 키로 접속한 UTC 시간대 GCP 호스트 `instance-20260422-022344`, Python `3.10.12`.
- 저장소·커밋: `/home/hatch/kiwoom-v29-live`, 커밋 `826ca281940d6111689dc0f01ac93856bed1236e`.
- 가짜 전송(`FakeKiwoom`)만 사용했습니다. 실제 키움 API 호출 0회, 실제 주문 0건.

```sh
python3.10 -X utf8 -m unittest -v v29live.tests.test_safety.Client_
# Ran 7 tests … OK
python3.10 -X utf8 -m unittest discover -s v29live/tests -t .
# Ran 75 tests … OK (skipped=1)
```

- `Client_` 7개 시험이 모두 통과했습니다. UTC 호스트에서도 `expires_dt`를 KST(UTC+09:00)로 해석하는 토큰 만료 처리가 정상임을 확인했습니다.
- 전체 시험은 75개 실행, 74개 통과, 1개 건너뜀입니다. 건너뛴 시험은 원본 시세·기준 체결 CSV(`V29_REPRO_CSV`)가 있어야 실행되는 `v29live.tests.test_engine_repro.RealDataRepro.test_475050_fills_byte_identical`입니다.
- 같은 커밋을 Windows Python 3.12에서 같은 `discover` 명령으로 실행했을 때도 `Ran 75 tests`, `OK (skipped=1)`로 개수가 일치했습니다.


## Round 3 검증 1·3·4 (2026-12-11)

범위: 세라핀 Round 3 요청 중 1·3·4번. 2번(모의 서버 주문 수명주기)과 모의 자격증명은 제외. 실전·모의 주문 0건, 키움 네트워크 호출 0회, 서버 적용 없음. 시험 파일: `tests/test_round3_items134.py`(15개). 시각 기록은 `V29_TIMELINE=1`로 실행하면 출력됩니다.

### 코드 변경

- `broker.py`: 응답 불명 주문 후보의 거래소 값이 어느 조회에도 없거나 `kt00007` 채널(`comm_ord_tp`) 값이 없으면 연결하지 않고 HALT(이전에는 값이 없으면 통과). 조회 행에 계좌번호가 있는데 설정 `account_no`가 비어 있으면 HALT. 같은 종목에 오늘 이 프로그램 것이 아닌 주문 이력이 있으면 HALT. `risk.unknown_order_link="halt"`면 후보가 1건이어도 연결하지 않음. 주문 전 조회 뒤 시세 나이를 다시 확인. 취소 의도 시각 `cancel_at` 기록과 `[CANCEL-SEND]` 로그.
- `kiwoom_client.py`: 연결 거부·DNS 실패(요청 바이트가 나가기 전 실패)는 `OrderRejected`(접수 안 됨). 그 밖의 전송 실패는 기존대로 `OrderUnknown`. `sor_yn=Y`를 SOR 거래소로 인식.
- `store.py`: `orders.cancel_at` 열(기존 DB는 시작 시 열만 추가). `config.py`: `risk.unknown_order_link` 검증, `db_path` 격리 검증.
- 가짜 키움: 키움 명세대로 `kt00007` 행에서 `acnt_no`를 빼고, `ka10075` 행에는 가짜 계좌 `0000000001`을 넣음. 시험 설정의 `account_no`도 같은 가짜 값.

### 1. 동일 REST 단독 후보

| 시험 | 결과 |
|---|---|
| 연결 거부로 미접수 + 같은 계좌·조건 외부 REST 주문 | 원장 `REJECTED`, 주문번호 연결 없음. 다음 봉 `CONFLICT: 같은 종목에 이 프로그램 것이 아닌 미체결 1건` HALT. 주문 전송 1회(거부된 시도), 취소 0건, 외부 주문 잔량 그대로, 원장 0주 |
| 타임아웃(미접수) + 같은 조건 외부 REST vs 타임아웃(접수 후 응답 유실) | `ka10075`·`kt00007` 응답이 주문번호 외 모든 필드에서 같음(`assertEqual`). 기본 `sole_candidate`는 두 경우 모두 `0001001`에 연결·취소 1회: 외부 주문 오연결이 가능한 경계이며 운영 조건으로만 막음 |
| 같은 두 경우, `unknown_order_link="halt"` | 두 경우 모두 HALT, 주문번호 연결 없음, 취소 0건, 전송 1회, 원장 = 가짜 키움 보유 |
| 계좌 필드 없음 | 연결(토큰 계좌 범위), `DONE`, 취소 1회 |
| 거래소 필드 양쪽 모두 없음 | HALT(`식별 정보 불일치·누락`), 연결 없음, 취소 0건 |
| 거래소 필드 `kt00007`에만 없음(`ka10075`는 KRX) | 연결, `DONE` |
| 채널 필드 없음 | HALT, 연결 없음, 취소 0건 |
| 계좌 필드 있음 + 설정 `account_no` 비어 있음 | HALT, 연결 없음, 취소 0건 |
| 운영 조건 위반: 주문 판정 전 같은 종목 외부(영웅문) 미체결 | `CONFLICT` HALT, 주문 전송 0건 |
| 운영 조건 위반: 판정 전 외부 체결로 보유 3주 | `CONFLICT: 계좌 보유 3주 != DB 0주` HALT, 전송 0건 |
| 운영 조건 위반: 같은 종목 외부 REST 주문이 오늘 있었고(잔량 0) 내 주문 응답 불명 | 연결 없이 HALT, 취소 0건 |
| 운영 조건 위반: 내 주문 미체결 중 외부 REST 주문 3주 체결 | 내 주문만 취소, `체결 반영 후 예상 보유 0주 / 키움 보유 3주`로 HALT, 신규 주문 0건, 외부 3주는 원장에 안 들어감 |

모든 경우 원장 불변식: 주문 전송 수 ≤ 제출 시각이 기록된 원장 행 수, 같은 주문 취소 2회 0건, 취소 의도 기록 없는 취소 0건.

### 3. 지연·취소 시계 (가짜 시계, KST, 주문 미체결로 설정)

| 시나리오 | 봉 끝 | 판정·기록 | 신규 주문 | 기존 주문 취소 |
|---|---|---|---|---|
| A. 63초 뒤 첫 폴링, 새 봉 없음 + 폴링 5회 실패 | 09:07:00 | 09:07:03 | 09:07:03 (#1) | **없음**: 09:08:06~09:14:06 폴링 7회 동안 취소 0건, #1은 키움에 계속 살아 있음. 실패 3회까지 매매 유지, 5회째 `API 오류 5회 연속`으로 새 주문 멈춤 |
| B1. 63초 뒤 첫 폴링, 새 봉 있음 | 09:07:00 / 09:08:00 | 09:07:03 / 09:08:06 | #1 09:07:03, #2 09:08:06 | #1 09:08:06 (제출 후 63초). 호출 순서 `kt10000 → kt10003 → kt10000` |
| B2. 폴링 2회 실패 뒤 봉 3개 한꺼번에 | 09:08:00, 09:09:00, 09:10:00 | 모두 09:10:03 | 09:08·09:09 봉은 `지난 봉(따라잡기 중)` BLOCKED, 09:10 봉 #4 09:10:03 | #1 09:10:03 (제출 후 180초) |
| B3. 지연 뒤 도착한 최신 봉이 80초 지난 시세 | 최신 09:09:00 | 09:10:20 | 없음(`오래된 시세 (80초)` BLOCKED) | #1 09:10:20 (제출 후 197초) |
| C. 주문 전 `kt00018` 조회가 2회 실패(각 40초) | 09:07:00 | 09:08:23 | 없음(`주문 전 조회 중 시세가 오래됨 (83초)` BLOCKED) | 해당 없음 |
| C 대조. 같은 실패가 각 15초 | 09:07:00 | 09:07:33 | 09:07:33 (시세 나이 33초) | 해당 없음 |

C는 이번 수정 전에는 조회 시작 전에만 시세 나이를 확인해 83초 지난 시세로 주문을 보냈을 경우입니다. 결론: 잔량 취소는 새 완성 봉을 처리할 때만 실행되므로, 60초 지정가는 최대 유지시간 보장이 아닙니다(REPORT §8).

### 4. 재시작·배포

배포 대상 파일(커밋 기준, 읽기 전용 확인): `v29live/__main__.py`(`--config` 필수, `--check`는 네트워크·DB를 열지 않음), `config.py`, `config.example.json`(`mode=dryrun`, `db_path`·`lock_path`·`log_path` 모두 `/var/lib/kiwoom-v29-live/`), `systemd/kiwoom-v29-live.service`(`StateDirectory=kiwoom-v29-live`, `--config /etc/kiwoom-v29-live/config.json`, `RestartPreventExitStatus=2 3`), `store.py`, `lock.py`. `.gitignore`가 `config.json`·`*.db*`·`*.lock`·`*.log`를 제외합니다. 시험 `DeployReadiness` 4개가 이 값들과 기존 Round 2 DB의 제자리 열 추가(행 보존)를 확인합니다.

DB 격리: v29 DB는 설정 `db_path` 하나뿐이며 매직스플릿의 계좌 DB(`R<숫자>.db`)·`orders.db`·백업 DB 경로를 읽거나 쓰는 코드가 없습니다. 이제 `db_path`가 `orders.db`나 `R<숫자>….db` 이름이거나 `.db`가 아니면, 또는 `db_path`·`lock_path`·`log_path`가 겹치면 설정 단계에서 시작을 거부합니다. 운영 PC의 매직스플릿 백업 DB 3개는 목록과 SHA-256만 읽었고(작업 전후 동일), 수정·복사·삭제하지 않았습니다.

강제 종료(`BaseException`) 후 새 `Runner`로 SQLite를 다시 열어 복구:

| 중단 단계 | 디스크 상태 | 복구 결과 | 신규 주문 중복 | 취소 중복 |
|---|---|---|---|---|
| `SENDING` 기록 전(주문 전 조회 중) | 원장 행 없음 | 재시작 뒤 그 봉은 따라잡기 봉으로 BLOCKED, 다음 봉에서 1회 주문 | 0 | 0 |
| `SENDING` 기록 후 제출 표시 전 | `SENDING`, 제출 시각 없음 | HALT, 원장 = 보유 | 0 (전송 0) | 0 |
| 제출 표시 후 POST 전 | `SENDING`, 제출 시각 있음 | 유예 3봉 뒤 HALT | 0 (전송 0) | 0 |
| POST 접수 후 원장 갱신 전 | `SENDING` | 조회로 주문번호 연결, 취소 1회, `DONE`, 원장 = 보유 | 0 | 0 |
| POST 응답 유실 | `UNKNOWN` | 같음 | 0 | 0 |
| 부분 체결 2주 확정 후 엔진 반영 전 | `DONE`, 엔진 0주 | 재시작 뒤 `DONE` 재사용해 2주 반영, 원장 = 보유 2주 | 0 | 0 (취소 1회) |
| 부분 체결 후 취소 의도 기록, `kt10003` 전 | `CANCELING`, `cancel_at` 있음 | 취소 전송 여부를 알 수 없어 다시 보내지 않음, HALT. 키움 보유 2주 / 원장 0주는 HALT로 남김(수동 확인) | 0 | 0 (취소 0) |
| 취소 접수 후 응답 유실 | `CANCELING` | 재취소 없이 조회로 `DONE`, 원장 = 보유 | 0 | 0 (취소 1회) |
| 체결 확인(`ka10076`+`kt00007`) 후 `DONE` 기록 전 | `CANCELING` | 재취소 없이 `DONE`, 원장 = 보유 | 0 | 0 |
| `DONE` 기록 후 엔진 반영 전 | `DONE` | 재시작 뒤 반영, 원장 = 보유 | 0 | 0 |

### 오프라인 시험 (Windows, Python 3.12.10, 임시 클론)

```text
python -X utf8 -m unittest discover -s v29live/tests -t .   # Ran 90 tests … OK (skipped=1)
python -X utf8 -m pytest -q                                  # 89 passed, 1 skipped, 123 subtests passed
```

- 건너뛴 1개는 `RealDataRepro.test_475050_fills_byte_identical`(`V29_REPRO_CSV` 없음). 로컬 원본 1분봉 CSV를 지정해 따로 실행하면 엔진·replay 일치 검사는 통과했습니다. `V29_REPRO_FILLS` 바이트 비교는 로컬에 남은 기준 체결 CSV 7개 중 2개와 일치, 5개와 불일치였습니다. 불일치 파일의 출처(어느 설정·엔진 판으로 만든 것인지)는 확인하지 못했습니다. 이번 커밋은 `engine_v29.py`·`replay.py`를 바꾸지 않았습니다.
- 추적 Python 파일 22개 `ast.parse(..., feature_version=(3, 10))` 통과. 전체 추적 파일 `detect-secrets` 1.5.0 결과 0건, 개인 Windows 경로 0건.

## 정책 결정 2개 (2026-12-11)

범위: 풀이님 결정 2개 반영. 실전·모의 주문 0건, 키움 네트워크 호출 0회, 모의 서버 시험 없음, 서버 적용 없음. 모든 시험은 `FakeKiwoom`과 임시 SQLite만 씁니다. 시험 계좌번호는 가짜 값 `0000000001`만 씁니다.

### 코드 변경

- `config.py`: `DEFAULTS["risk"]["unknown_order_link"]`를 `"halt"`로 변경. `mode == "real"`이면 `account_no`가 비어 있거나 공백일 때 `ConfigError`(시작 거부). `dryrun`·`mock`은 빈 값 허용.
- `broker.py`: 설정에 값이 없을 때의 대체값도 `"halt"`.
- `config.example.json`: `"unknown_order_link": "halt"`. `mode`는 `dryrun`, `account_no`는 빈 값 그대로(예시 설정으로 바로 시작 가능).
- 취소 의도 기록 뒤 전송 전 종료(결정 2): 코드 변경 없음.

### 기존 시험 정리

이전 기본값 `sole_candidate`에 기대던 시험은 `risk.unknown_order_link="sole_candidate"`를 명시해 선택 동작 회귀 시험으로 남겼습니다(`helpers.SOLE_CANDIDATE`): `test_safety.Orders.test_timeout_after_accept_no_resend`, `test_round2.Round2.test_unknown_order_halt_survives_restart_and_reconciles_late_evidence`, `test_round3.RestartRecovery.test_restart_faults`, `test_round3_items134.SoleRestCandidate.test_unaccepted_request_and_sole_external_rest_is_wire_identical`·`test_missing_identity_fields`, `RestartEveryStage.test_every_stage`. `DeployReadiness`는 예시 설정의 기본값 `halt`와 빈 `account_no`를 확인합니다. `test_real_needs_explicit_confirm`의 통과 사례에는 가짜 `account_no`를 넣었습니다.

### 새 시험

| 시험 | 결과 |
|---|---|
| `DefaultHaltPolicy.test_default_value_is_halt` | `DEFAULTS`와 `unknown_order_link`를 적지 않은 시험 설정 모두 `halt`. 허용되지 않는 값은 시작 거부 |
| `DefaultHaltPolicy.test_default_sole_candidate_halts_without_link_or_cancel` (타임아웃 후 접수·응답 유실 / 미접수 + 같은 조건 외부 REST 주문 1건) | 두 경우 모두 HALT(`unknown_order_link=halt`), 주문번호 연결 없음, 취소(`kt10003`) 0건, 전송 1회, 원장 = 가짜 키움 보유 |
| `DefaultHaltPolicy.test_default_restart_after_unknown_send_halts` (POST 접수 후 원장 갱신 전 종료 / POST 응답 유실 후 재시작) | HALT, 연결 없음, 취소 0건, 신규 주문 0건 |
| `DefaultHaltPolicy.test_default_cancel_intent_before_post_halts_without_recancel` (결정 2) | 취소 의도 기록 뒤 `kt10003` 전 종료 → 재시작 뒤 HALT, 재취소 0건, 신규 주문 0건. 기존 `RestartEveryStage`의 같은 단계도 그대로 통과 |
| `LockAndConfig.test_real_requires_account_no` | `mode=real`에서 `account_no` 없음·빈 값·공백 → `ConfigError`. 가짜 `0000000001`(하이픈 포함 형식도) → 통과. `dryrun`·`mock`은 빈 값 통과 |

### 오프라인 시험 (Windows, Python 3.12.10, 임시 클론)

```text
python -X utf8 -m unittest discover -s v29live/tests -t .   # Ran 95 tests in 61.8s … OK (skipped=1)
python -X utf8 -m pytest -q                                  # 94 passed, 1 skipped, 132 subtests passed in 61.14s
```

- 건너뛴 1개는 이전과 같은 `RealDataRepro.test_475050_fills_byte_identical`(`V29_REPRO_CSV` 없음).
- 추적 Python 파일 22개 `ast.parse(..., feature_version=(3, 10))` 통과. 전체 추적 파일 `detect-secrets` 1.5.0 결과 0건, 개인 Windows 경로 0건. 시험 계좌번호는 가짜 `0000000001`뿐입니다.

## 독립 취소 감시 구현 검증 (2026-12-11, item 68)

범위: 세라핀 의견(시세 폴링과 독립적인 미정리 주문·취소 감시, 실경과 시간 기준 및 재시작 복원, 단일 소유권·원자적 상태 전이, 응답/체결 불명 시 HALT 및 재취소 금지, 알림 전달 검증 및 독립 대체 경로) 구현 및 가짜 키움 장애 주입 검증. 실전·모의 주문 0건, 키움/텔레그램 실서버 네트워크 호출 0회, 서버 적용 없음.

### 작업 분장
- `claude` 미로그인(`notSignedIn`), `codex` 사용량 한도 도달(`usageLimitReached`), `cursor` 요금제 한도·`grok` 세션 만료 상태에서 가용한 `antigravity`의 서로 독립된 별도 오르카 워커 3개로 구현·테스트 작성·교차 검증을 순차 분할 진행함.
- 구현 (Worker 1, `ctx_e9a46f03fca5`): `v29live/watcher.py`, `v29live/alerts.py`, `v29live/broker.py`, `v29live/runner.py`, `v29live/store.py`, `v29live/telegram_bot.py`, `v29live/config.py`, `v29live/config.example.json`, `v29live/REPORT.md` 및 기존 시세 종속 단언 최소 조정(`tests/test_round2.py`, `tests/test_round3_items134.py`). `v29live/engine_v29.py` 무변경.
- 테스트 작성 (Worker 2, `ctx_f8190aad3ed2`): `v29live/tests/test_cancel_watcher.py` 신규 작성(운영 코드·`VERIFY.md` 미수정).
- 읽기 전용 교차 검증 (Worker 3, `ctx_a472a13b7b33`): 전체 요구사항 대비 라인 단위 감사 및 재실행(`VERDICT: PASS`).

### 코드 변경 요약
- `watcher.py` (`CancelWatcher`) / `runner.py` / `broker.py`: `minute_bars()` 및 `next_poll`과 무관하게 `Runner.tick()` 및 `watch_orders()`가 미정리 주문(`ka10075`·`ka10076`·`kt00007`·`kt00018`)을 감시. 시세 장애 시 단축 대기(`quote_error_cancel_after_s`), 조회 실패 지속 알림(`query_failure_alert_s`), 경과 시간 초과 시 자동 재취소 없이 `HALT` 및 신규 주문 차단.
- `store.py` / `broker.py`: `submitted_at`, `cancel_at`, `last_watch_at`, `watch_deadline_at`, `settled_at`, `applied_at`, `query_fail_since`, `query_fail_count` 영속화 및 재시작 복원. `Runner._lock`(`RLock`) + SQLite CAS(`mark_submitting`, `claim_cancel`, `mark_done`, `mark_applied`, `claim_halt`) 및 `apply_order_result()` 원자 반영으로 중복 취소·중복 반영·원장 불일치 방지.
- `alerts.py` (`AlertDispatcher`) / `telegram_bot.py`: `ok is True` 및 유효 `result.message_id` 확인(`send_verified`), SQLite `alerts` 아웃박스·`alert_stats` 기반 재시도, 실패 지속·중대 경보 시 독립 대체 알림 경로(`alert_fallback_webhook`, `alert_fallback_log_path`, `fallback_sink`, `v29live.alert` 치명 로그)로 에스컬레이션.

### 가짜 키움 주입 시험 및 오프라인 검증
- 대상 시나리오 (`v29live/tests/test_cancel_watcher.py`, 17건): ① 시세 장애·무봉 지연 중 독립 취소/정산 및 시간 초과 HALT, ② 주문 조회 장애 지속 알림·복구·초과 HALT(재취소 0건), ③ 텔레그램 전송 실패(`Exception`/HTTP 500/`ok:false`/재시작 유지) 시 `FAILED` 기록·대체 경로 에스컬레이션·복구 후 `flush()` 완료, ④ 부분체결·취소 경합 및 불일치 시 HALT·원장 일치, ⑤ 취소 직전·직후 및 반영 전 `BaseException` 강제 종료 후 기한 복원·중복 취소 0건·이중 반영 0건, ⑥ `Runner`·`CancelWatcher` 스레드 동시 경합, ⑦ Python 3.10 AST 검사.
- 최종 실행 결과 (커밋 직전 재확인, 외부 소켓 차단·오프라인 환경):
  - `python -X utf8 -m unittest v29live.tests.test_cancel_watcher -v`: **17건 실행 / 17건 통과 (`OK`, 6.521s)**
  - `python -X utf8 -m unittest discover -s v29live/tests -t . -v`: **112건 실행 / 111건 통과, 1건 건너뜀 (`OK (skipped=1)`, 154.451s)** — 건너뛴 1건은 `V29_REPRO_CSV` 미설정 시 기본 스킵되는 `RealDataRepro.test_475050_fills_byte_identical`
  - Python 3.10 AST (`ast.parse(..., feature_version=(3, 10))`): **25개 `.py` 파일 전부 통과 (`AST_3_10_OK:25`)**
  - `engine_v29.py` SHA-256 `B8397FECC0952AC7BE36E3CCA4ADFFE98AC489D06C7F5A56BEF02D341A4AD6B3` 무변경, 비밀값·개인 경로 검출 0건, 실전·모의 주문 0건.

## 독립 감시 보완 검증 (2026-12-12, item 69)

범위: item 69 구현 커밋(`eac5928c94b6d70aa0fa6f6b69b1dc67646893aa`, 원점 `ce6d323407917f4a13b6454ee3b14b67f02c401f` 대비 변경)의 진짜 독립 감시(스레드·종목별 잠금·알림/시세/텔레그램 분리), 외부 생존 감시(`watchdog.py`), 대체 알림 실제 전달 확인 및 빈 기본값 동작, 장애 주입 실측 시간 검증.
- **실전 주문 0건 · 모의 서버 주문 0건**: 모든 시험은 `FakeKiwoom`, 임시 SQLite, 루프백 HTTP(`127.0.0.1`)/인메모리 전송 스텁으로만 수행했으며 실전/모의 키움 서버·텔레그램 실서버 네트워크 호출 및 서버 적용은 0회입니다.
- **구현 코드 무변경**: `v29live/` 운영 코드는 수정하지 않고 `v29live/tests/test_independent_monitoring.py`(14건) 및 `v29live/VERIFY.md`만 추가·갱신했습니다.

### 1. 진짜 독립 감시 및 잠금 경합 검증 (`TestTrueIndependentWatcher`)

| 검증 항목 | 시험 메서드 | 확인 결과 |
|---|---|---|
| 시세(`ka10080`) hang 중 감시·취소·HALT·알림 | `test_quote_hang_does_not_block_watcher_cancel_halt_or_alert` | `minute_bars`가 블로킹된 채로도 `v29-watcher`가 `ka10075` 감시(0.205s)·`kt10003` 취소(1.011s)·HALT(2.030s)를 완료하고 `v29-alerts`가 텔레그램 알림(2.021s) 전달. 시세 해제 전 완료 |
| 텔레그램 `sendMessage`·`getUpdates` 동시 hang | `test_telegram_send_and_poll_hang_do_not_block_watcher` | `getUpdates`와 `sendMessage`가 모두 멈춘 상태에서 감시(0.205s)·취소(1.012s)·HALT(2.035s) 및 SQLite 아웃박스 적재가 블로킹 없이 완료, 해제 직후(2.036s) 알림 플러시 |
| 알림 재전송·타 종목 조회 동시 블로킹 분리 | `test_shared_lock_contention_and_alert_retry_query_decoupling` | `v29-alerts`가 HTTP 500 재시도/`send_gate`로 `_deliver_lock`을 점유하고 `475050`의 `ka10075`가 블로킹되어 `symbol_lock(475050)`을 점유한 상태에서도 `069500` 감시·취소·정산(`DONE`)이 1.020s 만에 완료 |
| 동시 경합 스트레스(교착 없음) | `test_concurrent_tick_prepare_send_alert_flush_stress_no_deadlock` | `watcher.poll_once`·`alerts.flush`·`tick_quotes(nonblocking_multi=True)`·`heartbeat_payload` 동시 반복 실행 시 예외·교착 0건, 중복 주문·취소 0건 |

### 2. 외부 생존 감시(`watchdog.py`)와 대체 알림·빈 기본값 검증 (`TestExternalWatchdogAndFallback`)

| 검증 항목 | 시험 메서드 | 확인 결과 |
|---|---|---|
| 프로세스 중단(`SIGKILL`) 및 정상 종료 구분 | `test_watchdog_detects_real_subprocess_crash_and_clean_shutdown` | 실제 자식 프로세스 `SingleInstance` 잠금·미정리 주문 보유 중 `SIGKILL` 시 `PROCESS_DOWN` 감지 및 `--watchdog-once` 종료 코드 `1` 반환. 정상 종료(`clean_shutdown=True`, 미정리 0건) 시 `RECOVERED:PROCESS_DOWN` 발행 및 종료 코드 `0` |
| heartbeat 정지·손상, SQLite DB 잠금, 감시 스레드 정지, 키움·텔레그램 장애 | `test_watchdog_detects_hang_db_lock_watcher_hang_kiwoom_and_telegram_outage` | heartbeat 지연/손상 및 SQLite `EXCLUSIVE` 잠금(`database is locked`) 시 `PROCESS_HANG`, `oldest_in_flight_s` 초과·기한 초과 미정리 주문 시 `WATCHER_HANG`, `query_fail_count`/`quote_loop.errors` 지속 시 `KIWOOM_OUTAGE`, `quote_loop.epoch` 정지 시 `QUOTE_LOOP_HANG`, `alert_stats` 연속 실패/에스컬레이션 시 `TELEGRAM_OUTAGE` 감지 및 텔레그램 우회 웹훅 직접 라우팅·쿨다운·`.watchdog.json` 상태 영속화 확인 |
| 대체 알림 실제 전달 확인 vs 단순 파일 로그 구분 | `test_fallback_delivery_verification_vs_log_only_and_failures` | ① 루프백 웹훅 HTTP 200 `{"ok":true}` → `SENT`, `ext_delivered=True`, `fallback_sent_at` 기록, `status_line()` `대체 전달됨`, ② 웹훅 `{"ok":false}` / HTTP 500 → `ERROR:webhook:...`, `ext_delivered=False`, `fallback_sent_at=None`, `대체 전달 실패`, ③ `alert_fallback_log_path`만 설정(웹훅 없음) → 파일 기록 후에도 `LOGGED_ONLY`, `ext_delivered=False`, `fallback_sent_at=None`, `로그만 기록됨, 외부 미전달`(Watchdog도 `channel="logged_only"`, `delivered=False`), ④ 웹훅 성공 + 로그 파일 오류 → `PARTIAL:...`, `ext_delivered=True` |
| 대체 웹훅·파일 빈 기본값 동작 및 경고 | `test_empty_fallback_defaults_warnings_and_no_channel_behavior` | `DEFAULTS`와 `config.example.json`의 `alert_fallback_webhook=""`, `alert_fallback_log_path=""` 확인. `C.alert_warnings()` 경고 3종(웹훅 빈 값·파일 빈 값·외부 채널 부재)이 `Runner.start()` 이벤트·`system_info()`·`Watchdog.detect()["fallback_warnings"]`에 노출됨. TG 비활성+빈 대체 기본값에서 `NO_CHANNEL` / `UNCONFIGURED`(`delivered=False`, `대체 경로 미설정`) 처리 및 잘못된 웹훅 URL/경로 충돌 설정 거부(`ConfigError`) 확인 |

### 3. 장애 주입 시나리오별 실측 시간 및 불변식 (`TestFaultInjectionTimingsAndInvariants`)

공통 테스트 설정(실시간 벽시계 `RealDeltaClock`, `watch_interval_s=0.15s`, `order_cancel_after_s=1.0s`, `cancel_wait_timeout_s=1.0~2.0s`, `bar_settle_s=0s`):

| 장애 주입 시나리오 | 감시(최초 `ka10075` 등) | 취소(`kt10003`) | HALT / 정산 완료 | 알림 전달(TG/웹훅) | 중복 주문 | 중복 취소 |
|---|---|---|---|---|---|---|
| 시세 조회(`ka10080`) 오래 멈춤 | 0.205s | 1.011s | HALT 2.030s | TG 2.021s | 0건 | 0건 |
| 주문 조회(`ka10075`) 오래 멈춤 + Watchdog 감지 | Watchdog `WATCHER_HANG` 0.738s | — (조회 오류 전환) | HALT 2.021s | TG 2.022s | 0건 | 0건 |
| 텔레그램(`sendMessage`+`getUpdates`) 오래 멈춤 | 0.205s | 1.012s | HALT 2.035s | 해제 직후 TG 2.036s | 0건 | 0건 |
| 복합 4중 동시 멈춤(시세+TG수신+TG송신+`475050` 조회) 중 정상 종목(`069500`) | 0.208s | 1.013s | HALT 2.032s | 웹훅 2.046s | 0건 | 0건 |
| 다종목 동시 지연(`475050` 시세 hang · `069500` 조회 hang · `122630` 정상) | — | `475050` 1.014s / `122630` 1.005s | `475050`·`122630` 2.029s (`069500` 해제 후 2.050s) | TG(`475050`·`122630`) 2.029s | 0건 | 0건 |
| 장애 중 프로세스 중단 후 재시작(상태·기한 복원 + TG 복구 플러시) | 재시작 전 취소(1회) | 재취소 0회 | 재시작 후 HALT 1.545s | 재시작 후 플러시 1.537s | 0건 | 0건 |
| 부분체결·취소 경합 ① 부분체결 후 잔량 취소 | 0.204s | 1.011s | `DONE` 1.022s (3주 반영) | TG 1.014s | 0건 | 0건 |
| 부분체결·취소 경합 ② 취소 전 완전체결(`check_accepted_before_cancel`) | 0.204s | 0회(취소 불필요) | `DONE` 0.207s (전량 반영) | TG 0.206s | 0건 | 0건 |
| 부분체결·취소 경합 ③ 취소 직전 완전체결 경합 | 0.205s | 1.011s (`취소할 잔량 없음`) | `DONE` 1.023s (전량 반영) | TG 1.015s | 0건 | 0건 |
| 부분체결·취소 경합 ④ 부분체결 + 보유 불일치 | 0.204s | 1.011s | HALT 2.034s (원장 0주 유지) | TG 2.021s | 0건 | 0건 |

### 4. 실행 명령 및 전체 결과 (Python 3.10.12)

```bash
python3 -X utf8 -m unittest v29live.tests.test_independent_monitoring -v
# Ran 14 tests in 24.315s ... OK

python3 -X utf8 -m unittest discover -s v29live/tests -t . -v
# Ran 126 tests in 110.584s ... OK (skipped=1)
```

- 건너뛴 1건: `V29_REPRO_CSV` 환경변수 미설정 시 기본 스킵되는 `RealDataRepro.test_475050_fills_byte_identical`.
- Python 3.10 AST (`ast.parse(..., feature_version=(3, 10))`): **`v29live/` 전체 27개 `.py` 파일 통과 (`AST_3_10_OK: 27`)**.
- `engine_v29.py` SHA-256 `B8397FECC0952AC7BE36E3CCA4ADFFE98AC489D06C7F5A56BEF02D341A4AD6B3` 무변경, 실전·모의 주문 0건.



## 교착·지연 시험 보강 (2026-12-12, item 70 할 일 3)

범위: 구현 커밋 `816b8f9` 위에 교착·지연 시험 `v29live/tests/test_item70_deadlock.py`(6건)를 추가했다. 시험이 찾은 결함 2건은 별도 커밋 `8201399`로 고쳤다.
- 실전·모의 주문 0건. 실제 키움·텔레그램·외부 네트워크 호출 0건. 가짜 키움(`FakeKiwoom`), 임시 SQLite, `127.0.0.1` 소켓만 썼다.
- systemd 설치·시작, 서버 적용, 원장·기록장 원본 접근, 키 파일 읽기, push는 하지 않았다.

### 1. 운영 설정값 시험과 단축 시간값 시험의 구분

| 구분 | 파일 | 시간 설정 |
|---|---|---|
| 단축 시간값 (item 69·70 기존) | `test_independent_monitoring.py`, `test_item70.py` | `watch_interval_s=0.15`, `order_cancel_after_s=1.0` 등으로 줄인 값. 텔레그램·키움 지연은 `Event` 대기로 흉내 냈다. |
| **운영 설정값 (이번)** | `test_item70_deadlock.py` | `config.DEFAULTS` 그대로 썼고, 시험 안에서 같은지 확인한다(`assertEqual`). 값은 아래와 같다. |

운영 설정값 시험에 쓴 값:
- 감시·주문 기한: `watch_interval_s=15`, `order_cancel_after_s=180`, `cancel_wait_timeout_s=180`, `query_failure_alert_s=60`, `alert_retry_interval_s=30`
- 생존 신호: `heartbeat_interval_s=5`, `heartbeat_stale_s=30`
- 키움 연결: `timeout_s=10`, `query_retries=3`(재시도 대기는 실제 sleep), `call_gap_s=0.4`
- DB: `db_synchronous=FULL`, SQLite busy timeout 10초(`store.py` 고정값)
- 전송 timeout: 텔레그램 10초, 대체 웹훅 5초

실행 방식:
- 시계는 실제 경과 시간으로 흐른다. 180초 기한은 시계를 181초 앞으로 옮겨 도달시켰다. 시간 설정값 자체는 바꾸지 않았다.
- 네트워크 지연은 `127.0.0.1` 의 무응답 소켓(Blackhole)으로 만들었다. 연결은 받지만 응답하지 않으므로, 실제 urllib 요청이 운영 timeout 만큼 막힌 뒤 `TimeoutError` 가 난다. 측정한 지연은 텔레그램 10.01초, 키움 주문 10.00~10.01초였다.
- DB 잠금은 별도 프로세스가 같은 DB 파일에 `BEGIN IMMEDIATE` 를 잡고 버티는 방식이다(운영 중 sqlite3 셸·백업 도구 흉내).
- 준비 단계(종목별 최초 주문 접수)만 `call_gap=0` 으로 돌렸다. 측정 구간은 운영값 0.4초다.

### 2. 추가한 시험과 결과 (HEAD `8201399` + 시험, Python 3.10.12)

| 시험 | 장애 | 확인 | 실측 |
|---|---|---|---|
| `test_lock_shorter_than_busy_timeout_delays_but_loses_nothing` | 다른 프로세스가 6초 잠금 (busy 10초보다 짧음) | `runner.log` 가 예외 없이 끝남. 이벤트 행 기록, 메모리 보관 0건, 알림 전달, 취소 1회, 스레드 4개 생존, heartbeat 간격 30초 미만 | log 6.05초 대기. 취소는 기한 후 6.06초(잠금 해제 직후). 알림은 해제 후 0.002초. heartbeat 최대 간격 6.08초 |
| `test_lock_longer_than_two_busy_timeouts_does_not_kill_watcher` | 24초 잠금 (busy 2회 초과). 감시기 주 루프가 잠금 중에 쓰기를 한다 | 감시 스레드 생존. 해제 뒤 취소 1회, 주문 `DONE`, 중복 0 | 해제 후 0.07초에 취소. heartbeat·감시 루프 최대 간격 20.0초(잠금 중 정지. 한도 30초보다 짧음) |
| `test_lock_longer_than_busy_timeout_does_not_lose_alert` | 24초 잠금 중 다른 스레드가 `runner.log(..., notify=True)` 호출 | 예외 없음. 알림이 메모리에 보관된 뒤(해제 시점 1건) 해제 후 아웃박스 적재, 텔레그램 전달 | log 20.04초 대기(이벤트 10초 + 아웃박스 10초). 해제 후 0.06초에 전달 |
| `test_quote_pool_saturated_by_stalled_quotes_does_not_delay_watcher` | 종목 9개. 시세 작업자 8개를 모두 `ka10080` 실제 지연(10초 x 3회 + 대기 1·2·3초)으로 채움 | 9종목 취소가 15초 안에 끝남. 감시 루프 간격 2초 미만, heartbeat 간격 7초 미만, 알림 적재 0.5초 미만 | 취소는 기한 후 0.02~4.12초(운영 call_gap 0.4초로 직렬). heartbeat 최대 5.0초, 감시 루프 최대 0.50초 |
| `test_watcher_pool_saturated_by_stalled_cancels_is_bounded` | 종목 17개. 감시 작업자 16개를 `kt10003` 실제 지연(10초, 재전송 없음)으로 채움 | 정상 종목 취소가 60초(`query_failure_alert_s`) 안에 끝남. 막힌 16건은 1회씩만 전송되고 HALT. 감시 루프·heartbeat 정상 | 정상 종목 취소는 기한 후 11.74초(작업자 1개가 timeout 으로 풀린 뒤). 지연 10.00~10.01초 |
| `test_stalled_telegram_webhook_and_quotes_do_not_block_watcher_heartbeat_or_callers` | 텔레그램(`sendMessage`·`getUpdates`)·대체 웹훅·A 종목 시세를 실제 지연. A 는 재시작 대조 불일치 HALT, 감시견 상태 파일 없음 | 17초 관찰 구간 동안 모든 알림 호출(감시기·heartbeat 스레드)이 0.5초 안에 돌아옴(끝나지 않은 호출 포함). `sendMessage` 는 `v29-alerts` 스레드에서만 호출됨. B 취소 3초 미만. 감시 루프 간격 2초 미만, heartbeat 간격 7초 미만 | 텔레그램 지연 10.01초. B 취소는 기한 후 0.80초. 알림 적재 최대 0.006초. heartbeat 최대 5.0초, 감시 루프 최대 0.55초 |

### 3. 시험이 찾은 결함 (`816b8f9` 에서 재현, `8201399` 에서 수정)

- **D1. 감시 스레드 정지.** 다른 프로세스가 DB 쓰기 잠금을 busy timeout(10초) 2회보다 오래 잡으면 `v29-watcher` 스레드가 죽는다.
  - 경로: 감시기 주기의 쓰기(`watch_deadline_at`)가 `OperationalError` 로 실패한다. `CancelWatcher._run_loop` 의 except 에서 `self.log("warning")` 를 부르는데, 그 안의 `store.event` 쓰기도 실패한다. 이 예외가 루프 밖으로 나가 스레드가 끝난다.
  - 결과: 잠금이 풀린 뒤에도 기한이 지난 주문의 취소가 영영 나가지 않았다(시험: `watcher thread died`, `cancel not sent within 20s`).
- **D2. 알림 유실.** 잠금이 busy timeout 보다 길면 다른 스레드의 `runner.log(..., notify=True)` 가 `OperationalError` 를 호출자에게 던진다. 알림은 아웃박스에 들어가지 않고 사라진다(시험: `runner.log raised`, `alert ... was lost`).
- 수정(`8201399`, 3개 파일):
  - `runner.log`: 이벤트 행 기록을 최선 노력으로 바꿨다. 실패하면 파이썬 로그만 남기고 알림은 계속 낸다.
  - `AlertDispatcher`: 아웃박스 적재에 실패하면 메모리에 보관한다. DB 가 풀리면 `flush`·알림 스레드가 순서대로 적재한다. 보관 건수는 heartbeat `alerts.unpersisted_count` 로 내보낸다.
  - `dispatch` 는 예외 대신 False 를 돌려준다.
  - `CancelWatcher` 의 오류 기록은 `_safe_log` 로 감쌌다.
- 남는 성질(결함 아님): 잠금이 busy timeout 보다 길면 그동안 감시 루프·heartbeat 가 최대 약 20초까지 멈춘다. 모든 스레드가 프로세스 공용 `Store._lock` 과 SQLite 연결 하나를 같이 쓰기 때문이다. 잠금이 30초를 넘으면 감시견이 `PROCESS_HANG` 으로 잡는 것이 정상 경로다.

### 4. 결함 주입 결과

결함은 원본 파일을 고치지 않고 시험 프로세스 안에서만 함수를 바꿔 끼워 넣었다. 끝난 뒤 저장소에 남은 결함 코드는 없다(`git status` 깨끗함).

| 주입한 결함 | 대상 시험 | 결과 | 실패 사유 |
|---|---|---|---|
| SQLite busy timeout 10초 → 1초 | 6초 잠금 | **실패** | event row lost although lock was shorter than busy timeout |
| `runner.log` 이벤트 기록 보호 제거 + `_safe_log` 제거 | 24초 잠금·감시기 | **실패** | cancel not sent within 20s after long DB lock released |
| `_safe_log` 만 제거 | 24초 잠금·감시기 | 통과 | `runner.log` 보호만으로 충분하다. `_safe_log` 는 이중 방어다 |
| 아웃박스 실패 알림을 버림(메모리 보관 없음) | 24초 잠금·알림 | **실패** | alert raised during DB lock was lost |
| 메모리 보관 알림을 다시 적재하지 않음 | 24초 잠금·알림 | **실패** | alert raised during DB lock was lost |
| 수정 전 코드 `816b8f9` 그대로 | 24초 잠금·감시기 / 24초 잠금·알림 / 6초 잠금 | **실패 / 실패** / 통과 | D1 / D2 / 짧은 잠금에는 결함 없음 |
| 감시기가 시세 작업자 풀을 같이 씀 | 시세 풀 포화 | **실패** | watcher cancels delayed while quote pool saturated |
| 감시 작업자 16 → 1 | 감시 풀 포화 | **실패** | healthy symbol cancel starved beyond 60s |
| `enqueue_or_dispatch` → `dispatch` (동기 전송) | 네트워크 지연 | **실패** | alert path blocked caller threads (synchronous send regression) |
| `halt()` 가 호출 스레드에서 `tg.send` 직접 호출 | 네트워크 지연 | **실패** | sendMessage outside alert thread: `v29-watcher` |
| heartbeat 스레드가 `alerts.dispatch` 동기 호출 | 네트워크 지연 | **실패** | heartbeat 간격 17.03초 > 7초 |
| 주입 없음(대조군) | 네트워크 지연 | 통과 | |

처음 작성한 시험에서 주입 3건을 못 잡은 것을 찾아 시험을 강화했다. 위 표는 강화한 뒤의 결과다.
- 알림 유실 시험: 처음엔 12초 잠금이었다. 이 길이면 아웃박스 쓰기가 잠금 해제 뒤 성공해서 메모리 보관 경로를 지나지 않는다. 24초로 늘렸고, 해제 시점 보관 1건을 측정해 경로를 지났음을 확인했다.
- 네트워크 지연 시험: 준비 단계의 시작 알림 지연 기록 때문에 관찰 구간이 4.8초로 짧아져 있었다. 텔레그램 10초 + 웹훅 5초 + 2초 = 17초 고정 구간으로 바꿨다.
- 같은 시험: 아직 돌아오지 않은 알림 호출도 지연으로 센다.

### 5. 실행 명령과 전체 결과 (GCP, Python 3.10.12)

```bash
python3 -X utf8 -m unittest -v v29live.tests.test_item70_deadlock
# Ran 6 tests in 141.855s ... OK

python3 -X utf8 -m unittest discover -s v29live/tests -t .
# Ran 160 tests in 248.844s ... OK (skipped=1)   (기존 154 + 새 6)
```

### 6. 실행하지 못한 것

- 실제 키움(모의·실전) 서버 지연, 실제 텔레그램 서버 지연: 루프백 무응답 소켓으로만 확인했다. 실제 인터넷 경로의 TLS 핸드셰이크 지연, 부분 응답, DNS 지연은 시험하지 않았다.
- 텔레그램 롱폴링: `getUpdates` 는 운영 호출(`poll(0)`, timeout 10초) 그대로만 시험했다.
- 운영 DB 크기·디스크 fsync 지연(`synchronous=FULL` 에서 느린 디스크): 임시 디렉터리의 작은 DB 로만 돌렸다.
- 종목 17개 넘는 감시 풀 포화: 17개(작업자 16)에서만 측정했다. 작업자 상한 16을 넘는 종목 수에서는 막힌 작업 수만큼 timeout(10초) 단위로 대기가 늘어난다(설계상 상한, 운영 설정은 1종목).
- 감시견(`watchdog.py`)이 이번 DB 잠금·포화 상황을 `PROCESS_HANG`·`WATCHER_HANG` 으로 실제 감지하는지는 운영값 시험에 넣지 않았다. 단축값 시험(item 69)에만 있다.
- systemd 아래 실제 프로세스·재시작 상태의 교착 시험: 설치·시작이 금지라 하지 않았다.
- Windows: DB 잠금 시험은 POSIX 전용이라 건너뛴다(`skipIf os.name == "nt"`). Windows 에서는 실행하지 않았다.

## 격리 systemd 실측 준비·취소 기록 실패 주입 (2026-12-13, item 71 — 1/3단계)

1/3단계(구현)에서 한 것: 실측 **도구**와 실패 주입 **시험**. systemd 실측 실행은 2단계, 교차 검증은 3단계 워커가 한다.
이 단계에서는 유닛을 설치하지 않았다. 실전·모의 주문 0건, 실제 키움·텔레그램·외부 네트워크 호출 0건.

### 할 일 2 — 취소 기록 실패 주입 (`tests/test_item71_cancel_record.py`)

**드러난 문제 (bd78b60 에서 재현)**
- 잠금 중: 취소(kt10003) 응답 불명 → note 쓰기가 `OperationalError: database is locked`(busy timeout 10초 초과)로
  실패 → 예외가 `settle()` 밖으로 나가 HALT·알림 없음. '응답 불명' 사실은 메모리·DB 어디에도 남지 않는다.
- 다음 대조부터는 보통의 '취소 확인 대기'로 보여 `cancel_wait_timeout_s` 기한 만료 때에야 HALT.
- 프로세스가 기록 전에 죽고 재시작해도 같다: 재시작 뒤 첫 감시에서 HALT 없음
  (`AssertionError: '475050' not found in {} : HALT delayed to deadline after restart`).

**고친 것**
- `orders.cancel_pending` 열(이전 DB 는 시작 때 자동 추가, 기본 0). `claim_cancel()` 이 CANCELING 과 함께 1 로 쓰고,
  취소 응답이 정상·거부로 **확정되어 기록된 때만** 0 으로 바꾼다(`record_cancel_response`). 응답 불명·전송 전 종료·
  결과 기록 실패는 모두 1 로 남아 재시작 뒤에도 '취소 상태 불명' → 미체결 잔존 시 **첫 감시에서 즉시 HALT**.
  `mark_done()` 은 0 으로 되돌린다.
- `Broker.settle()`: 취소 응답을 먼저 메모리(`_cancel_resp`)에 두고 DB 에 기록한다. 기록이 실패해도 같은 호출에서
  응답을 알고 판단하며, 다음 호출에서 다시 기록한다. 이 호출의 부수 기록(조회 실패 횟수 등)은 첫 실패 뒤 건너뛰어
  busy timeout 이 쌓이지 않게 했다. 실패 로그는 DB 를 거치지 않는 파이썬 로거로만 남긴다.
- `Runner.halt()`: HALT 를 메모리(`_unpersisted_halts`)에 먼저 올려 신규 주문을 즉시 막고, 알림을 넣은 뒤 DB 에
  기록한다. 기록 실패 시 메모리 차단을 유지하고 `halt()`/`tick_quotes()`/`watch_orders()` 에서 다시 기록한다.
- 감시견 `CANCEL_UNCONFIRMED` 경보: `state='CANCELING' and cancel_pending=1` 인 주문이 취소 의도 뒤
  `max(30초, 키움 timeout×2)` 넘게 남으면 critical 경보(텔레그램, 안 되면 대체 웹훅). 매매 프로세스가 죽었거나
  DB 쓰기가 막혀 자기 알림을 못 내도 감시견이 DB 를 읽기만 해서 밖으로 알린다. 열이 없는 이전 DB 에서는 건너뛴다.
- 자동 재취소는 여전히 하지 않는다(정책 결정 2). 취소 불명이어도 실제로 취소·체결이 대조되면 HALT 없이 DONE.

**시험 결과** (`python3 -X utf8 -m unittest discover -s v29live/tests -t .` → 174개, OK, skipped=1)

| 시험 | 결과 |
|---|---|
| 실제 다른 프로세스 `BEGIN IMMEDIATE` 13초(운영 busy timeout 10초), 취소 응답 불명 | 같은 감시 주기에서 HALT(메모리 차단) **10.1초**(기록 실패 busy 1회), 감시 주기 13.1초. 기한(+120초) 시계 이동 없음. kt10003 1건. 잠금 해제 뒤 HALT DB 기록·"주문 중지" 알림 아웃박스 적재 |
| 같은 잠금, 취소 응답 정상 | HALT 없음, 잠금 해제 뒤 DONE·부분체결 2주 반영 1회, `cancel_pending=0`, kt10003 1건 |
| 취소 응답 불명·미체결 잔존 뒤 기록 전 종료 → 재시작 20초 뒤 | 첫 감시에서 HALT(사유 "취소 결과 미기록 …"), DB 기록, 알림. 이후 3분간 신규 주문 0·재취소 0, 주문은 CANCELING 유지 |
| 응답 불명이지만 실제로 취소됨 → 종료·재시작 | HALT 없이 DONE(0주), 재취소 0 |
| 부분체결 2주 뒤 취소 접수 → 종료·재시작 | DONE 2주, 엔진 반영 1회, 재취소 0 |
| 위 종료 상태에서 프로세스도 감시견만 살아 있음 | 감시견 `CANCEL_UNCONFIRMED` 를 대체 웹훅으로 전달 |
| 열 없는 이전 DB | 감시견 오류 없음, `Store` 이전 행 `cancel_pending=0` |
| 템플릿 확인 | `config.example.json`·`config.DEFAULTS` 의 `allow_real_without_fallback_webhook` = false, `alert_fallback_webhook` = "" |

**바뀐 기존 시험 1건**: `test_cancel_watcher.test_kill_after_cancel_intent_before_post_never_recancels_and_halts`
는 '취소 의도 기록 뒤 전송 전 종료' 재시작 뒤 기한까지 WAIT 하고 기한에 HALT 하는 것을 기대했다. 이제는 첫 감시에서
즉시 HALT(재취소 0 은 그대로). 정책 결정 2의 "HALT + 즉시 알림"과 맞춘 것이다.

**남은 한계**
- DB 잠금이 길면 매매 프로세스 쪽 알림은 아웃박스 기록을 기다린다(item 70 설계: 메모리 보관 후 잠금 해제 때 기록·전송).
  잠금 중 사람에게 닿는 경로는 감시견 `CANCEL_UNCONFIRMED`(DB 읽기만 함)다.
- 취소 응답이 정상이었는데 '정상' 기록 전에 프로세스가 죽고, 재시작 때 주문이 아직 미체결로 보이면(키움 반영 지연)
  보수적으로 HALT 한다(오탐 가능, 사람 확인).
- 감시 시작 때(`last_watch_at` 쓰기) DB 가 잠겨 있으면 그 주기는 예외로 끝난다(이전과 같음, 아무것도 보내지 않음).
  → item 72 에서 고침(아래 item 72 절).

### 할 일 1 — 격리 systemd 실측 도구 (`v29live/systemd_lab/`)

`lab.py` 와 시험 전용 사용자 유닛 템플릿 5개(`v29-item71-test-*`). 자세한 절차·격리 원칙·운영 유닛과 다른 점은
`systemd_lab/README.md`.

| 확인 | 결과 |
|---|---|
| `lab.py check` (설치 없음) | systemd 249, 사용자 매니저 running, 남은 시험 유닛·임시 폴더 없음 |
| `lab.py selftest` (systemd 없이 같은 사슬) | 수신기 기동, dead-man ping, 수신 시험 코드 전송·확인(자동), PROCESS_DOWN 0.6초, CANCEL_UNCONFIRMED 1.0초, dead-man 경보 4.2초(판정 4초), `--notify-unit-failure` 웹훅 수신, 임시 폴더 삭제 — PASS |
| `tests/test_item71_lab.py` | 임시 경로·loopback·텔레그램/키 비움 확인, 실전 같은 경로·외부 웹훅·키 설정이면 거부, 시험 접두사 아닌 유닛 이름이면 `systemctl` 호출 전에 거부, `run` 은 `--confirm` 없이 거부, `cleanup` 은 접두사 파일만 지움 |

**아직 안 한 것 (2단계)**: `lab.py run --confirm v29-item71-test` 실제 설치·실측. Type=notify READY, SIGKILL 재시작,
WatchdogSec 강제 종료, OnFailure(자동 재시작 실패·단독 실패), dead-man 경보, 대체 웹훅 수신 사람 확인은 그때 잰다.
실제 키움 주문 수명주기는 모의 자격증명이 없어 이번에도 미검증이다.

## 격리 systemd 실측 (2026-12-13, item 71 — 2/3단계)

`lab.py check` → `selftest` → `run --confirm v29-item71-test --receipt auto` 를 GCP 서버(Ubuntu 22.04, systemd 249,
Python 3.10.12)의 **사용자 매니저**에서 실행했다. 설치한 것은 `v29-item71-test-*` 사용자 유닛 5개와 `/tmp` 임시 폴더뿐이다.
실전 유닛·설정·DB·계좌·키 접근 0건, 주문 0건, 외부 네트워크 0건(웹훅·dead-man 은 127.0.0.1 가짜 수신기).

### 실행 전 검토 (lab.py)
- 설치·삭제 대상: `~/.config/systemd/user/v29-item71-test-*` 와 `/tmp/v29-item71-test-lab-*` 만. `sctl()` 이 접두사가 아닌
  유닛 이름을 `systemctl` 호출 전에 거부한다.
- 매매 프로세스는 가짜(`trader-stub`: 락·heartbeat 만). 감시견은 실제 `v29live.watchdog` 를 임시 설정(mode=dryrun,
  텔레그램·키 파일 비움, 웹훅·ping 은 loopback)으로 돌린다. 감시견 코드는 `systemctl` 을 부르지 않는다.
- 임시 DB 는 lab 폴더 안 `Store` 로 새로 만든다. `validate_lab()` 이 실전 경로·외부 웹훅·키 설정이면 중단한다.

### 실측값 (단위 초. 범위는 5회 실행, ExecStopPost·정상 stop 무알림 단계는 수정 뒤 2회)

| 단계 | 결과 | 값 |
|---|---|---|
| 유닛 5개 설치 + daemon-reload | OK | 0.14 |
| 감시견 `Type=notify` READY=1 (`systemctl start` 반환까지) | OK | 0.14–0.16 |
| 첫 dead-man ping 수신 | OK | < 0.01 (시작 직후) |
| 대체 웹훅 수신 시험(RECEIPT_TEST) 수신 | OK | < 0.01 |
| 수신 코드 확인 | **AUTO** (프로그램이 수신 기록에서 코드를 읽어 `--fallback-confirm`) | 사람 확인은 **미실행** |
| 가짜 매매 SIGKILL → PROCESS_DOWN 대체 웹훅 | OK | 0.80 |
| 가짜 매매 Restart=on-failure 재시작 (새 pid, NRestarts +1) | OK | 2.33–2.54 (RestartSec=3 포함) |
| PROCESS_RESTARTED 대체 웹훅 | OK | 0.60–0.80 (재시작 감지 뒤) |
| 임시 DB 취소 결과 미기록 주문 → CANCEL_UNCONFIRMED | OK | 1.00 |
| 감시견 SIGSTOP → `Watchdog timeout (limit 6s)` → SIGABRT → `Result=watchdog` | OK | Result=watchdog 관측 5.9–6.03 |
| 위 강제 종료 → Restart=always 재시작 (새 pid) | OK | 9.72–9.88 (6 + 코어 처리 약 1.7 + RestartSec 2) |
| 감시견 멈춘 동안 DEADMAN_ALARM (판정 5초) | OK | 5.21–5.26 |
| 재시작 뒤 DEADMAN_RESUMED | OK | 재시작 직후 |
| **ExecStopPost** `UNIT_STOPPED_ABNORMAL result=watchdog` | OK | 7.66–7.74 |
| 감시견 SIGKILL → Restart=always 재시작 | OK | 2.31 |
| **ExecStopPost** `UNIT_STOPPED_ABNORMAL result=signal` | OK | 0.11–0.15 |
| 감시견 정상 stop → DEADMAN_ALARM | OK | 4.23–5.24 |
| 감시견 정상 stop 에서 ExecStopPost 알림 없음 | OK | — |
| 곧바로 실패하는 유닛 → OnFailure → `alert@` → `--notify-unit-failure` → 대체 웹훅 | OK | 0.20–0.40 |
| 가짜 매매 SIGTERM → PROCESS_STOPPED, PROCESS_DOWN 없음 | OK | 0.40–0.81 |
| OnFailure: 자동 재시작 실패(매매 SIGKILL / 감시견 WatchdogSec / 감시견 SIGKILL) | **불리지 않음** (관측값, 5회 모두) | — |
| 정리 | clean | 아래 |

저널(사용자 매니저)로 WatchdogSec 경로를 따로 확인했다: `Sent signal SIGSTOP` → 5.85초 뒤 `Watchdog timeout (limit 6s)!` →
`Killing process … with signal SIGABRT` → `Failed with result 'watchdog'` → `Scheduled restart job, restart counter is at 1`.
같은 구간에 `Triggering OnFailure=` 는 failer 유닛에서만 나왔다.

### 실측이 찾은 결함과 수정

1. **감시견 자신의 중단이 알림 없이 지나감 (설계 결함)**. `run_forever` 설명과 운영 유닛 주석은 "WatchdogSec 초과 →
   재시작 → OnFailure 가 알림"을 전제로 했다. 실측(systemd 249)에서는 `Restart=always` 로 자동 재시작되면 유닛이
   failed 를 거치지 않아 OnFailure 가 불리지 않았다. 운영값(WatchdogSec=60, RestartSec=10)이면 약 70초 동안 매매 감시가
   없어도, 보통 수 분 단위인 외부 dead-man 판정에 걸리지 않아 아무도 모른다. 실측에서 감시견 SIGKILL 은 2.3초 만에
   재시작돼 dead-man(5초)도 울리지 않았다.
   - 수정: `watchdog.py --notify-unit-stop UNIT` (`unit_stop_event()`): `SERVICE_RESULT` 가 success 가 아니면
     `UNIT_STOPPED_ABNORMAL` 을 텔레그램(가능하면)·대체 웹훅으로 보낸다. `SERVICE_RESULT` 가 없으면 판정 불가로 보고 알린다.
   - 운영 감시견 유닛과 시험 유닛에 `ExecStopPost=-… --notify-unit-stop %n` (자동 재시작 때도 매번 실행, `-` 로 알림
     실패가 유닛 결과를 바꾸지 않게). 매매 유닛의 자동 재시작은 감시견 PROCESS_DOWN/RESTARTED 가 알리므로 그대로 뒀다.
   - `alert@` 유닛·`DEPLOY_CHECKLIST.md` D6·`run_forever` 설명을 실측 결과로 고쳤다.
2. **측정 결함: WatchdogSec 단계의 `Result`**. 첫 실행은 재시작이 끝난 뒤 `Result` 를 읽어 `success` 로 기록했고, 통과 조건이
   '새 pid' 뿐이었다. 재시작 대기 동안 `Result` 를 0.1초 간격으로 관측해 `watchdog` 이 보여야 통과하도록 강화했다.
3. **정리 누락 2건**. (a) apport 가 SIGABRT 코어로 `/var/crash/_usr_bin_python3.10.<uid>.crash` 를 남겼다(감시견 임시 설정 경로가
   든 명령줄, 첫 실행에서 발견해 지움). `cleanup` 이 내 uid 소유이고 `ProcCmdline` 에 시험 임시 폴더 접두사가 든 보고서만
   지우고, `check` 는 남아 있으면 실패한다. (b) `alert@` 인스턴스가 만든 `app-v29\x2ditem71\x2dtest\x2dalert.slice` 가 active 로
   남았다. `cleanup` 이 서비스 정지 뒤 이 이름만 멈추고(접두사 외 유일한 허용 이름), 남은 유닛 검사에 포함했다.

수정 뒤 `check` → `selftest`(새 `notify_unit_stop_watchdog`/`_success` 포함) → `run` 2회 모두 PASS(필수 단계 실패 0건).

### 시험

`python3 -X utf8 -m unittest discover -s v29live/tests -t .` → **180개 OK** (skipped=1). 새 시험(`test_item71_lab.py`):
`unit_stop_event` 판정, `--notify-unit-stop` CLI(success 면 전송 0건, watchdog 이면 1건), 운영 감시견 유닛의 `ExecStopPost=-…`
한 줄, 시험 유닛 렌더링 결과의 ExecStopPost, 슬라이스 외 다른 슬라이스·유닛 거부, 크래시 보고서 정리 대상 한정(다른 경로·
다른 uid 제외). 기존 `cleanup` 시험은 `/var/crash` 를 읽지 않게 격리했다.

### 정리 확인 (lab.py 와 별개로 직접 확인)
매 실행 뒤 `cleanup.ok` 가 clean 이었고, 마지막 실행 뒤 직접 확인한 결과: 사용자 유닛 폴더의 `*item71*` 파일 0,
`systemctl --user list-units --all '*item71*'` 0(슬라이스 포함), `list-unit-files` 0, failed 사용자 유닛 0,
`/tmp/v29-item71*` 0, `/var/crash` 0, 관련 프로세스(`v29live.watchdog`·`lab.py`) 0, python 리슨 포트 0.
기존 사용자 유닛 `claude-rc.service` 는 시작 전과 같이 inactive. 결과 폴더(`~/v29-item71-lab-results/<시각>/`,
results.json·summary.md·received.jsonl)는 남겼고 저장소에는 넣지 않았다.

### 실행하지 않은 것
- **사람 수신 확인**: 수신 코드는 프로그램이 읽었다(`--receipt auto`). 사람이 수신 기록을 직접 보고 코드를 입력하는 절차는
  미실행. 실제 외부 웹훅·텔레그램 수신도 미실행(이 도구는 loopback 만 쓴다).
- **시스템 매니저(`/etc/systemd/system`)**: 사용자 매니저로만 쟀다. OnFailure·ExecStopPost·WatchdogSec 가 시스템 유닛에서도
  같은지는 미측정(같은 systemd 249 코드). 운영 유닛의 `User=`·`ProtectSystem=`·`PrivateTmp=` 아래에서 `--notify-unit-stop` 이
  설정을 읽고 웹훅을 보내는지도 미측정.
- **운영 시간값**: WatchdogSec=6·RestartSec=2·dead-man 5초로 줄여 쟀다. 운영값(60·10·외부 서비스 수 분)은 미측정.
- 서버 전원 차단·재부팅(dead-man 의 본래 대상)은 금지라 감시견 stop 으로 흉내 냈다.
- 실제 키움 주문 수명주기: 모의 자격증명이 없어 미검증.

## DB 장애 외부 경보·감시 시작 잠금·이전 버전 CANCELING 행 (2026-12-13, item 72 — 1/3단계 구현)

기준 커밋 `3096dc7`, 구현 커밋 `4177a28`. 시험 보강(2단계)·교차 검증(3단계)은 다른 워커가 한다.
실전·모의 주문 0건, 실제 키움·텔레그램·외부 네트워크 0건(가짜 키움·임시 SQLite·메모리 전송만).
systemd 유닛 설치·서버 적용·실전 설정/DB 접근 없음.

### 3096dc7 에서 재현한 결함 (기준 트리 사본에서 실행)
- 감시 시작 기록(`last_watch_at`) 실패: `Broker.settle()` 이 `sqlite3.OperationalError: database is locked` 를 밖으로 던짐
  → 그 감시 주기에서 HALT·알림 없음 (item 71 에 적은 남은 한계).
- 손상 DB: 감시견 `check_once()` 가 `sqlite3.DatabaseError: file is not a database` 로 끝남 → 경보 없음, `run_forever` 는
  WATCHDOG=1 을 보내지 않아 systemd 재시작이 반복될 뿐 DB 장애는 알리지 않음.
- 그 밖에 코드 읽기로 확인: 감시견이 DB 를 못 읽으면 `CANCEL_UNCONFIRMED` 등 DB 에서 오던 경보가 '사라진' 것으로 보여
  같은 프로세스가 RUNNING 이면 `RECOVERED:` 를 낼 수 있었다. 권한 오류 등 잠금이 아닌 읽기 오류는 `db_error` 로만 남고 경보가 없었다.
  WAL 에서는 다른 프로세스의 쓰기 잠금이 감시견 읽기를 막지 않으므로, 쓰기 잠금이 길어도 감시견은 알 수 없었다.

### 고친 것 (`4177a28`)
1. 매매 프로세스 DB 상태를 밖으로: `Store` 가 연결을 감싸 읽기·쓰기 실패를 메모리(`DbHealth`)에 남긴다. 쓰기 성공만 쓰기 실패를
   지운다(읽기·rollback 은 못 지움). heartbeat(파일)에 `db` 로 싣는다. heartbeat 와 알림 스냅샷은 Store 잠금을 0.5초까지만
   기다리고, 못 잡으면 마지막 값과 메모리 HALT 를 싣는다(`store_busy`).
2. 감시견 `DB_UNAVAILABLE`(critical): (a) 감시견 읽기가 `risk.db_unavailable_alert_s`(기본 30초) 넘게 잠김, (b) 잠금이 아닌 읽기 오류
   (손상·권한)는 바로, (c) 한 번 읽었던 DB 파일이 없어짐, (d) 신선한 heartbeat 가 DB 쓰기·읽기 실패를 30초 넘게 보고.
   메시지에 마지막 정상 읽기의 미정리 주문·취소 결과 미확정·HALT 를 넣는다. `_inspect_db` 는 모든 sqlite 오류·JSON 손상을 잡고,
   이전 버전 DB 에 없는 `kv`/`alerts` 표는 건너뛴다.
3. DB 를 못 읽는 동안 DB 에서 오던 경보는 유지한다(`RECOVERED:`/`CLEARED:`/재가동 메시지의 '경보 해제' 없음).
4. 감시 시작 잠금: `settle()` 은 DB 오류로 예외를 내지 않는다. 시작 기록 실패는 부수 기록으로 넘기고 대조를 계속한다. 취소 의도
   기록 실패(또는 같은 호출에서 이미 쓰기 실패)면 취소를 보내지 않고 WAIT(기한이면 HALT). 정리(DONE) 기록 실패는 WAIT 후 재시도.
   그 밖의 DB 오류는 `_settle_db_error` 가 메모리·DB 의 '취소 상태 불명' 또는 기한 초과면 HALT, 아니면 WAIT. 재취소 없음.
   감시기의 기한 저장도 실패해도 계속한다.
5. 이전 버전 CANCELING 행: `python3 -m v29live.legacy_check copy|report` (읽기 전용·immutable, 원본 옆 `-wal`/`-shm` 이 있으면 거부,
   사본 덮어쓰기 거부, DB 를 고치는 기능 없음)와 `DEPLOY_CHECKLIST.md` C5 절차. 자동 수정 없음.

### 새 시험 `tests/test_item72_db_outage.py` (25건)
| 묶음 | 확인 |
|---|---|
| 감시 시작 기록 실패 | 취소 결과 미기록 + 시작 기록 실패 → HALT, 재취소 0. DB 읽기도 실패하면 메모리 응답으로 판정(불명 → HALT, 모름 → WAIT). 기한 초과 + DB 오류 → HALT |
| 운영 busy timeout(10초) 잠금 | 재시작 뒤 감시 시작 때 잠금 13초 → 같은 주기에서 메모리 HALT(주기 13.1초), 해제 뒤 DB 기록·신규 주문 0·재취소 0. 취소 시각이 지난 ACCEPTED 를 잠금 11초 동안 감시 → 취소 0·HALT 0·예외 0, 해제 뒤 취소 1회 |
| 감시견 경보 | 매매 프로세스 쓰기 실패(실제 다른 프로세스 잠금) 31초 → `DB_UNAVAILABLE` 대체 웹훅 전달(감시견 읽기는 성공), 해제 뒤 2회 관측으로 `RECOVERED:DB_UNAVAILABLE`. 배타 잠금으로 읽기 불가 33초 → `DB_UNAVAILABLE`(취소 결과 미확정 1건 포함), 그동안 `CANCEL_UNCONFIRMED` 유지·`RECOVERED`/`CLEARED` 0. 30초 미만 잠금 → 경보 없음. 손상 DB → 바로 경보, `run_forever` 2주기 WATCHDOG=1 2회. 권한 000 → 바로 경보(root 면 건너뜀). 읽던 DB 가 없어짐 → 경보, 처음부터 없음 → 경보 없음 |
| 재시작 중 긴 쓰기 잠금 | 잠금 14초 동안 재시작 → 시작 실패(`OperationalError`), 신규 주문 0·재취소 0, 그동안 감시견 `PROCESS_DOWN`·`CANCEL_UNCONFIRMED` 전달. 해제 뒤 재시작 → 첫 감시 HALT, 신규 주문 0, 취소 1회 유지 |
| heartbeat·DbHealth | Store 잠금을 다른 스레드가 쥐어도 heartbeat 3초 안(`store_busy`, 메모리 HALT 포함). 문 종류 분류(쓰기 실패·rollback·읽기·begin immediate). 설정 기본값 30 |
| legacy_check | 열 없는 이전 DB 의 CANCELING → `LEGACY_NO_COLUMN`, 원본·사본 해시 불변, 원본 옆 파일 생성 0. 마이그레이션 뒤 0/1 구분. `-wal` 있으면 거부(종료 코드 2), 미정리 없음 → 0 |

바뀐 기존 시험: 없음. 이전 `test_item71_cancel_record.test_legacy_db_without_column_does_not_break_watchdog` 은 `rep["db"]` 에
`db_error` 키가 없어 항상 통과하던 확인이었다. 이번에 키를 내보내자 `no such table: kv` 가 드러났고, 감시견이 없는 표를 건너뛰게 고쳤다
(시험은 그대로).

### 남은 한계
- 다른 연결이 열려 있는 WAL DB 에서는 `locking_mode=EXCLUSIVE` 를 잡을 수 없어, '읽기 불가' 시험은 매매 프로세스의 DB 연결을 닫고
  살아 있다고 가정(락·heartbeat 파일)한 상태로 했다. 실제 운영에서 읽기까지 막히는 경우(배타 잠금 모드·손상·권한)는 드물다.
- 쓰기 잠금이 이어지는 동안 재시작하면 `Runner.start()` 가 `OperationalError` 로 끝난다(주문 0, systemd 가 재시작 반복). 그동안의
  경보는 감시견 `PROCESS_DOWN`·`CANCEL_UNCONFIRMED` 와(잠금 시간이 기준을 넘으면) 실패한 시작이 남긴 heartbeat 가 아니라 감시견
  읽기 기준이다. 시작 실패 자체를 별도 사건으로 내지는 않는다.
- 매매 프로세스가 보고하는 쓰기 실패는 실패한 쓰기가 있어야 생긴다. 쓰기를 시도하지 않는 동안(미정리 주문 없음·장외)에는 잠금이 길어도
  `DB_UNAVAILABLE` 이 나가지 않는다.
- 이전 버전 CANCELING 행은 여전히 즉시 경보 대상이 아니다(설계상, C5 절차로 사람이 대조).

## DB 장애 대조 시험 보강 (2026-12-13, item 72 — 2/3단계)

기준: 구현 커밋 `4177a28`(+ 기록 `dfdb8fd`). 보강 커밋 `cef946c`. 교차 검증(3단계)은 다른 워커가 한다.
실전·모의 주문 0건, 실제 키움·텔레그램·외부 네트워크 0건(가짜 키움·임시 SQLite·메모리 전송만). systemd 설치·서버 적용·
실전 설정/DB 접근·부하 시험 없음.

### item 71 `t_halt < 12.0` 실패 원인 (확인함)
- SQLite 기본 busy 처리기는 실제 경과 시간이 아니라 자기가 요청한 sleep 합계로 busy timeout 을 센다. 대기 프로세스가
  CPU 를 못 받아 sleep 이 늦게 깨면 10초 busy timeout 이 벽시계로 더 길어진다.
- 독립 실험(임시 DB, SQLite 3.37.2): 잠금 13초 + busy 10초 → 10.02초에 `locked`. 대기 프로세스를 4초 SIGSTOP 하면 → 13.00초에
  **쓰기 성공**(잠금이 먼저 풀림). 잠금 20초 + 4초 정지 → 13.97초에 `locked`.
- 그래서 병렬 실행에서 13초 고정 잠금이 먼저 풀리고 취소 결과 기록이 늦게 성공했다(13.07초). 시험이 보려던 '기록 실패'가
  일어나지 않은 것이다(제품 결함 아님, 시험 시나리오가 부하에 따라 바뀜).
- 재현: 시험 프로세스를 처음 20초 동안 2초마다 1초씩 SIGSTOP/SIGCONT(부하 없음, 시험 프로세스만 정지).
  `dfdb8fd` 의 시험 → `AssertionError: 13.099... not less than 12.0` FAIL. `cef946c` 의 시험 → OK(잠금 유지 중 HALT, 17.4초).
  같은 방법으로 1단계 시험 `test_accepted_past_cancel_time_defers_cancel_under_lock_then_cancels_once_prod_timeout`(11초 고정 잠금)도
  `dfdb8fd` 에서 `1 != 0 : cancel sent without a recorded cancel intent` FAIL(취소 의도 기록이 늦게 성공해 정상 취소된 것),
  `cef946c` 에서 OK.
- 고친 것: `HeldDbLocker`(시험이 풀 때까지 잠금 유지, 안전 상한 60초). item 71 시험은 벽시계 한도 대신 'HALT 가 잠금 유지 중에
  났고 취소 결과 기록이 실제로 실패(DbHealth write_fail_count ≥ 1)'를 단정한다. HALT 를 본 직후 잠금을 풀어 나머지 기록은
  이전과 같이 해제 뒤에 이뤄진다. 1단계 시험 중 잠금 실패가 전제인 4건(감시 시작 13초·취소 시각 11초·쓰기 실패 14초·재시작 14초)도
  `HeldDbLocker` 로 바꿨다. 감시 시작 시험은 같은 방식(잠금 유지 중 HALT·감시 시작 기록 실패)을 추가로 단정한다.

### 구현 한계 2건 수정 (`cef946c`)
1. 쓰기 잠금 중 재시작 실패: `Runner.start()` 가 `sqlite3.Error` 로 끝나면 다시 던지기 전에 heartbeat 에 `phase=start_failed`,
   `start_error`, DbHealth 를 남긴다. 감시견은 프로세스가 없고 마지막 heartbeat 가 `start_failed` 이면 바로 `DB_UNAVAILABLE`
   ("시작 중 DB 오류로 종료")을 낸다. 재시도마다 실패 지속은 busy timeout 정도라 30초 기준으로는 나가지 않기 때문이다.
   새 프로세스가 락을 잡으면 이전 기록은 쓰지 않는다.
2. 쓰기를 시도하지 않는 동안의 긴 쓰기 잠금: heartbeat 주기(`heartbeat_once`)마다 `Store.probe_write()` 가 `BEGIN IMMEDIATE`→
   `ROLLBACK`(데이터 변경 없음)을 busy timeout 0.2초로 해 보고 10초로 되돌린다. Store 잠금을 0.5초 안에 못 잡거나 트랜잭션 중이면
   건너뛴다. 결과는 DbHealth 의 별도 종류 `probe` 로 남고 감시견은 같은 30초 기준을 쓴다. 확인 성공은 `probe` 실패만 지운다
   (잠금은 잡히지만 실제 쓰기가 디스크·I/O 로 실패하는 경우를 가리지 않게). 실제 쓰기 성공은 둘 다 지운다.
   `DEPLOY_CHECKLIST.md` E5 에 반영.

### 새 시험 `tests/test_item72_hardening.py` (13건)
| 묶음 | 확인 |
|---|---|
| 재시작 실패 | 취소 미확정 주문이 있는 DB 를 다른 프로세스가 잠근 채 재시작 → `OperationalError`, heartbeat `start_failed`·`write_fail_since`, 감시견 읽기는 됨(WAL)인데 `DB_UNAVAILABLE`("시작 중 DB 오류") 대체 웹훅 전달 + `PROCESS_DOWN`·`CANCEL_UNCONFIRMED`. 신규 주문 0·재취소 0. 해제 뒤 재시작 → 첫 감시 HALT, `DB_UNAVAILABLE` 해소, `CANCEL_UNCONFIRMED` 유지·`RECOVERED`/`CLEARED` 0, 차단 유지. 새 프로세스가 락을 잡으면 이전 `start_failed` 로 경보하지 않음 |
| 쓰기 없는 동안의 잠금 | 미정리 주문 0, 실제 쓰기 0인 상태에서 잠금 33초 → probe 로 `DB_UNAVAILABLE`("쓰기 잠금 확인"), heartbeat 5주기가 8초 안. 해제 뒤 `RECOVERED:DB_UNAVAILABLE`. 22초 잠금 → 경보·복구 알림 0 |
| probe 성질 | 확인 성공이 실제 쓰기 실패를 지우지 않음(DbHealth·실제 Store), 실제 쓰기 성공은 둘 다 지움. 성공·실패 뒤 `busy_timeout`=10000, 열린 트랜잭션 없음, 실패는 2초 안·`write_fail_count` 0. Store 잠금을 다른 스레드가 쥐면 건너뜀(heartbeat 3초 안, `store_busy`) |
| 일시 실패 오탐 | 쓰기 실패 1회 뒤 29초까지 보고하고 성공 → 경보·복구 알림 0 |
| 잘못된 RECOVERED | 손상 DB(33초) 동안 `CANCEL_UNCONFIRMED` 유지, 원본 복원 뒤 `CANCEL_UNCONFIRMED` 다시 관측·`RECOVERED`/`CLEARED` 0, `RECOVERED:DB_UNAVAILABLE` 은 나감. 권한 000 상태에서 새 pid 재가동 → `PROCESS_RESTARTED` 에 '경보 해제' 없음, 경보 유지(root 면 건너뜀). 매매 프로세스 보고 `DB_UNAVAILABLE` 뒤 heartbeat 정지(멈춤)·프로세스 중단 → 경보 유지, `RECOVERED`/`CLEARED:DB_UNAVAILABLE` 0 |
| 중복·늦은 주문 | 첫 봉 주문 기록이 잠금으로 실패 → 잠금 유지 중 HALT, 주문 0, 이후 3봉 주문 0·취소 0. SENDING 기록 뒤 전송 기록(`submitted_at`) 직전 잠금 → 잠금 유지 중 HALT, 주문 0, 이후 4봉 동안 늦은 전송 0 |

바뀐 기존 시험: `test_item71_cancel_record`(`HeldDbLocker` 추가, 위 시험 1건의 단정 교체), `test_item72_db_outage`(잠금 4건 교체,
감시 시작 시험 단정 추가). 그 밖의 시험은 그대로.

### 결함 주입 (`cef946c` 위에서 한 번에 하나씩 바꾸고 해당 시험만 실행, 매번 `git checkout` 으로 되돌림, 끝에 작업 트리 깨끗함)
| 주입 | 결과 |
|---|---|
| F1 시작 실패 때 heartbeat 를 쓰지 않음 | 재시작 실패 시험 FAIL |
| F2 감시견이 `start_failed` heartbeat 무시 | 재시작 실패 묶음 2건 FAIL |
| F2b 실행 중에도 `start_failed` heartbeat 사용 | '새 프로세스가 락을 잡으면' 시험 FAIL |
| F3 heartbeat 주기에서 probe 제거 | 쓰기 없는 동안의 잠금 시험 FAIL |
| F4 probe busy timeout 을 줄이지 않음 | probe busy timeout 시험 FAIL |
| F5 probe 성공이 쓰기 실패도 지움 | probe 가림 시험 FAIL |
| F6 probe 뒤 busy timeout 을 되돌리지 않음 | probe busy timeout 시험 FAIL |
| F7 DB 읽기 불가여도 경보 해제(`_clear_decision` keep 제거) | 잘못된 RECOVERED 2건 FAIL |
| F7b 재가동 알림의 '경보 해제' 목록 비우기 제거 | 재시작 중 읽기 불가 시험 FAIL |
| F8 `db_unavailable_alert_s` 0 | 일시 실패 시험·22초 잠금 시험 FAIL |
| F9 `DB_UNAVAILABLE` 은 사라지면 항상 recover | 보고 끊김 시험 FAIL |
| F10 전송 기록(`mark_submitting`) 실패해도 전송 | 전송 직전 잠금 시험 FAIL |
| F11 취소 응답 불명 메모리 기록을 잃음(item 71 결함) | 바꾼 item 71 시험 FAIL |
| F12 감시 시작 기록만 부수 기록에서 빼기 | 감시 시작 시험 **통과**(바깥 `settle()` 의 DB 오류 처리가 같은 HALT 를 냄: 동작은 안전) |
| F12b F12 + `settle()` 의 DB 오류 처리 제거(3096dc7 동작) | `TestWatchStartWriteFailure` 4건 ERROR |

### 남은 한계 (이 단계)
- 감시견 읽기 잠금 시험은 1단계와 같이 매매 프로세스 연결을 닫고 했다(WAL 에서 `locking_mode=EXCLUSIVE` 제약).
- probe 는 heartbeat 스레드가 Store 잠금을 0.5초 안에 잡을 때만 돈다. 다른 스레드가 busy timeout 을 기다리며 Store 잠금을 계속
  쥐는 동안에는 probe 대신 그 스레드의 실제 쓰기 실패(`write`)가 신호다.
- `start_failed` 는 `sqlite3.Error` 만 다룬다. `Runner.__init__`(Store 열기) 단계의 손상·권한 오류는 heartbeat 를 쓰기 전이라
  감시견 자신의 읽기 오류(바로 경보)로만 드러난다.
- 시간 측정 출력은 참고값이다. 부하에서 busy 대기가 길어지는 것은 위 재현대로 SQLite 동작이며 시험 단정에서 뺐다.

## item 72 — 전체 실행 기록

이 절의 값만 해당 커밋의 전체 실행 결과다. 위 절들의 건수는 그 절의 커밋 기준이다.

### 구현 커밋 `4177a28` (1/3단계, GCP 서버, Python 3.10.12, 작업 트리 깨끗함 `git status --porcelain` 0줄)

```bash
python3 -X utf8 -m unittest discover -s v29live/tests -t .
# Ran 207 tests in 345.483s
# OK (skipped=1)
# real 5m45.742s
```
- 건너뛴 1건: `test_engine_repro.RealDataRepro.test_475050_fills_byte_identical` (`V29_REPRO_CSV` 미설정).
- 실패 0, 오류 0. 기준 `3096dc7` 의 시험 182건 + 새 25건 = 207건.
- 같은 실행의 측정 출력: `[item71] lock 13s, busy timeout 10s: cancel->HALT(memory block) 10.1s, watch cycle 13.1s`,
  `[item72] lock at watch start (13s, busy 10s): watch cycle 13.1s, HALT in memory`.
- 참고(최종 아님): 이 커밋 전 작업 중 실행에서 item 70 시험 4건이 실패했다(시험 대역이 DB 없이 heartbeat 만 쓰는데 'DB 없음'을
  장애로 본 탓). '한 번 읽었던 DB 가 없어짐'만 장애로 보게 고친 뒤 위 실행에서 통과. 또 다른 시험 실행과 겹쳐 돌린 기준 실행에서
  item 71 의 시간 단정(`t_halt < 12.0`, 실측 13.07)이 1회 실패했고, 단독·위 실행에서는 10.1초로 통과했다(부하 의존 시간 단정).

### 시험 보강 커밋 `cef946c` (2/3단계, GCP 서버, Python 3.10.12, 작업 트리 깨끗함 `git status --porcelain` 0줄, 다른 시험 실행과 겹치지 않게 단독)

```bash
time python3 -X utf8 -m unittest discover -s v29live/tests -t .
# Ran 220 tests in 365.099s
# OK (skipped=1)
# real 6m5.369s
```
- 건너뛴 1건: `test_engine_repro.RealDataRepro.test_475050_fills_byte_identical` (`V29_REPRO_CSV` 미설정, `-v` 재실행으로 확인).
- 실패 0, 오류 0. `4177a28` 의 207건 + 새 13건 = 220건.
- 같은 실행의 측정 출력: `[item71] lock held until released, busy timeout 10s: cancel->HALT(memory block) 10.1s, watch cycle 10.1s`,
  `[item72] lock at watch start (held until HALT, busy 10s): watch cycle 10.1s, HALT in memory`.

### 미실행 (이 단계까지)
- 3단계 교차 검증 뒤의 최종 커밋 전체 실행: 아래 「교차 검증 최종 커밋 `63d14a9`」에 기록.
- Windows 실행, 실제 systemd 아래 DB 잠금 시험, 운영 크기 DB, 실제 외부 채널 사람 수신 확인, 실제 키움 주문 수명주기: **미검증**.

### 교차 검증 최종 커밋 `63d14a9` (3/3단계, GCP 서버, Python 3.10.12, 작업 트리 깨끗함 `git status --porcelain` 0줄, 다른 시험 실행과 겹치지 않게 단독)

```bash
time python3 -X utf8 -m unittest discover -s v29live/tests -t . -v
# Ran 221 tests in 368.216s
# OK (skipped=1)
# real 6m8.883s
```
- 건너뛴 1건: `test_engine_repro.RealDataRepro.test_475050_fills_byte_identical` (`V29_REPRO_CSV` 미설정).
- 실패 0, 오류 0. `cef946c` 의 220건 + 새 1건(`test_item72_crosscheck`) = 221건.
- 같은 실행의 측정 출력: `[item71] lock held until released, busy timeout 10s: cancel->HALT(memory block) 10.1s, watch cycle 10.1s`,
  `[item72] lock at watch start (held until HALT, busy 10s): watch cycle 10.1s, HALT in memory`.
- 이 기록을 담은 문서 커밋은 `63d14a9` 위에 VERIFY.md 만 바꾼다(코드·시험 변경 없음).

3단계에서 한 일 (이전 단계 보고는 믿지 않고 직접 확인):
- `5001a2d` 전체 실행: `Ran 220 tests in 398.017s`, `OK (skipped=1)` (2단계 기록과 같은 건수).
- 결함 주입 표본(`5001a2d` 를 `git archive` 로 뽑은 별도 사본에서 한 번에 하나씩, 저장소 작업 트리는 건드리지 않음):

| 주입 | 결과 |
|---|---|
| G1 `_settle_db_error` 가 취소 상태 불명에서 HALT 대신 WAIT | `TestWatchStartWriteFailure` FAIL |
| G2 취소 의도 기록 실패에도 취소 전송 | 통과 (같은 호출의 감시 시작 기록 실패 분기가 먼저 막음) |
| G2b 「같은 호출에서 이미 쓰기 실패」 분기 제거 | 통과 (취소 의도 기록 실패 분기가 막음) |
| G2 + G2b | `cancel sent without a recorded cancel intent` FAIL |
| G3 probe 가 ROLLBACK 하지 않음 | probe 시험 FAIL |
| G4 legacy_check report 의 `-wal`/`-shm` 거부 제거 | `TestLegacyCheck` FAIL |
| G5 감시견이 `OperationalError` 만 잡음(손상 DB 의 `DatabaseError` 누락) | 손상 DB 시험 ERROR |
| G6 감시기 `_try_write` 가 DB 오류를 다시 던짐(3096dc7 동작) | **모든 시험 통과** → 빈틈. `test_item72_crosscheck` 추가 뒤 ERROR |

- 추가 시험 `tests/test_item72_crosscheck.py`(커밋 `9a91be8`): 감시 기한이 저장되지 않은 취소 결과 미기록 주문을 감시 시작 때
  DB 쓰기 실패 상태로 감시 → 예외 없음, 같은 주기 HALT, 재취소 0, 신규 주문 0.
- `9a91be8` 전체 실행에서 item 70 `test_watcher_pool_saturated_by_stalled_cancels_is_bounded` 가 1회 실패(`'CANCELING' != 'DONE'`).
  로그: 정상 종목 취소 전송과 막힌 취소들의 HALT 가 같은 순간이고, 시험이 DONE 을 기다리지 않고 바로 단정한 뒤 정리(DB 닫힘)했다.
  item 72 와 무관한 시험 경합. `63d14a9` 에서 DONE 을 최대 15초 기다린 뒤 같은 단정을 하도록 고침(단독 3회 OK, 위 전체 실행 OK).
- 읽기 전용 확인(코드 읽기): 감시견은 `mode=ro` 로만 연다. legacy_check 는 원본·사본 모두 `mode=ro&immutable=1` 로 열고 쓰기 문이 없다
  (사본 생성 때 새 사본 파일에만 `journal_mode=delete`). v29 DB 는 첫 커밋부터 WAL 이라 `-journal` 핫 저널은 해당 없음.
- probe 는 매매 프로세스 자신의 연결에서 Store 잠금 아래 `BEGIN IMMEDIATE`→`ROLLBACK`(최대 0.2초 대기)만 한다. 다른 쓰기 프로세스는 없고
  감시견 읽기는 WAL 이라 막히지 않는다.

남은 관찰 (안전 방향, 수정 안 함):
- 매매 프로세스 쓰기 실패(`write_fail_since`)는 실제 쓰기 성공만 지운다. 한 번의 긴(10초 이상) 잠금 뒤 30초 동안 쓰기가 없으면
  잠금이 풀렸어도 `DB_UNAVAILABLE` 이 나갈 수 있다(오탐 방향, 다음 쓰기 성공 때 해소).
- `_settle_db_error` 는 주문 읽기도 실패하고 메모리 취소 응답이 없으면 기한이 지났어도 WAIT 를 낸다. WAL 에서 읽기 실패는 손상·권한 등이며
  그때는 감시견 `DB_UNAVAILABLE` 이 바로 나간다.
- 감시견 `state['db'].read_fail_since` 는 상태 파일에 남는다. 감시견이 읽기 실패 중 멈췄다가 한참 뒤 다시 떠 첫 읽기가 잠깐 잠기면 바로 경보할 수 있다(오탐 방향).

미검증 (이번에도): 실제 외부 채널 사람 수신 확인, 실제 키움 주문 수명주기, Windows 실행, 실제 systemd 아래 DB 잠금, 운영 크기 DB.

## DB 읽기 불가 실패 폐쇄·WAL 작업 사본·legacy_check 엄격화·DB 경보 오탐 대책 (2026-12-13, item 73 — 1/3단계 구현)

기준 커밋 `b258dea`. 시험·측정 보강(2단계)·교차 검증(3단계)은 다른 워커가 한다.
실전·모의 주문 0건, 실제 키움·텔레그램·외부 네트워크 0건(가짜 키움·임시 SQLite·메모리 전송만).
systemd 유닛 설치·서버 적용·실전 설정/DB 접근 없음(크기 확인을 위한 열람도 없음).

### b258dea 에서 재현한 결함 (기준 트리를 `git archive` 로 뽑은 사본에서, 공통 API 만 쓰는 재현 스크립트)

| # | 상황 | b258dea | 이 커밋 |
|---|---|---|---|
| 1 | ACCEPTED 주문, 기한 1시간 경과, 주문 행 읽기 실패, 메모리 취소 응답 없음 → `broker.settle` | `wait` | `halt` (마지막으로 읽은 행으로 기한 판정) |
| 1 | 같은 상황에서 Store 읽기 전체 실패 → `watch_orders(force=True)` | `OperationalError` 가 밖으로 나감 | 반환, 같은 주기 HALT(메모리) |
| 1 | 그 뒤 `runner.halts()` | `OperationalError` (halt() 안에서도 같아 HALT 알림 경로가 끊김) | 마지막 값 + 메모리 HALT |
| 2 | 비정상 종료로 `-wal` 이 남은 원본 → `legacy_check copy` | 거부 | 사본 생성(원본·WAL 불변) |
| 2 | C5 2단계 안내대로 `.db`+`-wal` 을 다른 폴더로 `cp` 후 그 복사본을 `--src` | **다시 거부 (모순)** | 동작하지만 문서에서 폐기 |
| 2 | 원본 `.db` 만 immutable 로 열기 | 최신 행 0건 (WAL 에만 있음) | 같음 (그래서 그렇게 하지 않음) |
| 3 | `settled_at`·`applied_at`·`kv` 없는 DB, 미정리 0 → `report` | 종료 코드 0 | 3 |
| 3 | 알 수 없는 상태 `WEIRD` 행 | 0 | 3 |
| 3 | 미정리 0, kv `halts` 만 있음 | 0 | 1 |
| 4 | 읽기 실패 1회 뒤 70초 동안 읽기 시도 없음(heartbeat 신선) → 감시견 | `DB_UNAVAILABLE` | 경보 없음 |

### 고친 것
1. **DB 읽기 불가 시 실패 폐쇄** (`broker.py`, `watcher.py`, `runner.py`, `alerts.py`)
   - Broker 가 마지막으로 읽은 주문 행을 메모리에 둔다(감시기 목록 읽기·`send()`·시작 대조·`settle` 이 갱신). DB 오류로 대조가 끝나지
     못하면 `_settle_db_error` 가 DB 행, 없으면 이 행으로 '취소 상태 불명'·기한 경과를 판정해 HALT 한다. 행이 하나도 없으면 WAIT.
   - DB 오류로 대조를 끝내지 못한 주문은 메모리 '상태 확인 불가' 목록(`order_unverified`)에 오른다. 그 종목 신규 주문은
     `block_reason`·`prepare` 에서 DB 를 읽지 않고 막힌다(`prepare` 는 BLOCKED 행도 쓰지 않고 연결 없음으로 돌려줌).
     목록에서 빠지는 조건: 그 주문의 `settle`/취소 전 감시가 DB 읽기·쓰기 오류 없이 키움 조회까지 끝남, 또는 DB 를 다시 읽을 수 있게 된 뒤
     그 행이 정리 상태(DONE·BLOCKED·REJECTED)임을 확인. DB 잠금이 풀린 것만으로는 빠지지 않는다.
   - 감시기는 미정리 목록·주문 읽기가 실패하면 마지막 목록으로 감시를 이어 간다(기한 HALT). 취소는 보내지 않는다(취소 의도 기록이 먼저 필요).
   - `halts()` 는 DB 읽기 실패에도 예외 없이 마지막 값 + 메모리 HALT. 알림 처리 중 DB 오류가 HALT 호출자를 끝내지 않는다(`Runner.log`,
     `AlertDispatcher._stats`).
   - heartbeat `db.order_unverified`·`db.open_read_fail` → 감시견 `ORDER_UNVERIFIED`(critical, 30초 유예). 해제는 매매 프로세스가
     목록이 비었다고 보고할 때만(`RECOVERED:ORDER_UNVERIFIED` 에 근거와 "계좌 대조는 이 알림으로 확정되지 않음"). 매매 프로세스 재시작은
     재가동 알림의 "경보 해제(복구 아님)".
2. **WAL 포함 작업 사본** (`legacy_check.py copy`, `DEPLOY_CHECKLIST.md` C1·C5·「WAL 작업 사본」)
   - 원본 `.db`·`-wal` 을 sqlite 로 열지 않고 바이트 복사 → 임시 폴더에서 WAL 반영·`quick_check` → 백업 API 로 사본. 복사 전후 해시가
     다르면 거부·정리. `--lock` 이 잡혀 있으면 거부. `-shm` 은 복사하지 않는다. `-journal` 이 있으면 거부. 원본 옆에 파일을 만들지 않는다.
   - C5 2단계의 `cp` 안내는 폐기라고 적었다. 서비스 DB 를 사본으로 바꾸는 복구는 도구가 하지 않고, 사람이 원본 세 파일을 함께 보존한 뒤
     하도록 적었다.
3. **legacy_check 엄격화** (`report`)
   - 종료 코드: 0 = 미정리·미반영·HALT·연결 불일치·스키마 누락·알 수 없는 상태 없음(**안전 점검 완료 아님**, 출력 마지막 줄에도 표시),
     1 = 대조할 것(미정리·미반영·HALT·연결/HALT 불일치), 2 = 거부, 3 = 판단 불가(필수 표·열 누락, 알 수 없는 주문 상태(NULL 포함), kv 손상).
   - 연결·HALT 불일치: `LINK_MISSING_ORDER`, `LINK_CODE_MISMATCH`, `LINK_BAD_VALUE`, `UNLINKED_OPEN`(새 코드 시작 대조가 HALT),
     `HALT_ORDER_WITHOUT_KV_HALT`.
4. **DB 경보 오탐 대책·해제 구분** (`store.py`, `runner.py`, `watchdog.py`, `config.py`)
   - `DbHealth` 에 종류별 마지막 실패 시각·마지막 잠금 확인 성공·마지막 읽기 성공을 둔다. 감시견은 실패 지속 시간이 30초를 넘어도
     '지금도 실패 중'(마지막 실패가 `risk.db_fail_recent_s`=60초 안, 쓰기는 그 뒤 잠금 확인 성공 없음, 또는 `store_busy`)일 때만 새로 경보한다.
     이전 형식 heartbeat 는 이어지는 것으로 본다.
   - 이미 난 `DB_UNAVAILABLE` 은 잠금 확인 성공만으로 풀지 않는다. 쓰기 실패 기록이 남아 있고 잠금이 잡히면 heartbeat 가 kv
     `db_write_check` 한 행을 실제로 써(busy 0.2초) 실제 쓰기 성공으로만 지운다.
   - `RECOVERED:DB_UNAVAILABLE` 메시지에 근거 구분: 실제 쓰기 성공(시각) / 잠금 확인 성공뿐 / 감시견 읽기 정상뿐, 남은 `ORDER_UNVERIFIED`,
     "계좌 대조는 이 알림으로 확정되지 않음".
   - 감시견 재시작: 직전 점검이 `max(3×poll, 60초)` 보다 오래전이면 상태 파일의 `read_fail_since` 를 쓰지 않고 다시 센다(item 72 교차 검증의
     관찰). 이미 경보 중이면 다시 세는 동안에도 유지한다.
5. **측정 준비** (`measure_db_lock.py`): 합성 DB 생성(`synth`, `<db>.synthetic` 표시 파일), 다른 프로세스 쓰기 잠금 중 probe·write_check·
   운영 busy 10초 쓰기·감시견식 읽기·Store 열기 지연(`measure`, `--external-lock` 은 systemd 격리 유닛이 잠금을 잡을 때), 작업 사본 시간
   (`copy-time`). 표시 파일이 없는 DB 는 열지 않고 거부한다. 운영 크기·실제 systemd 잠금 측정 자체는 하지 않았다(2단계 몫).

### 새 시험 `tests/test_item73.py` (25건)
| 묶음 | 확인 |
|---|---|
| `TestDbReadOutageFailClosed` (7) | 읽기 실패 + 기한 경과 → HALT(WAIT 아님), 신규 주문은 DB 를 읽지 않고 차단(`new_order` 가 실패해도 `prepare` 가 None), 3분 동안 신규 주문 0·취소 0. 기한 전 → WAIT + 차단. step 경로(snapshot 없음)도 마지막 행으로 HALT. CANCELING(취소 응답 OK 기록) + 읽기 불가 → 기한 HALT·재취소 0, 재시작 뒤 키움 조회로 DONE·취소 1회 유지. 목록 읽기 실패 → 마지막 목록으로 배경 주기 HALT, heartbeat `order_unverified`, 30초 유예 뒤 `ORDER_UNVERIFIED` 대체 웹훅, DB 복구만으로는 유지, 대조(취소 1회·DONE) 뒤 `RECOVERED`(근거 문구), HALT 는 사람이 풀 때까지 유지·DB 기록. 짧은 기록 실패 → 표시 뒤 다음 감시에서 해제, 경보 없음. 이미 DONE 인 주문의 차단은 깨끗한 목록 읽기로 해제 |
| `TestDbAlertFalsePositiveAndClearing` (7) | 쓰기 실패 1회 뒤 idle(잠금 확인 성공) → 경보 없음, 잠금 확인 성공이 없으면 경보. 읽기 실패 1회 뒤 idle → 경보 없음, 이전 형식 heartbeat → 경보. 경보 중 잠금 확인만 → 유지(해제 알림 0), 감시견 재시작 뒤 유지, 실제 쓰기 성공 → `RECOVERED`(근거: 실제 쓰기 성공). 감시견 읽기 잠김 경보 해제 근거 "감시견 읽기 정상뿐". 감시견 1시간 정지 뒤 재시작 → 남은 `read_fail_since` 로 바로 경보하지 않음, 경보 중 재시작은 유지. 실제 다른 프로세스 쓰기 잠금으로 쓰기 실패 → 해제 뒤 쓰기 없음 → heartbeat `write_check` 가 실패 기록을 지움. 매매 프로세스 재시작 → `ORDER_UNVERIFIED` 는 재가동 알림의 "복구 아님" |
| `TestLegacyCopyWithWal` (3) | 비정상 종료(`os._exit`)로 체크포인트 안 된 WAL 이 남은 격리 DB: 원본 폴더 파일 목록·해시 불변(`-wal` 남음, `-shm` 그대로), immutable 원본만 열면 0건, 사본에 최신 행·연결, 사본을 `Store` 가 열어 WAL 에만 있던 값 확인. 락 보유 중 거부, 복사 중 WAL 변경 → 거부·사본 없음·임시 폴더 없음. 원본 `report` 거부 |
| `TestLegacyReportStrict` (7) | 깨끗한 DB 0 + "안전 점검 완료 아님". 열 누락·kv 없음·알 수 없는 상태(NOT_FOUND·WEIRD·NULL)·kv 손상 → 3. HALT 만 → 1. 연결·HALT 불일치 5종 → 1 |
| `TestMeasureToolPreparation` (1) | 작은 합성 DB 로 synth·measure(2초 잠금)·copy-time 이 돌고, 표시 파일 없는 DB 는 열지 않고 거부(해시 불변) |

바뀐 기존 시험 2건 (`test_item72_db_outage.TestLegacyCheck`, item 73 지시로 의미가 바뀜):
- 열 없는 이전 버전 DB: 종료 코드 1 → 3 (`settled_at`·`applied_at` 누락으로 미반영 체결 판정 불가).
- 원본 옆 `-wal` 이 있으면 `copy` 거부 → 원본·`-wal` 을 바꾸지 않고 사본 생성 (`report` 의 거부는 그대로).

### 남은 한계 (이 단계)
- DB 읽기 불가는 Store 읽기 메서드 패치로 만들었다. 매매 프로세스 자신의 연결이 열린 WAL DB 에서 다른 연결의 읽기까지 막는 잠금은 잡을 수
  없다(item 72 와 같은 이유). 실제 손상·권한 오류에서 매매 프로세스가 같은 경로로 가는지는 코드 읽기로만 확인.
- 매매 프로세스가 한 번도 읽지 못한 주문(마지막 행 없음)은 기한을 알 수 없어 WAIT + 차단(종목 불명이면 모든 종목 차단)이다.
- `order_unverified` 는 메모리다. 프로세스가 죽으면 사라지고, 그때는 DB 의 미정리 행·시작 대조·감시견의 DB 기반 경보가 막는다.
- `write_check` 는 kv 에 한 행(`db_write_check`)을 쓴다(주문·원장·HALT 와 무관). 쓰기 실패 기록이 남아 있을 때만 쓴다.
- 운영 크기 DB·실제 systemd 아래 잠금 지연은 재지 않았다(`measure_db_lock.py` 준비만, 2단계 몫).
- 실제 외부 채널 사람 수신 확인, 실제 키움 주문 수명주기, Windows 실행: **미검증**.

## item 73 — 전체 실행 기록

이 절의 값만 해당 커밋의 전체 실행 결과다.

### 구현 커밋 `faa1de5` (1/3단계, GCP 서버, Python 3.10.12, 작업 트리 깨끗함 `git status --porcelain` 0줄, 다른 시험 실행과 겹치지 않게 단독)

```bash
time python3 -X utf8 -m unittest discover -s v29live/tests -t . -v
# Ran 246 tests in 369.857s
# OK (skipped=1)
# real 6m10.152s
```
- 건너뛴 1건: `test_engine_repro.RealDataRepro.test_475050_fills_byte_identical` (`V29_REPRO_CSV` 미설정).
- 실패 0, 오류 0. `b258dea` 의 221건 + 새 25건(`test_item73`) = 246건.
- 같은 실행의 측정 출력: `[item71] lock held until released, busy timeout 10s: cancel->HALT(memory block) 10.1s, watch cycle 10.1s`,
  `[item72] lock at watch start (held until HALT, busy 10s): watch cycle 10.1s, HALT in memory`.
- 참고(최종 아님): 작업 중 첫 전체 실행에서 `test_item72_db_outage.TestLegacyCheck` 2건이 실패했다(item 73 지시로 바뀐 종료 코드·WAL 처리).
  위 「바뀐 기존 시험 2건」대로 고친 뒤 이 실행에서 통과.
- 이 기록을 담은 문서 커밋은 `faa1de5` 위에 VERIFY.md 만 바꾼다(코드·시험 변경 없음).

## item 73 — 2/3단계 시험·측정 (2026-12-13)

구현 `faa1de5`·기록 `6ef9f09` 위. 이 단계 코드 커밋 `e7fba41`(시험 추가·`measure_db_lock.py systemd` 추가, 매매 코드 변경 없음).
실전·모의 주문 0건, 실제 키움·텔레그램·외부 네트워크 0건, 실전 설정·DB·계좌·키 접근 0건(운영 DB 는 크기를 보려고도 열지 않음).
기존 유닛·서비스·프로세스 변경 없음. systemd 는 시험 전용 접두사(`v29-item71-test-`)의 임시 사용자 유닛만 썼다. 부하 시험·재부팅·push 없음.

### 실제 SQLite 장애로 다시 잰 것 (`tests/test_item73_ops.py`, Store·Broker·감시견 메서드 패치 없음)
| 장애 | 만드는 법 | 결과 |
|---|---|---|
| 손상 | 매매 프로세스 연결이 열린 채 orders 루트 페이지를 0xff 로 덮고 다른 연결이 kv 한 행을 써 WAL 을 바꿈 (열린 연결의 페이지 캐시 무효화) | `Store.order` 가 실제 `DatabaseError: database disk image is malformed`. kv 는 읽힘. 기한 경과 → HALT(마지막으로 읽은 행 기준 "경과 시간 초과"), 메모리 차단, 신규 주문 0·취소 0(3분). 감시견 자체 읽기도 손상에 걸려 `DB_UNAVAILABLE` 즉시, 30초 뒤 `ORDER_UNVERIFIED`. 원래 페이지를 되돌리면(실제 복구) 취소 1건 → DONE 0주, 차단 해제, `RECOVERED:ORDER_UNVERIFIED`·`RECOVERED:DB_UNAVAILABLE`, HALT 는 유지. 기한 전 손상은 WAIT + 차단, 복구 뒤 대조로 해제·취소 0 |
| 권한 | DB·`-wal`·`-shm` 을 `chmod 0` | 열린 연결(파일 설명자)에는 영향 없음: 오탐 HALT·차단·실패 기록 없음. 재시작은 `Store` 를 열지 못해 `OperationalError` 로 끝나고 키움 호출 0건. 권한 복구 뒤 재시작은 취소 1건·DONE |
| 배타 잠금 | 다른 프로세스가 `locking_mode=EXCLUSIVE` + `begin exclusive` | 매매 프로세스 연결이 열려 있으면 WAL 에서 잡히지 않는다(잠금 프로세스가 `database is locked`). 매매 프로세스가 멈춘 사이 잡히면 재시작이 busy timeout(시험에서 0.3초로 줄임) 뒤 `database is locked` 로 끝나고 키움 호출 0건. 잠금 해제 뒤 재시작은 중복 취소 없이 DONE |

그 밖에 `legacy_check`: 손상된 원본 `copy` 는 거부(`quick_check` 가 `DatabaseError` 를 냄, CLI 종료 코드 2)·사본·임시 폴더 없음·원본 해시 불변. WAL 꼬리가 잘린(비정상 종료 중 쓰다 만) 원본은 마지막 완료 커밋까지만 사본에 들어가고 `quick_check` ok. 원본 옆 `-journal`, 사본 경로가 원본·`-wal`·`-shm`·없는 폴더·옆에 `-wal` 있음 → 거부, 원본 불변. 실제로 연결을 연 서비스 + `--lock` → 거부(종료 코드 2). `report`: `cancel_pending` 이 2·-1·NULL·'1'·'abc' 여도 0 아님, 상태 철자 변형(`done`, `DONE `, ` ACCEPTED`, `Halt`, 빈 문자열) → 3, 미반영 DONE → 1. `measure_db_lock` systemd 모드는 표시 파일 없는 DB·시험 접두사가 아닌 유닛 이름을 systemd 를 부르기 전에 거부.

### 결함 주입 (코드를 한 군데씩 바꿔 새 시험만 돌리고 `git checkout` 으로 되돌림)
| # | 넣은 결함 | 실패한 새 시험 |
|---|---|---|
| D1 | `broker._settle_db_error` 가 마지막으로 읽은 행을 쓰지 않음(`seen = o`, b258dea 동작) | 손상·기한 경과 시험 (HALT 없음) |
| D2 | `broker.db_block_reason` 이 차단 사유를 내지 않음 | 손상·기한 경과 시험 |
| D3 | 감시견 `_unverified_incident` 가 항상 None | 손상·기한 경과 시험 (`ORDER_UNVERIFIED` 없음) |
| D4 | `make_copy` 가 임시 폴더를 지우지 않음 | 손상 원본 거부 시험 |
| D5 | `make_copy` 가 `-wal` 을 복사하지 않음 | WAL 꼬리 잘림 시험 |
| D6 | `-journal` 거부 제거 | hot journal 시험 |
| D7 | `report` 가 상태를 `strip().upper()` 로 정규화 | 상태 철자 변형 시험 |
| D8 | `--lock` 거부 제거 | 실행 중 서비스 `--lock` 시험 |
8건 모두 해당 시험이 실패했고 되돌린 뒤 `git status` 깨끗함.

### 찾았지만 고치지 않은 빈틈 (교차 검증·구현 판단 몫)
1. **`--lock` 경로 오타는 검사되지 않는다.** `_lock_held` 는 파일이 없으면 False. 락을 잡고 Store 를 연(쓰기 없음) 실행 중 서비스에서
   `copy --lock <없는 경로>` 가 종료 코드 0 으로 사본을 만들었다(원본이 복사 중 바뀌지 않으면 해시 검사도 통과). 락 파일은 해제 뒤에도
   남으므로(`lock.py`) "없는 락 파일 = 거부" 로 바꿀 여지가 있다. 지금 절차에서는 `--lock` 경로를 사람이 확인해야 한다.
2. **`report` 가 `cancel_pending='abc'`(정수 아님)에서 예외로 끝난다**: `ValueError` 역추적, 종료 코드 1 (3 이 아님). 0 은 아니다.
   `cancel_pending` 2·-1 은 `CANCELING_PENDING_0`(결과 기록됨) 으로 분류된다. 미정리 행이라 종료 코드는 1.
3. **매매 프로세스 `DbHealth` 의 읽기 실패는 다른 표의 읽기 성공으로 지워진다.** orders 표만 손상되고 kv 가 읽히면 heartbeat 의
   `read_fail_since` 가 곧 None 이 된다(손상 실험에서 관측). 이번 시험에서는 감시견 자체 읽기(`DB_UNAVAILABLE`)와 `ORDER_UNVERIFIED` 가
   잡았지만, heartbeat 의 읽기 실패 지속만으로는 이 장애를 보지 못한다.
4. `copy` 의 임시 폴더는 사본 폴더에 만든다. 사본을 원본과 같은 폴더로 지정하면 복사 중 원본 옆에 `.v29-legacy-stage-*` 가 잠깐 생긴다
   (코드 읽기, 실행 확인 안 함). 절차는 다른 작업 폴더를 쓰라고 한다.

### 운영 크기 DB·systemd 잠금 지연 측정 (`measure_db_lock.py`)
**운영 크기는 가정이다.** 지시문·코드에 운영 DB 크기 근거가 없다(`measure_db_lock` 기본값도 "사람이 정한다"는 추정치). 기본값(주문 5만·이벤트
20만·알림 2만)을 1× 로 두고 10×·20× 를 쟀다. 합성 DB 는 매번 만든 직후 재고 바로 지웠다(최대 495MB, 1GB 미만).
GCP 서버(2코어, Python 3.10.12, SQLite WAL, synchronous=NORMAL), 시험 실행과 겹치지 않게 단독. 값은 한 번씩 잰 것(반복·분포 없음).

| | 1× | 10× | 20× |
|---|---|---|---|
| 합성 DB 크기 | 24.3MB | 245.5MB | 494.9MB |
| 잠금 중 Store 열기(재시작 첫 단계) | 0.002초 ok | 0.001초 ok | 0.001초 ok |
| 잠금 중 `probe_write`(busy 0.2초) | 0.202초 False | 0.202초 False | 0.202초 False |
| 잠금 중 `write_check`(busy 0.2초) | 0.203초 False | 0.203초 False | 0.203초 False |
| 잠금 중 `Store.put`(운영 busy 10초) | 10.027초 `database is locked` | 10.025초 실패 | 10.028초 실패 |
| 잠금 중 감시견식 읽기(미정리 주문 조회, 전체 훑기) | 0.018초 | 0.173초 | 0.291초 |
| 해제 뒤 첫 put | 0.004초 | 0.003초 | 0.004초 |
| `legacy_check copy` / `report` (WAL 없음) | 0.865초 / 0.648초 | 8.271초 / 5.956초 | 16.525초 / 11.561초 |

위 줄은 잠금 프로세스가 측정 프로세스의 자식인 `measure`(15초 잠금). systemd 사용자 매니저 아래 임시 유닛이 잠금을 잡은 `systemd`(60초 잠금)는
같은 연산이 같은 결과·같은 지연(감시견 읽기 외 차이 0.01초 이내, 감시견 읽기 20× 0.364초)이었다. systemd 쪽만 재는 값:

| | 1× | 10× | 20× |
|---|---|---|---|
| `systemd-run --user` → 유닛이 잠금 획득 (첫 유닛 / 둘째 유닛) | 0.128 / 0.050초 | 0.086 / 0.049초 | 0.145 / 0.049초 |
| `systemctl --user stop`(SIGTERM) 명령 시간 | 0.011초 | 0.010초 | 0.010초 |
| stop 명령 → 기다리던 `Store.put` 성공 | 0.025초 | 0.025초 | 0.024초 |
| `systemctl --user kill --signal=SIGKILL` 명령 시간 | 0.008초 | 0.009초 | 0.006초 |
| SIGKILL 명령 → 기다리던 `Store.put` 성공 | 0.022초 | 0.023초 | 0.023초 |
| 측정 뒤 남은 `v29-item71-test-dblock-*` 유닛 | 없음 | 없음 | 없음 |

WAL 이 있는 사본: 1× DB + 체크포인트되지 않은 WAL 8.98MB(짝수 id 주문 갱신 + kv, `os._exit`) → `copy` 1.079초, `report` 0.539초.

해석: 잠금 지연은 DB 크기와 무관하게 busy timeout(0.2초·10초)으로 정해진다. 잠금을 잡은 프로세스를 systemd 로 멈추면 약 0.025초 안에
기다리던 쓰기가 성공한다. DB 크기에 비례하는 것은 감시견의 미정리 주문 조회(orders 전체 훑기, `state` 색인 없음)와 `legacy_check`
copy/report 시간이다. 20× 에서도 감시견 읽기 0.3초대로 점검 주기(운영 10초)보다 작다.
측정하지 않은 것: 시스템 유닛(root)·운영 유닛 아래 잠금, 운영 디스크·`synchronous=FULL` 의 fsync 지연, 실제 운영 DB 크기, 반복 측정의 분포.

### 정리 확인 (측정·시험 뒤 직접 확인)
- `systemctl --user list-units --all 'v29-item71-test-*'` 0건, `~/.config/systemd/user/` 에 `v29-item71-test-*` 파일 없음, `lab.py check` ok.
- `/var/crash` 비어 있음. 측정에 쓴 임시 폴더·합성 DB·표시 파일·`-wal`/`-shm`·`.locked-flag` 없음. 측정·잠금 프로세스 남은 것 없음.
- `/tmp` 의 `v29live-test-*`·`kiwoom-v29-verify-b258dea` 는 이 작업 시작 전부터 있던 다른 실행의 것이라 건드리지 않았다
  (이 작업의 시험 실행이 새로 남긴 `v29live-test-*` 는 없음).

### 남은 한계 (이 단계)
- 손상 장애는 orders 루트 페이지 하나를 덮은 것 한 가지다. 디스크 I/O 오류(`disk I/O error`)·파일 시스템 가득 참은 실제로 만들지 않았다.
- 실제 외부 채널 사람 수신 확인, 실제 키움 주문 수명주기, Windows 실행, 시스템(root) 유닛 아래 잠금: **미검증**.

### 시험 커밋 `e7fba41` 전체 실행 (2/3단계, GCP 서버, Python 3.10.12, 작업 트리 깨끗함, 측정·다른 시험 실행과 겹치지 않게 단독)

```bash
time python3 -X utf8 -m unittest discover -s v29live/tests -t . -v
# Ran 258 tests in 393.665s
# OK (skipped=1)
# real 6m34.028s
```
- 건너뛴 1건: `test_engine_repro.RealDataRepro.test_475050_fills_byte_identical` (`V29_REPRO_CSV 가 없으면 실제 데이터 재현은 건너뜀`).
- 실패 0, 오류 0. `faa1de5` 의 246건 + 새 12건(`test_item73_ops`) = 258건.
- 같은 실행의 측정 출력: `[item71] lock held until released, busy timeout 10s: cancel->HALT(memory block) 10.1s, watch cycle 10.1s`,
  `[item72] lock at watch start (held until HALT, busy 10s): watch cycle 10.0s, HALT in memory`.
- 이 기록을 담은 문서 커밋은 `e7fba41` 위에 VERIFY.md 만 바꾼다(코드·시험 변경 없음).

## item 73 — 3/3단계 교차 검증 (2026-12-13)

대상 `b258dea..a4520ae` (`faa1de5`·`6ef9f09`·`e7fba41`·`a4520ae`). 앞 단계 보고·VERIFY 기록을 믿지 않고 코드 diff 를 읽고 시험을 직접 돌렸다.
실전·모의 주문 0건, 실제 키움·텔레그램·외부 네트워크 0건, 실전 설정·DB·계좌·키 접근 0건. 기존 유닛·서비스·프로세스 변경 없음,
부하 시험·재부팅·서버 적용 없음. 결함 주입은 저장소 밖 임시 사본에서 했다(작업 트리는 건드리지 않음).

### 지시문 4가지 반영 판정
| # | 지시 | 판정 | 근거 (직접 확인) |
|---|---|---|---|
| 1 | DB 읽기 불가 시 실패 폐쇄: 신규 주문 차단·경보 유지·복구 뒤 중복 취소 없음 | 통과 | `_settle_db_error` 가 읽기 실패 때 마지막으로 읽은 행으로 기한·취소 불명을 판정(HALT), `db_block_reason` 은 DB 를 읽지 않고 `prepare`·`block_reason` 에서 막음. `ORDER_UNVERIFIED` 는 heartbeat 목록이 빌 때만 해제. 결함 주입 G2(차단 판정 제거)·G6(감시견이 목록 무시)을 기존 시험이 잡음. 실제 페이지 손상 시험에서 복구 뒤 취소 1건·DONE·차단 해제 |
| 2 | WAL 작업 사본 (원본 안 엶·WAL 제거 없음·C5 모순 해소) | 통과 | `make_copy` 는 원본·`-wal` 을 `shutil.copyfile` 바이트 복사만 하고 sqlite 로는 임시 사본만 연다. 원본 쪽 파일을 지우는 코드 없음(`os.remove` 는 이 호출이 만든 `dst` 만). C5 2단계 `cp` 안내 폐기 명시. 결함 주입 G3(원본을 sqlite 로 먼저 열기)을 기존 시험 3건이 잡음 |
| 3 | legacy_check 엄격화 (0 의 의미, 스키마 누락·알 수 없는 상태 → 0 아님) | 통과 (빈틈 b 고침) | 종료 코드 0 의 한계가 docstring·출력·체크리스트에 있음. 스키마 누락·알 수 없는 상태는 3 |
| 4 | 경보 해제 구분·오탐·측정 | 통과 (빈틈 c 고침) | 해제 문구가 실제 쓰기 성공 / 잠금 확인뿐 / 감시견 읽기뿐을 구분하고 "계좌 대조는 이 알림으로 확정되지 않음". 결함 주입 G1(잠금 확인이 쓰기 실패를 지움)을 기존 시험이 잡음. 측정은 2단계 기록(합성 DB 1×·10×·20×, 사용자 systemd 유닛) |

### 2단계가 남긴 빈틈 판단과 수정 (커밋 `f6f3551`)
| | 빈틈 | 판단 | 수정 |
|---|---|---|---|
| a | `copy --lock <없는 경로>` 가 실행 중 서비스에서도 종료 코드 0 | 지시문 2(서비스 정지 확인) 위반 → 고침 | `--lock` 경로가 없거나·폴더이거나·열 수 없으면 거부(종료 코드 2). 락 파일은 종료 뒤에도 남으므로 정지한 서비스는 영향 없음 |
| b | `report` 가 `cancel_pending='abc'` 에서 `ValueError` 역추적·종료 코드 1, 2·-1 은 "결과 기록됨"으로 분류 | 지시문 3(알 수 없는 값은 판단 불가) 위반 → 고침 | 0·1 이 아닌 값(문자열·NULL·2·-1·실수·blob)은 `CANCEL_PENDING_UNKNOWN`, 행 상태와 무관하게 종료 코드 3. 판정·출력 중 예상 못 한 예외도 3 |
| c | orders 표만 손상되면 kv 읽기 성공이 heartbeat `read_fail_since` 를 지움 | 지시문 4(해제를 실제 성공과 구분) 위반 → 고침 | `DbHealth` 가 읽기 실패를 표별로 둔다(`read_fail_tables`). 같은 표 읽기 성공만 그 표 실패를 지운다. 표를 모르는 읽기(pragma)의 실패는 어떤 읽기 성공이든 지운다(이전 동작) |

남긴 것: `--lock` 을 아예 빼면 락 확인 없이 복사 전후 해시만 본다(체크리스트 절차는 항상 `--lock` 을 준다). 한 번 실패한 뒤 다시
읽지 않는 표가 있으면 `read_fail_since` 가 남는다(실패 쪽으로 남음. 이미 난 경보가 풀리지 않는 방향이고 새 경보는 `db_fail_recent_s` 가 막는다).

### 새 시험 `tests/test_item73_crosscheck.py` (14건)
- `TestCopyLockPathStrict` (3): 락을 잡고 연결을 연 서비스 + 오타 `--lock` → 거부·원본 폴더 불변·락 파일 안 만듦. 폴더·권한 0 락 경로 → 거부. 해제된 락 파일 → 사본 생성.
- `TestReportUnknownCancelPending` (4): `'abc'`·2·-1·NULL·1.5·blob → `report()`·CLI(텍스트·`--json`) 모두 3, 역추적 없음. DONE 행의 이상한 값도 3. 0·1·`'1'`(정수로 저장) 은 의미 유지(1). 예상 못 한 예외 → 3.
- `TestDbHealthReadFailurePerTable` (3): 다른 표·pragma 성공이 지우지 않음, 같은 표 성공이 지움, 두 표 실패 시 남은 가장 오래된 시각, 스냅샷은 복사본.
- `TestRealCorruptionHeartbeatKeepsReadFailure` (1): 실제 orders 루트 페이지 손상 + kv 읽기 성공 → heartbeat `read_fail_since` 유지, 30초 뒤 감시견이 "매매 프로세스 DB 읽기 실패" 로 `DB_UNAVAILABLE`, 복구 뒤 지워짐·취소 0.
- `TestSettleBookkeepingFailureKeepsGate` (3): 아래 결함 주입에서 기존 시험이 놓친 두 곳. settle 의 감시 기록 실패 → 차단 유지·취소 보류, 다음 정상 settle 에서 해제·취소 정확히 1건. `mark_done` 실패 → 차단 유지, 복구 뒤 DONE·재취소 없음. DB 행이 없는 미확인 주문은 깨끗한 목록 읽기로 풀리지 않음.

### 결함 주입 (저장소 밖 임시 사본, 한 번에 하나)
| # | 넣은 결함 | 결과 |
|---|---|---|
| F1 | `_check_lock_path` 호출 제거 | 새 시험 2건 실패 |
| F2 | `cancel_pending` 을 예전처럼 `int(...)` 로 분류·판단 불가에서 제외 | 새 시험 2건 실패(1건은 `ValueError`) |
| F3 | 읽기 성공이 모든 표의 실패를 지움 | 새 시험 3건 실패(실제 손상 시험 포함) |
| F4 | `main` 의 예상 못 한 예외 → 3 처리 제거 | 새 시험 1건 실패 |
| G1 | 잠금 확인(probe) 성공이 쓰기 실패도 지움 | 기존 `test_item73` 1건 실패 |
| G2 | `prepare`·`block_reason` 의 메모리 차단 제거 | 기존 2건 실패 |
| G3 | `make_copy` 가 원본을 sqlite 로 먼저 열어 읽음 | 기존 3건 실패 |
| G4 | `release_closed_unverified` 가 행 상태와 무관하게 해제 | **기존 시험 통과(놓침)** → 새 시험 1건 실패 |
| G5 | settle 이 부수 기록 실패에도 차단을 해제 | **기존 시험 통과(놓침)** → 새 시험 2건 실패 |
| G6 | 감시견이 heartbeat `order_unverified` 를 무시 | 기존 3건 실패 |

### 미검증 (코드·시험만으로 완료 처리할 수 없음)
실제 외부 채널 사람 수신 확인, 실제 키움 주문 수명주기(취소·체결·잔고 대조), Windows 실행, 시스템(root)·운영 유닛 아래 DB 잠금,
실제 운영 DB 크기(측정은 합성 DB 가정), `disk I/O error`·디스크 가득 참.

### 교차 검증 최종 코드 커밋 `f6f3551` 전체 실행 (GCP 서버, Python 3.10.12, 작업 트리 깨끗함, 다른 시험·측정과 겹치지 않게 단독)

```bash
time python3 -X utf8 -m unittest discover -s v29live/tests -t . -v
# Ran 272 tests in 389.907s
# OK (skipped=1)
# real 6m30.176s
```
- 실행 272, 통과 271, 건너뜀 1, 실패 0, 오류 0. `e7fba41` 의 258건 + 새 14건(`test_item73_crosscheck`).
- 건너뛴 1건: `test_engine_repro.RealDataRepro.test_475050_fills_byte_identical` (`V29_REPRO_CSV 가 없으면 실제 데이터 재현은 건너뜀`).
- 같은 실행의 측정 출력: `[item71] lock held until released, busy timeout 10s: cancel->HALT(memory block) 10.1s, watch cycle 10.1s`,
  `[item72] lock at watch start (held until HALT, busy 10s): watch cycle 10.0s, HALT in memory`.
- 실행 뒤 `systemctl --user list-units --all 'v29-item71-test-*'` 0건, 사용자 유닛 폴더에 `v29-item71-test-*` 파일 없음, 이 실행이 새로 남긴 `/tmp/v29live-test-*` 없음.
- 참고(최종 아님): 교차 검증 시작 때 `a4520ae` 전체 실행도 258건 OK(skipped=1)였으나 실행 도중 수정을 시작해 CLI 하위 프로세스 시험 일부가 수정본을 읽었을 수 있어 기록으로 쓰지 않는다.
- 이 기록을 담은 문서 커밋은 `f6f3551` 위에 VERIFY.md 만 바꾼다(코드·시험 변경 없음).

## item 73 — Muse 조건 확인 (2026-12-13)

Muse 답: 세 가지 모두 현재 안전 동작 유지, 조건 붙음. `bce6de1` 기준으로 코드·시험으로 확인하고 부족한 것만 고쳤다(커밋 `c6c4962`).
실전·모의 주문 0건, 실전 설정·DB·계좌 접근 0건, 서버 적용 없음.

| # | 조건 | 판정 | 근거 |
|---|---|---|---|
| 1 | 복원 명령은 넣지 않는다. 수동 절차에 db/wal/shm 한 묶음 보관·복원, 복원 전 기존 파일 백업, 복원 후 무결성 확인 | `bce6de1` 부족 → 고침 | `legacy_check.py` 에 복원 명령 없음(`copy`·`report` 만). `DEPLOY_CHECKLIST.md` 「수동 복원 절차 (item 73)」 추가: 세 파일 묶음째 이동 보관(삭제 없음)·묶음째 복원, 다른 묶음 `-wal` 섞임 금지, 복원 전 지금 파일을 `before-restore-<시각>/` 로 이동·해시, 복원 뒤 `legacy_check copy`(임시 사본에 WAL 반영 + `quick_check`)·`report` 로 확인하고 복원 파일 해시 불변 확인, 복원은 HALT 를 풀지 않음 |
| 2a | db_write_check 는 같은 키 upsert 한 줄만 | 충족 | `store.py` `write_check` 의 단일 `insert … on conflict(key) do update` (kv `db_write_check`). 시험 `test_item73_muse.TestWriteCheckConditions.test_write_check_upserts_one_kv_row_and_nothing_else` (3회 호출 뒤 그 행 하나, 나머지 DB 덤프 동일) |
| 2b | 실패해도 heartbeat 가 죽지 않고 원래 쓰기 실패·HALT 를 가리지 않음 | 충족 | `runner.py` `heartbeat_once` 가 write_check 예외를 잡음. 실패는 `write_fail_since` 를 바꾸지 않음(처음 실패 시각 유지). 시험 `test_write_check_failure_keeps_original_failure_and_halt_and_heartbeat_survives` (실제 잠금 실패·False·RuntimeError·sqlite 오류 모두 heartbeat 파일 기록, `write_fail_since` 동일, HALT 유지) |
| 2c | 성공해도 HALT 자동 해제 안 함 | 충족 | write_check 는 kv `halts` 를 건드리지 않고 `persist_halts` 는 추가만(`setdefault`). 시험 `test_write_check_success_does_not_release_halt` |
| 2d | 로그는 상태가 바뀔 때만 | `bce6de1` 부족(결과 로그 없음·예외는 매 주기 로그) → 고침 | `runner.py` `_note_write_check`: ok/fail/error 가 바뀔 때만 한 줄. 시험 `test_write_check_logs_only_on_state_change` (9회 호출 → 4줄) |
| 3a | 어느 종목인지 모르는 미확인 주문은 전 종목 차단 | 충족 | `broker.py` `db_block_reason` 의 `v.get("code") in (code, None)`, `prepare`·`Runner.block_reason` 이 이것을 먼저 봄. 시험 `TestUnknownOrderAndManualHaltRelease.test_unverified_order_with_unknown_code_blocks_every_symbol` (한 번도 읽지 못한 주문 → 세 종목 모두 차단, `prepare` None, 주문 0) |
| 3b | DB 장애 기한 HALT 는 수동 `--clear-halt` 로만. 자동 재개 금지 | 충족 | HALT 를 지우는 코드는 `__main__.py` 의 `--clear-halt`(락을 잡아야 실행 = 서비스 정지 상태) 하나뿐. 감시견은 DB 를 읽기만 함. 시험 `test_db_outage_deadline_halt_survives_recovery_and_restart_cleared_only_by_clear_halt` (읽기 장애 기한 HALT → DB 복구·대조·heartbeat 쓰기 확인·재시작 뒤에도 HALT·차단 유지 → `python -m v29live --clear-halt` 로만 해제) |

결함 주입 (저장소 밖 임시 사본, 새 시험만 실행): M1 write_check 가 kv `halts` 삭제 → 1건 실패, M2 로그 상태 비교 제거 → 1건, M3 종목 불명 차단 제거 → 1건,
M4 heartbeat 가 write_check 예외를 못 잡음 → 2건, M5 미확인 주문이 없으면 HALT 를 비움(자동 재개) → 3건, M6 write_check 가 매번 다른 키에 씀 → 2건. 6건 모두 잡힘.

### Muse 조건 반영 커밋 `c6c4962` 전체 실행 (GCP 서버, Python 3.10.12, 작업 트리 깨끗함, 단독)

```bash
time python3 -X utf8 -m unittest discover -s v29live/tests -t . -v
# Ran 278 tests in 437.613s
# OK (skipped=1)
# real 7m18.049s
```
- 실행 278, 통과 277, 건너뜀 1, 실패 0, 오류 0. `f6f3551` 의 272건 + 새 6건(`test_item73_muse`).
- 건너뛴 1건: `test_engine_repro.RealDataRepro.test_475050_fills_byte_identical` (`V29_REPRO_CSV 가 없으면 실제 데이터 재현은 건너뜀`).
- 같은 실행의 측정 출력: `[item71] lock held until released, busy timeout 10s: cancel->HALT(memory block) 10.1s, watch cycle 10.1s`,
  `[item72] lock at watch start (held until HALT, busy 10s): watch cycle 10.1s, HALT in memory`.
- 실행 뒤 시험용 사용자 유닛 `v29-item71-test-*` 0건.
- 이 기록을 담은 문서 커밋은 `c6c4962` 위에 VERIFY.md 만 바꾼다(코드·시험 변경 없음).

## item 74 — 2/3단계 시험 보강 (2026-12-13)

기준: 구현 커밋 `66ec4df` (기준 `9a01fc6`). 가짜 객체·임시 SQLite·임시 락 파일만 썼다. 실전 설정·DB·계좌·키·서비스·유닛·프로세스는
건드리지 않았고 주문·서버 적용·push 는 하지 않았다.

### 새 시험 `tests/test_item74_edges.py` (20건, 커밋 `e16c06d` 17건 + `1d1cc48` 3건)

| 묶음 | 확인한 것 |
|---|---|
| settled_at·applied_at 조합 | 각각 NULL / `''` / 공백 / 탭·줄바꿈 / 값 의 25개 조합: settled 없음 → 3 (applied 유무 `applied_missing` 로 따로), settled 있고 applied 없음 → 1, 둘 다 있음 → 0. CLI 종료 코드는 대표 4조합 |
| 섞인 경우 | 미반영(1)+정리 시각 없는 DONE(3) → 3, 두 목록 모두 채움. DONE 이 아닌 행(ACCEPTED·CANCELED·REJECTED·SENDING)은 settled 없음으로 잡지 않음 |
| 정상 DONE | `Store.mark_done` → `mark_applied` 실제 경로로 끝난 DONE(전부·부분·0 체결) → 0 (모듈·CLI). `mark_done` 만 → 1 |
| filled_qty·qty 이상값 | integer 친화성 열에서 `1.0`·`'1.0'`·`' 1'`·`'1e0'`·`'1'` 은 sqlite 가 정수 1 로 저장 → 0. `1.5`·`'1.5'`·`'one'`·`''`·`' '`·blob·`1e300`·`-0.5`·qty 초과(int64 최대) → 3. 미정리 주문 행에서도 비정상 filled_qty → 3. 형 친화성 없는 구버전 열에서 `1.0`(REAL)·`'1'`(TEXT)·qty `2.0`·`'2'` → 3 |
| 구버전 스키마 | settled_at·applied_at·filled_qty·qty·state 열을 하나씩 뺀 표 → 3 (`schema_missing` 에 열 이름, 예외 없음). kv 표 없음 → 3 |
| 별도 프로세스 copy | `copy` CLI 를 별도 프로세스로 돌리고 바이트 복사·사본 해시·백업·최종 원본 해시 단계마다 멈춘 채 또 다른 프로세스의 `SingleInstance` 시작 → 모두 거부(7), 끝나면 시작 가능 |
| 풀림 | SIGKILL(복사·백업·최종 단계) 뒤, OSError·KeyboardInterrupt·예상 못 한 오류(CLI 3) 뒤, 앞 단계 거부 뒤 → 시작 가능 |
| 경로 | 없는 폴더의 lock 경로·폴더·읽기 권한 없음 → 거부, 아무것도 만들지 않음. 락 파일을 가리키는 심볼릭 링크 → 같은 락을 쥐어 원래 경로·링크 경로 시작 모두 막힘, 서비스가 쥐고 있으면 링크로도 거부. 끊긴 링크 → 거부하고 대상 파일을 만들지 않음. 폴더 링크 → 거부 |
| 락 파일 불변 | copy 전후 락 파일 내용(pid)·inode·크기·mtime·권한 불변 |
| 결함 수정 회귀 (`1d1cc48`) | 백업·최종 단계에서 SIGKILL → `--dst` 없음(임시 폴더만). 복사 중 남이 `--dst` 를 만들면 덮어쓰지도 지우지도 않고 거부. 결과 sha256 = 실제 사본 |

### 찾은 결함과 수정 (커밋 `1d1cc48`, 별도 커밋)

- `copy` 가 sqlite backup 으로 `--dst` 에 직접 썼다. 백업 뒤·최종 원본 해시 검사 전에 SIGKILL 되면 **검사받지 않은 사본이 성공한
  사본과 같은 이름으로 남았다** (`66ec4df` 에서 재현: 최종 단계 kill 뒤 `v29-work.db` 존재). 백업 도중이면 덜 쓴 파일이 남을 수 있다.
  또 복사 중 남이 `--dst` 를 만들면 그 파일에 백업한 뒤 오류 경로에서 지웠다.
- 수정: 사본을 임시 폴더 안에서 만들고 최종 검사를 통과한 뒤에만 하드 링크(못 쓰면 존재 확인 뒤 rename)로 `--dst` 에 내보낸다.
  이미 있으면 거부하고 그대로 둔다. 오류 경로는 이 호출이 내보낸 사본만 지운다. DEPLOY_CHECKLIST 에 "죽으면 `--dst` 없음,
  `.v29-legacy-stage-*` 가 남으면 확인 후 지움" 을 적었다.
- 회귀 시험 2건(`test_sigkill_leaves_no_unverified_copy` 최종 단계, `test_dst_appearing_during_copy_is_not_overwritten_or_removed`)은
  수정 전 코드(`e16c06d` 의 legacy_check.py)에서 실패·오류, 수정 뒤 통과.

### 결함 주입 (legacy_check.py 를 한 군데씩 바꿔 `test_item74_edges`·`test_item74` 31건을 돌리고 원래대로 되돌림, `e16c06d` 기준)

| 주입 | 결과 |
|---|---|
| D1 빈·공백 문자열을 시각 없음으로 보지 않음 | 실패 2 (matrix, blank) |
| D2 settled 없음을 applied 도 없을 때만 잡음 | 실패 2 |
| D3 실수를 정수로 인정 | 실패 3 |
| D4 filled_qty 를 DONE 에만 검사 | 실패 1 |
| D5 락을 잡자마자 놓음 (기준 동작) | 실패 10 |
| D6 락 파일을 O_CREAT 로 엶 | **통과 (잡지 못함)**: `_check_lock_path` 가 먼저 없는 경로를 거부하므로 관찰할 수 없다. 확인과 열기 사이 경합에서만 차이가 나는 사실상 동등 변이 |
| D7 copy 가 락 파일에 pid 를 씀 | 실패 11 |
| D8 fd 를 닫지 않음 (락 누수) | 실패 4·오류 2 |
| D9 정리 시각 없는 DONE 을 판단 불가에서 뺌 | 실패 5 |
| D10 settled_at 을 필수 열에서 뺌 | 실패 1 |
| D11 없는 lock 경로를 '락 없음'으로 통과 | 실패 3 |

### 미검증 (코드·시험만으로 완료 처리할 수 없음)

- **사람의 외부 알림(텔레그램 등) 실제 수신**: 미검증. 가짜 전송 함수만 썼다.
- **실제 키움 주문 수명주기**(접수·체결·취소·정리가 실전 서버에서 DB 의 settled_at·applied_at·filled_qty 로 이어지는지): 미검증.
  가짜 서버 시험으로 대체하지 않았다.
- Windows(`msvcrt`) 락 경로: 이 서버(Linux)에서 실행하지 않음.
- systemd 가 복사 중 `Restart=` 로 재시작을 시도하는 실제 유닛 동작: 실행하지 않음(유닛·서비스 변경 금지). 같은 `SingleInstance` 호출을
  별도 프로세스에서 한 것으로 갈음.
- 시험용 사용자 유닛 `v29-item71-test-*`: 사용자 유닛 폴더에 파일 0개. `systemctl --user` 목록은 이 세션에서 사용자 버스에 연결할 수 없어(`DBUS_SESSION_BUS_ADDRESS` 없음) 확인하지 못함. `/tmp/v29live-test-*` 4개는 이 실행과 시각이 달라 이 실행이 남긴 것이 아니며 건드리지 않았다.

### 시험 보강 최종 코드 커밋 `1d1cc48` 전체 실행 (GCP 서버, Python 3.10.12, 작업 트리 깨끗함 `git status --porcelain` 0줄, 다른 시험 실행과 겹치지 않게 단독)

```bash
time python3 -X utf8 -m unittest discover -s v29live/tests -t . -v
# Ran 312 tests in 377.570s
# OK (skipped=1)
# real 6m17.899s
```
- 실행 312, 통과 311, 건너뜀 1, 실패 0, 오류 0. `c6c4962` 의 278건 + 구현 `test_item74` 14건 + 이 단계 `test_item74_edges` 20건.
- 건너뛴 1건: `test_engine_repro.RealDataRepro.test_475050_fills_byte_identical` (`V29_REPRO_CSV 가 없으면 실제 데이터 재현은 건너뜀`).
- 같은 실행의 측정 출력: `[item71] lock held until released, busy timeout 10s: cancel->HALT(memory block) 10.1s, watch cycle 10.1s`,
  `[item72] lock at watch start (held until HALT, busy 10s): watch cycle 10.1s, HALT in memory`.
- 이 기록을 담은 문서 커밋은 `1d1cc48` 위에 VERIFY.md 만 바꾼다(코드·시험 변경 없음).

## item 74 — 3/3단계 교차 검증 (2026-12-13)

대상 `9a01fc6..98d9fb5`. 구현·시험 워커의 보고를 믿지 않고 기준 커밋(`9a01fc6`)과 최종 커밋(`98d9fb5`)을 따로 풀어 같은 재현 스크립트로 비교했다.
임시 SQLite·임시 락 파일만 썼고 실전 설정·DB·계좌·서비스·유닛은 건드리지 않았다. 코드 수정 없음.

### 재현 (report CLI 종료 코드, 기준 → 최종)

| 행 | 기준 | 최종 |
|---|---|---|
| 정상 DONE (settled·applied 있음, filled=qty) | 0 | 0 |
| DONE, settled_at·applied_at NULL | **0** | 3 |
| DONE, settled_at·applied_at `''` | **0** | 3 |
| DONE, settled_at NULL, applied_at 있음 | **0** | 3 |
| DONE, settled 있음, applied 없음 | 1 | 1 |
| DONE, filled_qty NULL / -1 / qty 초과 / `'x'` | **0** | 3 |
| DONE filled 0, REJECTED filled 0, 빈 DB | 0 | 0 |

### 복사 중 락 (별도 프로세스에서 `SingleInstance` 시작을 `_sha256` 호출마다 시도)

- 기준: 바이트 복사 전후·사본 해시 5단계 모두 **시작됨**, `copy` 에 `--lock`/`--no-lock` 없으면 0 (락 확인 없이 복사).
- 최종: 5단계 모두 거부, 끝난 뒤 시작 가능, 예외 뒤에도 시작 가능, 실패한 호출의 `--dst` 와 임시 폴더 안 남음, 플래그 없으면 2.
- 임시 폴더 → link 내보내기: 체크포인트 안 된 WAL(50행) 원본 → 사본 50행, journal_mode=delete, 사본 옆 `-wal` 없음, 원본 `.db`·`-wal`·`-shm` 해시 불변,
  사본 nlink 1. 내보내기 직전 남이 `--dst` 를 만들면 거부하고 그 파일 내용 유지. 시작 때 `--dst` 있으면 거부.
- 잔여 위험(낮음): 하드 링크를 못 쓰는 파일 시스템에서만 쓰는 대체 경로는 존재 확인 뒤 `os.rename` 이라 그 사이 경합에서 덮어쓸 수 있다. Linux ext4 에서는 이 경로를 타지 않는다.
- 락 방식: `lock.py` 의 `SingleInstance` 와 같은 `fcntl.flock`(Windows 는 같은 바이트 `msvcrt.locking`)이라 서로 막는다.
- DEPLOY_CHECKLIST 의 `copy` 명령 4곳 모두 `--lock <lock_path>`. `--no-lock` 은 절차에서 쓰지 않는다고 적혀 있고 CLI 경고와 일치.

### 결함 주입 표본 (최종 코드 사본에서 한 군데씩 바꿔 `test_item74`·`test_item74_edges` 실행 뒤 되돌림)

| 주입 | 결과 |
|---|---|
| 정리 시각 없는 DONE 을 판단 불가에서 뺌 | 실패 5 |
| 락을 잡자마자 놓고 복사 | 실패 10 |
| 내보내기를 `os.replace`(덮어쓰기)로 | 실패 1 |
| CLI 가 `--lock`/`--no-lock` 없이 허용 | 실패 1 |
| filled_qty > qty 허용 | 실패 3 |

### 최종 커밋 `98d9fb5` 전체 실행 (GCP 서버, Python 3.10.12, 작업 트리 깨끗함)

```bash
time python3 -X utf8 -m unittest discover -s v29live/tests -t . -v
# Ran 312 tests in 398.896s
# OK (skipped=1)
# real 6m39.180s
```
- 실행 312, 통과 311, 건너뜀 1 (`test_engine_repro.RealDataRepro.test_475050_fills_byte_identical`, `V29_REPRO_CSV` 없음), 실패 0, 오류 0.
- 측정 출력: `[item71] ... cancel->HALT(memory block) 10.1s, watch cycle 10.1s`, `[item72] ... watch cycle 10.1s, HALT in memory`.
- 이 섹션을 더한 커밋은 VERIFY.md 만 바꾼다(코드·시험은 `98d9fb5` 와 같음).

### 미검증 (이번에도)

- 사람의 외부 알림(텔레그램 등) 실제 수신: 미검증.
- 실제 키움 주문 수명주기(접수·체결·취소·정리가 settled_at·applied_at·filled_qty 로 이어지는지): 미검증. 가짜 서버 시험으로 대체하지 않았다.
- Windows `msvcrt` 락 경로, systemd `Restart=` 실제 유닛 동작: 실행하지 않음.

## item 75 — 배포 준비 자료 (DEPLOY.md) 작성 (2026-12-13, 작성 워커 1/2단계)

기준 커밋 `6a1ef2b40508cab04792310d0531da126263f355`. 바꾼 파일: `v29live/DEPLOY.md`(새로 만듦), `v29live/VERIFY.md`(이 절).
코드·설정 템플릿·유닛 파일은 바꾸지 않았다 (`git diff --stat 6a1ef2b HEAD -- . ':(exclude)*.md'` 출력 없음).
서버 설치·서비스 시작·실전 주문·조회 호출·실제 DB 복사·실전 설정/키 열람·push 는 하지 않았다. 교차 검증과 push 는 다음 워커가 한다.

### 실행해 확인한 것 (GCP 서버 작업 트리, Python 3.10.12, 임시 폴더의 가짜 DB·가짜 설정)

- `git rev-parse HEAD` → `6a1ef2b40508cab04792310d0531da126263f355`. `sha256sum v29live/engine_v29.py` → `b8397fec…4ad6b3`. 코드·템플릿·유닛
  22개 파일 sha256 을 DEPLOY.md 1.2 표에 적음. `git merge-base --is-ancestor` → ancestor-ok.
- `--help`: `python3 -X utf8 -m v29live`, `v29live.legacy_check copy`/`report`, `v29live.watchdog` 의 옵션이 DEPLOY.md 에 적은 것과 같음.
  저장소 루트 밖에서 실행하면 `No module named v29live`(종료 1) → 문서에 저장소 루트에서 실행하라고 적음.
- `--check`: 예시 설정 그대로 0(WARNING 4줄). 가짜 설정으로 real_confirm 빈 값 2, account_no 빈 값 2, 웹훅 빈 값 1(BLOCKED),
  `allow_real_without_fallback_webhook=true` 0(BLOCKED 없음), 웹훅·ping 채움 0, `lock_path`=`db_path` 2,
  `unknown_order_link=sole_candidate` 0(경고 없음). 결과는 DEPLOY.md 2.2.
- `legacy_check copy`/`report` (가짜 DB, DEPLOY.md 3.4): 락 파일 없음 2, `--lock`/`--no-lock` 없음 2, 다른 프로세스가 락 보유 2,
  정상 0 + sha256 줄, 같은 dst 재실행 2(덮어쓰기 거부), `-wal` 남은 원본에 report 2, 같은 원본 copy 0(WAL 바이트·해시 출력, 사본 report 가
  WAL 에만 있던 HALT 행을 보여 1), 원본 `.db`·`-wal`·`-shm` sha256 전후 같음.
- `--clear-halt` (가짜 DB): 락 보유 중 3(`이미 실행 중입니다`), 락 비어 있음 0(`해제: 475050 시험용 HALT`), 다시 0(`(중지 아님)`).
  kv `halts` 만 지우고 주문 행·`day_halt` 는 바꾸지 않음(코드 확인).
- `stat -f -c %T /var/lib` → `ext2/ext3` (하드 링크 지원, rename 대체 경로 안 탐).
- 전체 시험 (작업 트리 = 기준 커밋, 문서 추가 전):

```bash
python3 -X utf8 -m unittest discover -s v29live/tests -t .
# Ran 312 tests in 419.896s
# OK (skipped=1)
```
- 실행 312, 통과 311, 건너뜀 1 (`V29_REPRO_CSV` 없음), 실패 0, 오류 0. 종료 코드 0.

### 실행하지 않은 것 (DEPLOY.md 에 [미실행] 으로 표시)

- 서버 배포 경로의 1.1 대조 명령, 실제 DB 의 `copy`, `ln` 시험, `systemctl status`, `sudo -u`, `--fallback-test`/`--fallback-confirm`,
  `--watchdog-status`, 롤백(`git checkout <이전 커밋>`).

### 문서와 코드가 어긋나 보이는 점 (코드는 고치지 않음, 보고만)

1. 예시 매매 유닛의 `ProtectSystem=full` 은 `/etc` 를 읽기 전용으로 만들므로, 텔레그램 설정 변경(`config.write_symbol_value`·`add_symbol`)이
   `/etc/kiwoom-v29-live/config.json` 을 쓰지 못할 것으로 보인다 (분석, 미실행). 실패하면 값은 바뀌지 않고 `FILE_ERROR` 로 기록된다(안전 쪽).
2. `unknown_order_link="sole_candidate"` 와 `allow_real_without_fallback_webhook=true` 는 `mode=real` 에서도 `--check` 종료 0 으로
   통과한다. 결정(halt·우회 끔)은 코드가 강제하지 않고 눈 대조로만 확인된다.
3. `legacy_check copy` 출력은 하드 링크/rename 중 어느 경로로 내보냈는지 표시하지 않는다. 문서에서는 백업 폴더 파일 시스템 확인으로 대신했다.

### 미검증 (이번에도)

- 외부 알림(텔레그램·대체 웹훅·dead-man ping)의 사람 수신: 미검증.
- 실제 키움 주문 수명주기(모의·실전): 미검증. 가짜 서버 시험으로 대체하지 않았다.
- systemd 유닛 설치·`Restart=`·`WatchdogSec`·`OnFailure` 의 시스템 매니저 동작: 미검증 (설치 안 함).
- Windows (`msvcrt` 락 경로 포함): 실행하지 않음.

## item 75 — 배포 준비 자료 교차 검증 (2026-12-13, 2/2단계)

기준 커밋 `6a1ef2b40508cab04792310d0531da126263f355`, 작성 커밋 `70a6f4f`. 바꾼 파일: `v29live/DEPLOY.md`, `v29live/VERIFY.md`(이 절).
코드·설정 템플릿·유닛 파일은 바꾸지 않았다 (`git diff --stat 6a1ef2b -- . ':(exclude)*.md'` 출력 없음).
서버 설치·서비스 시작·실전/모의 주문·실전 API 조회·실제 DB 복사·비밀값/계좌번호 열람 및 기록은 하지 않았다.

### 교차 검증 및 `DEPLOY.md` 보완 내역

1. **코드·설정 템플릿 대조**: `v29live/config.example.json`, `config.py`, `legacy_check.py`, `runner.py`, `broker.py`, `watchdog.py`, `alerts.py`, `telegram_bot.py`, `lock.py`, `__main__.py`, `v29live/systemd/*`, `REPORT.md`, `DEPLOY_CHECKLIST.md` 와 대조해 명령·CLI 옵션·경로·기본값·검증 규칙 일치 확인.
2. **문서 보완**:
   - `risk.alert_retry_interval_s` 는 0 허용(음수만 거부), `alert_failure_escalate_count` 는 1 미만 거부로 `config.py` 와 일치시킴.
   - `symbols[*]` 템플릿 항목에 `name`, `enabled true` 및 코드 6자리·중복 거부·`core_ratio` 기본값 0.19·`market` 검증 명시.
   - `3.3` 백업 전 경로 확인을 `config.load` 기반 한 줄 명령(`WorkingDirectory` 기준 상대 경로·`DEFAULTS` 포함)으로 보강.
   - `4절` 감시견의 짧은 락 점검(`watchdog.py` `_default_lock_held`)과 `copy --lock`·`--clear-halt`·매매 서비스 시작(`RestartPreventExitStatus=2 3`) 간 락 경합 조건 및 대응 추가.
   - `6.1` 롤백 시 백업·`report` 점검을 `git checkout` 전에 실행하도록 순서 명시, 감시견 유닛 재시작 포함.
   - `6.2` `--clear-halt` 는 `log_path`·`lock_path`·DB 를 열므로 `sudo -u <서비스 사용자>` 로 실행하도록 명시.
   - `2.1`·`5절` 의 체크리스트 절 번호 오기(`6절` → `7절` / `7절 R7·R8`) 수정, `7절 R3` 에 `fallback_receipt.json` 소유권 문제 방지를 위해 `sudo -u <서비스 사용자>` 실행 명시.
   - `7절 R12`(`ProtectSystem=full` 아래 텔레그램 설정 변경 불가 → `FILE_ERROR`), `8절` 미검증 항목, `9절` Muse에게 묻는 질문 2건 정리.

### 직접 실행한 검증 (GCP 환경, Python 3.10.12, 임시 폴더·가짜 설정/DB)

- `sha256sum v29live/*.py v29live/config.example.json v29live/systemd/*` → `DEPLOY.md` 1.2 표 22개 파일 해시와 전부 일치 (`engine_v29.py` = `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`).
- CLI 스모크 (`python3.10 -X utf8`): `v29live`, `v29live.legacy_check copy|report`, `v29live.watchdog` `--help` 종료 0, 루트 밖 실행 실패 확인, `config.example.json` `--check` 종료 0 (WARNING 4줄), 변형 가짜 설정(`real` 확인문구/계좌 누락·빈 웹훅·우회 켜짐·`alert_retry_interval_s` 0/-1·`alert_failure_escalate_count` 0·경로 중복·`sole_candidate`) 종료 코드 및 `config.load` 한 줄 명령 확인, 임시 DB 로 `legacy_check copy --lock` / `report` / `--clear-halt` (락 없음 2, 플래그 없음 2, 락 보유 중 2/3, 정상 복사 0, 중복 dst 2, HALT report 1, 해제 0) 확인 (`ALL_SMOKE_CHECKS_PASSED`).
- 락 경합 재현: 임시 폴더에서 `Watchdog._default_lock_held` 반복 호출 중 `SingleInstance` 획득 1초간 1,036회 중 `AlreadyRunning` 231회 관측.
- R12 `unshare -rm` 읽기 전용 bind mount 모의 실행: 가짜 설정 폴더를 읽기 전용 마운트 후 `Runner.request`·`add_symbol` 호출 → 둘 다 `[Errno 30] Read-only file system`, `settings_log` 에 `FILE_ERROR` 2행, 설정 파일 바이트·메모리 시드(`1000000.0`) 불변, `.cfg-*` 임시 파일 없음 (`R12_UNSHARE_VERIFIED`).
- 전체 가짜 키움 단위·통합 시험:

```bash
python3.10 -X utf8 -m unittest discover -s v29live/tests -t . -v
# Ran 312 tests in 433.831s
# OK (skipped=1)
```
- 실행 312, 통과 311, 건너뜀 1 (`test_engine_repro.RealDataRepro.test_475050_fills_byte_identical`, `V29_REPRO_CSV` 미설정), 실패 0, 오류 0. 실전·모의 주문 0건.

### 미검증 (이번에도)

- 외부 알림(텔레그램·대체 웹훅·dead-man ping)의 사람 수신: 미검증.
- 실제 키움 주문 수명주기(모의·실전): 미검증. 가짜 서버 시험으로 대체하지 않음.
- 실제 systemd 유닛 설치·`Restart=`·`WatchdogSec`·`OnFailure` 의 시스템 매니저 동작: 미검증 (설치 안 함).
- Windows(`msvcrt` 락 경로), 이전 코드가 새 열이 붙은 DB 를 여는지(롤백 호환), `ProtectSystem=full` 실제 유닛 내 동작: 미검증.

## item 76 — 세라핀 지적 4건·확인 사항 4건 문서 정정 (2026-12-13, 1/2단계)

기준 커밋 `3c90004a887a17aa59fb627161c316bc29bd33d3` (item 75 최종, 코드·설정 템플릿·유닛은 `6a1ef2b40508cab04792310d0531da126263f355` 와 동일).
수정한 파일: `v29live/DEPLOY_CHECKLIST.md`, `v29live/DEPLOY.md`, `v29live/VERIFY.md`(이 절).
코드(`.py`), 설정 템플릿(`.json`), systemd 유닛(`.service`) 파일은 바꾸지 않았다.
서버 설치·서비스 시작·재시작·실전 주문 0건·모의 주문 0건·실제 DB 복사 0건·비밀값/계좌번호 열람 및 기록 0건.

### 정정 내역 및 코드·유닛 대조 근거

1. **락 경합 후 자동 재시작 문서 충돌 정정**
   - 근거: `v29live/systemd/kiwoom-v29-live.service:22-25` (`Restart=on-failure`, `RestartSec=30`, `RestartPreventExitStatus=2 3`, line 12 `OnFailure=kiwoom-v29-live-alert@%n.service`), `v29live/__main__.py:67-71` (`AlreadyRunning` 시 종료 코드 `3` 반환).
   - 정정: `DEPLOY_CHECKLIST.md` C 「WAL 작업 사본」의 "systemd `Restart=` 가 있으면 복사가 끝난 뒤 다음 재시도에서 뜬다"는 충돌 문구를 제거하고, 종료 코드 3 에서는 `RestartPreventExitStatus=2 3` 으로 자동 재시작하지 않음을 명시. 복사·점검 뒤 사람이 서비스를 다시 시작하고 유닛 상태를 확인하는 절차(D8·E1)와 `DEPLOY.md` 4절을 일치시킴.
2. **백업 중 강제 종료 단정 정정**
   - 근거: `v29live/legacy_check.py:216-227` (`_make_copy_locked` 가 `_publish(out, dst)` 뒤 `published = True` 를 설정하나, `_publish` 내부 `os.link`/`os.rename` 완료 직후부터 line 509-513 해시 출력·`EXIT_OK` 직전까지의 `SIGKILL`·전원 단절 경계는 `except BaseException:` 으로 회수 불가), `legacy_check.py:240-251` (`_publish`), `legacy_check.py:508-513`.
   - 정정: `DEPLOY_CHECKLIST.md` C 「WAL 작업 사본」 및 `DEPLOY.md` 3.1·3.3 에서 "도중에 죽으면 `--dst` 는 생기지 않는다"는 단정 서술을 수정해, 내보내기 전 비정상 종료 시에는 `--dst` 가 생기지 않지만 검사 완료 후 `--dst` 공개 직후 경계에서 강제 종료되면 `--dst` 가 남아 있을 수 있음을 명시. **종료 코드 0 과 sha256 출력이 없으면 성공한 백업으로 간주하지 말고 사본 폴더의 `--dst` 와 `.v29-legacy-stage-*` 임시 파일을 확인**하도록 정정.
3. **텔레그램 설정 변경과 권한 (초기 준비 기본값 확정)**
   - 근거: `v29live/systemd/kiwoom-v29-live.service:29` (`ProtectSystem=full`, `ReadWritePaths=` 없음), `v29live/telegram_bot.py:334-357` (`on_confirm`), `v29live/runner.py:340-348` (`request` `FILE_ERROR`), `v29live/runner.py:368-377` (`add_symbol` `FILE_ERROR`), `v29live/config.py:296-335` (`write_symbol_value`, `_atomic_write`, `add_symbol`).
   - 정정: `DEPLOY_CHECKLIST.md`(B13·D9) 및 `DEPLOY.md`(5절·7절 R12·9절 질문 1)에 `/etc` 쓰기 제한으로 텔레그램 설정 변경이 `FILE_ERROR` 로 실패할 수 있음을 반영하고, **초기 준비 단계에서는 텔레그램 설정 변경을 사용하지 않고 승인된 사람이 설정을 변경(`--check`·재시작)하는 방식을 기본값**으로 명시. **실제 시스템 유닛에서의 쓰기 동작은 별도 검증 필요**로 표시(코드·유닛 무변경).
4. **감시견과 매매 락 경합 및 시작 직후 상태 확인 절차**
   - 근거: `v29live/watchdog.py:66-95, 197, 655` (`_default_lock_held` 비차단 `flock`), `v29live/lock.py:14-30` (`SingleInstance.acquire`), `v29live/__main__.py:67-71` (종료 코드 `3`), `v29live/systemd/kiwoom-v29-live.service:25` (`RestartPreventExitStatus=2 3`).
   - 정정: `DEPLOY_CHECKLIST.md`(C 「복사 전후 확인」 (e)·D8·E1) 및 `DEPLOY.md`(4절·7절 R5·9절 질문 2)에 감시견의 짧은 락 점검과 매매 서비스 시작이 겹치면 종료 코드 3 으로 끝나고 자동 재시작되지 않을 수 있음(임시 환경 재현, 운영 유닛 미검증)을 반영하고, **시작 직후 `systemctl status kiwoom-v29-live` 와 `systemctl status kiwoom-v29-live-watchdog` 및 `--watchdog-status` 를 함께 확인하는 절차**를 명시.
5. **세라핀 확인 사항 4건 반영 (`DEPLOY.md`·`DEPLOY_CHECKLIST.md`)**
   - `--check` 가 성공(종료 0)해도 실제 계좌 일치나 알림의 사람 수신을 확인하지 못하므로 설정값을 별도로 대조해야 함을 `DEPLOY.md` 2절·R2 및 `DEPLOY_CHECKLIST.md` B1 에 명시.
   - 일일 손실 한도는 새 주문을 멈추는 조건이지 실제 손실 최대치를 보장하지 않음을 `DEPLOY.md` 2.1·5절·R10 및 `DEPLOY_CHECKLIST.md` B7 에 명시 (`runner.py:830-856` `check_daily_loss`).
   - 실전 전 `min_cash_reserve_krw` 와 다른 프로그램의 `exclude_symbols` 결정이 필요함을 `DEPLOY.md` 2.1·5절·R7·R8 및 `DEPLOY_CHECKLIST.md` B3·B6 에 유지·보강.
   - 실제 외부 경보의 사람 수신, 운영 systemd 동작, 실제 키움 접수·부분체결·취소 수명주기가 여전히 미검증임을 `DEPLOY.md` R3~R5·8절 및 `DEPLOY_CHECKLIST.md` 「미검증으로 남는 것」에 명시.

### 확인 (문서 정정 후 비코드 변경 확인)

- `git diff --stat 3c90004 -- . ':(exclude)*.md'` 및 `git diff --stat 6a1ef2b -- . ':(exclude)*.md'` 로 코드·설정 템플릿·유닛 파일 무변경 확인(2단계 교차 검증 워커가 전체 테스트·독립 대조 및 `main` push 수행).
- 실전 주문 0건, 모의 주문 0건, 실제 DB 복사 0건.

### 미검증 (이번에도)

- 실제 외부 경보(텔레그램·대체 웹훅·dead-man ping)의 사람 수신: 미검증.
- 운영 systemd 동작(시스템 매니저 설치·`Restart=`·`RestartPreventExitStatus=2 3`·`WatchdogSec`·`OnFailure`·`ProtectSystem=full`·감시견 락 경합): 미검증.
- 실제 키움 접수·부분체결·취소·취소 확인 수명주기(모의·실전): 미검증.

## item 77 — 감시견 점검 명령 충돌 정정 및 `--watchdog-status`·전체 시험 확인 (2026-12-13, 1/2단계)

기준 커밋 `6974b030f03a65a52157865a6b6c3530841ce5a6` (item 76 최종; 코드·설정 템플릿·유닛은 `6a1ef2b40508cab04792310d0531da126263f355` 와 동일).
수정한 파일: `v29live/DEPLOY_CHECKLIST.md`, `v29live/DEPLOY.md`, `v29live/VERIFY.md`(이 절).
코드(`.py`), 설정 템플릿(`.json`), systemd 유닛(`.service`) 파일은 바꾸지 않았다 (`git diff --stat 6974b03 -- . ':(exclude)*.md'` 및 `git diff --stat 6a1ef2b -- . ':(exclude)*.md'` 출력 없음).
서버 설치·서비스 시작/재시작·실전 주문 0건·모의 주문 0건·실제 DB 복사 0건·비밀값/계좌번호 열람 및 기록 0건. (`git push` 는 2단계 교차 검증 워커가 독립 대조 후 수행.)

### 1. D3 충돌 정정 내역 및 코드 대조 근거

- **기존 충돌**: `DEPLOY_CHECKLIST.md` D3 이 상주 감시견 시작 뒤 `--watchdog-once` 로 `NOT_STARTED`/정상을 확인하라고 안내한 반면, 같은 문서 하단(191행)은 "상주 감시견이 도는 동안에는 `--watchdog-once` 를 쓰지 않는다 (같은 상태 파일을 쓰고 알림을 보냄). 수동 점검은 `--watchdog-status`" 로 금지해 서로 충돌함.
- **코드 대조 근거** (`v29live/__main__.py:37-58`, `v29live/watchdog.py:66-95, 445, 909-916, 1248-1314`):
  - `--watchdog-once` (`watchdog.py --once`)는 `Watchdog.check_once(ping=False)` 를 실행하므로 `_maybe_probe_fallback`·`_notify` 전송, `_beat_self` 갱신, `_save_state()` 를 통한 상태 파일 `<heartbeat>.watchdog.json` 덮어쓰기(`_atomic_write_json`)를 수행해 상주 감시견과 충돌하며, `--json` 없는 기본 출력은 `healthy=%s incidents=%d` 만 출력해 `NOT_STARTED` 도 보이지 않음.
  - `--watchdog-status` (`watchdog.py --status`)는 `Watchdog.detect()` 만 실행하는 읽기 전용 점검이다: 상태 파일을 쓰지 않고, 알림·probe·ping 을 보내지 않으며, DB 는 `file:<db_path>?mode=ro` 읽기 전용으로 열고(`_inspect_db`), 락 파일은 `_default_lock_held` 로 존재할 때만 비차단 `flock(LOCK_EX | LOCK_NB)` 을 잠깐 확인 후 바로 푼다(미존재 시 파일 생성·열기 없이 `False`, D3 시점은 매매 유닛 시작 전이라 경합 대상 없음). 출력 JSON 에 `process.state`·`watchdog_self`·`incidents`·`healthy`·`fallback_receipt`·`deploy_warnings` 를 담고 종료 코드 `0`(`healthy=true`) / `1`(`healthy=false`) / `2`(설정 오류)를 반환함.
- **문서 정정**:
  - `DEPLOY_CHECKLIST.md`(제목·D3·하단 안내): D3 을 감시견 유닛 시작 → `systemctl status kiwoom-v29-live-watchdog` (`active (running)`) 확인 → 읽기 전용 `--watchdog-status` 로 `process.state=NOT_STARTED`(이전 정상 종료 heartbeat 가 남은 교체 배포면 `STOPPED_CLEAN`), `healthy=true`, `incidents=[]`, `watchdog_self.seq>=1`, `fallback_receipt.ok=true`, `deploy_warnings=[]`(종료 코드 0) 확인 뒤 매매 유닛 시작으로 정정하고, 상주 감시견 실행 중 `--watchdog-once` 금지를 명시. 하단 안내도 `--watchdog-once` 가 상태 파일 덮어쓰기·알림/probe 전송 외에 기본 출력에서 `NOT_STARTED` 를 표시하지 않는 점과 상주 감시견 정지 상태 단독 점검용임을 명확히 적음.
  - `DEPLOY.md`(제목·개요·1절·4절·7절 R5): 같은 D3 순서·`--watchdog-status` 점검과 상주 감시견 실행 중 `--watchdog-once` 금지 원칙을 일치시킴. (`VERIFY.md` 의 기존 기록에는 배포 절차 충돌 문구 없음 확인; `483`행은 과거 `test_independent_monitoring` 시험 기록.)

### 2. `--watchdog-status` 및 초기 `NOT_STARTED` 검증 (Python 3.10.12, 격리 임시 디렉터리)

실전 설정·실전 DB·실전 계좌를 건드리지 않고 임시 디렉터리의 가짜 설정·가짜 DB·127.0.0.1 loopback 웹훅으로 직접 실행해 확인했다.

1. **감시견 기동 전 초기 상태 (dryrun 임시 설정, heartbeat 없음, DB 없음)**:
   - `python3.10 -X utf8 -m v29live --config <임시> --watchdog-status` → 종료 코드 `0`, `"process": {"state": "NOT_STARTED", "pid": null, "started_at": null, "start_age_s": null}`, `"healthy": true`, `"incidents": []`, `"watchdog_self": {}`. 임시 폴더 파일 목록 `['config.json']` 불변(쓰기 0).
2. **상주 감시견 실행 중 `NOT_STARTED` (real 임시 설정 + loopback 웹훅 `--fallback-test`/`--fallback-confirm` 완료 + 빈 DB `open_orders=0` + `v29live.watchdog` 백그라운드 프로세스 실행 중)**:
   - `python3.10 -X utf8 -m v29live --config <임시> --watchdog-status` → 종료 코드 `0`, `process.state: "NOT_STARTED"`, `healthy: True`, `incidents: []`, `fallback_receipt.ok: True`, `deploy_warnings: []`, `watchdog_self.pid` = 상주 감시견 PID 일치. 연속 2회 호출 시 `watchdog_self.seq` `1` → `3` 으로 상주 감시견 갱신 확인.
3. **상태 파일 무변경 및 `--watchdog-once` 대조**:
   - `Watchdog.check_once(ping=False)` 직후 `--watchdog-status` 실행 시 `<heartbeat>.watchdog.json` 내용 완전 불변 (`state_file_unchanged: True`, 종료 코드 `0`, `state="NOT_STARTED"`).
   - 이어서 `--watchdog-once` 실행 시 stdout 은 `healthy=True incidents=0` 만 출력(`NOT_STARTED` 미표시)했고 `<heartbeat>.watchdog.json` 을 덮어씀 (`state_file_unchanged_after_once: False`).
4. **교체 배포 `clean_shutdown` 경계 확인**:
   - `clean_shutdown=true` 인 기존 heartbeat 가 남은 임시 디렉터리에서 `--watchdog-status` → 종료 코드 `0`, `process.state: "STOPPED_CLEAN"`, `healthy: True`. (`PROCESS_DOWN` 시 종료 코드 `1`·상태 파일 미생성·알림 미전송은 기존 단위 시험 `TestSystemdUnitFiles.test_status_cli_is_read_only` 통과로 확인.)

### 3. 최종 전체 시험 실행 (GCP 환경, Python 3.10.12, 가짜 키움 전용, 실전·모의 주문 0건)

문서 정정 후(`DEPLOY_CHECKLIST.md`·`DEPLOY.md` 반영 뒤, `VERIFY.md` 기록 직전; `.py`/`.service`/`.json` 무변경) 전체 단위·통합 시험을 실행했다.

```text
$ python3.10 -X utf8 -m unittest discover -s v29live/tests -t . -v
...
test_475050_fills_byte_identical (v29live.tests.test_engine_repro.RealDataRepro) ... skipped 'V29_REPRO_CSV 가 없으면 실제 데이터 재현은 건너뜀'
...
----------------------------------------------------------------------
Ran 312 tests in 399.615s

OK (skipped=1)
```

- 실행 `312`건, 통과 `311`건, 건너뜀 `1`건 (`test_engine_repro.RealDataRepro.test_475050_fills_byte_identical`, `V29_REPRO_CSV` 미설정), 실패 `0`건, 오류 `0`건. 종료 코드 `0`.

### 미검증 유지 (item 76 과 동일, 삭제 없음)

- 실제 외부 경보(텔레그램·대체 웹훅·dead-man ping)의 사람 수신: 여전히 **미검증**.
- 운영 systemd 동작(시스템 매니저에서의 실제 설치·`Restart=`·`RestartPreventExitStatus=2 3`·`WatchdogSec`·`OnFailure`·`ProtectSystem=full`·감시견 락 경합): 여전히 **미검증**.
- 실제 키움 접수·부분체결·취소·취소 확인 수명주기(모의·실전): 여전히 **미검증**.

## item 78 — 서버 설치 준비 (2026-12-14 KST, 1/2단계: 설치와 기록)

풀이님 승인 범위 = **설치 준비까지**. 서비스 시작·enable·실전 주문·`mode=real`·실전 계좌 조회·텔레그램/웹훅 전송·`--watchdog-once`·
`--fallback-test` 는 하지 않았다. 독립 검증과 push 는 다음 단계(2/2) 몫이다. 계좌번호·키 내용·토큰·웹훅 주소는 적지 않는다.
서비스 사용자 계정 이름은 공개 저장소라 `<서비스 사용자>` 로 적는다 (키 파일을 소유한 기존 운영 계정. 새 사용자는 만들지 않았다).

### 0. 설치 전 상태 (읽기만 함, 2026-12-13T19:49Z)

- `/opt/kiwoom-v29-live`, `/etc/kiwoom-v29-live`, `/var/lib/kiwoom-v29-live`: **없음**.
- `/etc/systemd/system/kiwoom-v29-live{,-watchdog,-alert@}.service`: **없음**. `/etc/systemd/system`·`/lib/systemd/system` 에 `kiwoom` 이름 유닛 없음.
- 이름에 `kiwoom`·`v29` 가 들어간 계정 없음.
- 운영 v29 DB(`v29live*.db*`): 서버에 없음 (예전 작업의 시험용 임시 폴더 사본만 있음) → **백업할 기존 DB 없음**(C1·C2·C5 해당 없음, 기존 백업 무변경).
- 실행 중 서비스 38개(빗썸·매직스플릿 텔레그램·메리츠·토스·bot-office·bot-updater 등), 타이머 24개 목록을 기록해 두고 설치 뒤 비교 → **같음**(아래 4절).
- daemon-reload 전에 `NeedDaemonReload=yes` 인 서비스·타이머 유닛 없음 확인 (reload 가 다른 유닛의 미반영 변경을 끌어들이지 않음).

### 1. 배포본 (DEPLOY.md 1.1·1.2·1.3)

```text
sudo install -d -o <서비스 사용자> -g <서비스 사용자> -m 0755 /opt/kiwoom-v29-live
git clone --no-checkout -q <서버의 저장소 체크아웃> /opt/kiwoom-v29-live      # <서비스 사용자> 로
git checkout -q --detach 6af867017cd75a1fa1af5cc72ad3214390c23865
git rev-parse HEAD             → 6af867017cd75a1fa1af5cc72ad3214390c23865
git status --porcelain         → (출력 없음)
git merge-base --is-ancestor 6a1ef2b40508cab04792310d0531da126263f355 HEAD → ancestor-ok
git diff --stat 6a1ef2b4… HEAD -- . ':(exclude)*.md' → (출력 없음)
sha256sum v29live/engine_v29.py → b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3
sha256sum -c <DEPLOY.md 1.2 표 22줄>  → 22개 모두 OK (종료 0)
```

- 시험 (A3, 배포 경로, Python 3.10.12, `PYTHONDONTWRITEBYTECODE=1`): `python3 -X utf8 -m unittest discover -s v29live/tests -t .` →
  `Ran 312 tests in 388.605s` / `OK (skipped=1)` (건너뜀은 `V29_REPRO_CSV` 미설정 재현 시험). 시험의 외부 주소는 `127.0.0.1`·`*.invalid`·
  가짜 키움 문자열뿐임을 실행 전에 확인. 시험 뒤 `git status --porcelain` 출력 없음.

### 2. 설정 파일 (`/etc/kiwoom-v29-live/config.json`)

`config.example.json` 을 그대로 복사하고 **`kiwoom.appkey_file`·`kiwoom.secretkey_file` 두 줄만** 서버의 기존 키 파일 경로
(`/home/<서비스 사용자>/keys/<…>_appkey.txt`·`_secretkey.txt`, 파일 이름에 계좌형 숫자가 있어 적지 않음)로 채웠다. 키 파일 내용은
열거나 출력하지 않았다(`stat` 으로 권한 `0600`, 소유자 = 서비스 사용자, 일반 파일임만 확인). 템플릿 대비 **값이 다른 키는 이 두 개뿐**
(2/2단계 정정: 글자 단위 `diff` 는 JSON 을 다시 써서 `market.special_sessions`·`symbols` 의 줄바꿈 모양도 다르게 나온다. 값은 같다 — JSON 을 읽어 키별로 비교하면 `kiwoom.appkey_file`·`kiwoom.secretkey_file` 만 다름).

| 키 | 값 |
|---|---|
| `mode` | `dryrun` |
| `real_confirm` | `""` |
| `quote_env` | `mock` (템플릿 그대로) |
| `risk.unknown_order_link` | `halt` |
| `risk.allow_real_without_fallback_webhook` | `false` |
| `symbols` | `475050`, seed `1000000`, core_ratio `0.19`, KOSPI, etf true, enabled true |
| `db_path`·`lock_path`·`log_path`·`heartbeat_path` | 템플릿 그대로 `/var/lib/kiwoom-v29-live/…` (서로 다름) |

**비어 있는 설정** (값을 모르거나 결정 전이라 비워 둠): `account_no`, `account_label`, `telegram.token_file`, `telegram.chat_id`,
`telegram.allowed_user_ids`, `risk.alert_fallback_webhook`, `risk.alert_fallback_log_path`, `risk.watchdog_ping_url`, `exclude_symbols`(빈 목록),
`risk.min_cash_reserve_krw`(템플릿 0, 결정 필요). 텔레그램 토큰은 서버에 다른 봇(매직스플릿) 것만 있어 공유하지 않았다(409 충돌 위험, R6).

권한: 폴더 `root:<서비스 사용자> 0750`, 파일 `root:<서비스 사용자> 0640` (서비스 사용자는 읽기만. 텔레그램 설정 변경은 R12 기본값대로 쓰지 않음).

### 3. systemd 유닛

```text
sed 's/^User=CHANGE_ME_USER$/User=<서비스 사용자>/' 로 3개 생성 (WorkingDirectory·설정 경로는 템플릿 그대로)
sudo install -o root -g root -m 0644 -t /etc/systemd/system kiwoom-v29-live.service kiwoom-v29-live-watchdog.service kiwoom-v29-live-alert@.service
sudo systemctl daemon-reload
```

- A4: `diff v29live/systemd/<유닛> /etc/systemd/system/<유닛>` → 3개 모두 `User=` 한 줄만 다름.
- `systemd-analyze verify` (두 서비스 유닛): kiwoom 유닛에 대한 경고·오류 없음 (다른 유닛 파일 읽기 권한 경고만 출력).
- 상태 (daemon-reload 뒤):
  - `kiwoom-v29-live.service`: `LoadState=loaded ActiveState=inactive SubState=dead UnitFileState=disabled NeedDaemonReload=no`
  - `kiwoom-v29-live-watchdog.service`: 같음 (`inactive`/`disabled`)
  - `kiwoom-v29-live-alert@.service`: `static` (템플릿, 인스턴스 없음)
  - `systemctl list-timers --all` 에 kiwoom 타이머 없음. `/var/lib/kiwoom-v29-live` 는 아직 없음 (`StateDirectory=` 는 첫 시작 때 만들어짐).
- **하지 않음**: start·restart·enable·`--now`·try-restart·preset, OnFailure 인스턴스 실행.

### 4. 점검 (실행 전에 코드로 읽기 전용임을 확인)

- `--check` (`__main__.py` `check`: 설정 로드·엔진 계산·경고 출력만, 네트워크·키·DB 안 씀):
  `python3 -X utf8 -m v29live --config /etc/kiwoom-v29-live/config.json --check` → **종료 0**, BLOCKED 없음.
  출력: `mode=dryrun quote_env=mock db=/var/lib/kiwoom-v29-live/v29live.db …`, `475050 seed=1,000,000 core_ratio=19.00% 코어=600,000 현금=400,000 1층=114,000 f_lock=False`,
  WARNING 4줄 (대체 웹훅 없음 / 대체 로그 없음 / 텔레그램·웹훅 모두 없음 / ping URL 없음) — 모두 위 "비어 있는 설정" 때문이며 dryrun 준비 단계에서는 의도.
- `--watchdog-status` (`watchdog.py main --status`: `detect()` 만, 알림·상태 파일 쓰기 없음, DB 는 `mode=ro`):
  → **종료 0**, `process.state=NOT_STARTED`, `healthy=true`, `incidents=[]`, `watchdog_self={}`(감시견 미시작), `fallback_receipt.ok=false`(웹훅 미설정),
  `deploy_warnings` 2줄(ping 없음·수신 확인 안 됨). 실행 뒤 `/var/lib/kiwoom-v29-live` 생기지 않음.
- 돌리지 않은 것: `--watchdog-once`·`--fallback-test`·`--fallback-confirm`(전송·상태 파일 쓰기), 매매 실행(키움 호출), `legacy_check copy/report`(대상 DB 없음).
- 설치 뒤 실행 중 서비스 목록·타이머 목록이 설치 전과 같음.

### 5. 되돌리는 방법 (서비스를 시작하지 않았으므로 파일만 지우면 됨)

```text
sudo rm /etc/systemd/system/kiwoom-v29-live.service /etc/systemd/system/kiwoom-v29-live-watchdog.service /etc/systemd/system/kiwoom-v29-live-alert@.service
sudo systemctl daemon-reload
sudo rm -r /etc/kiwoom-v29-live
sudo rm -r /opt/kiwoom-v29-live
```
키 파일·다른 서비스·기존 DB 는 이번에 바꾸지 않았으므로 되돌릴 것이 없다.

### 6. 남은 확인·결정 (실전 전)

- 시작 전 채울 값: 위 "비어 있는 설정". 특히 `account_no`(dryrun 에서는 불필요), 대체 웹훅·ping·v29 전용 텔레그램 봇.
- 키 파일은 같은 계좌의 다른 프로그램(매직스플릿)이 쓰는 키와 같은 파일이다. 두 프로그램이 같은 앱키로 토큰을 따로 발급할 때 서로의 토큰에
  영향이 있는지 확인 필요(미확인). 또 `quote_env=mock`(모의 시세 서버)과 실전 앱키 조합이 dryrun 시세 조회에서 통하는지 미확인 — 시작 전 결정 필요.

### 미검증 유지

- 실제 외부 경보(텔레그램·대체 웹훅·dead-man ping)의 사람 수신: 여전히 **미검증**.
- 운영 systemd 실제 시작·`Restart=`·`RestartPreventExitStatus=2 3`·`WatchdogSec`·`OnFailure`·`ProtectSystem=full`·감시견 락 경합: 유닛은 **설치만** 했고 시작하지 않아 여전히 **미검증**.
- 실제 키움 주문 수명주기(접수·부분체결·취소·취소 확인, 모의·실전): 여전히 **미검증**.

## item 78 — 독립 검증 (2026-12-14 KST, 2/2단계)

설치한 워커와 다른 검증자가 1/2단계 기록을 믿지 않고 서버에서 **읽기 전용**으로 다시 확인했다. 서비스 start·restart·enable,
주문, 키움·텔레그램·웹훅 호출, `--watchdog-once`, `--fallback-test`, mode 변경, 설치물 수정, 키 파일 열람은 하지 않았다.
검증 대상 커밋: 1/2단계 기록 커밋 `328411b4fcb2660733ff03f6f69d156a9462430f`(기준 `6af867017cd75a1fa1af5cc72ad3214390c23865`, 차이는 `VERIFY.md` 뿐).

**판정: PASS** (설치물은 지시 범위·DEPLOY.md 와 맞음). 아래 지적 V1 은 이 문서에서 정정했고, V2~V5 는 설치물을 고치지 않고
시작 전 확인·결정 항목으로 남긴다.

### 1. 배포본

- `/opt/kiwoom-v29-live`: `git rev-parse HEAD` → `6af867017cd75a1fa1af5cc72ad3214390c23865`, `git status --porcelain --ignored` → 출력 없음
  (`__pycache__` 등 무시 파일도 없음), `merge-base --is-ancestor 6a1ef2b…` → `ancestor-ok`, `git diff --stat 6a1ef2b… HEAD -- . ':(exclude)*.md'` → 출력 없음.
- `sha256sum v29live/engine_v29.py` → `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`.
- DEPLOY.md 1.2 표를 이 저장소 문서에서 뽑아 `sha256sum -c` → 22줄 모두 OK (실패 0).
- 소유·권한: `/opt` `root:root 0755`, `/opt/kiwoom-v29-live`·`v29live/` `<서비스 사용자>:<서비스 사용자> 0755` (V2 참고).
- 시험(이 검증 워크트리, 코드는 배포본과 같음 — `git diff --stat 6af8670 HEAD -- . ':(exclude)*.md'` 출력 없음):
  `PYTHONDONTWRITEBYTECODE=1 python3 -X utf8 -m unittest discover -s v29live/tests -t .` → `Ran 312 tests in 397.108s` / `OK (skipped=1)` (종료 0, 건너뜀은 `V29_REPRO_CSV` 미설정 재현 시험). 시험 뒤 `git status` 는 `VERIFY.md` 편집만.

### 2. 설정 (`/etc/kiwoom-v29-live/config.json`)

- 폴더 `root:<서비스 사용자> 0750`, 파일 `root:<서비스 사용자> 0640` 일반 파일 (1/2단계 기록과 같음. 서비스 사용자는 쓰기 불가 = R12 기본값).
- JSON 을 읽어 템플릿과 키별 비교 → 다른 키는 `kiwoom.appkey_file`·`kiwoom.secretkey_file` 둘뿐 (V1).
- 값: `mode=dryrun`, `real_confirm=""`, `quote_env=mock`, `risk.unknown_order_link=halt`, `risk.allow_real_without_fallback_webhook=false`,
  `symbols` = `475050` 하나(seed `1000000`, core_ratio `0.19`, KOSPI, etf, enabled), `account_no`·`account_label` 빈 값,
  `db_path`·`lock_path`·`log_path`·`heartbeat_path` 네 경로 서로 다름(모두 `/var/lib/kiwoom-v29-live/` 아래),
  텔레그램·대체 웹훅·대체 로그·ping 빈 값, `exclude_symbols=[]`, `min_cash_reserve_krw=0`.
- 키 파일: 경로 두 개 모두 서비스 사용자 홈의 `keys/` 아래, 일반 파일 `0600`, 소유자 = 서비스 사용자 (`os.stat` 만. 내용은 열지 않음).
  `keys/` 폴더 `0700`, 홈 폴더 `0750` 서비스 사용자 소유. 세 유닛 모두 `ProtectHome=` 이 없어 서비스가 읽을 수 있다.

### 3. systemd 유닛

- `/etc/systemd/system/kiwoom-v29-live{,-watchdog,-alert@}.service`: `root:root 0644`. `diff v29live/systemd/<유닛> /etc/systemd/system/<유닛>` →
  세 개 모두 `User=CHANGE_ME_USER` → `User=<서비스 사용자>` 한 줄만 다름.
- `systemctl show`: 매매·감시견 둘 다 `LoadState=loaded ActiveState=inactive SubState=dead UnitFileState=disabled NeedDaemonReload=no`,
  alert@ 는 `static`. `list-units --all 'kiwoom*'` → 0개(인스턴스 없음), `*.wants/` 에 kiwoom 링크 없음, `list-timers --all` 에 kiwoom·v29 없음.
- `ps` 에 v29live·kiwoom 프로세스 없음. `/var/lib/kiwoom-v29-live` 없음.
- `sudo systemd-analyze verify` (두 서비스 유닛) → kiwoom 유닛에 대한 줄 없음 (systemd 249).
- 시작 때 상태 폴더: 매매·감시견 유닛 모두 `StateDirectory=kiwoom-v29-live` 라 systemd 가 첫 시작 때 `/var/lib/kiwoom-v29-live` 를
  `User=` 소유(기본 0755)로 만든다. db·lock·log·heartbeat 네 경로가 모두 그 안이고, `ProtectSystem=full` 은 `/usr`·`/boot`·`/efi`·`/etc` 만
  읽기 전용으로 하므로 `/var/lib` 쓰기는 막히지 않는다 (유닛 내용으로 판단. 시작하지 않았으므로 실측 아님).
  alert@ 유닛에는 `StateDirectory=` 가 없다 (폴더가 아직 없을 때 실행되면 상태 파일 쓰기가 실패할 수 있음 — 미검증).
- 다른 서비스: 실행 중 서비스 38개·타이머 24개 (1/2단계 기록과 같은 수), 실행 중 서비스 모두 `NeedDaemonReload=no`.
  실패 상태 유닛은 `bot-office-assets.service` 하나인데, 타이머로 도는 구글 시트 읽기 작업이 시트 값 형식 오류로 12/10 이후 반복해서
  실패해 온 것(journal 에 실패 112건)이라 이번 설치와 관계없다. 설치 시각(20:04Z) 무렵 `/etc/systemd/system` 아래에서 바뀐 파일은 kiwoom 유닛 3개뿐
  (`orca-worker.service` enable 링크는 19:40Z, 설치 전 점검 시각 19:49Z 보다 앞서고 kiwoom 과 무관).

### 4. 점검 명령 (코드로 읽기 전용임을 먼저 확인)

- `--check` (`__main__.py` `check()`): `C.load`(설정 읽기) → `Trader(make_cfg(s))`(엔진 계산) → 경고·BLOCKED 출력. 파일 쓰기·DB·키·네트워크 없음.
- `--watchdog-status` (`watchdog.py` `main --status`): `Watchdog.__init__`(상태 파일 읽기만) → `detect()` → 출력. `_inspect_db` 는
  `file:…?mode=ro`, DB 가 없으면 열지 않음. `_default_lock_held` 는 락 파일이 없으면 열지 않음(`O_CREAT` 없음). 알림·ping·상태 저장 없음.
- 실행 (배포 경로, `PYTHONDONTWRITEBYTECODE=1 python3 -B`):
  - `--check` → 종료 0, BLOCKED 없음, `mode=dryrun quote_env=mock …`, `475050 seed=1,000,000 core_ratio=19.00% 코어=600,000 현금=400,000 1층=114,000 f_lock=False`,
    WARNING 4줄 (1/2단계 기록과 같음).
  - `--watchdog-status` → 종료 0, `process.state=NOT_STARTED`, `healthy=true`, `incidents=[]`, `watchdog_self={}`, `fallback_receipt.ok=false`
    (`대체 웹훅 미설정`), `deploy_warnings` 2줄, `db.readable=true`·`open_orders=0` (1/2단계 기록과 같음).
  - 실행 뒤 `/var/lib/kiwoom-v29-live` 여전히 없음, 배포본 `git status --porcelain --ignored` 출력 없음.

### 5. 지적

- **V1 (문서, 정정함)**: 1/2단계 2절 "템플릿 대비 `diff` 는 이 두 줄뿐" → 글자 단위 diff 에는 JSON 줄바꿈 차이도 나온다. 값 기준으로 고쳐 적었다.
- **V2 (권한, 설치물 무수정)**: 코드 경로 `/opt/kiwoom-v29-live` 가 서비스 사용자 소유라 매매 프로세스나 같은 계정의 다른 작업이 실행 코드를
  바꿀 수 있다. 해시 대조는 대조한 순간만 보증한다. DEPLOY.md 는 소유자를 정하지 않았고, 코드 안에 배포본을 고치는 기능은 없다
  (🚀 버튼은 정보 표시만, DEPLOY.md 5절). 또 서비스 사용자는 다른 작업에도 쓰는 기존 운영 계정이다(유닛의 `NoNewPrivileges=true` 가 서비스 안에서의
  권한 상승은 막는다). 시작 전 결정: 코드 경로를 `root` 소유로 바꿀지, 아니면 시작 직전에 DEPLOY.md 1.1 대조를 다시 하는 것으로 갈음할지.
- **V3 (시작 전 확인: `quote_env=mock` + 실전 키)**: dryrun 에서 `build_client` 는 `env = quote_env` 이므로(`runner.py` `build_client`)
  시세 조회와 토큰 발급(au10001)을 `https://mockapi.kiwoom.com` 으로 보내고, 키는 설정의 키 파일(= 실전 앱키)을 쓴다. 코드에는 키가 모의용인지
  실전용인지 확인하는 부분이 없다. dryrun 은 `Broker` 를 만들지 않아(`mode in ("mock","real")` 일 때만) 주문·계좌 조회는 없다.
  모의 서버가 실전 앱키를 받지 않으면 `ensure_token` 이 `토큰 발급 실패` 로 `KiwoomError` 를 내고, 종목 조회 실패가 5회 이어지면
  `paused` 가 되지만 시세 폴링은 계속되므로 **매분 토큰 발급 시도가 장 시간 내내 반복**되고 dryrun 결과(시세·가상 체결)는 하나도 생기지 않는다.
  모의 서버 발급은 실전 서버(`api.kiwoom.com`)와 다른 주소이므로 이 조합이 매직스플릿의 실전 토큰에 닿는 코드 경로는 없다(서버 쪽 정책은 코드로 확인 불가).
  → 시작 전 결정: (a) 모의투자용 앱키를 따로 두고 그 파일을 지정, 또는 (b) `quote_env=real` (아래 V4 위험 포함).
- **V4 (시작 전 확인: 같은 앱키를 매직스플릿과 공유)**: `quote_env=real`(또는 이후 `mode=real`)이면 v29 가 매직스플릿과 같은 앱키로
  `api.kiwoom.com` 에서 따로 토큰을 받는다. v29 는 폐기(au10002)를 부르지 않는다(`kiwoom_client.py` 머리말). 하지만 키움이 같은 앱키의 새 발급 때
  이전 토큰을 무효로 하는지는 코드로 알 수 없다. 만약 무효로 한다면 코드상 영향:
  매직스플릿 조회(`kiwoom.py` `_read`, `can_retry`)는 8005 를 받으면 한 번 재로그인하지만, 매직스플릿 **주문**(`_request`, ORDER_IDS)에는 재발급 경로가
  없어 그 주문이 토큰 오류로 실패한다. 반대로 매직스플릿 재로그인은 v29 토큰을 무효로 만들고, v29 는 `TOKEN_ERRORS`(8005·8001·8003, 미확인 코드)에서
  조회마다 한 번 강제 재발급하므로 **두 프로그램이 번갈아 재발급하는 상황**이 생길 수 있다. v29 는 만료 600초 전에도 정기 재발급한다.
  → 시작 전 결정: v29 전용 앱키를 발급받아 쓰거나, 키움 문서·문의로 "같은 앱키 다중 토큰 유지" 정책을 확인한 뒤 공유 여부를 정한다. 확인 전에는 v29 를
  `quote_env=real` 로 시작하지 않는 것을 권한다.
- **V5 (참고)**: 매매 유닛의 `Environment=KIWOOM_APPKEY_FILE=/etc/kiwoom-v29-live/appkey.txt`(·secretkey) 파일은 없다. 설정의
  `kiwoom.appkey_file`·`secretkey_file` 이 우선이라(`runner.py` `k.get("appkey_file") or os.environ…`) 지금은 쓰이지 않는다. 설정 두 줄을 비우면
  없는 파일을 읽어 시작 때 오류로 끝난다(안전한 쪽). DEPLOY_CHECKLIST B12 대조는 환경변수가 아니라 설정 경로로 한다.

### 6. 시작 전 확인 항목 (이번 검증에서 추가)

1. V3: dryrun 시세에 쓸 키를 정한다 (모의용 키 또는 `quote_env=real`). 지금 설정 그대로 시작하면 dryrun 이 시세를 받지 못할 수 있다.
2. V4: 매직스플릿과 같은 앱키 공유 시 토큰 무효화 여부 확인 또는 v29 전용 앱키. 확인 전 `quote_env=real`·`mode=real` 금지 권고.
3. V2: 코드 경로 소유자 결정, 시작 직전 DEPLOY.md 1.1 대조 재실행.
4. 1/2단계 6절의 빈 설정(대체 웹훅·ping·v29 전용 텔레그램 봇·`account_no`·`exclude_symbols`·`min_cash_reserve_krw`)은 그대로 남음.

### 확인하지 못한 것

- 1/2단계 0절(설치 전 상태, daemon-reload 전 `NeedDaemonReload`)은 지난 시점이라 다시 확인할 수 없다. 파일 시각·현재 상태가 기록과 모순되지 않음만 확인.
- 실제 시작 때 `StateDirectory` 생성·권한, alert@ 유닛 실행, 키움 서버의 모의/실전 키 처리와 다중 토큰 정책: 시작·API 호출 금지라 **미검증**.

### 미검증 유지

- 실제 외부 경보의 사람 수신, 운영 systemd 실제 시작·`Restart=`·`RestartPreventExitStatus=2 3`·`WatchdogSec`·`OnFailure`·`ProtectSystem=full`·
  감시견 락 경합, 실제 키움 주문 수명주기(모의·실전): 여전히 **미검증**.

## item 79 — 권한 분리 적용·점검 (2026-12-14 KST, 1/2단계: 적용과 기록)

기준 커밋 `5212d5c881a6f784cd14297af88705686e3cbd55` (item 78 최종, 코드·템플릿 기준 `6af867017cd75a1fa1af5cc72ad3214390c23865`).
적용 결과: **APPLIED** (항목 1~5 모두 적용 완료, 권한 차단 없음). 독립 교차 검증 및 `main` push 는 2/2단계 워커가 수행한다.

- **준수 확인**: 서비스 `start`/`restart`/`enable --now` 0회, dryrun 시작 0회, 실전 주문 0건, `mode=real` 전환 없음, 기존 키 재발급·폐기 없음, 키 값·토큰·계좌번호 열람 및 기록 0건, 매직스플릿 파일·키·DB·유닛 무변경, `git push` 미실시(`item79-privsep` 로컬 커밋만).

### 1. 배포 코드 잠금 (`/opt/kiwoom-v29-live`)

- `sudo -n chown -R root:root /opt/kiwoom-v29-live` 및 `sudo -n chmod -R go-w,a+rX /opt/kiwoom-v29-live` 적용.
- 디렉터리 `root:root 0755`, 코드 파일 `root:root 0644`.
- 권한 시험: `kiwoom-v29` 는 `engine_v29.py` 읽기(`test -r`) 성공, `/opt/kiwoom-v29-live` 및 `engine_v29.py` 쓰기(`test -w`) 모두 거부됨(item 78 V2 해소).

### 2. 전용 서비스 사용자 (`kiwoom-v29`)

- `sudo -n useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --comment "kiwoom-v29-live dedicated service user" kiwoom-v29`
- 확인: `uid=997(kiwoom-v29) gid=997(kiwoom-v29) groups=997(kiwoom-v29)`, 로그인 셸 `/usr/sbin/nologin`, 홈 `/nonexistent`, `sudo`/운영 그룹 미소속.

### 3. 전용 쓰기 경로 분리 및 설정·유닛 일치화

- `/var/lib/kiwoom-v29-live` 생성: `kiwoom-v29:kiwoom-v29 0750` (전용 서비스 사용자와 root 외 접근·쓰기 불가).
- 설정(`/etc/kiwoom-v29-live/config.json`) 쓰기 경로:
  - `db_path`: `/var/lib/kiwoom-v29-live/v29live.db`
  - `lock_path`: `/var/lib/kiwoom-v29-live/v29live.lock`
  - `log_path`: `/var/lib/kiwoom-v29-live/v29live.log`
  - `heartbeat_path`: `/var/lib/kiwoom-v29-live/v29live.heartbeat.json`
- `/etc/systemd/system/kiwoom-v29-live.service`, `kiwoom-v29-live-watchdog.service`, `kiwoom-v29-live-alert@.service` 3개 유닛 모두 일치화:
  - `User=kiwoom-v29`, `Group=kiwoom-v29`, `WorkingDirectory=/opt/kiwoom-v29-live`, `Environment=PYTHONDONTWRITEBYTECODE=1`
  - `StateDirectory=kiwoom-v29-live`, `StateDirectoryMode=0750`, `ReadWritePaths=/var/lib/kiwoom-v29-live` (`alert@.service` 포함)
  - `ProtectSystem=strict`, `ProtectHome=true`, `NoNewPrivileges=true`, `PrivateTmp=true`

### 4. 키·설정 읽기 제한 및 매직스플릿 분리

- 기존 키 파일(`<기존 운영 계정 홈>/keys/<…>_appkey.txt`·`_secretkey.txt`, 매직스플릿 `keys/` 와 inode 별개)은 내용을 읽거나 출력하지 않고 `install -o root -g kiwoom-v29 -m 0440` 로 `/etc/kiwoom-v29-live/appkey.txt`·`secretkey.txt` 에 복사했다(각 43바이트, item 78 V5 의 `KIWOOM_APPKEY_FILE`·`KIWOOM_SECRETKEY_FILE` 경로와 일치).
- `/etc/kiwoom-v29-live/config.json` 은 `kiwoom.appkey_file`·`secretkey_file` 만 위 `/etc/kiwoom-v29-live/*.txt` 경로로 갱신했고, `mode=dryrun`, `real_confirm=""`, `quote_env=mock`, `account_no=""`, `risk.unknown_order_link=halt`, `risk.allow_real_without_fallback_webhook=false`, `symbols=['475050']` 를 유지했다.
- 권한: `/etc/kiwoom-v29-live` `root:kiwoom-v29 0750`, `config.json` `root:kiwoom-v29 0640`, `appkey.txt`·`secretkey.txt` `root:kiwoom-v29 0440`.
- 격리 확인:
  - `kiwoom-v29`: `config.json`·`appkey.txt`·`secretkey.txt` 읽기 가능·쓰기 불가, `/var/lib/kiwoom-v29-live` 쓰기 가능, 기존 운영 계정 홈 및 매직스플릿 경로 접근 거부됨.
  - 비특권 기존 운영 계정: `/etc/kiwoom-v29-live/config.json`·`appkey.txt` 읽기 거부, `/var/lib/kiwoom-v29-live` 목록 조회 거부됨.
- 매직스플릿 무변경 확인: 매직스플릿 디렉터리·`keys/`·`data/` 및 기존 `keys/` 의 소유자·권한·mtime 변함없음, `magicsplit-telegram.service` `active (running)` 유지, 실행 중 서비스 39개·타이머 24개 유지.

### 5. 재대조 및 읽기 전용 `--check`

- **배포본 해시 재대조** (`/opt/kiwoom-v29-live`):
  - `sudo -n git -C /opt/kiwoom-v29-live rev-parse HEAD` → `6af867017cd75a1fa1af5cc72ad3214390c23865`
  - `sudo -n git -C /opt/kiwoom-v29-live status --porcelain --ignored` → 출력 없음
  - `sudo -n git -C /opt/kiwoom-v29-live merge-base --is-ancestor 6a1ef2b40508cab04792310d0531da126263f355 HEAD` → `ancestor-ok`
  - `DEPLOY.md` 1.2 표 22개 `sha256sum -c` → 22개 모두 `OK` (종료 코드 `0`)
- **systemd 유닛 재대조**:
  - `sudo -n systemctl daemon-reload` 뒤 `sudo -n systemd-analyze verify` → kiwoom 유닛 경고·오류 없음.
  - `systemctl show` 확인: 3개 유닛 모두 `User=kiwoom-v29`, `Group=kiwoom-v29`, `WorkingDirectory=/opt/kiwoom-v29-live`, `ProtectSystem=strict`, `ProtectHome=yes`, `StateDirectory=kiwoom-v29-live`, `StateDirectoryMode=0750`, `ReadWritePaths=/var/lib/kiwoom-v29-live`, `NoNewPrivileges=yes`, `PrivateTmp=yes`, `NeedDaemonReload=no`.
  - `ExecStart`: 매매 `-m v29live --config /etc/kiwoom-v29-live/config.json`, 감시견 `-m v29live.watchdog --config /etc/kiwoom-v29-live/config.json`, 알림 `-m v29live.watchdog --config /etc/kiwoom-v29-live/config.json --notify-unit-failure %i`.
  - 상태: `kiwoom-v29-live.service`·`kiwoom-v29-live-watchdog.service` 모두 `LoadState=loaded ActiveState=inactive SubState=dead UnitFileState=disabled`, `kiwoom-v29-live-alert@.service` `static`. `systemctl list-units --all 'kiwoom*'` 0건, 실행 프로세스 0건.
- **`kiwoom-v29` 권한 읽기 전용 점검**:
  - `(cd /opt/kiwoom-v29-live && sudo -n -u kiwoom-v29 env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 python3 -X utf8 -m v29live --config /etc/kiwoom-v29-live/config.json --check)` → 종료 코드 `0`, BLOCKED 없음, `mode=dryrun quote_env=mock db=/var/lib/kiwoom-v29-live/v29live.db heartbeat=/var/lib/kiwoom-v29-live/v29live.heartbeat.json`, `475050 seed=1,000,000 core_ratio=19.00% 코어=600,000 현금=400,000 1층=114,000 f_lock=False`, WARNING 4줄(웹훅·대체로그·텔레그램·ping 미설정).
  - `(cd /opt/kiwoom-v29-live && sudo -n -u kiwoom-v29 env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 python3 -X utf8 -m v29live --config /etc/kiwoom-v29-live/config.json --watchdog-status)` → 종료 코드 `0`, `process.state=NOT_STARTED`, `healthy=true`, `incidents=[]`, `deploy_warnings` 2줄.
  - 점검 뒤 `/var/lib/kiwoom-v29-live` 여전히 비어 있음(DB·락·로그·heartbeat 미생성), `/opt/kiwoom-v29-live` `git status --porcelain --ignored` 출력 없음.

### 남은 확인·미검증 (item 78 유지분)

- **해소됨**: item 78 V2(배포 코드 `root` 소유 잠금), V5(유닛 `KIWOOM_APPKEY_FILE`·`KIWOOM_SECRETKEY_FILE` 경로 파일 실재).
- **유지(시작 전 결정·확인 필요)**: item 78 V3(`quote_env=mock` + 실전 앱키 조합), V4(매직스플릿과 같은 앱키 공유 시 토큰 경합 위험), 빈 설정(`account_no`, 대체 웹훅, `watchdog_ping_url`, v29 전용 텔레그램 봇, `exclude_symbols`, `min_cash_reserve_krw`).
- **미검증 유지**: 실제 외부 경보 사람 수신, 운영 systemd 실제 기동 동작(`ProtectSystem=strict`·`ProtectHome=true`·`StateDirectoryMode=0750`·`Restart=`·`WatchdogSec`·`OnFailure`·락 경합), 실제 키움 주문 수명주기(모의·실전).

<a id="item80"></a>

## item 80 — 475050 오프라인 replay 검증 + 문서·예시 동기화 (2026-12-14 KST, 1/2단계: 실행·갱신)

기준 커밋 `81d940190f654764a3fac85ed55f136ea54b663e` (item 79 최종). `v29live/*.py` 와 `v29live/config.example.json` 은 수정하지 않았으며(`engine_v29.py` sha256 `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`), `v29live/systemd/*` 와 문서(`DEPLOY.md`·`DEPLOY_CHECKLIST.md`·`VERIFY.md`)만 갱신하고 로컬 브랜치 `item80-impl` 에 커밋한다(독립 교차 검증 및 `main` push 는 2/2단계 워커가 수행).

- **금지사항 준수 확인**: 서비스 시작·재시작·enable 0회, dryrun 시작 0회, 실전·모의 주문 0건, 토큰 발급 0건, `mode=real` 전환 없음, 매직스플릿 파일·키·DB 및 실서버 `/opt/kiwoom-v29-live`·`/etc/kiwoom-v29-live`·`/etc/systemd/system` 무변경, 비밀값·토큰·계좌번호 열람/기록 0건, `git push` 미실시.

### 1. 475050 CSV 기반 오프라인 `replay.py` 실행 (`unshare -rn` 네트워크 차단)

- **CSV 입력**: `/home/hatch/v29-domestic3/data/475050_1min_2024-2026_raw.csv`
  - sha256: `53fcb1b95928c0681ff26e8b4b073edcb26203a1190218ca1e00d7185aae992f`
  - 규모·기간: 전체 `268,591`줄(헤더 제외 `268,590`행), `689`거래일(`2024-01-30` ~ `2026-11-30`), 거래량>0 정규장 봉 `210,641`개.
- **실행 조건**: `unshare -rn` 네트워크 네임스페이스 격리(외부 NIC·라우팅 0, 주문 0건, 토큰 발급 0건), 종목 `475050`, 시드 `1,000,000`원, 코어 비율 `19%` (`0.19`), 시장 `KOSPI`, `--etf`, 임시 출력 디렉터리(`mktemp -d`, 종료 시 정리).
- **1) `replay.py` CLI 직접 실행 결과** (`f_lock=True` 기본값 — `replay.py:53` 이 `f_lock` 인자를 넘기지 않아 `Cfg` 기본 `True` 적용, `--end 9999-12-31`, 무배당):
  - 명령: `unshare -rn ... python3.10 -X utf8 -m v29live.replay --csv /home/hatch/v29-domestic3/data/475050_1min_2024-2026_raw.csv --code 475050 --seed 1000000 --ratio 0.19 --market KOSPI --etf --out "$TMPD/fills_cli.csv"`
  - stdout: `{"buy": 100, "sell": 73, "shares": 73, "layers": 7, "core": 0, "reserve": 149309, "vault": 309778}` (`fills_cli.csv` `174`줄 = 헤더 + `173`체결)
  - `v29.metrics(e)`: 최종 자산 `1,086,522.07원`, 최종 수익률 **`+8.65%`** (`0.0865220675`), CAGR `+2.97%`, 일별 종가 MDD **`33.24%`** (`0.3323696656`, `2025-08-11` ~ `2026-11-04`, 분봉 기준 `mdd_min=34.07%`), 총 체결 **`173`건** (매수 **`100`**건 / 매도 **`73`**건, 완결 거래 `92`건, `f_events=3`건).
- **2) 실전 설정 동일 조건(`f_lock=False`, `trader.make_cfg` 기준) 오프라인 replay 대조**:
  - 실전 프로그램(`trader.make_cfg`)은 F 1년 잠금을 쓰지 않으므로(`f_lock=False`), 같은 CSV·시드 `1,000,000원`·코어 `19%` 로 `replay.replay(..., Cfg(..., f_lock=False))` 도 함께 측정했다 (`replay.py` 코드는 미수정).
  - 무배당(`689`일 `2024-01-30` ~ `2026-11-30`): 최종 자산 `1,266,535.61원`, 최종 수익률 **`+26.65%`** (`0.2665356055`), CAGR `+8.70%`, 일별 종가 MDD **`32.31%`** (`0.3231126458`, `2026-02-23` ~ `2026-11-04`, 분봉 기준 `mdd_min=34.04%`), 총 체결 **`693`건** (매수 **`383`**건 / 매도 **`310`**건, 완결 거래 `362`건, `f_events=0`건, 종료 보유 `109`주 @`8,595`원, 코어 `285,512원` / 예비 `0원` / 금고 `44,169원`).
  - `symbols.json` 분배금(`2025-04-29=5`, `2026-04-29=60`) 포함 시: 최종 자산 `1,271,835.61원`, 최종 수익률 **`+27.18%`** (`0.2718356055`), 일별 종가 MDD **`31.95%`** (`0.3194554403`, 분봉 기준 `mdd_min=33.67%`), 분배금 `5,300원`, 체결 수 동일 `693`건(매수 `383` / 매도 `310`).

### 2. `DEPLOY.md` · `DEPLOY_CHECKLIST.md` · `v29live/systemd/*` item 79 상태 동기화

- `v29live/systemd/kiwoom-v29-live.service`, `kiwoom-v29-live-watchdog.service`, `kiwoom-v29-live-alert@.service` 3개 예시 유닛을 item 79 실배포(`/etc/systemd/system/kiwoom-v29*`)와 1:1 일치시켰다 (`diff -u` 출력 없음):
  - `User=kiwoom-v29`, `Group=kiwoom-v29`, `Environment=PYTHONDONTWRITEBYTECODE=1`, `StateDirectory=kiwoom-v29-live`, `StateDirectoryMode=0750`, `ReadWritePaths=/var/lib/kiwoom-v29-live`, `ProtectHome=true`, `ProtectSystem=strict`.
  - 갱신 sha256: `kiwoom-v29-live.service`=`f5c3da38e462365b5f80fd2e23d6d517673b52ed53f884d3cce29b2f9d994d5f`, `kiwoom-v29-live-watchdog.service`=`6536ed51e19e16b413eb582b4a2b6f490fde8d0f3cde451eb9d2636f788c8552`, `kiwoom-v29-live-alert@.service`=`44f7a509e380e459a60f099cccb9413838ca220f492ab68fd60d56e7cb11a987`.
- `v29live/DEPLOY.md` 및 `v29live/DEPLOY_CHECKLIST.md` 갱신:
  - `1.1`·`1.2` 대조 명령과 sha256 표(22개 파일 모두 검증 script `ALL 22 SHA256 OK`), `/opt/kiwoom-v29-live` (`root:root` 읽기·실행 전용), `/etc/kiwoom-v29-live/{config.json,appkey.txt,secretkey.txt}` (`root:kiwoom-v29 0750/0640/0440`), `/var/lib/kiwoom-v29-live` (`0750`) 반영.
  - **운영 규칙 명시**: `/etc`가 읽기 전용(`ProtectSystem=strict` + `root` 소유 `/etc/kiwoom-v29-live`)이므로 텔레그램에서 시드·코어비율·종목 변경(`FILE_ERROR`)이 차단되며, 초기·운영 중 모든 설정 변경은 승인된 사람이 `/etc/kiwoom-v29-live/config.json` 을 직접 수정한 뒤 `kiwoom-v29` 사용자로 `--check` 검증 후 서비스를 재시작해야 함을 `DEPLOY.md` 5절·7절 R12·9절과 `DEPLOY_CHECKLIST.md` B13·D9 에 명확히 기록했다.

### 3. 문법·유닛 검증 및 Python 3.10 테스트 결과 (실전/모의 주문 0건)

- **Python 3.10 AST + `py_compile`** (`v29live/**/*.py` 43개 파일, 임시 출력 폴더): `AST_AND_PYCOMPILE_OK files=43` (오류 0).
- **`systemd-analyze verify`** (`v29live/systemd/kiwoom-v29-live.service`, `v29live/systemd/kiwoom-v29-live-watchdog.service`): 종료 0, kiwoom 유닛 경고·오류 없음(타 시스템 유닛 읽기 권한 경고·무관한 `snapd.service` 경고만 출력).
- **실제 475050 데이터 재현 시험** (`unshare -rn`, `V29_REPRO_CSV=/home/hatch/v29-domestic3/data/475050_1min_2024-2026_raw.csv`, `V29_REPRO_FILLS=/home/hatch/v29-domestic3/out/fills_475050.csv`):
  ```text
  PYTHONDONTWRITEBYTECODE=1 python3.10 -X utf8 -m unittest v29live.tests.test_engine_repro -v
  -> Ran 9 tests in 76.181s / OK (test_475050_fills_byte_identical 포함 9건 전부 통과)
  ```
- **전체 가짜 키움 테스트 스위트** (비특권 `hatch` 실행, 가짜 키움 + `127.0.0.1` loopback, 실전/모의 주문 0건):
  ```text
  PYTHONDONTWRITEBYTECODE=1 python3.10 -X utf8 -m unittest discover -s v29live/tests -t . -v
  ...
  Ran 312 tests in 398.537s

  OK (skipped=1)
  ```
  - `skipped=1` 은 `test_475050_fills_byte_identical (v29live.tests.test_engine_repro.RealDataRepro) ... skipped 'V29_REPRO_CSV 가 없으면 실제 데이터 재현은 건너뜀'` 으로, 바로 위 `V29_REPRO_CSV` 실행에서 별도 9/9 통과를 확인했다.
  - 참고(`unshare -rn` 전체 실행 기록): `unshare -rn` 내부는 UID 0 으로 매핑되어 `POSIX non-root only` 3건이 추가 건너뛰기 되고(`skipped=4`), `test_shared_lock_contention_and_alert_retry_query_decoupling` 에서 `watcher.py` 가 주문을 DB `DONE` 처리한 직후 `finally` 의 `in_flight_codes.discard` 직전 순간 `heartbeat_payload()` 를 읽는 기존 테스트 타이밍 경합이 1회 관측됐다(`AssertionError: '069500' unexpectedly found in ['069500', '475050']`, `421.069s`). 동일 테스트 단독 재실행(`1.185s OK`) 및 이어진 비특권 전체 312건 실행(`398.537s OK (skipped=1)`)에서는 정상 통과했다(코드 `.py` 무수정 원칙에 따라 테스트 코드는 바꾸지 않았다).

### 미검증 유지

- 실제 외부 경보(텔레그램·대체 웹훅·dead-man ping)의 사람 수신, 운영 systemd 실제 기동 동작(`ProtectSystem=strict`·`ProtectHome=true`·`StateDirectoryMode=0750`·`Restart=`·`WatchdogSec`·`OnFailure`·락 경합), 실제 키움 주문 수명주기(모의·실전)는 여전히 **미검증**이다.

## item 81 — 검증 기간·분배금 조건 및 결과 안내 보완 (2026-12-14)

- 작업 전 원격 main과 로컬 HEAD가 item 80 기준 커밋 `66fb16afcad79c000c698df5eea8fd035e8df785`와 일치함을 확인했다.
- 원본 CSV의 SHA-256을 item 80 기록과 대조하고 날짜별로 중복을 제거해 종료일별 687일과 689일을 확인했다.
- `verify_real_data.py`와 `replay.py`의 종료일·분배금 설정을 대조해 §3을 보완하고 서두에 item 80 결과 위치를 안내했다. 문서만 수정했으며 replay와 테스트는 재실행하지 않았다.

## item 82 — 실전 시작 준비 1단계: 설정 채우기 (1/2단계, 2026-12-14)

- **기준 커밋 확인**: 원격 `main` fetch 후 `HEAD` = `2492ccb7430379a962f2f90c491da1d8a81c3493` 일치 확인. 로컬 작업 브랜치 `item82-config` (push 미실시).
- **금지사항 준수 확인**: 서비스 `start`/`restart`/`enable` 0회(`kiwoom-v29-live`, `kiwoom-v29-live-watchdog` 모두 `inactive`), dryrun 시작 0회(`/var/lib/kiwoom-v29-live` 빈 디렉터리 유지), 실전 주문 0건, 토큰 발급 0건, `mode=real` 전환 없음, 비밀값·토큰·계좌번호 열람 및 기록 0건, 매직스플릿 원장/기록장/키 파일 무변경(읽기 전용 조회 전후 SHA-256 일치).

### 1. 변경 전후 `--check` 점검 (`kiwoom-v29` 권한, `/opt/kiwoom-v29-live`에서 실행)

```bash
cd /opt/kiwoom-v29-live
sudo -n -u kiwoom-v29 env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 \
    python3 -X utf8 -m v29live --config /etc/kiwoom-v29-live/config.json --check
```

- **변경 전**: 종료 코드 `0`, `BLOCKED` 0건, `WARNING` **4건**:
  1. `risk.alert_fallback_webhook 이 비어 있습니다: 텔레그램 장애·프로세스 중단 시 외부 사용자 전달 경로가 없습니다.`
  2. `risk.alert_fallback_log_path 가 비어 있습니다: 텔레그램 장애 시 별도 대체 알림 JSONL 파일이 기록되지 않습니다.`
  3. `텔레그램과 risk.alert_fallback_webhook 이 모두 비어 있어 외부 사용자 알림 채널이 전혀 없습니다.`
  4. `risk.watchdog_ping_url 이 비어 있습니다: 감시견 자체가 멈추거나 서버가 꺼지면 외부에서 감지할 경로가 systemd 재시작과 매매 프로세스의 감시견 확인뿐입니다 (서버 전체 중단은 감지 못 함).`
- **변경 후**: 종료 코드 `0`, `BLOCKED` 0건, `WARNING` **3건** (4건 → 3건, 1건 해소):
  - 해소됨: `risk.alert_fallback_log_path` 경고 (단, `alerts.py`상 로컬 JSONL 기록만으로는 `LOGGED_ONLY`, `ext_delivered=False`이므로 외부 전달 채널 대체가 아님).
  - 남은 3건: ① `risk.alert_fallback_webhook` 빈 값, ② `텔레그램과 risk.alert_fallback_webhook` 모두 빈 값, ③ `risk.watchdog_ping_url` 빈 값.
- **설정 파일 권한 유지**: `/etc/kiwoom-v29-live/config.json` `root:kiwoom-v29 0640` 유지(`appkey.txt`·`secretkey.txt` `root:kiwoom-v29 0440` 무변경). `mode=dryrun`, `real_confirm=""`, `quote_env=mock`, `risk.unknown_order_link=halt`, `risk.allow_real_without_fallback_webhook=false`, `symbols=['475050']` 유지.

### 2. 비밀값 없이 반영한 항목 (`/etc/kiwoom-v29-live/config.json`)

1. **`exclude_symbols` (27종목)**:
   - 추출 근거: 매직스플릿 원장 DB(`<기존 운영 계정 홈>/magicsplit/data/R<10자리>.db`, SHA-256 `dd99c10d33acc0385494ae40d32ce471f0ffa60706cfa892078f8169f13ee6e6`, `-wal`/`-shm` 없음)를 `sqlite3` `uri=True` `?mode=ro&immutable=1` 읽기 전용으로 조회한 결과 `tb_auto_config (ac_mode='AUTO')` 27종목과 `tb_trade` `DISTINCT tr_code` 27종목이 완전 일치했다. 조회 전후 원장·백업·`orders.db` SHA-256 동일.
   - 반영 목록(27개, 오름차순): `000660`, `000720`, `0015G0`, `0046A0`, `005380`, `005490`, `005930`, `007660`, `0148J0`, `018880`, `022100`, `032820`, `035420`, `066570`, `145020`, `148020`, `178920`, `247540`, `281740`, `360750`, `371160`, `371460`, `394280`, `411060`, `449450`, `462010`, `570100`.
   - 충돌 점검: v29 대상 종목 `475050` 은 `tb_auto_config`·`tb_trade` 모두에 없어 겹침 0건.
2. **`risk.min_cash_reserve_krw` 제안값: `500000` (500,000원, 풀이님 최종 확정 필요)**:
   - 코드 동작 확인:
     - `v29live/config.py`: 기본값 `0`.
     - `v29live/replay.py` · `trader.py` · `engine_v29.py`: 오프라인 가상 장부(`Engine.available() = core + reserve + vault`, 시드 `1,000,000`원 기준 코어 `600,000`원 + 예비 현금 `400,000`원, 1층 예산 `114,000`원)만 사용하며 `min_cash_reserve_krw`를 참조하지 않음.
     - `v29live/runner.py`: `dryrun`에서는 `self.broker is None`이라 미적용.
     - `v29live/broker.py` (`_checks`): `mock`/`real` 매수 주문 직전 `cash = orderable_cash()` (`kt00001` `100stk_ord_alow_amt`, 계좌 전체 100% 종목 주문가능금액) 대비 `need (= qty * price * 1.0007) + min_cash_reserve_krw > cash` 이면 매수를 차단한다.
   - 제안값 `500,000`원 근거: 시드 `1,000,000`원의 50%(1층 예산 `114,000`원의 약 4.4회분)를 공용 계좌의 최소 잔류 예수금 하한으로 설정해 `0`원(무보호) 상태를 피하면서도, 계좌 예수금이 `1,000,000`원 부근인 경우에도 초기 1~4층(약 `456,000`원) 진입 여유를 남기는 보수적 제안값이다.
   - 최종 확정 기준: 3단계(`dryrun`)에서 실제 계좌 `100stk_ord_alow_amt` 확인 후 `max(타 프로그램 유보 필요액, 계좌 주문가능금액 - 1,000,000)` 기준으로 풀이님이 확정해야 한다. (주의: `계좌 주문가능금액 < 1,000,000 + min_cash_reserve_krw` 이면 v29 시드 전체 투입이 제한되며, `< 114,080 + min_cash_reserve_krw` 이면 1층 진입부터 차단된다.)
3. **`risk.alert_fallback_log_path`**:
   - `/var/lib/kiwoom-v29-live/v29live.fallback.jsonl` 설정(`/var/lib/kiwoom-v29-live` `0750 kiwoom-v29:kiwoom-v29`, 유닛 `ReadWritePaths` 범위 내, `db_path`·`lock_path`·`log_path`·`heartbeat_path`와 비중복).

### 3. `telegram.token_file` (`@magic324342Bot`) 탐색·충돌 확인 및 매치

- **토큰 파일 탐색(토큰 값 미출력·원본 무변경)**:
  - `<기존 운영 계정 홈>/magicsplit/keys/magicsplit_telegram.json` 은 현재 `magicsplit-telegram.service`가 실행 중인 실전 봇(`@magicsplit_live_bot`)용이므로 사용하지 않음.
  - `<기존 운영 계정 홈>/magicsplit/keys/magicsplit_telegram_test.json` 및 `<기존 운영 계정 홈>/keys/magicsplit_telegram.json` 두 파일에 동일 토큰이 들어 있으며, 메모리 내 `getMe` 확인 결과 `username=magic324342Bot`, `is_bot=True` 로 확인됨(실전 봇 토큰과 다름).
  - `/etc/systemd/system/` 및 실행 중 프로세스(`ps -ef`)에 `magicsplit_telegram_test.json`이나 `<기존 운영 계정 홈>/keys/magicsplit_telegram.json`을 쓰는 활성 서비스가 없음을 확인(`magicsplit-telegram-test.service`는 `inactive (dead)`/`disabled`이며 환경변수도 실전 JSON을 가리킴).
- **409 충돌 및 웹훅 확인**:
  - `@magic324342Bot` 토큰에 대해 메모리 내 읽기 전용 확인 결과 `getWebhookInfo`=`webhook_url_set=False`, `pending_update_count=0`, `getUpdates?timeout=0&limit=1`=`HTTP 200 ok=True error_code=None count=0` 으로 **409 Conflict 및 타 프로세스 폴링 없음** 확인.
- **분리 파일 배치 및 설정 매치**:
  - 매직스플릿 JSON 형식(`{"bot_token": ..., "chat_id": ...}`)과 달리 `v29live` `config.read_secret_file`은 순수 토큰 문자열 파일을 읽으므로, 원본 파일·키·DB를 건드리지 않고 메모리에서만 토큰을 읽어 `/etc/kiwoom-v29-live/telegram_token.txt`(`root:kiwoom-v29 0440`, 46바이트)로 분리 배치했다.
  - 권한 확인: `kiwoom-v29` 읽기 가능·쓰기 거부, 비특권 계정 읽기 거부, `config.load` + `read_secret_file` 정상 로드 확인.
  - `/etc/kiwoom-v29-live/config.json`의 `telegram.token_file`을 `"/etc/kiwoom-v29-live/telegram_token.txt"`로 설정(`root:kiwoom-v29 0640` 유지). `chat_id`(`""`)와 `allowed_user_ids`(`[]`)는 풀이님이 `@magic324342Bot`에 `/start`를 보낸 뒤 확인·입력해야 하므로 비워 둠(따라서 `--check`의 `chat_id` 미설정 기준 `텔레그램과 risk.alert_fallback_webhook 이 모두 비어 있어` 경고는 계속 유지, 총 `WARNING` 3건·종료 `0`).

### 4. `account_no` · `account_label` 파일명 수준 확인 범위 (계좌번호·비밀값 미기재)

- `<기존 운영 계정 홈>/keys/` 및 `<기존 운영 계정 홈>/magicsplit/keys/` 파일명 확인 결과: `<8자리 계좌 앞부분>_appkey.txt` · `<8자리 계좌 앞부분>_secretkey.txt` 형태로 계좌번호 앞 8자리 패턴이 파일명에 포함돼 있으나, 뒤 2자리 상품코드는 키 파일명만으로 확정할 수 없고 키 파일 내용은 열람하지 않았다. 같은 디렉터리의 `magicsplit_telegram.json`은 매직스플릿 전용이므로 공유하지 않는다.
- `<기존 운영 계정 홈>/magicsplit/data/` 파일명 및 `magicsplit.service` (`--quote real`) 맥락상 실전(`R`) 계좌용 키임은 파일명·옵션 수준에서 추정 가능하나, `/etc/kiwoom-v29-live/`에는 item 79에서 `appkey.txt`·`secretkey.txt`(`root:kiwoom-v29 0440`)로 계좌번호 없는 파일명으로 분리돼 있다.
- 현재 `/etc/kiwoom-v29-live/config.json`의 `account_no`와 `account_label`은 모두 `""`(비어 있음) 유지. `dryrun`에서는 허용되나 `mode=real`에서는 `account_no`(10자리)가 필수이므로 실전 전환 전 풀이님이 영웅문/키움 앱과 대조해 직접 입력해야 한다.

### 5. 풀이님 조치 필요 항목 목록

1. **v29 전용 텔레그램 채팅방·사용자 확인 (`@magic324342Bot`)**: `@magic324342Bot`으로 `/start` 메시지를 전송해 `chat_id`와 본인 `from.id`(`allowed_user_ids`)를 확인한 뒤 `/etc/kiwoom-v29-live/config.json`의 `telegram.chat_id`, `telegram.allowed_user_ids`에 입력 (`telegram.token_file=/etc/kiwoom-v29-live/telegram_token.txt`는 매치 완료).
2. **외부 대체 알림 웹훅 (`risk.alert_fallback_webhook`)**: HTTP/HTTPS 웹훅 URL 입력 (`mode=real` 필수, `allow_real_without_fallback_webhook=false` 유지) 및 `--fallback-test` / `--fallback-confirm` 사람 수신 확인.
3. **감시견 dead-man ping (`risk.watchdog_ping_url`)**: 외부 모니터링 URL 입력 및 끊김 경보 수신 시험.
4. **계좌번호·별칭 (`account_no`, `account_label`)**: 영웅문/키움 앱 10자리 실전 계좌번호 대조 입력 및 계좌번호가 포함되지 않은 별칭 지정.
5. **유보 예수금 (`risk.min_cash_reserve_krw`) 확정**: 제안값 `500000`원을 실제 계좌 `100stk_ord_alow_amt` 확인 후 최종 확정(필요 시 조정).
6. **2단계(토큰 경합 해결)**: v29 전용 실전 앱키/시크릿키 별도 발급 및 `/etc/kiwoom-v29-live/{appkey,secretkey}.txt` 교체 (현재 키는 매직스플릿과 동일 계좌 키 사본이라 동시 기동 시 토큰 경합 발생).
7. **(3~4단계 별도 승인)** `dryrun` 시작 및 실전(`mode=real`, `real_confirm="REAL-ORDERS-ON"`, `quote_env`) 전환은 1·2단계 완료 후 별도 승인으로 진행.

## item 83 — 별도 계좌 열쇠 적용 + 읽기 전용 확인 (1/2단계, 2026-12-14)

- **기준 커밋 확인**: 원격 `main` fetch 후 `HEAD` = `bd612868b30352059c13a99e4d16ad4207b5bf5c` 일치 확인. 로컬 작업 브랜치 `item83-apply` 커밋(push 미실시, 독립 교차 검증 및 `main` push는 2/2단계 워커가 수행).
- **금지사항 준수 확인**: 서비스 `start`/`restart`/`enable` 0회(`kiwoom-v29-live.service`, `kiwoom-v29-live-watchdog.service` 모두 `inactive`), dryrun 시작 0회(`/var/lib/kiwoom-v29-live` 빈 디렉터리 유지), 실전·모의 주문 및 취소 0건, `mode=real` 전환 없음, 매직스플릿 파일·키·DB 및 유닛 무변경, 비밀값·토큰·계좌번호·정확한 금액·주식 수·텔레그램 ID 원문 기록 및 출력 0건.

### 1. 별도 계좌 열쇠 설치·백업 및 `/tmp/v29key` 정리

- **상호 해시 대조(비밀값 미출력·미기록)**:
  - 설치 전 `/tmp/v29key/appkey.txt`(43바이트) SHA-256 `feeef4048328eeaa6a394e24b89c6dfbc4bef3ff436475c810a961f552c3113e`, `/tmp/v29key/secretkey.txt`(43바이트) SHA-256 `51a5c7ad4e49945156ce62999315026b2ba2f1b48557cf28e0e034593347cbb6`.
  - 기존 `/etc/kiwoom-v29-live/appkey.txt` SHA-256 `548de7a9d96202ac509a684bf897a01466266ae15d07472a5f34e48f947ad261`, `secretkey.txt` SHA-256 `d0902a2ad46df8ed79cdae0a98c78b71e8ea1afc34f505ece626bdbe84d9e036` (매직스플릿 `<기존 운영 계정 홈>/keys/` 및 `<기존 운영 계정 홈>/magicsplit/keys/`와 동일 해시였으며, 새 열쇠와 **모두 상이**함을 확인).
- **백업**: 기존 `/etc/kiwoom-v29-live/{appkey.txt,secretkey.txt}`를 `/etc/kiwoom-v29-live/backup_item82/`(`root:root`, 디렉터리 `0700`, 파일 `0400`)로 백업하고 SHA-256 일치를 확인했다.
- **설치 및 정리**: 새 열쇠를 `/etc/kiwoom-v29-live/{appkey.txt,secretkey.txt}`(`root:kiwoom-v29 0440`, 각 43바이트)로 설치해 SHA-256 일치 확인 후 `/tmp/v29key` 디렉터리를 삭제했다(`rm -rf /tmp/v29key`, 삭제 확인 완료).

### 2. 읽기 전용 API 확인 (실전 엔드포인트, 토큰 1회 + 보유 + 주문가능 현금)

- `kiwoom-v29` 권한으로 메모리 내에서만 허용 TR 화이트리스트(`au10001` 1회 제한, `kt00018`, `kt00001`)만 통과시키는 전송 래퍼로 실전 REST 엔드포인트(`https://api.kiwoom.com`)를 호출했다(주문·취소·토큰 폐기 호출 0건, 임시 토큰 파일 저장 0건).
- **토큰 발급 (`au10001`)**: 1회 발급 성공 (`expires_dt` KST `2026-12-15T11:56:27+09:00`).
- **보유 조회 (`kt00018`)**: `return_code=0`, `cont-yn=N`, `acnt_evlt_remn_indv_tot` `0`행 → **보유 0종목**(`475050` 포함 미보유).
- **주문가능 현금 조회 (`kt00001`, `qry_tp="3"`)**: `return_code=0`, `cont-yn=N`, 예수금(`entr`)·주문가능현금(`100stk_ord_alow_amt`, `ord_alow_amt`)이 모두 비어 있음(미입금 상태, `> 0` 아님).
- **비율 요약**: **보유 0종목 (보유 비중 0.0%), 현금 비중 0.0%** (보유 종목과 주문가능 현금이 모두 없는 미입금 빈 계좌 상태라 비중 산출 분모가 0임). 정확한 금액·수량·계좌번호·응답 원문은 저장·출력하지 않았다.

### 3. `account_no`·`account_label` 및 `@magic324342Bot` 설정 반영

- **`account_no`·`account_label`**: `/tmp/v29key` 키 파일(2개, 파일 내 메타 없음)과 키움 읽기 전용 API 응답(`au10001`, `kt00018`, `kt00001`) 모두에 계좌번호(`acnt_no` 등 8~10자리 계좌 식별자)가 포함되지 않아 확인할 수 없었다. 추측 없이 빈 값(`""`)으로 유지하고 아래 「Muse에게 묻는 질문」에 보고한다.
- **`@magic324342Bot` `/start` 반영**: `/etc/kiwoom-v29-live/telegram_token.txt`를 메모리에서 읽어 Telegram `getUpdates`를 1회 호출(offset 미소비)한 결과, private 채팅 `/start` 메시지 1건(`is_bot=False`, `distinct_chats=1`, `distinct_users=1`)을 확인했다. 추출한 `chat.id`와 `from.id`를 `/etc/kiwoom-v29-live/config.json`의 `telegram.chat_id`와 `telegram.allowed_user_ids`(1명)에 원자적으로 저장했다(실제 ID 값 미출력·미기재).
- **설정·권한 검증**: `/etc/kiwoom-v29-live/config.json` 권한 `root:kiwoom-v29 0640`, `mode=dryrun`, `real_confirm=""`, `quote_env=mock`, `risk.unknown_order_link=halt` 유지 확인. `kiwoom-v29` 권한 오프라인 로드 시 `Telegram.enabled=True`, `Telegram.poll_ok=True` 확인(메시지 발송 0회).

### 4. `--check` 전후 경고 변화 및 `--watchdog-status` 점검

- 점검 전 `v29live/__main__.py` `check()`가 설정 로드·엔진 계산·경고 출력만 수행하고 네트워크·키·DB를 열지 않음을 확인한 뒤 `kiwoom-v29` 권한으로 실행했다.

```bash
cd /opt/kiwoom-v29-live
sudo -n -u kiwoom-v29 env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 \
    python3 -X utf8 -m v29live --config /etc/kiwoom-v29-live/config.json --check
```

- **변경 전(item 82 기준)**: 종료 코드 `0`, `BLOCKED` 0건, `WARNING` **3건** (`risk.alert_fallback_webhook`, `텔레그램과 risk.alert_fallback_webhook`, `risk.watchdog_ping_url`).
- **변경 후**: 종료 코드 `0`, `BLOCKED` 0건, `WARNING` **2건** (3건 → 2건, **1건 해소**):
  - **해소됨**: `텔레그램과 risk.alert_fallback_webhook 이 모두 비어 있어 외부 사용자 알림 채널이 전혀 없습니다.`
  - **남은 경고 2건**:
    1. `risk.alert_fallback_webhook 이 비어 있습니다: 텔레그램 장애·프로세스 중단 시 외부 사용자 전달 경로가 없습니다.`
    2. `risk.watchdog_ping_url 이 비어 있습니다: 감시견 자체가 멈추거나 서버가 꺼지면 외부에서 감지할 경로가 systemd 재시작과 매매 프로세스의 감시견 확인뿐입니다 (서버 전체 중단은 감지 못 함).`
- `--watchdog-status` (`kiwoom-v29` 권한): 종료 코드 `0`, `process.state=NOT_STARTED`, `healthy=true`, `incidents=[]`, `db.open_orders=0`, `deploy_warnings` 2건(`watchdog_ping_url` 빈 값·대체 웹훅 미설정). 실행 뒤 `/var/lib/kiwoom-v29-live` 빈 디렉터리 유지.

### 5. Muse에게 묻는 질문

1. **별도 계좌 `account_no`·`account_label` 확인**: `/tmp/v29key` 키 파일과 키움 읽기 전용 API(`au10001`·`kt00018`·`kt00001`) 응답에서 계좌번호를 확인할 수 없었습니다. 이 별도 계좌의 10자리 `account_no`와 `account_label` 값을 확인·제공해 주시겠습니까?
2. **계좌 입금 및 `risk.min_cash_reserve_krw` 확정**: 현재 새 별도 계좌는 보유 0종목·주문가능 현금 미입금 상태(현금 비중 0.0%)입니다. 시드 입금 후 전용 계좌 기준 `risk.min_cash_reserve_krw`를 `0`으로 둘지, 기존 제안값 `500000`을 조정할지 확인 부탁드립니다.
3. **`quote_env` 전환 여부 (3단계 `dryrun` 시작 전)**: `/etc/kiwoom-v29-live/config.json`의 `quote_env`는 아직 `"mock"`입니다. 새 열쇠는 `api.kiwoom.com` 실전 API에서 정상 동작을 확인했으므로, 3단계 `dryrun` 시작 시 `quote_env="real"`로 전환해 진행할지 확인 부탁드립니다.

## item 84 — 입금 확인 및 `@magic324342Bot` 테스트 메시지 전송 (1/2단계, 2026-12-14)

- **기준 커밋 확인**: 원격 `main` fetch 후 `FETCH_HEAD` = `5d8581bf30fb64f9f1ced2a9a4da37cdb9c9ee89` 일치 확인 및 `git reset --hard FETCH_HEAD` 적용. 로컬 작업 브랜치 `item84-check` 커밋(`git push` 미실시, 독립 교차 검증 및 `main` push는 2/2단계 워커가 수행).
- **금지사항 준수 확인**: 서비스 `start`/`restart`/`enable` 0회(`kiwoom-v29-live.service`, `kiwoom-v29-live-watchdog.service` 모두 `inactive`), dryrun 시작 0회(`/var/lib/kiwoom-v29-live` 빈 디렉터리 유지), 실전·모의 주문 및 취소 0건, `mode=real` 전환 없음, 매직스플릿 파일·키·DB 및 시스템 파일(`/opt/kiwoom-v29-live`, `/etc/kiwoom-v29-live`, `/etc/systemd/system`) 무변경, 비밀값·토큰·계좌번호·정확한 원화 금액·텔레그램 `chat_id`·봇 URL 원문 출력 및 기록 0건.

### 1. 읽기 전용 입금 확인 (실전 엔드포인트, 토큰 1회 + 주문가능 현금 1회)

- `kiwoom-v29` 권한으로 `/etc/kiwoom-v29-live/{appkey.txt,secretkey.txt}`를 메모리에서만 읽어 `https://api.kiwoom.com`에 허용 화이트리스트(`au10001` 1회 + `kt00001` `qry_tp="3"` 1회만 허용, 보유·주문·취소·토큰 폐기 차단, `retries=1`)로 호출했다.
- **토큰 발급 (`au10001`)**: 1회 발급 성공 (`expires_dt` KST `2026-12-15T11:56:27+09:00`).
- **주문가능 현금 조회 (`kt00001`, `qry_tp="3"`)**: `return_code=0`, `cont-yn=N`.
- **시드 `1,000,000`원 대비 비율**: **`100stk_ord_alow_amt` `110.0%` (`> 0`, 입금 확인 완료)** (`ord_alow_amt`·`entr` 모두 `110.0%`, 정확한 원화 금액 숫자는 미출력·미기재).

### 2. `@magic324342Bot` 테스트 메시지 1건 전송

- `kiwoom-v29` 권한으로 `/etc/kiwoom-v29-live/telegram_token.txt`와 `/etc/kiwoom-v29-live/config.json`의 `telegram.chat_id`를 메모리에서만 읽어 `Telegram.send_verified` (`sendMessage` 1회 제한 래퍼)를 1회 호출했다.
- 전송 문구: `"키움 v29 테스트 메시지입니다. 알림 연결 확인."`
- 응답 검증: **`ok=True`**, `result.message_id` 존재 확인 (**`message_id=50`**), 오류 없음(`chat_id`·토큰·봇 URL 원문 미출력·미기재).

### 3. Muse에게 묻는 질문

- 없음 (이번 item 84 수행 중 차단 사항 없음. 단, item 83에서 이월된 `account_no`·`account_label`, `risk.min_cash_reserve_krw` 확정, `quote_env` 전환 여부 및 외부 웹훅·ping 설정은 기존 확인 항목으로 유지).

## item 85 — dryrun 시작·상태·텔레그램·주문 0건 확인 (1/2단계, 2026-12-14)

- **기준 커밋 동기화**: SSH 배포키로 원격 `main` fetch 후 `FETCH_HEAD` = `fa7b28e6089b01b9cd27a0c8ef83f9c7958bed59` 일치 확인(로컬 브랜치 `kiwoom-v29-dryrun-start`, `HEAD` = `fa7b28e6089b01b9cd27a0c8ef83f9c7958bed59`). `git push` 미실시(2단계 교차 검증 워커 수행).
- **금지사항·보안 준수 확인**: 실전 주문 0건, 모의 주문 0건, 주문/취소 API 호출 0회, `mode=real` 전환 없음, 비밀값(앱키·시크릿·봇토큰)·계좌번호·원시 `chat_id`·실계좌 원화 잔고/금액 출력 및 기록 0건, 매직스플릿(`magicsplit-telegram.service` `active` 유지, 파일·키·DB) 무변경·무간섭.

### 1. 배포 상태 및 `/etc/kiwoom-v29-live/config.json` 재확인·반영

- **코드·유닛 대조**:
  - `/opt/kiwoom-v29-live`는 커밋 `6af867017cd75a1fa1af5cc72ad3214390c23865`를 유지했으며, `v29live/*.py`(18개) 및 `v29live/config.example.json`의 SHA-256이 `fa7b28e6089b01b9cd27a0c8ef83f9c7958bed59`와 전수 일치함을 `sha256sum -c`로 확인했다(`v29live/engine_v29.py` SHA-256 `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`).
  - `/etc/systemd/system/kiwoom-v29-live.service`(`f5c3da38e462365b5f80fd2e23d6d517673b52ed53f884d3cce29b2f9d994d5f`), `kiwoom-v29-live-watchdog.service`(`6536ed51e19e16b413eb582b4a2b6f490fde8d0f3cde451eb9d2636f788c8552`), `kiwoom-v29-live-alert@.service`(`44f7a509e380e459a60f099cccb9413838ca220f492ab68fd60d56e7cb11a987`)는 `fa7b28e6`의 `v29live/systemd/*`와 1:1 일치(`diff -u` 출력 없음, SHA-256 동일)함을 확인했다.
- **설정 백업 및 수정**:
  - 수정 전 백업: `/etc/kiwoom-v29-live/backup_item85/config.json.pre_item85` (`0400`, SHA-256 `0ee3b484ed394574bd56ddd189e52b0da4d64d67fec63ab38ee60823f98c174b`).
  - 수정 후 설정: `/etc/kiwoom-v29-live/config.json` (`root:kiwoom-v29 0640` 유지, SHA-256 `8538575c66350fb61c5b08aa8554c19cbdd8f93d45bb722ed93bca26277bab2d`).
  - 반영 항목 확인:
    - `mode = "dryrun"`, `real_confirm = ""` (비활성), `risk.unknown_order_link = "halt"` 유지.
    - `quote_env`: `"mock"` → **`"real"`** 로 변경(별도 계좌 키라 매직스플릿 토큰 경합 없음).
    - `risk.min_cash_reserve_krw`: **`500000`** 확정 반영(item 82 제안값 유지). 참고: `dryrun`에서는 `self.broker is None`이므로 가상 장부(`1,000,000`원 시드)만 사용하며 제약을 받지 않지만, 향후 `mode=real` 전환 시 item 84 기준 약 `110.0%` 입금 상태에서 `500000`을 유보하면 실전 매수 가용 여력이 약 `60%` 수준으로 제한되므로 실전 전환 전 입금/유보액 조율 여부를 함께 검토해야 한다.
    - `account_no = ""`, `account_label = ""`: 별도 계좌 키·API에서 확인할 수 없어 빈 값 유지(`dryrun` 시작 차단 없음 확인, `mode=real` 전환 전 Muse 확인 필요로 이월).

### 2. `--check` 점검 (`kiwoom-v29` 권한)

```bash
cd /opt/kiwoom-v29-live
sudo -n -u kiwoom-v29 env -i PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 \
    python3 -X utf8 -m v29live --config /etc/kiwoom-v29-live/config.json --check
```

- **종료 코드**: **`0`** (`BLOCKED` 0건).
- **출력 요약**: `mode=dryrun quote_env=real db=/var/lib/kiwoom-v29-live/v29live.db heartbeat=/var/lib/kiwoom-v29-live/v29live.heartbeat.json`, `475050 seed=1,000,000 core_ratio=19.00% 코어=600,000 현금=400,000 1층=114,000 f_lock=False`.
- **경고(`WARNING`) 2건**:
  1. `risk.alert_fallback_webhook` 빈 값 (대체 외부 웹훅 경로 없음).
  2. `risk.watchdog_ping_url` 빈 값 (외부 dead-man ping 경로 없음).

### 3. 서비스·감시견 enable/start 및 기동 상태 확인 (`DEPLOY_CHECKLIST.md` D3 순서 준수)

```bash
sudo -n systemctl enable kiwoom-v29-live-watchdog.service kiwoom-v29-live.service
sudo -n systemctl start kiwoom-v29-live-watchdog.service
# --watchdog-status 로 NOT_STARTED, healthy=true, watchdog_self.seq=1 확인(종료 0) 후:
sudo -n systemctl start kiwoom-v29-live.service
```

- **`systemctl status`** (두 유닛 모두 `enabled` / `active (running)`):
  - `kiwoom-v29-live-watchdog.service`: `Loaded: enabled`, `Active: active (running)` (`Main PID: 739621`, 시작 `2026-12-14 06:35:02 UTC` / `15:35:02 KST`).
  - `kiwoom-v29-live.service`: `Loaded: enabled`, `Active: active (running)` (`Main PID: 739710`, 시작 `2026-12-14 06:35:11 UTC` / `15:35:11 KST`).
- **`--watchdog-status` (`kiwoom-v29` 권한, 종료 코드 `0`)**:
  - 시작 전: `process.state="NOT_STARTED"`, `healthy=true`, `incidents=[]`, `watchdog_self.seq=1`.
  - 시작 직후 (`15:35:17+09:00`): `process.state="RUNNING"`, `pid=739710`, `healthy=true`, `incidents=[]`, `db.open_orders=0`, `db.readable=true`, `halts={}`, `watchdog_self.seq=2`.
  - 1분 경과 재점검 (`15:35:58+09:00`): `process.state="RUNNING"`, `healthy=true`, `incidents=[]`, `db.pending_alerts=0`, `watchdog_self.seq=6`, `active_alerts=[]`.
- **`journalctl` 및 `heartbeat`**:
  - `v29live.heartbeat.json`(`15:36:14+09:00`, `seq=14`): `phase="running"`, `watcher.alive=true`(`seq=71`), `quote_loop.errors=0`(`seq=50`, `last_ok_at=2026-12-14T15:36:05+09:00`), `alerts.alive=true`(`consecutive_failures=0`, `pending_count=0`), `telegram_poll.alive=true`(`last_error=null`), `open_orders=0`, `halts={}`.
  - `journalctl`에 `409 Conflict`·예외·재시작 오류 없음.

### 4. `@magic324342Bot` 텔레그램 메뉴 및 시작 알림 확인 (`getUpdates` 미호출)

- **봇/명령어 API 읽기 전용 확인** (`getUpdates` 호출 없이 `getMe`·`getMyCommands`만 호출):
  - `getMe`: `ok=True`, `is_bot=True`, `username="magic324342Bot"`.
  - `getMyCommands`: `ok=True`, `result=[]` (`v29live/telegram_bot.py`는 `/` 슬래시 명령어 목록 등록 대신 메시지 `ReplyKeyboardMarkup` 2x2 고정 키보드 `🔫 스나이퍼 레이더` | `🔄 잔고 동기화` / `⚙️ 전술 제어반` | `🚀 시스템 업데이트`를 사용).
- **시작 알림 및 메뉴 응답 확인 (DB `alerts`·`kv`·`v29live.log`)**:
  - `v29live.db` `alerts` 1번 행: `created_at="2026-12-14T15:35:11+09:00"`, `msg="v29 시작 (dryrun)\n상태: 정상"`, `status="SENT"`, `attempts=1`, `message_id="52"`, `keyboard=1` (고정 2x2 키보드 포함 전송 성공).
  - `alerts` 전체 5건(`message_id=52, 56, 57, 58, 59`) 모두 `status="SENT"`, `attempts=1`, `last_error=None`; `kv.alert_stats` 기준 `total_failures=0`, `consecutive_failures=0`.
  - `v29live.log` (`06:35:20~21 UTC` = `15:35:20~21 KST`)에 `[TG] 메뉴를 아래 고정 키보드에 띄웠습니다.` 3회 기록 및 `kv.tg_offset` 갱신(양수 저장)으로 상주 폴링(`telegram_poll.alive=True`)과 메뉴 송신 정상 동작을 확인했다.

### 5. 장중/장후 판단 로그 및 주문 전송 0건 근거

- **시각 및 장 상태**: 기동 시각 `15:35:11 KST`는 정규장(`09:00~15:30`) 마감 직후이나 `v29.AUCTION_LAG=10` 및 `Runner.window`(`08:58~15:50 KST`) 내 마감 구간이므로 시세 폴링 루프가 즉시 가동됐다.
- **실전 시세(`quote_env=real`) 및 판단 로그**:
  - `15:35:20 KST`: `토큰 발급 (real, 만료 KST 2026-12-15T11:56:27+09:00)` 성공.
  - `15:35:22 KST`: `분봉 시각 표기 판정: start (첫 봉 09:00)` (`kv.bar_label="start"`).
  - `engine_state` (`475050`): 당일 1분봉 `364`개(`bars=364`, `last_m=931`)를 처리했고, `v29live.log`에 가상 장부 판정 로그 `체결(가정) 475050` 4건(`매수 14주 @7,835`, `매도 14주 @7,995`, `매수 14주 @8,050`, `매도 14주 @8,135`)을 기록했다. 이어 `15:36:05 KST` 주기 폴링까지 오류 `0`으로 유지됐다.
- **주문 전송 0건 근거**:
  - 코드 구조(`v29live/runner.py:59-61`): `mode=="dryrun"`에서는 `self.broker = None`이므로 주문/취소 TR(`kt10000`/`kt10001`/`kt10003`) 호출 경로가 생성되지 않는다.
  - DB 확인 (`file:/var/lib/kiwoom-v29-live/v29live.db?mode=ro`): `SELECT COUNT(*) FROM orders` = **`0`**, `kv.link:475050` = `null`, `heartbeat.open_orders` = **`0`**, `halts` = `{}`.
  - 대체 로그 파일(`/var/lib/kiwoom-v29-live/v29live.fallback.jsonl`): 미생성(대체 경보 발송 0건).

### 6. Muse에게 묻는 질문

1. **별도 계좌 `account_no`·`account_label` 입력 확인**: 현재 `/etc/kiwoom-v29-live/config.json`의 `account_no`·`account_label`은 빈 값(`""`)입니다(`dryrun`은 통과하나 `mode=real` 전환 시 필수). 이 별도 계좌의 10자리 `account_no`와 `account_label` 값을 확인·제공해 주시겠습니까?
2. **`mode=real` 전환 전 유보금(`500000`) 및 외부 경보 설정**: `risk.min_cash_reserve_krw=500000`을 확정 반영했으나, item 84 입금 비율(`110.0%`) 기준으로 `mode=real` 전환 시 실전 매수 가용 여력이 약 `60%` 수준으로 제한될 수 있습니다. 실전 전환 시 유보금을 유지할지(또는 입금/조정할지)와 `--check` 경고 2건(`risk.alert_fallback_webhook`, `risk.watchdog_ping_url`) 입력 일정을 확인 부탁드립니다.

## item 86 — dryrun 후속 정리: 계좌 반영·시드 저장 경로 수정안·메뉴 로그·경고 수용 (1단계, 2026-12-14)

- **기준 커밋 동기화**: SSH 배포키로 원격 `main` fetch 후 `FETCH_HEAD` = `d9f7468f8f1c6e09d07365a5319e27efc42bf5f2` (item 85 최종) 일치 확인. 로컬 작업 브랜치 `kiwoom-v29-dryrun-cleanup` 커밋(push 미실시, `/opt/kiwoom-v29-live` 덮어쓰기·서비스 재시작 미실시; 테스트 작성 및 교차 검증 후 후속 단계 진행).
- **역할 분리 및 금지사항 준수**: `tests/` 파일 미수정, `v29live/engine_v29.py` 미수정, 실전·모의 주문 0건, 주문/취소 TR 0회, `mode=real` 전환 없음, 텔레그램 `getUpdates` 0회(409 충돌 방지), 비밀값·토큰·계좌번호·원시 `chat_id`·정확한 실계좌 원화 금액 출력 및 기록 0건, 매직스플릿 파일·키·DB·서비스 무접근·무변경.

### 1. `account_no`·`account_label` 확인 및 `/etc/kiwoom-v29-live/config.json` 반영

- **코드 및 API 확인**:
  - 저장소 내 현행 키움 클라이언트(`v29live/kiwoom_client.py`, 지시문의 `kiwoom.py` 해당)에는 `ka00001` TR이 구현돼 있지 않으며, 기존 item 83에서 확인한 `au10001`·`kt00018`·`kt00001` 응답에도 `acctNo`/`acnt_no`가 포함되지 않았다.
  - 키움 실전 REST API 계좌번호조회 TR **`ka00001`** (`POST https://api.kiwoom.com/api/dostk/acnt`, `{}`)를 `kiwoom-v29` 권한으로 메모리 내 1회 읽기 전용 조회한 결과, `au10001`은 기존 만료 시각(`expires_dt=20261215115627`)과 동일한 토큰을 반환해 실행 중인 `dryrun` 서비스와 토큰 경합이 없었고, `ka00001`은 `HTTP 200`, `return_code=0`, `return_msg="정상적으로 처리되었습니다"`, **10자리 `acctNo`**(`len=10`, `digits=10`)를 반환했다(주문/취소 0건, 값 미출력).
- **설정 백업 및 반영**:
  - 백업: `/etc/kiwoom-v29-live/backup_item86/config.json.pre_item86` (`root:root`, 디렉터리 `0700`, 파일 `0400`, SHA-256 `8538575c66350fb61c5b08aa8554c19cbdd8f93d45bb722ed93bca26277bab2d`).
  - 반영: `/etc/kiwoom-v29-live/config.json` (`root:kiwoom-v29 0640` 유지, SHA-256 `8264355886c0b03afbf793168c8e9a2fa64c7f991499913db7c3f98b2aea5cd3`)에 10자리 `account_no`를 기록하고, 계좌번호가 포함되지 않는 비숫자 별칭 `account_label="v29-separate"`를 설정했다(계좌번호 원문 미출력·미기재).
  - 반영 후 `kiwoom-v29` 권한 `--check`: 종료 코드 `0`, `BLOCKED` 0건, 경고 2건(`risk.alert_fallback_webhook`, `risk.watchdog_ping_url`).

### 2. 텔레그램 시드 변경 저장 확인 및 쓰기 가능 경로 수정안 구현

- **실서비스 권한·저장 경로 확인**:
  - `/etc/kiwoom-v29-live` (`root:kiwoom-v29 0750`), `config.json` (`root:kiwoom-v29 0640`), `kiwoom-v29-live.service` (`User=kiwoom-v29`, `ProtectSystem=strict`, `ReadWritePaths=/var/lib/kiwoom-v29-live`) 구조상 기존 `config.write_symbol_value` / `config.add_symbol`은 `/etc/kiwoom-v29-live`에 임시 파일 생성을 시도해 `FILE_ERROR`로 차단된다(`v29live.db` `settings_log` `0`건 확인).
  - 반면 `/var/lib/kiwoom-v29-live`는 `kiwoom-v29:kiwoom-v29 0750`이며 유닛 `ReadWritePaths`로 쓰기가 허용돼 있다.
- **최소 수정 구현 (`v29live/config.py`, `v29live/runner.py`)**:
  - `v29live/config.py`:
    - `resolve_runtime_path(c)` 추가: `<db_path>.runtime.json` (운영 경로 `/var/lib/kiwoom-v29-live/v29live.db.runtime.json`, `0600` `kiwoom-v29:kiwoom-v29`).
    - `write_symbol_value(..., runtime_path=None)` 및 `add_symbol(..., runtime_path=None)`: 기본 설정 파일 쓰기를 먼저 시도하되 읽기 전용/권한 오류(`PermissionError` / `EACCES` / `EPERM` / `EROFS`) 발생 시 `validate()` 검증을 통과한 변경분만 `<db_path>.runtime.json`에 원자적으로 저장(`_atomic_write`). (기본 설정 파일에 쓰기가 가능한 테스트·환경에서는 기존과 동일하게 `config.json`에 기록해 기존 동작과 하위 호환 유지.)
    - `load(path)`: `config.json` 병합 후 `<db_path>.runtime.json`의 시드·코어비율 오버라이드(`symbols`) 및 추가 종목(`added_symbols`)을 적용한 뒤 `validate()` 수행(읽기 전용 유지, `--check`·`--watchdog-status` 파일 쓰기 없음). 오버라이드 항목마다 `base` 값을 함께 기록해, 추후 관리자가 `config.json`의 해당 필드를 직접 수정한 경우 관리자 수동 편집이 우선하도록 처리.
  - `v29live/runner.py`:
    - `Runner.request` 및 `Runner.add_symbol`이 `self.cfg.get("_runtime_path") or C.resolve_runtime_path(self.cfg)`를 `config.write_symbol_value` / `config.add_symbol`에 전달하도록 수정.
- **검증 결과 (프로덕션 코드 기준, `tests/` 미수정)**:
  - 기존 관련 단위 테스트 실행:
    - `PYTHONDONTWRITEBYTECODE=1 python3 -X utf8 -m unittest v29live.tests.test_telegram v29live.tests.test_safety -v` → `Ran 55 tests in 45.239s` **`OK`**
    - `PYTHONDONTWRITEBYTECODE=1 python3 -X utf8 -m unittest v29live.tests.test_item70 v29live.tests.test_round3_items134 -v` → `Ran 47 tests in 7.392s` **`OK`**
  - 격리 임시 디렉터리 스모크 시험(`etc` `0555`, `config.json` `0440`, 비특권 `hatch` 실행):
    - 텔레그램 시드 변경(`1,000,000 -> 1,500,000`), 코어비율 변경(`19% -> 25%`), 종목 추가(`069500`) 모두 `FILE_ERROR` 없이 `<db_path>.runtime.json`에 저장되고 `config.json` 원본 SHA-256 불변 확인.
    - 재시작(`C.load` → `Runner.start` → `--check`) 후 `475050` 시드 `1,500,000`·코어비율 `25%` 및 추가 종목 `069500` 유지, 추가 종목 시드 변경(`2,000,000`), 관리자 `config.json` 직접 수정 우선순위까지 확인(`SMOKE_READONLY_OVERRIDE_OK`).

### 3. 텔레그램 메뉴 버튼 응답 로그 점검 (`getUpdates` 미호출)

- `journalctl -u kiwoom-v29-live` 및 `/var/lib/kiwoom-v29-live/v29live.log` 확인 결과(`2026-12-14 07:49:09~26 UTC` = `16:49:09~26 KST`) 4개 고정 메뉴 버튼 모두 실제 클릭 응답이 정상 기록됐다(409 충돌·핸들러 예외 0건):
  1. **`🔫 스나이퍼 레이더`** (`07:49:09,805 UTC`): `475050 ACE KPOP포커스` 현재가·VWAP·층 게이지(`0/7`)·게이트·오늘 수익(`3,116원`)·평가액·수익률 정상 응답.
  2. **`🔄 잔고 동기화`** (`07:49:18,712 UTC`): `475050` 보유·코어 현금·40% 현금·수익 금고·`예수금(100%종목주문가능) 조회 안 함(dryrun)` 정상 응답.
  3. **`⚙️ 전술 제어반`** (`07:49:22,519 UTC`): `현재: 🟢 매매 ON (새 주문 허용)` 및 인라인 제어 버튼(`panel_buttons`) 정상 응답.
  4. **`🚀 시스템 업데이트`** (`07:49:26,982 UTC`): `kiwoom-v29-live v1`, 엔진 sha256 `b8397fecc095`, `mode dryrun`, 경고 상태 정상 응답.
- 참고: `events` 테이블상 `16:00~16:16 KST` 구간에 일시적 `텔레그램 getUpdates 실패: URLError` 4건이 있었으나 자동 복구되어 `16:49 KST` 메뉴 응답 및 `heartbeat` (`telegram_poll.alive=true`, `last_error=null`)가 정상 유지됐다.

### 4. 경고 2건 명시적 수용 (`accepted warnings`)

- **`risk.alert_fallback_webhook` (미설정)**: `dryrun` 단계에서는 전용 텔레그램 봇(`@magic324342Bot`) 및 로컬 대체 로그(`/var/lib/kiwoom-v29-live/v29live.fallback.jsonl`)로 경보를 기록·확인하고, 외부 웹훅 미설정을 **명시적으로 수용(accepted warning)** 한다(`mode=real` 전환 전 재검토 필요; 현재 `real_start_blockers`가 `mode=real` 시작을 차단하는 안전장치 유지).
- **`risk.watchdog_ping_url` (미설정)**: `dryrun` 단계에서는 `systemd` `Restart=on-failure`·`WatchdogSec=60` 및 매매 프로세스 상호 생존 확인(`check_watchdog_alive`)으로 운영하며, 외부 dead-man ping URL 미설정을 **명시적으로 수용(accepted warning)** 한다.

### 5. 서비스 상태·재시작 필요 여부 및 Muse에게 묻는 질문

- **현재 라이브 상태**: `kiwoom-v29-live.service` (`PID 739710`, `06:35:11 UTC` 기동) 및 `kiwoom-v29-live-watchdog.service` (`PID 739621`) 모두 `active (running)`, `--watchdog-status` `healthy=true`, `incidents=[]`, `open_orders=0`.
- **재시작 필요 여부**: `/etc/kiwoom-v29-live/config.json`의 `account_no`·`account_label` 반영과 텔레그램 시드 저장 수정안(`config.py`, `runner.py`)은 아직 실행 중 프로세스(`/opt/kiwoom-v29-live` 커밋 `6af86701`)에 적용·재시작하지 않았다. 다음 단계(테스트 보강 및 교차 검증 완료) 후 `/opt/kiwoom-v29-live` 배포 및 `kiwoom-v29-live`·`kiwoom-v29-live-watchdog` 재시작이 필요하다.
- **Muse에게 묻는 질문**:
  1. `account_no`는 `ka00001` 응답으로 채웠고 `account_label`은 비숫자 별칭 `"v29-separate"`로 임시 입력했습니다. 로그용 `account_label`을 이대로 사용할지, 다른 별칭을 원하시는지 확인 부탁드립니다.
  2. `risk.alert_fallback_webhook`과 `risk.watchdog_ping_url` 2건은 `dryrun` 단계 명시적 수용(accepted warnings)으로 기록했습니다. 향후 `mode=real` 전환 전 두 항목을 채울지, 별도 확인 정책으로 갈지 확인 부탁드립니다.

### 6. 테스트 보강 및 전체 오프라인 회귀 시험 결과 (2단계, 2026-12-14)

- **기준 커밋 및 작업 범위**: `3200807eae3d8da3a1b6c172498e183fc711587b` 기반 로컬 브랜치 `v29-item86-dryrun-tests`. 프로덕션 코드(`v29live/config.py`, `v29live/runner.py`) 무수정, `/opt/kiwoom-v29-live` 배포·서비스 재시작·`git push` 미실시, 실전·모의 API/주문/실계좌·비밀값 접근 없음.
- **추가 테스트 파일**: `v29live/tests/test_item86_runtime_config.py` (18개 단위·통합 회귀 테스트)
  - `ReadOnlyFallbackTests`: 읽기 전용 `etc`(`0555`/`0440`) 및 모의 `PermissionError`/`EACCES`/`EPERM`/`EROFS` 시 `<db_path>.runtime.json` 원자적 기록(`0600`, 임시파일 미잔류, `config.json` SHA-256 불변), 비읽기오류(`ENOSPC`) 재전파, `etc`·`runtime` 양쪽 쓰기 불가 시 `FILE_ERROR` 처리.
  - `RestartAndPrecedenceTests`: 재시작(새 `C.load` + `Runner.start`) 후 `seed`·`core_ratio`·`added_symbols` 및 추가 종목 시드 변경 유지, 미체결(`pending`) 주문 중 지연 반영 후 재시작 유지, 관리자 `config.json` 수동 편집(`base` 불일치 시 수동 편집 우선), 미생성 `runtime` 상위 디렉터리 자동 생성.
  - `WritableConfigCompatibilityTests`: 쓰기 가능 `config.json` 직접 기록 및 `runtime.json` 미생성, 쓰기 가능 전환 시 `runtime.json` 필드 정리 및 빈 파일 자동 삭제.
  - `DefensiveLoadAndCheckTests`: `runtime.json` 누락·손상(빈 파일/잘못된 JSON/비객체/비어 있지 않은 잘못된 타입/범위 밖 값) 시 `ConfigError` 및 `--check` 종료 코드 `2`, `Runner.request` 중 `runtime.json` 손상 시 `FILE_ERROR` 방어, 부분 키(`{}`/`null`/스칼라/미등록 필드·종목/`exclude_symbols` 제외) 방어, 읽기 전용 `--check` 무쓰기 호환성 및 `validate()` 선행 실패 시 파일 미기록, `added_symbols` 중복 거부.
- **검증 명령 및 결과**:
  - Python 3.10 AST 전수 검사 (`v29live/**/*.py` 44개 파일): **`AST_OK count=44`**.
  - `PYTHONDONTWRITEBYTECODE=1 python3.10 -X utf8 -m unittest v29live.tests.test_item86_runtime_config -v`: **`Ran 18 tests in 0.501s — OK`**.
  - 전체 오프라인 테스트 (`PYTHONDONTWRITEBYTECODE=1 python3.10 -X utf8 -m unittest discover -s v29live/tests -t . -v`): **`Ran 330 tests in 401.595s — OK (skipped=1)`**.
    - 통과 `329`건, 실패 `0`건, 오류 `0`건, 건너뜀 `1`건(`test_475050_fills_byte_identical`: `'V29_REPRO_CSV 가 없으면 실제 데이터 재현은 건너뜀'`).
- **점검 중 확인한 경계 조건(프로덕션 코드 무수정, 보고용)**:
  1. `v29live/config.py:_load_runtime` (`syms = data.get("symbols") or {}`, `added = data.get("added_symbols") or []`): `{"symbols": []}` 또는 `{"added_symbols": {}}`처럼 빈(falsy) 오타입 컨테이너가 들어온 경우, 비어 있지 않은 오타입(`["475050"]`, `{"069500": {}}`)과 달리 `ConfigError`를 내지 않고 빈 `{}` / `[]` 기본값으로 처리한다(크래시는 없으나 타입 검증 비대칭; `test_empty_wrong_type_runtime_containers_do_not_crash_load`로 현행 동작 고정).
  2. `v29live/config.py:_effective_symbol_value` / `write_symbol_value`: 관리자가 `config.json`의 필드를 수동 편집(`base` 불일치 상태)한 직후 `runtime.json`이 남아 있는 상태에서 `C.write_symbol_value`를 직접 호출하면, 반환값 `old`가 `load()` 시 적용된 관리자 값이 아닌 기존 `runtime.json` 값을 돌려줄 수 있다(`Runner.request`는 `Trader`에서 `self.current()`를 읽으므로 영향 없음).
  3. `v29live/config.py:_apply_runtime_overrides_data`: `added_symbols`에 들어 있던 종목이 이후 `config.json`의 `exclude_symbols`에 추가되면 `C.load()`는 예외 대신 해당 `added_symbols` 항목을 조용히 건너뛴다(`config.json` `symbols` 직접 기재 시에는 `ConfigError`).

### 7. 독립 교차 검증, `/opt` 배포·서비스 재시작 확인 및 `main` push (3단계, 2026-12-14)

- **판정: `VERDICT: PASS`** (실전·모의 주문 0건, 텔레그램 `getUpdates` 직접 호출 0회, 비밀값·계좌번호·원시 `chat_id`·실계좌 원화 잔고 미기재).
- **1) 원격 계보·변경 파일 검증**:
  - SSH 배포키로 `git@github.com:now4happy/kiwoom-v29-live.git` `main`을 fetch한 `FETCH_HEAD`(`d9f7468f8f1c6e09d07365a5319e27efc42bf5f2`)에서 `3200807eae3d8da3a1b6c172498e183fc711587b` → `501dfe82c59b3b4dba8f96f738db1017d54c55c2`까지의 fast-forward 계보를 확인했다.
  - `git diff --stat d9f7468..501dfe8` 결과 변경 파일은 `v29live/config.py`, `v29live/runner.py`, `v29live/tests/test_item86_runtime_config.py`, `v29live/VERIFY.md` 4개뿐임을 확인했다.
- **2) 코드·테스트·보안 독립 감사**:
  - `config.py`·`runner.py` 검토: 읽기 전용 `/etc` 오류(`PermissionError`/`EACCES`/`EPERM`/`EROFS`) 시에만 `<db_path>.runtime.json`으로 원자적 폴백 저장하고, `load()`는 쓰기 없이 오버라이드·`validate()`만 수행하며, `base` 비교로 관리자 `config.json` 수동 편집이 우선함을 확인했다.
  - 2단계 워커가 기록한 경계 조건 3건(빈 오타입 컨테이너 `{}`/`[]` 기본값 처리, 수동 편집 직후 `write_symbol_value` 직접 호출 시 반환 `old` 값 차이, `exclude_symbols` 추가 시 런타임 `added_symbols` 조용한 건너뜀)은 모두 실운영 및 `dryrun` 차단 결함이 아님을 확인했다(비차단).
  - Diff 보안 패턴 스캔 결과 봇 토큰·IPv4·홈 경로·계좌번호·원시 `chat_id`·실계좌 원화 잔고 노출 0건 확인.
  - Python 3.10 AST 검사(`v29live/**/*.py` 44개 파일 `AST_OK count=44`) 및 전체 오프라인 unittest(`PYTHONDONTWRITEBYTECODE=1 python3.10 -X utf8 -m unittest discover -s v29live/tests -t . -v`) 직접 재실행 결과: **`Ran 330 tests in 402.352s — OK (skipped=1)`**(통과 `329`건, 건너뜀 `1`건 `test_475050_fills_byte_identical`, 실패 `0`건, 오류 `0`건).
- **3) `/opt/kiwoom-v29-live` 배포 및 유닛·권한 대조**:
  - 두 서비스 정지 후 `/opt/kiwoom-v29-live`를 검증 커밋 `501dfe82c59b3b4dba8f96f738db1017d54c55c2`로 체크아웃하고 기존 `__pycache__`를 정리한 뒤 `root:root` 소유·`go-w,a+rX`(디렉터리 `0755`, 파일 `0644`) 권한으로 배포했다(`kiwoom-v29` 읽기·실행 가능, 쓰기 거부 확인).
  - `/opt/kiwoom-v29-live/v29live/*.py` 18개 파일 SHA-256이 `501dfe8`과 전수 일치함을 확인했다(`config.py` `e9b6001af6859483f7ba7c7f7ef740d860e28bed9578495099db14aa75be027f`, `runner.py` `006e061a8448bd01f148c0ab1d55f0b1025c12f17d3e84407007b9ad8872407d`, `engine_v29.py` `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`).
  - `/etc/systemd/system/kiwoom-v29-live{,-watchdog,-alert@}.service` 3개 유닛이 `/opt/kiwoom-v29-live/v29live/systemd/*`와 `diff -u` 0차이로 일치함을 확인했다.
- **4) `--check` 및 서비스 재시작 직후 상태 확인**:
  - `kiwoom-v29` 권한 `--check`: 종료 코드 `0`, `mode=dryrun`, `real_confirm` 비활성(`""`), `unknown_order_link="halt"`, `quote_env="real"`, `account_no` 10자리 숫자·`account_label="v29-separate"` 입력 확인(값 미출력), `min_cash_reserve_krw=500000`, 수용된 경고 2건(`risk.alert_fallback_webhook`, `risk.watchdog_ping_url`).
  - `DEPLOY.md` / `DEPLOY_CHECKLIST.md` D3 순서로 `kiwoom-v29-live-watchdog.service` 선기동 후 `kiwoom-v29-live.service`를 기동했다:
    - 두 유닛 모두 `enabled` / `active (running)` (`watchdog` `Main PID: 758450`, `trader` `Main PID: 758464`), 서비스 기동 후에도 `/opt/kiwoom-v29-live` `git status --porcelain --ignored` 출력 없음.
    - `--watchdog-status` (`kiwoom-v29`): 종료 코드 `0`, `process.state="RUNNING"` (`pid=758464`), `healthy=true`, `incidents=[]`, `active_alerts=[]`, `db.open_orders=0`, `watchdog_self.seq=651`.
    - `journalctl`·`v29live.log`·DB(`mode=ro`): 재시작 직후 기동 알림 `v29 시작 (dryrun)\n상태: 정상` (`alerts` id=6, `created_at="2026-12-14T17:24:00+09:00"`, `status="SENT"`, `attempts=1`, `message_id="69"`, `keyboard=1` 2x2 고정 메뉴 포함) 전송 완료, `telegram_poll.alive=True` (`last_error=None`), `alert_stats.total_failures=0`, HTTP 409 오류 0건(`getUpdates` 직접 호출 0회).
    - 주문 0건 근거: `v29live.db` (`mode=ro`) `orders` `0`건, `kv.link:475050` `null`, `kv.halts` `None`, `heartbeat.open_orders=0`, `/var/lib/kiwoom-v29-live` (`kiwoom-v29:kiwoom-v29 0750`) 쓰기 권한 정상.
    - 매직스플릿 무변경·무간섭: `magicsplit-telegram.service` `active (running)` (`MainPID=748482`) 유지 및 `/home/hatch/magicsplit/keys`·`/home/hatch/magicsplit/data`·`/home/hatch/keys` 무변경 확인.

---

## item 87 텔레그램 메뉴 변경 및 정정 구현 초안 (1단계 구현 워커, 2026-12-14)

- **기준 커밋**: `98dcf6843ab69035c9cb5b9b3d66e850e448606f` (item 86 최종 `main`)
- **작업 브랜치**: `v29-telegram-menu-item87` (프로덕션 코드 + `VERIFY.md` 초안만 반영, `v29live/tests/` 미수정, `/opt/kiwoom-v29-live` 배포·재시작·`git push` 미실행)
- **구현 요약**:
  1. **`v29live/telegram_bot.py`**:
     - 하단 고정 2x2 키보드(`REPLY_KEYBOARD`)에서 `"🚀 시스템 업데이트"`(`KB_UPDATE`)를 제거하고 `"➕ 종목 추가"`(`KB_ADD`)로 교체(`🔫 스나이퍼 레이더 | 🔄 잔고 동기화` / `⚙️ 전술 제어반 | ➕ 종목 추가`). 기존 `"🚀 시스템 업데이트"`·`/system`·`/info`는 구 키보드 호환 텍스트 명령으로 유지.
     - `"➕ 종목 추가"`(하단 키보드 및 전술 제어반 인라인 버튼) 입력 시 6자리 종목번호 입력 안내(취소 `/cancel` 포함)를 전송하고 `tg_wait` 대기 상태로 진입(`parse_add_input`으로 6자리 종목번호 `^[0-9A-Z]{6}$` 및 기존 4토큰 상세 입력 호환).
     - 입력 후 중복 확인(`check_new_symbol`), 키움 시세 API 조회(`lookup_symbol`), 매직스플릿 제외 종목 확인(`is_excluded_symbol`)을 거쳐 확인 메시지 및 `[✅ 적용]` / `[❌ 취소]` 인라인 버튼을 표시. 제외 종목이어도 차단하지 않고 `"⚠️ 매직스플릿 종목입니다. 그래도 추가할까요?"` 안내 후 확인 시 추가(item 87 정정 반영). 시세 조회 실패 시 예외 없이 실패 사유를 표시한 안전 확인 흐름 제공.
     - 추가 저장 완료 시 해당 종목의 시드를 바로 조절할 수 있는 `💵 <종목> 시드 조절` 인라인 버튼을 함께 제공하고, 전술 제어반 다종목 선택 버튼에도 종목 라벨·현재 값을 표시.
  2. **`v29live/kiwoom_client.py`**:
     - `APIS`에 `ka10001`(`/api/dostk/stkinfo` 주식기본정보)·`ka10100`(`/api/dostk/stkinfo` 종목정보 조회) 등록 및 읽기 전용 `Client.stock_info(code)` 추가(종목명 `stk_nm`·현재가 `cur_prc` 조회, 가짜 서버 등에서 `ka10001` 미구현 시 `minute_bars` 보조 및 `ka10100`/종목명 기반 `market`·`etf` 추정).
  3. **`v29live/config.py`**:
     - `DEFAULT_ADD_SEED = 1_000_000` 추가.
     - `add_symbol(..., allow_excluded=True)`에서 선택적 `name` 및 확인된 제외 종목의 `allow_excluded=True` 플래그를 보존하고, `validate()`·`_apply_runtime_overrides_data()`에서 `allow_excluded=True` 항목은 `exclude_symbols`에 포함돼 있더라도 거부하거나 건너뛰지 않도록 보장(읽기 전용 `/etc` 환경의 `<db_path>.runtime.json` 및 쓰기 가능한 `config.json` 모두 재시작 후 정상 로드·매매 유지). 기존 `allow_excluded` 없는 오설정/레거시 `exclude_symbols` 거부 규칙은 유지.
  4. **`v29live/runner.py`**:
     - `Runner.lookup_symbol()`, `Runner.is_excluded_symbol()`, `Runner.symbol_label()`, `Runner._symbol_spec()` 추가.
     - `Runner.check_new_symbol()`에서 `exclude_symbols` 차단 제거(중복 종목만 거부) 및 `Runner.add_symbol()`에서 `allow_excluded=True` 저장 지원.
     - `Runner.symbols()`, `Runner.current()`, `Runner.request()`, `Runner.symbol_list()`, `Runner.radar()`가 실행 중 종목뿐 아니라 추가 직후 `pending_restart` 상태인 종목의 종목별 시드·코어비율 조회/수정/표시도 지원하도록 보완.
- **1단계 확인 결과 (`tests/` 미수정 기준)**:
  - Python AST 검사(`v29live/**/*.py` 44개 파일): `AST_OK count=44`.
  - 기존 관련 단위 테스트 실행:
    - `test_independent_monitoring`: `Ran 14 tests — OK`.
    - `test_telegram` + `test_item86_runtime_config` + `test_safety`: `Ran 73 tests — 72 OK, 1 FAIL` (`test_telegram.Menu.test_start_shows_fixed_2x2_keyboard` 1건만 기존 2x2 키보드 라벨 `"🚀 시스템 업데이트"` 단언으로 인해 예상대로 실패, 2단계 테스트 워커가 메뉴 변경에 맞춰 갱신 필요).
  - 격리 임시 디렉터리(`etc` `0555`, `config.json` `0440`, 가짜 `ka10001`/`ka10100` 포함) 스모크 검증: 2x2 키보드 교체, 잘못된 형식·`/cancel`·중복·조회 실패 안전 처리, 일반/매직스플릿 제외 종목(`exclude_symbols`) 안내·확인 후 `<db_path>.runtime.json` 저장, 재시작 전/후 종목별 시드 변경, `--check` 종료 `0` 및 재시작 후 정상 틱 처리를 확인(`ITEM87_SMOKE_OK`).

### item 87 테스트 보강·갱신 및 전체 오프라인 시험 (2단계 테스트 워커, 2026-12-14)

- **기준 커밋**: `a441037e554a4874f5e4ed2514f99d102287982d` (`v29-telegram-menu-item87`)
- **작업 브랜치**: `kiwoom-telegram-menu-tests` (`v29live/tests/*` 및 `v29live/VERIFY.md`만 수정·커밋, 프로덕션 `.py` 무변경, 배포·서비스 재시작·`git push` 미실행)
- **수정/추가된 테스트**:
  1. `v29live/tests/test_telegram.py`:
     - `Menu.test_start_shows_fixed_2x2_keyboard`: 하단 고정 2x2 키보드 레이아웃(`🔫 스나이퍼 레이더 | 🔄 잔고 동기화`, `⚙️ 전술 제어반 | ➕ 종목 추가`) 및 `"🚀 시스템 업데이트"` 제거 검증으로 갱신.
     - `Menu.test_radar_balance_update_list`: `/system`·`/info` 및 구 키보드 호환 `"🚀 시스템 업데이트"`의 무호출 상태 안내와 하단 `"➕ 종목 추가"` → `/cancel` 흐름 검증 추가.
  2. `v29live/tests/test_item87_telegram_menu.py` (신규 10개 시험):
     - `TestMenuLayoutAndAddPrompt` (`test_bottom_keyboard_has_add_symbol_and_no_system_update`, `test_add_prompt_invalid_input_and_cancel_flows`, `test_add_input_and_confirm_timeouts`): 하단/인라인 `"➕ 종목 추가"` 6자리 입력 안내, 오입력 안내·대기 유지, `/cancel` 및 `❌ 취소` 취소, 입력/확인 만료 검증.
     - `TestSymbolQuoteLookupAndAdd` (`test_six_digit_code_lookup_etf_and_kosdaq_stock_via_ka10001_ka10100`, `test_quote_lookup_failure_and_minute_bar_fallback_are_safe`, `test_duplicate_active_and_pending_symbol_rejected_without_duplication`): `ka10001`/`ka10100` 모의 조회(ETF·KOSDAQ·부호 포함 현재가), 시세 조회 실패·현재가 공란·분봉(`ka10080`) 폴백·`dryrun` 방어, 실행 중/재시작 대기 중복 종목 차단 검증.
     - `TestExcludedSymbolConfirmAllow` (`test_excluded_symbol_shows_warning_confirm_and_cancel_does_not_add`, `test_excluded_symbol_confirmed_saves_allow_excluded_and_survives_restart`, `test_unconfirmed_excluded_symbol_without_allow_excluded_still_refused`): [정정] `exclude_symbols` 종목 입력 시 `"⚠️ 매직스플릿 종목입니다. 그래도 추가할까요?"` 안내·거절 시 미추가·확인 시 `allow_excluded=True` 저장 및 재시작(Config 재로드) 후 매매 대상 유지·미확인 항목 거부 규칙 보존 검증.
     - `TestReadOnlyRuntimeAddedAndPerSymbolSeed` (`test_readonly_etc_add_and_excluded_and_per_symbol_seed_survive_restarts`): 읽기 전용 `/etc`(`0555`/`0440`) 환경에서 `<db_path>.runtime.json` 저장·추가 직후/전술 제어반/재시작 후 종목별 시드 조절 및 다회 재시작 유지 검증.
- **검증 결과**:
  - Python 3.10 AST 전수 검사(`v29live/**/*.py` 45개 파일): `AST_OK count=45`.
  - 전체 오프라인 unittest (`PYTHONDONTWRITEBYTECODE=1 python3.10 -X utf8 -m unittest discover -s v29live/tests -t . -v`): `Ran 340 tests in 609.644s — OK (skipped=1)` (실패 0건, 오류 0건; 건너뜀 1건: `test_engine_repro.RealDataRepro.test_475050_fills_byte_identical` — `V29_REPRO_CSV 가 없으면 실제 데이터 재현은 건너뜀`).
  - 경계/결함 점검: 1단계 구현(`a441037e554a4874f5e4ed2514f99d102287982d`)에서 기능 결함 미발견(모든 시험 통과). 단, `FakeKiwoom` 기본 클래스는 `ka10001`/`ka10100` 미정의로 `Client.stock_info()` 호출 시 분봉 폴백 경로를 타므로, `test_item87_telegram_menu.py`의 `QuoteFakeKiwoom`으로 `ka10001`/`ka10100` 응답 및 오류 경로를 별도 검증했다.

### item 87 독립 교차 검증, `/opt` 배포·서비스 재시작 메뉴 확인 및 `main` push (3단계 검증·배포 워커, 2026-12-14)

- **판정: `VERDICT: PASS`** (실전·모의 주문 0건, 실전·모의 API 호출 0건, 텔레그램 `getUpdates` 직접 호출 0회, 비밀값·토큰·계좌번호·원시 `chat_id`·정확한 원화 금액 미기재).
- **1) 원격 계보·변경 파일 검증**:
  - SSH 배포키(`~/.ssh/kiwoom_v29_live_deploy`)로 `git@github.com:now4happy/kiwoom-v29-live.git` `main`을 fetch한 `FETCH_HEAD`(`98dcf6843ab69035c9cb5b9b3d66e850e448606f`)에서 `a441037e554a4874f5e4ed2514f99d102287982d` → `1d35ce43da28560ed09a9feea9201a9d32fa19e1`까지의 fast-forward 계보를 확인했다.
  - `git diff --stat 98dcf684..1d35ce43` 결과 변경 파일은 `v29live/config.py`, `v29live/kiwoom_client.py`, `v29live/runner.py`, `v29live/telegram_bot.py`, `v29live/tests/test_item87_telegram_menu.py`, `v29live/tests/test_telegram.py`, `v29live/VERIFY.md` 7개뿐임을 확인했다(`v29live/engine_v29.py` SHA-256 `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3` 불변).
- **2) 코드·테스트·보안 독립 감사**:
  - `telegram_bot.py`·`kiwoom_client.py`·`runner.py`·`config.py` 및 테스트 diff 검토: 하단 고정 2x2 키보드(`REPLY_KEYBOARD`)에서 `"🚀 시스템 업데이트"` 제거 및 `"➕ 종목 추가"` 교체, 6자리 종목번호 입력 + `ka10001`/`ka10100`(및 미지원 시 분봉) 조회·확인 흐름, `exclude_symbols` 매직스플릿 종목 차단 없는 `"⚠️ 매직스플릿 종목입니다. 그래도 추가할까요?"` 안내·확인 후 `allow_excluded=True` 저장 및 재시작 유지, 중복 종목 차단, 읽기 전용 `/etc` 환경(`<db_path>.runtime.json`)에서의 추가 종목·매직스플릿 허용 종목·종목별 시드 조절 및 다회 재시작 영속 저장 구현·시험을 확인했다.
  - Diff 및 `v29live/VERIFY.md` 보안 패턴 스캔 결과 봇 토큰·IPv4(테스트용 `127.0.0.1` 외)·홈 경로·계좌번호·원시 `chat_id`·정확한 실계좌 원화 금액 노출 0건을 확인했다.
  - Python 3.10 AST 검사(`v29live/**/*.py` 45개 파일 `AST_OK count=45`) 및 전체 오프라인 unittest(`PYTHONDONTWRITEBYTECODE=1 python3.10 -X utf8 -m unittest discover -s v29live/tests -t . -v`) 직접 재실행 결과: **`Ran 340 tests in 405.305s — OK (skipped=1)`**(통과 `339`건, 건너뜀 `1`건 `test_475050_fills_byte_identical` — `'V29_REPRO_CSV 가 없으면 실제 데이터 재현은 건너뜀'`, 실패 `0`건, 오류 `0`건).
- **3) `/opt/kiwoom-v29-live` 배포 및 유닛·권한 대조**:
  - 두 서비스 정지 후 `/opt/kiwoom-v29-live`를 검증 커밋 `1d35ce43da28560ed09a9feea9201a9d32fa19e1`로 체크아웃하고 `__pycache__` 정리 및 `root:root` 소유·`go-w,a+rX` 권한으로 배포했다(`kiwoom-v29` 읽기·실행 가능, 쓰기 거부 확인).
  - `/opt/kiwoom-v29-live/v29live/*.py` 18개 파일 SHA-256이 `1d35ce43`과 전수 일치함을 확인했다(`config.py` `a7ace104613671f5765829601847aca5f7201d658955e0e5697e81c064e0225f`, `kiwoom_client.py` `e9b2d5a78f0885a65c503bcd995f77b1681465b93ae680b0552fb544794314e4`, `runner.py` `64e01a15cddd9fa78fe48e3d981328565c46a421209e34bcf1e2e716ea6d2d47`, `telegram_bot.py` `3ff0fe690f566b2bb2b9f6e8df638c91bdcd2a19c56498a57f55ed1d4caab843`, `engine_v29.py` `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`).
  - `/etc/systemd/system/kiwoom-v29-live{,-watchdog,-alert@}.service` 3개 유닛이 `/opt/kiwoom-v29-live/v29live/systemd/*`와 `diff -u` 0차이로 일치함을 확인했다.
- **4) `--check` 및 서비스 재시작 직후 새 2x2 메뉴·상태 확인**:
  - `kiwoom-v29` 권한 `--check`: 종료 코드 `0`, `mode=dryrun`, `real_confirm` 비활성(`""`), `unknown_order_link="halt"`, `quote_env="real"`, `symbols=['475050']`, `exclude_symbols` `27`종목, `account_no` `10`자리 숫자 확인(값 미출력), 수용된 경고 2건(`risk.alert_fallback_webhook`, `risk.watchdog_ping_url`).
  - `DEPLOY.md` / `DEPLOY_CHECKLIST.md` D3 순서로 `kiwoom-v29-live-watchdog.service` 선기동 후 `kiwoom-v29-live.service`를 기동했다:
    - 두 유닛 모두 `enabled` / `active` (`watchdog` `pid=767521`, `trader` `pid=767532`), 기동 후 `/opt/kiwoom-v29-live` `git status --porcelain --ignored` 출력 없음.
    - `--watchdog-status` (`kiwoom-v29`): 종료 코드 `0`, `process.state="RUNNING"` (`pid=767532`), `healthy=true`, `incidents=[]`, `active_alerts=[]`, `db.open_orders=0`, `db.pending_alerts=0`, `watchdog_self.seq=870`.
    - 재시작 직후 2x2 메뉴 송신 및 무충돌 확인: `v29live.db` (`mode=ro`) `alerts` id=7(`created_at="2026-12-14T18:00:37+09:00"`, `status="SENT"`, `attempts=1`, `last_error=None`, `message_id="72"`, `keyboard=1`, `msg="v29 시작 (dryrun)\n상태: 정상"`), `v29live.log`(`09:00:37,179 UTC` `[TG] v29 시작 (dryrun) | 상태: 정상`), `telegram_bot.py` `REPLY_KEYBOARD` (`[['🔫 스나이퍼 레이더', '🔄 잔고 동기화'], ['⚙️ 전술 제어반', '➕ 종목 추가']]`, `"🚀 시스템 업데이트"` 제거됨) 송신 확인. `heartbeat` `telegram_poll.alive=true`(`last_error=null`), `alert_stats.total_failures=0`, `journalctl`·`events`에 HTTP 409 오류 0건(`getUpdates` 직접 호출 0회).
    - 주문 0건·무간섭 확인: `v29live.db` (`mode=ro`) `orders` `0`건, `kv.link:475050` `null`, `kv.halts` 미등록, `heartbeat.open_orders=0`. `magicsplit-telegram.service` `active (running)` (`MainPID=748482`) 유지 및 `/home/hatch/magicsplit/keys`·`/home/hatch/magicsplit/data`·`/home/hatch/keys` mtime·소유·권한 무변경 확인.

---

## item 88 — 실전 전환 전 전체 점검: 코드·장애경로 점검, 수정안 및 전환 체크리스트 (1단계, 2026-12-14)

- **기준 커밋**: `938ae44be395686fc1e2a7bc4b984af36a047a9a` (item 87 완료 원격 `main` 동기화 확인)
- **작업 브랜치**: `item-88-v29-live` (프로덕션 코드 최소 수정 + `v29live/VERIFY.md`만 반영; `v29live/tests/` 추가·수정은 2단계 테스트 워커, `/opt/kiwoom-v29-live` 배포·재시작·`git push`는 3단계 검증 워커 담당)
- **금지사항·보안 준수 확인**: 실전·모의 주문 0건, `mode=real` 전환 없음, 실계좌 API 호출 없음, 비밀값·계좌번호·원시 `chat_id`·실계좌 원화 금액 기록 및 출력 0건, 매직스플릿 파일·키·DB 무접근·무변경, 전략 숫자·돈 관련 결정 임의 수정 없음(`v29live/engine_v29.py` SHA-256 `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3` 불변).

### 1. 매매 로직 명세 일치 점검 (7개 항목, 코드 대조)

`v29live/engine_v29.py`는 원본 `src/v29.py`의 바이트 무수정 사본이며(`b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`), `v29live/trader.py` (`make_cfg`에서 `f_lock=False` 지정)와 `v29live/runner.py` (`process`·`step`)가 봉 단위로 이를 그대로 호출한다. 7개 항목 점검 결과는 다음과 같다.

| # | 항목 | v29 명세 / 기대 동작 | 코드 근거 (파일·함수·줄번호) | 일치 판정 및 비고 |
|---|---|---|---|---|
| 1 | 데드존 (`deadzone`) | 기준가 중심 ±1.00% 구간 매매 안 함 (`REPORT.md §7 #1` 기준: 별도 데드존 함수 대신 진입·재장전·추매·매도 조건으로 ±1% 내 미매매 구현) | `engine_v29.py` `place_buy` (L302-332), `ladder` (L49-50), `trail` (L243, L252, L269), `sell_signal` (L209-227) | **일치** (`REPORT.md §7 #1`과 동일). 0주 첫 진입(`ENTRY`, L302-305)은 가격 조건이 없고, 공석 1층 재장전(`RELOAD`, L309)은 기준가 대비 `-1.00%` 이하, 추매(`ADD`, L322)는 `-1.0/-2.0/-3.5/-5.5%` 이하, 매도 점화(`trail`, L243·L252) 및 상단 매도(`WMA`/`L2`, L211·L221)는 `+1.00%` 이상(`target(..., 1.0)`)에서만 발동하므로 기준가 ±1.00% 내부에서는 매매가 발생하지 않는다. |
| 2 | 재장전 (`reload`) | 공석 1층(`l1 is None`) 재장전은 `ref = min(직전 매도가, 최하단 상단층 단가)` 대비 `-1.00%` 이하 눌림목에서만 | `engine_v29.py` `place_buy` (L306-313), `fill_buy` (L398-402, L408), `fill_sell` (L445); `runner.py` `_gate` (L553-556) | **일치**. `l1 is None`일 때 `ceil = min(x.p for x in self.stack)`, `ref = min(self.anchor, ceil) if self.anchor else ceil`을 계산한다. 1층 매도 후 `fill_sell`(L445)이 `self.anchor = px`(직전 매도가)로 설정하므로 `ref = min(직전 매도가, 최하단 상단층 단가)`가 되며, `c <= ceil + EPS` 및 `(c / ref - 1) * 100 <= -1.0 + 1e-9` 조건을 만족할 때만 `RELOAD` 매수한다. |
| 3 | VWAP + HA 패스 | 매수 시 세션 VWAP 이하 조건과 무머리 완결 1분봉 HA 음봉 패스(HA 음봉이면 보류) 적용 | `engine_v29.py` `update_ha` (L179-186), `ha_ok` (L187-189), `place_buy` (L303, L311, L330-331), `run_day` (L483-492); `trader.py` `decide` (L64-73), `observe` (L80-92); `runner.py` `engine_bars` (L678-683) | **일치** (`REPORT.md §7 #2`와 동일). `runner.py` `engine_bars`는 거래량 0 봉을 제외하고 완료된 1분봉만 전달하며, `trader.py`가 매 봉마다 `update_ha`와 세션 `pv`/`vv`를 갱신한다. `ha_ok()`(`not self.bear`, 무머리 HA 음봉 아님)는 `ENTRY`·`RELOAD`·`ADD` 3개 매수 경로 전부에서 확인하며(`ADD`에서 HA 패스 시 10분 게이트 미소모, L331), 세션 VWAP 조건(`c <= vwap + EPS`)은 원본 명세대로 `RELOAD`(L311)에만 적용된다. |
| 4 | 추매 게이트 | 10분 게이트 (`bucket` 단위) | `engine_v29.py` `place_buy` (L314-332, L349), `run_day` (L467); `trader.py` `begin_day` (L38) | **일치**. `l1 is not None`일 때 `b = (m - (op + 7)) // 10`, `if b <= self.bucket: return`으로 10분 버킷당 최대 1회만 추매 주문을 낸다. `dip` 미충족 시 `self.bucket = b`로 게이트를 소모(L328)하고, HA 음봉 패스 시에는 소모하지 않는다(L331). `begin_day`에서 `bucket = -1`로 초기화한다. |
| 5 | 개장 쉴드 | 정규장 개장 7분 쉴드 (`09:00~09:06 KST`) | `engine_v29.py` `place_buy` (L299, L303, L311, L315); `runner.py` `session` (L619-621), `engine_bars` (L681) | **일치** (`REPORT.md §7 #3`과 동일). `shield = m <= op + 6` (`op=540`이면 `m <= 546`, 즉 봉 끝 09:06까지 차단·첫 매수 09:07 봉). `ENTRY`(L303)·`RELOAD`(L311)·`ADD`(`m < op + 7`, L315) 모두 차단하며 매도에는 쉴드가 없다. 특수 개장(`op=600`) 시 `10:06`까지 연동된다. |
| 6 | 0주 진입 차단 | 0주 신규 진입은 `14:00` 이후 차단 | `engine_v29.py` `Cfg` (L124), `place_buy` (L302-304) | **일치** (`REPORT.md §7 #4`와 동일). `self.c.cutoff = 840`(14:00)이며 `not self.stack`(0주)일 때 `m >= self.c.cutoff + (op - 540)` 조건으로 차단한다(10:00 개장일은 15:00 이후 차단). `RELOAD`·`ADD`는 차단하지 않는다. |
| 7 | T4 래칫 | `+1.00%` 점화 후 T4 5단 샤프 래칫 (`1.35→1.15`, `2.00→1.65`, `3.00→2.60`, `4.00→3.55`, `5.00→4.50`, `+6.00%` 하드캡) | `engine_v29.py` `RATCHET` (L9), `sell_signal` (L203-240), `trail` (L242-279), `place_sell` (L281-293) | **일치**. `RATCHET` 5단 튜플이 명세와 정확히 일치하고, `arm = target(l1.p, 1.0)` 점화 후 고점 갱신에 따라 `floor`를 상향하며 `CAP6`(L261)·`RATCHET`(L263)·`HA_EXIT`(점화 다음 봉부터 무밑꼬리 HA 양봉이 아니면 매도, L265)로 매도한다. 종가가 `+1%` 미만으로 내려가면 주문 없이 해제(L269-271)하며, 상단층 `WMA`(L209-214)·`L2`(L220-227)와 함께 `place_sell`에서 지정가 매도를 생성한다. |

- **매매 로직 외 엔진 경계 참고(`engine_v29.py` 무수정 유지)**:
  1. `engine_v29.py:17-20` `sell_tax(day, etf)`: `etf=True`(`475050`)는 항상 `0.0`을 반환해 2027년에도 문제없으나, 비-ETF 개별주(`etf=False`)의 세율 표가 `"2022"~"2026"`까지만 정의돼 있어 **2027년 이후 비-ETF 종목을 매도 체결할 경우 `KeyError: '2027'`이 발생**한다(2027년 전 개별주 추가 시 별도 검토·수정 필요, Muse 확인 항목).
  2. `engine_v29.py:10-11` `CSAT`·`LATE_OPEN`: `2026`년까지만 내장되어 있어, `2027-01-04`(연초 10:00 개장) 등 2027년 특수 장시간은 설정 파일 `market.special_sessions`에 명시해야 한다(`config.example.json:26`에는 `{"2027-01-04": ["10:00", "15:30"]}` 예시 포함).

---

### 2. 빠진 곳 / 운영 장애 경로 점검 (9개 항목) 및 최소 수정안

#### 점검 결과 요약 및 발견·수정한 결함 (총 3개 파일 최소 수정)

점검 과정에서 실전 운영 시 조용한 장애·오경보·조기 HALT·일시적 네트워크 오류로 인한 영구 중지를 유발할 수 있는 **기술적 결함 3군데(파일 3개)**를 발견해 최소 범위로 수정했다(`engine_v29.py`·`tests/`·전략 숫자·돈 관련 결정 무변경).

| # | 점검 경로 | 점검 결과 및 근거 | 발견 결함 / 수정 내용 |
|---|---|---|---|
| 1 | **알림 없이 조용히 멈출 수 있는 경로** (예외 삼킴·스레드 사망·감시견 사각지대·DB 락) | `CancelWatcher`·`AlertDispatcher`·`_hb_loop`·`_tg_loop`는 각각 내부 `try/except`로 예외를 잡아 스레드 사망을 막고 `heartbeat` + `Watchdog` (`PROCESS_DOWN`, `PROCESS_HANG`, `WATCHER_HANG`, `ALERT_WORKER_DOWN`, `QUOTE_LOOP_HANG`, `DB_UNAVAILABLE`, `ORDER_UNVERIFIED`)로 감시한다. 단, 메인 루프(`Runner.run_forever`), `Runner.stop`, `Runner.close_day`, `__main__.py` `SIGTERM`, DB 잠금 중 `paused` 기록, `Runner.__init__` 알림 초기화 순서에 아래 결함이 확인됐다. (참고: `heartbeat.telegram_poll.alive`는 `Watchdog.detect`가 별도 검사하지 않으나 `_tg_loop`가 `except Exception`으로 보호돼 있다.) | **수정 완료**: (a) `runner.py` `run_forever` 루프 내 `tick_quotes`에 `try/except Exception` 방어 추가 및 `stop(clean_shutdown=...)` 분기 도입(비정상 예외 탈출 시 `clean_shutdown=True`로 위장하지 않음), (b) `__main__.py`에 메인 스레드 `SIGTERM` 핸들러 추가(`runner.request_stop()`으로 `systemd stop/restart` 시 정상 종료 기록·락 해제 보장, 오탐 `PROCESS_DOWN` 방지), (c) `runner.py` `_poll_one_symbol_quote` 연속 오류 `paused` 기록 시 `sqlite3.Error`가 루프를 깨지 않도록 메모리 `_unpersisted_pause` 폴백 및 `persist_halts()` 지연 flush 추가, (d) `Runner.__init__`에서 `Telegram(...)` 초기화 전 `self.alerts = None` 선할당 및 `Runner.log` 가드 추가(`token_file` 누락 시 `AttributeError` 대신 `ConfigError`/로그 유지). |
| 2 | **토큰 만료·재발급** (장중 만료·동시 갱신·실패 시 복구) | `kiwoom_client.py:18, 231-258`에서 `expires_dt`를 `KST(+09:00)`로 파싱해 만료 600초(`token_refresh_before_s`) 전 재발급하며, `self._token_lock` 이중 잠금 + `failed_token` 비교로 동시 재발급 중복을 막는다. `au10002`(폐기)는 호출하지 않아 안전하다. | **수정 완료**: (a) `ensure_token()` (`kiwoom_client.py:240-246`)이 `au10001` 전송 중 `URLError`/`TimeoutError`/`OSError`/`ValueError`를 잡지 않아 `_poll_one_symbol_quote`가 `KiwoomError` 대신 `except Exception:`으로 빠져 **일시적 토큰 갱신 네트워크 오류 1회에 종목이 영구 HALT**되는 결함을 수정(`KiwoomError`로 변환), (b) `_order()` (`kiwoom_client.py:414-417`)에서 주문 바이트 전송 전 `ensure_token()`이 `KiwoomError`를 낼 때 `broker.send()`가 못 잡아 `SENDING` 잔류·HALT되던 문제를 `OrderRejected`로 전환, (c) `query()` (`kiwoom_client.py:271-289`)가 마지막 재시도(`i == retries-1`)에서 토큰 오류(`8005` 등)를 받아 재발급했을 때 재시도 없이 종료되던 루프를 수정해 갱신된 토큰으로 1회 재시도하도록 보완. |
| 3 | **주문 응답 불명 처리** (`unknown_order_link=halt`, 미확인 주문 정산/대조) | `config.py:35`·`config.example.json:35` 기본값은 `halt`. `broker.py:626-631`은 후보 1건이 매칭돼도 `unknown_order_link=halt`이면 즉시 `claim_halt(..., set_order_state=True)` 후 `HALT`하며, 후보 중복/식별 누락/외부 주문 혼입(L621-625), 보유 불일치/미연결 체결(L638), 기한 초과(`unknown_order_timeout_s=180s`, L593) 시에도 모두 `HALT`로 보류한다. 재전송은 절대 하지 않는다. | **결함 없음** (명세 및 정책 결정과 일치). |
| 4 | **재시작 복구** (포지션·주문·가상/실제 상태, `runtime.json` 승계) | `config.load` (`config.py:374-383`)가 `config.json`과 `<db_path>.runtime.json`(`seed`/`core_ratio`/`added_symbols`)을 병합·검증한다. `Runner._start` (`runner.py:240-305`)가 `engine_state` 복원(`f_lock=False`), `DONE` 미반영 체결 1회 반영(`apply_order_result`), `broker.startup_check` (`broker.py:751-768`: DB 미연결 미정리 주문·외부 미체결·계좌 보유≠DB 보유 확인)를 수행하며, 불일치 시 해당 종목을 `HALT`한다. 취소 의도(`cancel_pending=1`) 뒤 종료 시 자동 재취소 없이 HALT한다(`broker.py:134-141, 689-695`). | **결함 없음** (재시작 복구·불일치 HALT·`runtime.json` 승계 정상). |
| 5 | **장 마감 후 처리** (미체결 정리, 당일 종료, 다음 날 초기화) | `tick_quotes`가 `mins >= hi` (정규장 기준 `15:45`, 수능일 등 확장)에서 `close_day`를 호출해 잔여 `pending` 정리 후 `t.end_day()`·`save(code, None)`로 일일 자산곡선(`curve`)을 기록하고 `day_open=False`로 닫는다. 다음 날 첫 완료 봉에서 `process` → `t.begin_day`가 `bucket`·`slot`·`pv`/`vv`·`last_m`을 초기화하며, `day_halt`와 `day_ref:<day>`는 날짜 키로 자연 초기화된다. | **수정 완료**: 기존 `close_day` (`runner.py:767-804`)는 `tick_quotes` 1초 루프에서 `pending` 주문이 `WAIT`를 반환할 때 `increment_checks=True`로 매 1초마다 `broker.settle()`을 호출해 **3~6초 만에 `checks >= limit`으로 조기 HALT**되고 키움 API를 초당 1회 호출하는 결함이 있었다. 또한 `close_day` 내 DB `sqlite3.Error`가 미포착돼 `run_forever`가 죽을 수 있었다. 이를 `increment_checks=False`(월클락 기한은 유지), `throttle=True` 시 `watch_interval_s`(15초) 재시도 간격 적용, `sqlite3.Error` 방어로 수정했다. |
| 6 | **휴장일 처리** (주말/공휴일/KRX 휴장일 판별 및 동적 갱신 여부) | 주말·공휴일에도 루프 시간(`08:58~15:45`) 동안 `minute_bars`(`ka10080`)를 조회하지만, `engine_bars` (`runner.py:678-683`)가 `ts[:8] == ymd`(오늘 날짜)로 엄격 필터링하므로 전 거래일 봉이 무시되고 `done`이 비어 `t.begin_day()`가 호출되지 않는다(`runner.py:828-829`). 따라서 주말·휴장일에 거래일 수(`di`)·일별 자산곡선(`curve`)·HA·VWAP가 오염되지 않는다. `self.errors`는 `0`으로 유지돼 `Watchdog` 오경보도 없다. | **한계 보고(운영 주의)**: KRX 휴장일·특수 개장일 동적 조회 API는 없으며, `engine_v29.py`의 `CSAT`·`LATE_OPEN`은 `2026`년까지만 포함하고 있다. 따라서 **2027년 개장 지연일(`2027-01-04` 등)·2027년 수능일은 `/etc/kiwoom-v29-live/config.json`의 `market.special_sessions`에 수동 반영**해야 한다(실전 전환 전 확인 필수). |
| 7 | **텔레그램 장애 시 경로** (`alert_fallback_webhook` 미설정 수용 상태에서의 fallback 로그/감시견 경보 경로) | `AlertDispatcher._deliver` (`alerts.py:360-437`)는 텔레그램 실패 시 `alerts` 행을 `FAILED`(30초 재시도)로 두고 `_send_fallback`을 호출한다. 현재 `dryrun` 설정처럼 `alert_fallback_webhook=""`·`alert_fallback_log_path="/var/lib/kiwoom-v29-live/v29live.fallback.jsonl"` 상태에서는 `deliver_fallback_channels` (`alerts.py:56-121`)가 `v29live.alert` CRITICAL 로그(`journald`)와 `v29live.fallback.jsonl` 파일에만 기록하고 **`LOGGED_ONLY` (`ext_delivered=False`)** 로 분류한다. `Watchdog` (`watchdog.py:840-858, 950-1006`)은 텔레그램 장애 지속 시 `TELEGRAM_OUTAGE`를 생성하나 `is_tg_outage=True`이므로 역시 `LOGGED_ONLY`로만 남는다. 즉 **웹훅 미설정 상태에서는 텔레그램 장애 시 외부 사용자 알림이 전혀 도달하지 않는다.** | **결함 없음(설계된 안전 차단 유지)**. 단, `config.py:275-287` `real_start_blockers`가 `mode=real`에서 `alert_fallback_webhook`이 비어 있으면(`allow_real_without_fallback_webhook=false`) **시작 자체를 거부(종료 코드 2)**하므로, 실전 전환 전 웹훅 설정 또는 명시적 정책 결정이 필수다. |
| 8 | **현금 보유 한도 영향** (`min_cash_reserve_krw=500000`이 110% 입금 기준 진입/추매에 미치는 영향 — **숫자 미수정·보고 전용**) | `dryrun`에서는 `self.broker is None`이라 미적용되지만, `mock`/`real` 전환 시 `broker._checks` (`broker.py:282-286`)가 매수 주문마다 `need (= qty * price * (1 + 0.0007)) + min_cash_reserve_krw > orderable_cash()`이면 주문을 `BLOCKED` 처리한다. `block_reason`이 아닌 `_checks` `BLOCKED`는 `HALT`를 유발하지 않고 다음 봉에서 미체결(`qty=0`)로 정리된다(`step` L862-865). | **영향 보고(Muse/풀이님 결정 필요)**: item 84 기준 별도 계좌 입금 비율이 시드(`1,000,000`원) 대비 **`110%`** 인 상태에서 `min_cash_reserve_krw=500000`(시드의 50%)을 유지하면 **실전 매수 가능 한도가 시드의 약 `60%` 수준으로 제한**된다. 1층 진입(약 11.4% + 50% = 61.4% ≤ 110%) 및 초반 4~5층까지는 가능하나, **코어 60% 소진 후 40% 예비현금 구간(6~7층 추매 등)에서 `주문가능금액 부족`으로 추매가 차단**될 수 있다. 별도 전용 계좌로 분리된 만큼 `0`원 조정 또는 추가 입금 여부를 실전 전환 전 확정해야 한다. |
| 9 | **제외 종목 안내 동작** (item 87 정정 기준: 매직스플릿 종목 안내·확인 추가 및 `exclude_symbols` 겹침 실행 동작) | `telegram_bot.py:275-293, 333-372`에서 `"➕ 종목 추가"` 입력 시 `Runner.check_new_symbol`은 중복만 거부하고, `is_excluded_symbol(code)`가 참이면 `spec["allow_excluded"] = True`를 설정한 뒤 `"⚠️ 매직스플릿 종목입니다. 그래도 추가할까요?"` 확인 버튼을 띄운다. `[❌ 취소]` 시 저장하지 않으며, `[✅ 적용]` 시 `Runner.add_symbol`→`config.add_symbol`이 `<db_path>.runtime.json`에 `allow_excluded=True`를 저장한다. `config.validate` (`config.py:127`)와 `_apply_runtime_overrides_data` (`config.py:354`) 모두 `allow_excluded=True` 항목은 `exclude_symbols`와 겹쳐도 거부·누락하지 않고 재시작 후 정상 로드한다. `allow_excluded` 없이 수동으로 `exclude_symbols`와 겹치게 넣은 경우는 기존처럼 `ConfigError`로 차단하며, 재시작 시 `broker.startup_check`가 계좌 보유/미체결 불일치를 감지하면 해당 종목만 `HALT`로 보호한다. | **결함 없음** (item 87 정정 요구사항 및 안전 경계와 완전 일치). |

---

### 3. 수정 파일 및 무회귀 사전 확인 (1단계 범위)

- **수정된 프로덕션 파일 (3개, `engine_v29.py`·`tests/` 무변경)**:
  1. `v29live/kiwoom_client.py` (SHA-256 `d94e361ad9fc92bbae06bd6ca4aa23ac36c6e297189713a9f4017e87070228b9`): `ensure_token()` 네트워크/HTTP/JSON 오류 → `KiwoomError` 래핑, `_order()` 전송 전 토큰 발급 실패 → `OrderRejected` 전환, `query()` 마지막 재시도 토큰 오류 시 갱신 토큰 1회 재시도 보장.
  2. `v29live/runner.py` (SHA-256 `204520bdab39a24fa081ce8da2cc9fa384f040711ca6dc824ddfd93fe091c77f`): `Runner.__init__` `self.alerts` 선초기화 및 `log()` 가드, `_unpersisted_pause` DB 잠금 폴백 및 `persist_halts()` 지연 저장, `close_day(throttle=...)` `increment_checks=False` + `watch_interval_s` 재시도 스로틀 + `sqlite3.Error` 방어, `stop(clean_shutdown=...)` 및 `run_forever` 루프 예외 방어/비정상 종료 시 `clean_shutdown=False` 유지.
  3. `v29live/__main__.py` (SHA-256 `67e02570d667ffc4668a03f30880c687f67faaea12ccee2735a547b3f16586e4`): 메인 스레드 `SIGTERM` 수신 시 `runner.request_stop()` 호출로 `systemd stop/restart` 정상 종료(`clean_shutdown=True`·락 해제) 보장.
- **무변경 확인**: `v29live/engine_v29.py` SHA-256 `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`.
- **1단계 사전 문법·회귀 확인**:
  - `PYTHONDONTWRITEBYTECODE=1 python3.10 -X utf8 -c '...ast.parse(..., feature_version=(3,10))'` (`v29live/**/*.py` 45개 파일): **`AST_OK count=45`**.
  - 수정안 관련 단위·통합 회귀 시험(`test_safety`, `test_round3`, `test_round3_items134`, `test_cancel_watcher`, `test_independent_monitoring`, `test_telegram`, `test_item86_runtime_config`, `test_item87_telegram_menu`): **`Ran 137 tests in 68.166s — OK`** (실패 0건, 오류 0건).
  - 수정안 스모크 확인(`ensure_token` 전송 오류→`KiwoomError`, `_order` 토큰 실패→`OrderRejected`, `query` 마지막 재시도 `8005` 재발급 재시도, `close_day(throttle=True)`, `run_forever` 비정상 예외 종료 시 `clean_shutdown=False`): **`ITEM88_FIX_SMOKE_OK`**.
  - 2단계 테스트 워커에게 위 수정안 3건(`kiwoom_client.py`·`runner.py`·`__main__.py`) 단위/통합 시험 추가 및 전체 340+건 오프라인 테스트 스위트 재실행을 인계한다.

---

### 4. 실전 전환(`mode=real`) 체크리스트 및 실행 순서

아래 순서를 위에서 아래로 밟고, 각 항목 완료 후에만 다음 단계로 넘어간다. **한 항목이라도 미해소면 `mode=real`로 전환하지 않는다.**

| 순서 | 단계 | 확인 항목 및 실행 방법 | 합격 기준 |
|---|---|---|---|
| **S1** | 코드·테스트·배포 동기화 | 1. 2단계 테스트 워커의 신규 시험 추가 + 전체 테스트(`unittest discover -s v29live/tests -t .`) 실패 0건 확인<br>2. 3단계 검증 후 `/opt/kiwoom-v29-live` 최신 커밋 체크아웃(`root:root`, `go-w,a+rX`) 및 `v29live/engine_v29.py` 해시(`b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`) 대조 | 전체 시험 실패 0, `/opt` `git status --porcelain --ignored` 출력 없음, 유닛 3개 `diff -u` 일치 |
| **S2** | 전략·자금·일정 결정 | 1. `risk.min_cash_reserve_krw` 확정(`500000` 유지 vs `0` 조정 또는 추가 입금 — 110% 입금 기준 ~60% 가용 한도 검토)<br>2. `account_label` 최종 확정<br>3. `market.special_sessions`에 2027년 특수 장시간(`"2027-01-04": ["10:00", "15:30"]` 등) 반영 및 `market.bar_label` 확인(`"start"` 또는 `"auto"`)<br>4. 2027년 이후 비-ETF 종목(`etf=false`) 추가 계획 시 `sell_tax` 2027 세율 보완 여부 결정 | 풀이님/Muse 결정 완료 (475050 ETF 단일 운용은 2027 세율 무영향) |
| **S3** | 외부 경보·감시 확인 | 1. `risk.alert_fallback_webhook` 설정(`allow_real_without_fallback_webhook=false`, 우회 금지) 후 `--fallback-test` → 받은 코드로 `--fallback-confirm` (`kiwoom-v29` 권한)<br>2. `risk.watchdog_ping_url` 설정 및 외부 dead-man 끊김 경보 수신 시험<br>3. `@magic324342Bot` 알림·메뉴 응답 및 `409 Conflict` 0건 재확인 | `--watchdog-status` `fallback_receipt.ok=true`, 외부 웹훅·dead-man ping 사람 수신 확인 완료 |
| **S4** | `dryrun` 장중 하루 관측 | 1. 장 시작(09:00 KST) 전부터 장 마감(15:45 KST)까지 `dryrun`(`quote_env=real`) 무중단 관측<br>2. 09:07 이전 매수 0건(개장 쉴드), 14:00 이후 0주 진입 0건, 토큰 24h/만료 600초 전 재발급 오류 0건, 봉 결측/중복/오래된 시세 여부, `15:45` `장 마감 처리` 정상 종료, 텔레그램 메뉴(`스나이퍼 레이더`/`잔고 동기화`/`전술 제어반`) 및 주문 전송 0건 확인 | 장중 예외·토큰 오류·`HALT`·주문 0건, `v29live.db` `orders=0` 및 정상 `curve` 저장 |
| **S4a** | 모의 검증과 별도 승인 | `dryrun → mock → real` 순서 준수. 독립 모의 계좌로 DEPLOY_CHECKLIST R4 접수·부분체결·미체결·취소 확인·`DONE`·`applied_at`·보유 대조 검증 | R4 증빙, 일일 손실 한도 및 `allow_excluded` 승인, 실전 전환 별도 승인 모두 필수 |
| **S5** | `mode=real` 설정 전환 및 정적 점검 | 1. 두 서비스 정지(`systemctl stop kiwoom-v29-live kiwoom-v29-live-watchdog`) 후 `legacy_check copy --lock`으로 `dryrun` DB 백업·해시 기록<br>2. 계좌·DB·락·로그·heartbeat 분리, `risk.expect_watchdog=true` 또는 `null` 확인. 미정리 주문·미반영 체결 0건 확인 후 가상 원장 자동 승계 금지. 새 `db_path`에는 기존 `.runtime.json`이 승계되지 않으므로 승인된 종목·시드 재대조(불일치 방지: 실계좌 0주이면 DB도 0주/`orders=0` 상태 확인, 필요 시 `legacy_check report` 종료 0 확인)<br>3. `/etc/kiwoom-v29-live/config.json` 수정: `mode="real"`, `real_confirm="REAL-ORDERS-ON"`, `account_no`(10자리 눈 대조), `unknown_order_link="halt"`, `exclude_symbols`(27종목), 확정된 `min_cash_reserve_krw`·`alert_fallback_webhook`·`watchdog_ping_url`·`special_sessions`<br>4. `sudo -u kiwoom-v29 ... python3 -X utf8 -m v29live --config /etc/kiwoom-v29-live/config.json --check` 실행 | `--check` **종료 코드 0**, `BLOCKED` 0건, 의도치 않은 `WARNING` 0건, `unknown_order_link="halt"` 및 `account_no` 10자리 육안 대조 완료 |
| **S6** | 감시견·매매 기동 및 실전 초기 감시 | 1. `DEPLOY_CHECKLIST.md` D3 순서로 `kiwoom-v29-live-watchdog` 먼저 시작 → `--watchdog-status` (`NOT_STARTED`/`STOPPED_CLEAN`, `healthy=true`) 확인 후 `kiwoom-v29-live` 시작<br>2. 직후 `systemctl status` 둘 다 `active (running)` 및 `--watchdog-status` `process.state="RUNNING"`, `incidents=[]` 확인(종료 3 락 경합 시 재기동 확인)<br>3. 텔레그램 `"v29 시작 (real)"` 수신 및 첫 실전 주문·체결·취소 수명주기(`ka10075`·`ka10076`·`kt00007`·`kt00018` 필드 정합성, R4 모의 검증 완료 후 재확인) 실시간 관측 | 시작 대조 HALT 0건, 첫 실전 주문 전 `[ORDER-PRE]` 로그 및 접수/정리 `DONE` 정상 확인(불명/불일치 시 즉시 HALT 수동 대조) |

---

### 5. Muse / 풀이님 확인 필요 항목

1. **`risk.min_cash_reserve_krw=500000` 유지 vs 조정 (돈/전략 결정)**: 현재 별도 전용 계좌(매직스플릿과 분리됨)에 시드(`1,000,000`원) 대비 `110%` 수준이 입금돼 있습니다. `min_cash_reserve_krw=500000`을 그대로 두면 실전 매수 가용 금액이 약 `60%`로 제한돼 6~7층 추매(40% 예비현금 구간)가 차단됩니다. 전용 계좌이므로 `0`원으로 낮출지, `500000`을 유지하고 추가 입금할지 결정해 주십시오.
2. **외부 대체 알림 웹훅(`risk.alert_fallback_webhook`) 및 dead-man ping(`risk.watchdog_ping_url`)**: `dryrun`에서는 빈 값 수용 상태이나, `mode=real`에서는 `real_start_blockers`가 `alert_fallback_webhook` 미설정을 시작 거부(종료 2)로 막습니다. 실전 전환 전 두 URL을 설정하고 `--fallback-test`/`--fallback-confirm` 사람 수신 시험을 완료해야 합니다.
3. **2027년 특수 개장일(`market.special_sessions`) 및 비-ETF 매도세 한계**: `engine_v29.py`의 `LATE_OPEN`/`CSAT`와 `sell_tax`는 2026년까지만 내장돼 있습니다. `475050`(ETF)은 매도세 `0`이라 2027년에도 영향이 없으나, (a) `/etc/kiwoom-v29-live/config.json`의 `market.special_sessions`에 `"2027-01-04": ["10:00", "15:30"]`을 반영해 둘지, (b) 향후 텔레그램 `"➕ 종목 추가"`로 비-ETF 개별주를 추가해 2027년까지 운용할 계획이 있어 `engine_v29.py`의 `sell_tax`에 2027년 세율을 반영할지 확인 부탁드립니다.
4. **`mode=real` 전환 시 `dryrun` DB 처리 방식**: 내일 장중 `dryrun` 하루 관측을 마친 뒤 `mode=real`로 전환할 때, `dryrun` 동안 `engine_state`에 가상 체결이 쌓여 있을 수 있습니다(실계좌 보유는 0주). 전환 시 기존 `dryrun` DB를 백업 보관한 뒤 새 DB로 초기화해 실계좌(0주)와 맞추고 시작할지 확인 부탁드립니다.
5. **`account_label` 최종 확정**: 현재 임시 별칭 `"v29-separate"`를 그대로 사용할지 다른 별칭을 원하시는지 확인 부탁드립니다.
6. **모의 계좌 확보와 R4 검증 필수**. 모의 계좌가 없으면 실전 전환 보류. 첫 실전 주문으로 대체할 수 없다.

---

### 6. item 88 2단계 회귀 테스트 및 전체 오프라인 시험 결과 (2026-12-14)

- **기준 커밋**: `63a0621da6fdfe26d053d092ff64335eed3d7efa` (1단계 `item-88-v29-live` 브랜치)
- **작업 브랜치**: `kiwoom-v29-item88-regression` (프로덕션 `.py` 파일·`engine_v29.py` 무수정, `/opt/kiwoom-v29-live`·systemd·`git push` 미실행)
- **추가된 오프라인 회귀 테스트**: [`v29live/tests/test_item88_regression.py`](file:///home/hatch/orca/workspaces/kiwoom-v29-live/guppy/v29live/tests/test_item88_regression.py) (4개 테스트 클래스, 23개 단위·통합·서브프로세스 테스트 — 모두 임시 디렉터리·가짜 객체만 사용하며 실전/모의 API 호출·주문 0건):
  1. `TestKiwoomClientTokenRecovery` (7건): `ensure_token()` 전송/HTTP/JSON/비-dict/빈 토큰 오류 → `KiwoomError` 변환, 잘못된 `expires_dt` 1시간 폴백·만료 전 재사용, 동시 `force=True` 재발급 1회 직렬화(`failed_token`), `query()` 마지막 재시도(`i == retries - 1`) 토큰 오류(8005) 시 재발급 후 1회 재시도 및 반복 토큰 오류 시 무한루프 방지, `_order()`/`limit_order()` 및 `Broker.send()` 직전 토큰 실패 시 `OrderRejected` 변환(주문 API 미호출·`REJECTED` 종료·`HALT`/`SENDING` 잔류 없음), `Runner` 시세 폴링 중 토큰 오류 시 영구 `HALT` 없이 `errors` 카운트 후 복구.
  2. `TestRunnerCloseDayAndDbErrorDefense` (5건): `Runner.__init__` `self.alerts = None` 선초기화 및 `log()` 가드, `close_day(throttle=True)` 미체결 정산 시 `increment_checks=False` 및 `watch_interval_s` 스로틀링(`throttle=False` 즉시 정산·`DONE` 시 마감 완료), `close_day()` 중 `KiwoomError`·`sqlite3.OperationalError`(조회·정리·저장) 발생 시 크래시 없이 경고 기록·재시도 예약, `_poll_one_symbol_quote` 연속 API 오류·`pause()` 중 DB 잠금(`sqlite3.OperationalError`) 시 `_unpersisted_pause` 메모리 차단·`trading_on()=False`·`block_reason()` 차단·오류 알림 발송 및 `persist_halts()` 지연 저장.
  3. `TestMainRunForeverAndSigterm` (7건): `run_forever()` 중 `tick_quotes` 예외 발생 시 에러 로그·알림 기록 후 루프 지속 및 `clean_shutdown=True` 종료, 치명적 예외(`start()` 실패) 시 `clean_shutdown=False` 하트비트 기록, `KeyboardInterrupt` 시 `clean_shutdown=True` 종료, `__main__.main()` `SIGTERM` 핸들러 종료 코드 `0`·기존 핸들러 복원·락 해제, 실제 서브프로세스(`python3.10 -X utf8 -m v29live`) `phase="running"`/`seq>=1` 기동 후 `SIGTERM` 수신 시 종료 코드 `0`·`clean_shutdown=True`·락 재획득 확인, 서브프로세스 치명적 크래시 시 0이 아닌 종료 코드·`clean_shutdown=False`, `__main__.main()` 설정/실전차단(`2`)·락 점유(`3`) 종료 코드 확인.
  4. `TestItem88CoreSpecAndHolidayRegressions` (4건): `engine_v29.py` SHA-256(`b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`) 및 전략 상수(`RATCHET`, `cutoff=840`, `ratio=0.19`, `f_lock=False`) 불변, 개장 7분 쉴드·데드존(±1.00% 미매매)·0주 14:00 이후 진입 차단(`ENTRY`), T4 5단 래칫(`RATCHET`)·`+6.00%` `CAP6` 매도, 휴장일(전 거래일 봉만 수신) 일자 미개시(`day_open=False`, `di=-1`, `curve=[]`, `errors=0`).
- **Python 3.10 AST 전수 검사**:
  - `PYTHONDONTWRITEBYTECODE=1 python3.10 -X utf8 -c '...ast.parse(..., feature_version=(3,10))'` (`v29live/**/*.py` 46개 파일): **`AST_OK count=46`**.
- **전체 오프라인 `unittest` 실행 결과**:
  - 명령: `PYTHONDONTWRITEBYTECODE=1 python3.10 -X utf8 -m unittest discover -s v29live/tests -t . -v`
  - 결과: **`Ran 363 tests in 400.190s — OK (skipped=1)`** (총 363건: 통과 362건, 실패 0건, 오류 0건, 건너뜀 1건).
  - 건너뜀 1건 사유: `v29live.tests.test_engine_repro.RealDataRepro.test_475050_fills_byte_identical` (`V29_REPRO_CSV 가 없으면 실제 데이터 재현은 건너뜀`).
- **관찰된 경계·결함 보고 (프로덕션 `.py` 무수정 원칙에 따라 코드 미변경, 3단계/후속 확인 권장)**:
  1. **`Runner.start_background()`의 조기 `SIGTERM` 덮어쓰기 경합 (`v29live/runner.py:1211`, `__main__.py:88-92`)**: `__main__.py`가 `runner.run_forever()` 호출 전에 `SIGTERM` 핸들러(`runner.request_stop()`)를 등록하지만, `run_forever()`는 `self.start()`(네트워크 `startup_check`·`write_heartbeat(phase="starting")` 포함) 완료 후 `self.start_background()`를 호출하고, `start_background()` 첫 줄(`L1211`)에서 무조건 `self._stop_event.clear()`를 실행한다. 따라서 `Runner.start()` 진행 중에 `SIGTERM`이 도착하면 `request_stop()`으로 세팅된 `_stop_event`가 `start_background()`에서 초기화되어 종료 신호가 무시된다(`start_background()`가 기동 완료된 `phase="running"`, `seq>=1` 이후 수신 시에는 정상 종료).
  2. **`Runner.close_day()`의 `t.end_day()` 선행 후 `save()` DB 실패 시 재시도 누락 (`v29live/runner.py:841-846`)**: `t.end_day()`가 먼저 `t.day_open = False`와 `e.curve` 추가를 수행한 뒤 `self.save(code, None)`를 호출하므로, `save()`가 `sqlite3.Error`로 실패하면 같은 프로세스 내 후속 `close_day()`가 `if not t.day_open: continue`로 건너뛰어 당일 `curve` 저장이 지연된다(재기동·다음 거래일 `process()`에서는 `t.e.day != today` 분기로 재처리됨). 또한 `close_day()`의 DB/Kiwoom 오류는 `warning`(`notify=None`)으로 기록되어 텔레그램 직접 발송 없이 로거/`events`·`DbHealth` 하트비트로만 남는다.
  3. **`Runner.close_day()`의 `LedgerError` 미포착 (`v29live/runner.py:833`)**: `_poll_one_symbol_quote`와 달리 `close_day()` 내 `apply_order_result`에서 `LedgerError`가 발생하면 `run_forever` 루프 예외 방어로 올라가 오류 알림은 나가지만 해당 종목을 자동 `halt()`하지는 않는다.
  4. **`kiwoom_client.py` `query()`의 비-dict 응답 가드 부재 (`v29live/kiwoom_client.py:282-284`)**: `ensure_token()`에는 `isinstance(data, dict)` 검사가 추가되었으나 `query()`는 `_send()` 반환 `data`가 dict임을 가정하고 `data.get(...)`을 직접 호출한다.
  5. **기존 테스트 타이밍 메모 (`test_independent_monitoring.py:1324-1328`)**: `test_restart_during_outage_restores_deadlines_and_recovers`는 단독 실행(`3.100s`)과 최종 전체 363건 실행 모두 통과했으나, CPU 부하가 높은 환경에서는 `CODE in recovered.halts()`(`_unpersisted_halts` 선반영) 직후 `halt()`가 `alerts` 행을 적재하기 전에 `pending_count == 0`을 검사할 여지가 있다.

---

### 7. item 88 보완 수정(3건) 검토 및 추가 회귀 테스트 결과 (2026-12-14)

- **기준 커밋**: `b171061fb0500b83ee83ee10bd45e95b2301ce3c` (1단계 `item-88-v29-live` 보완 수정 반영; `kiwoom-v29-item88-regression` fast-forward 완료)
- **프로덕션 `.py` 무변경 확인**: `v29live/engine_v29.py` SHA-256(`b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`) 불변, `kiwoom_client.py`·`runner.py`·`__main__.py` 무수정(`/opt/kiwoom-v29-live`·`systemd`·`git push` 미실행).
- **보완 수정 3건 코드 검토 결과 (추가 경계 결함 없음)**:
  1. `Runner.request_stop` / `start_background` / `run_forever` (`v29live/runner.py:77, 1223-1231, 1248, 1272-1276`): `_stop_requested` 플래그로 `start()`/`start_background()` 중 조기 `SIGTERM`이 `_stop_event.clear()`에 덮어쓰이지 않고 즉시 안전 종료(`clean_shutdown=True`)됨을 확인.
  2. `Runner.close_day` (`v29live/runner.py:837-863`): `apply_order_result` `LedgerError` → `halt()`, `save(code, None)` `sqlite3.Error` 시 `t.e.pending`·`t.e.slot`·`t.e.curve`·`t.day_open` 원상 복구 및 `(code, "save")` 스로틀 키 예약 + `notify=True` 경고 알림 발송(재시도 성공 시 두 스로틀 키 정리) 확인.
  3. `Client.query` (`v29live/kiwoom_client.py:282-285`): `not isinstance(data, dict)` 시 `KiwoomError` 발생 및 정상 응답 시 `h or {}` 반환 가드 확인.
- **추가된 회귀 테스트 ([`test_item88_regression.py`](file:///home/hatch/orca/workspaces/kiwoom-v29-live/guppy/v29live/tests/test_item88_regression.py), +4건 → 파일 총 27건)**:
  1. `test_query_non_dict_json_raises_kiwoom_error_and_none_headers_safe` (list/str/int/None 응답 → `KiwoomError`, `headers=None` 정상 응답 → `{}` 반환)
  2. `test_close_day_save_error_rolls_back_end_day_throttles_notifies_and_recovers` (`save()` `sqlite3.OperationalError` 시 상태 롤백·스로틀·`notify=True` 알림 후 15초 뒤 정상 마감·스로틀 키 정리)
  3. `test_close_day_ledger_error_halts_symbol_safely` (`close_day` 중 `LedgerError` 발생 시 해당 종목 `halt` 전환 및 `end_day` 보류)
  4. `test_early_request_stop_during_start_or_before_start_background_is_preserved` (`start()` 중 `request_stop()` 및 `_stop_requested=True` 상태 `start_background()` 시 스레드 미기동·`clean_shutdown=True` 즉시 종료)
- **검증 결과**:
  - Python 3.10 AST 전수 검사 (`v29live/**/*.py` 46개 파일): **`AST_OK count=46`**
  - 전체 오프라인 `unittest` (`PYTHONDONTWRITEBYTECODE=1 python3.10 -X utf8 -m unittest discover -s v29live/tests -t . -v`): **`Ran 367 tests in 399.580s — OK (skipped=1)`** (총 367건: 통과 366건, 실패 0건, 오류 0건, 건너뜀 1건 — `RealDataRepro.test_475050_fills_byte_identical`, 사유 `'V29_REPRO_CSV 가 없으면 실제 데이터 재현은 건너뜀'`).

---

### 8. item 88 독립 교차 검증, `/opt` 배포·서비스 재시작 확인 및 `main` push (3단계 검증·배포 워커, 2026-12-14)

- **판정: `VERDICT: PASS`** (실전·모의 주문 0건, 실전·모의 API 호출 0건, 텔레그램 `getUpdates` 직접 호출 0회, 비밀값·토큰·계좌번호·원시 `chat_id`·정확한 실계좌 원화 금액 미기재).
- **1) 원격 계보·변경 파일 검증**:
  - SSH 배포키(`~/.ssh/kiwoom_v29_live_deploy`)로 `git@github.com:now4happy/kiwoom-v29-live.git` `main`을 fetch한 `FETCH_HEAD`(`938ae44be395686fc1e2a7bc4b984af36a047a9a`)에서 `63a0621da6fdfe26d053d092ff64335eed3d7efa` → `d20dc817c18252e097aa049c87cf1bf0a4783423` → `b171061fb0500b83ee83ee10bd45e95b2301ce3c` → `acc557cd80ac3ca325b085ad29ecd98ed3f9712c`까지의 fast-forward 계보를 확인했다.
  - `git diff --stat 938ae44..acc557c` 결과 변경 파일은 `v29live/__main__.py`, `v29live/kiwoom_client.py`, `v29live/runner.py`, `v29live/tests/test_item88_regression.py`, `v29live/VERIFY.md` 5개뿐임을 확인했다(`v29live/engine_v29.py` SHA-256 `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3` 불변, 전략 숫자·돈 설정 미변경).
- **2) 코드·테스트·보안 독립 감사**:
  - `git diff 938ae44..acc557c` 검토: `kiwoom_client.py`(`ensure_token` 오류 래핑 및 비-dict 가드, `query` 마지막 재시도 토큰 재발급 재시도 및 비-dict/`h or {}` 가드, `_order` 토큰 실패 `OrderRejected` 전환), `runner.py`(`self.alerts=None` 선초기화 및 `log()` 가드, `_unpersisted_pause` DB 잠금 폴백 및 `persist_halts()` flush, `close_day` `increment_checks=False`·`watch_interval_s` 스로틀·`LedgerError`→`halt`·`save()` `sqlite3.Error` 상태 롤백 및 `notify=True`, `request_stop`/`_stop_requested` 조기 `SIGTERM` 보존, `run_forever` 예외 방어 및 비정상 종료 `clean_shutdown=False`), `__main__.py`(메인 스레드 `SIGTERM`→`runner.request_stop()` 등록·복원), `test_item88_regression.py` 27건이 item 88 요구사항(7개 매매 로직 명세 일치, 9개 장애 경로 및 3건 경계 결함 보완)을 정확히 충족함을 확인했다.
  - `v29live/VERIFY.md` item 88 점검 표·실전 전환 체크리스트·Muse 질문 전체 보안 패턴 점검 결과 비밀값·토큰·계좌번호·원시 `chat_id`·정확한 실계좌 원화 금액 노출 0건을 확인했다.
  - Python 3.10 AST 검사(`v29live/**/*.py` 46개 파일 `AST_OK count=46`) 및 전체 오프라인 `unittest`(`PYTHONDONTWRITEBYTECODE=1 python3.10 -X utf8 -m unittest discover -s v29live/tests -t . -v`) 직접 재실행 결과: **`Ran 367 tests in 391.660s — OK (skipped=1)`**(통과 `366`건, 건너뜀 `1`건 `RealDataRepro.test_475050_fills_byte_identical` — `'V29_REPRO_CSV 가 없으면 실제 데이터 재현은 건너뜀'`, 실패 `0`건, 오류 `0`건).
- **3) `/opt/kiwoom-v29-live` 배포 및 설정·권한 대조**:
  - 두 서비스 정지(`kiwoom-v29-live.service` → `kiwoom-v29-live-watchdog.service`) 후 `/opt/kiwoom-v29-live`를 검증 커밋 `acc557cd80ac3ca325b085ad29ecd98ed3f9712c`로 체크아웃하고 `__pycache__` 정리 및 `root:root` 소유·`go-w,a+rX` 권한으로 배포했다(`kiwoom-v29` 읽기·실행 가능, 쓰기 거부 확인).
  - `/opt/kiwoom-v29-live/v29live/*.py` 18개 파일 SHA-256이 `acc557c`와 전수 일치함을 확인했다(`__main__.py` `67e02570d667ffc4668a03f30880c687f67faaea12ccee2735a547b3f16586e4`, `kiwoom_client.py` `fc3d4bb061d1220a916611b945dbf7e582a85f426ac5de6eb4257fc50ed77cb4`, `runner.py` `bf68f6eed02fb5deee3b10ece6351d28ba19d4714f24ab2220647b71b98829f2`, `engine_v29.py` `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`).
  - `/etc/systemd/system/kiwoom-v29-live{,-watchdog,-alert@}.service` 3개 유닛이 `/opt/kiwoom-v29-live/v29live/systemd/*`와 `diff -u` 0차이로 일치함을 확인했다.
  - `/etc/kiwoom-v29-live/config.json` 비비밀 필드 확인: `mode=dryrun`, `quote_env=real`, `real_confirm` 비활성(`""`), `unknown_order_link="halt"`, `symbols=['475050']`, `exclude_symbols` `27`종목, `account_no` `10`자리(값 미출력).
- **4) `--check` 및 서비스 재시작 직후 상태 확인**:
  - `kiwoom-v29` 권한 `--check`: 종료 코드 `0`, `BLOCKED` 0건, 수용된 경고 2건(`risk.alert_fallback_webhook`, `risk.watchdog_ping_url`).
  - `DEPLOY.md` / `DEPLOY_CHECKLIST.md` D3 순서로 `kiwoom-v29-live-watchdog.service` 선기동 후 `kiwoom-v29-live.service`를 기동했다(구버전 `1d35ce4` 정지 시 미구현이던 `SIGTERM` 핸들러로 인해 `pid=767532`가 일시 `PROCESS_DOWN`을 남겼으나 신버전 `acc557c` 기동 직후 즉시 해소됨):
    - 두 유닛 모두 `enabled` / `active (running)` (`watchdog` `pid=856234`, `trader` `pid=856251`), 기동 후 `/opt/kiwoom-v29-live` `git status --porcelain --ignored` 출력 없음.
    - `--watchdog-status` (`kiwoom-v29`): 종료 코드 `0`, `process.state="RUNNING"` (`pid=856251`), `healthy=true`, `incidents=[]`, `active_alerts=[]`, `db.open_orders=0`, `db.pending_alerts=0`, `watchdog_self.seq=5746`.
    - 재시작 직후 기동 알림·2x2 메뉴 송신 및 무충돌 확인: `v29live.db` (`mode=ro`) `alerts` id=8(`created_at="2026-12-15T07:34:41+09:00"`, `status="SENT"`, `attempts=1`, `last_error=None`, `message_id="85"`, `keyboard=1`, `msg="v29 시작 (dryrun)\n상태: 정상"`), `v29live.log`(`2026-12-14 22:34:41,304` `[TG] v29 시작 (dryrun) | 상태: 정상`), `heartbeat` `phase="running"`, `telegram_poll.alive=true`(`last_error=null`), `alert_stats.total_failures=0`, `journalctl`·`events`·`v29live.log`에 재시작 후 HTTP 409 및 오류 0건(`getUpdates` 직접 호출 0회).
    - 주문 0건·무간섭 확인: `v29live.db` (`mode=ro`) `orders` `0`건, `kv.link:475050` `null`, `kv.halts` 미등록, `heartbeat.open_orders=0`. `magicsplit-telegram.service` `active (running)` (`MainPID=789328`) 유지 및 `/home/hatch/magicsplit/keys`·`/home/hatch/magicsplit/data`·`/home/hatch/keys` mtime·소유·권한 무변경 확인.

---

### 9. item 88 지피티(codex exec) 독립 검증 결과 (2026-12-15)

- **최종 판정**: **`반려`** (현재 커밋 `e24e77d1877f772f05e2bc6292c0ed33851b2e9c`의 `mode=real` 전환 보류, `mode=dryrun` 유지 권고)
- **실행 정보 및 검증 범위**:
  - **실행 명령**: `codex exec -s read-only -C <worktree> -o <tmp_out> -` (`OpenAI Codex v0.177.1`, 모델 `gpt-6.3-astra`, 종료 코드 `0`)
  - **대상 커밋·diff**: `938ae44be395686fc1e2a7bc4b984af36a047a9a..e24e77d1877f772f05e2bc6292c0ed33851b2e9c` (변경 5개 파일: `v29live/VERIFY.md`, `v29live/__main__.py`, `v29live/kiwoom_client.py`, `v29live/runner.py`, `v29live/tests/test_item88_regression.py`; 합계 `+1,250 / -48`줄)
  - **엔진 무변경 및 보안 준수**: `v29live/engine_v29.py` diff 0건·SHA-256 `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3` 일치, Python 3.10 AST 검사 46개 파일 전부 통과(`AST_OK count=46`), item 88 테스트 메서드 27건 확인. 저장소 외부 경로(`/etc/kiwoom-v29-live`, `/var/lib/kiwoom-v29-live`, `/opt/kiwoom-v29-live`, 매직스플릿 등) 접근·네트워크 호출·주문 실행 0건, 비밀값·계좌번호·원시 `chat_id`·실계좌 원화 금액 미노출 확인.
  - **실행 한계**: `-s read-only` 샌드박스 제약으로 임시 파일·SQLite·서브프로세스를 쓰는 전체 `unittest` 스위트(기존 기록 367건: 통과 366, 건너뜀 1)는 재실행하지 않았으며, 핵심 결함 3건(`_last_err` 미초기화, `resume()` 실패 시 `PAUSE` 소실, `LedgerError` 시 `pending` 유실)은 실제 소스 메서드를 AST로 추출해 메모리 내 가짜 객체로 단위 재현 확인.
- **영역별 검증 요약**:
  1. **7개 매매 로직 명세 일치 (`PASS` — 단 명세 표현 보완 필요)**: 원본 `engine_v29.py` 및 `REPORT.md` 상세 명세 기준 7개 로직(데드존·재장전·VWAP+HA 패스·추매 10분 게이트·개장 7분 쉴드·14시 이후 0주 진입 차단·T4 5단 래칫 및 `+6%` 하드캡)의 코드 구현 유지 확인. 단 `VERIFY.md:2340, 2346`은 `STEP2X` 예외·상단층 `WMA`/`L2` 별도 기준가·경계값 허용 여부, 그리고 `CAP6` 종가/지정가 체결 비보장·점화 해제 타이밍까지 정밀하게 서술할 필요 있음.
  2. **6건 수정(`63a0621`·`b171061`) 및 9개 운영/장애 경로 (`FAIL` — P0 2영역 / P1 3건 잔존)**: 6건 수정 코드 반영 자체는 확인했으나, 실전 주문 허용 기준에서 아래 P0/P1 결함 및 승인 기준 충돌이 확인됨.
- **핵심 근거 및 발견 결함 (등급·파일:줄번호)**:
  1. **[P0] `Trader.apply_result` `LedgerError` 시 `pending` 유실 및 감시 경로 허위 `applied_at` 기록 가능성** (`v29live/trader.py:109-136`, `v29live/runner.py:212-217, 837-838, 864-865`, `v29live/watcher.py:167-170, 272-277`): `apply_result()`가 수량 초과/가용자금 검증 전에 `od, e.pending = e.pending, None`을 먼저 비우므로 `LedgerError` 발생 시 `halt()`는 걸리지만 `pending`은 복구되지 않음(메모리 재현: `ledger_exception_pending_cleared True`). 이후 `CancelWatcher` 등이 미반영 `DONE` 주문을 재처리하면 `runner.py:212-217`이 `t.e.pending is None`만 보고 원장 반영 없이 `store.mark_applied(oid, at)`을 기록할 위험이 있음.
  2. **[P0] `Runner.apply_order_result` 중 `save()` SQLite 오류 시 메모리 엔진 상태 롤백 누락** (`v29live/runner.py:223-228`, `v29live/store.py:485-519`): `with self.store.tx():` 내부에서 `_apply()`가 Python 메모리 상태(보유 층·수량·현금·`pending`)를 먼저 바꾼 뒤 `self.save(code, None)`를 호출하므로 `save()` 실패 시 DB(`applied_at`·엔진 상태)만 롤백되고 메모리 변경은 그대로 남음(`runner.py:847-856` 롤백은 `end_day()`만 보호).
  3. **[P0] DB 장애 중 `Runner.resume()` 실패 시 메모리 `PAUSE` 차단 소실** (`v29live/runner.py:494-521`): `resume()`이 `self.store.put("paused", None)` 호출 전에 `self._unpersisted_pause = None`을 먼저 제거하므로, DB 쓰기 잠금으로 `paused`가 메모리에만 있던 상태에서 `resume()` DB 쓰기가 실패하면 DB·메모리 양쪽에서 `PAUSE` 차단이 사라짐(메모리 재현: `failed_resume_pause_lost True`). 또한 `stop()` 시 미기록 `PAUSE` 영속 보장/재시작 안전 정책이 부재함.
  4. **[P1] `Telegram` 초기화 오류 시 `Runner._last_err` 미초기화로 `AttributeError`** (`v29live/runner.py:54-68, 119-122`, `v29live/telegram_bot.py:95-99`): `self.alerts = None`(L54) 후 `Telegram(...)`(L56)을 생성하고 `self._last_err = {}`(L68)를 뒤에 할당해, 생성 중 `token_file` `ConfigError` 등으로 `log("error", ...)` 호출 시 `self._last_err.get(...)`(L119)에서 `AttributeError`가 발생함(메모리 재현 확인).
  5. **[P1] `SIGTERM` 이후 진행 중 시세 작업의 신규 주문 전송 및 정상 종료 기록 경합** (`v29live/runner.py:760-775, 950-992, 1247-1265`, `v29live/__main__.py:85-99`): `block_reason()`에 종료 요청 검사가 없고 `stop()`이 스레드 풀 `shutdown(wait=False)` 직후 정상 종료 heartbeat·인스턴스 락을 해제하므로, 이미 제출된 시세 작업이 `SIGTERM` 직후 주문을 전송하거나 작업 완료 전에 락이 해제될 수 있음.
  6. **[P1] `VERIFY.md` 체크리스트 S1~S6 모순·누락 및 테스트 커버리지 한계**:
     - **모의 주문 수명주기 충돌**: `VERIFY.md:2400, 2411` S6는 모의 계좌 미보유 사유로 실전 첫 소액 주문 시 주문 수명주기를 최초 검증하도록 기술했으나, `DEPLOY.md:104, 358, 391`과 `DEPLOY_CHECKLIST.md:6-8, 26`은 실전 전 `dryrun → mock → real` 및 R4 모의 계좌 주문 수명주기(접수·부분체결·미체결·취소·`DONE`·`applied_at`·보유 대조) 검증을 필수로 요구함.
     - **웹훅 우회 모순**: `VERIFY.md:2397` S3의 `allow_real_without_fallback_webhook` 허용 문구와 `DEPLOY.md:127-128`·`DEPLOY_CHECKLIST.md:32-34`의 우회 비활성화 및 `watchdog.py:344-349` `fallback_receipt.ok=true` 조건이 양립 불가.
     - **S1~S6 누락 항목**: 일일 손실 한도 승인, 계좌/DB/락/로그/heartbeat 분리, `expect_watchdog`, 기존 미정리 주문·미반영 체결 및 가상 원장 승계/신규 `db_path` 시 `runtime.json` 미승계 처리, `종료 코드 3`(락 경합) 재기동 확인 누락.
     - **테스트(`test_item88_regression.py` 27건) 한계**: 생성자 내부 오류, 실제 `Trader.apply_result` `LedgerError`, `_apply` 뒤 `save()` 실패, DB 잠금 중 `resume()` 실패, 실행 중 `SIGTERM` 경합, 데드존 다음 버킷 경계(`-0.99%`/`-1.00%`/`-1.01%`), 서브프로세스 transport/환경변수 격리가 검증되지 않음.
- **실전(`mode=real`) 전환 전 필수 선결 조건 vs 참고/개선 권고**:
  - **필수 선결 조건 (코드·회귀 테스트)**: (1) `Trader.apply_result()` 실패 시 `pending`·엔진 상태 복원 및 `Runner.apply_order_result()` 메모리/DB 원자성 보장 + `pending=None`만으로 허위 `applied_at` 방지, (2) `resume()` 저장 실패 시 메모리 `PAUSE` 유지 및 미기록 `PAUSE` 재시작 안전 정책 확정, (3) `Runner._last_err` 선초기화, (4) `SIGTERM` 이후 신규 주문 차단 및 작업 종료 확인 후 정상 종료/락 해제, (5) 위 P0/P1 실제 경로 회귀 테스트 추가 후 전체 오프라인 시험·`engine_v29.py` SHA-256 재검증.
  - **필수 선결 조건 (운영·정책·배포 기준)**: (1) `risk.min_cash_reserve_krw` 유지/조정 또는 추가 입금(시드 110% 입금 기준 ~60% 가용 한도 및 6~7층 추매 차단 영향 확정), 일일 손실 한도, `account_label`, `dryrun` DB 백업·실전 독립 DB 및 `runtime.json` 승계 방식, `allow_excluded` 승인, 2027년 `special_sessions`·비-ETF 정책 확정, (2) `DEPLOY.md`/`DEPLOY_CHECKLIST.md` 기준 모의 계좌 주문 수명주기 검증, 외부 웹훅·dead-man ping 사람 수신 확인(`--fallback-test`/`--fallback-confirm`), 장중 하루 `dryrun` 관측, 실전 설정 `--check` 및 감시견 선기동·비상 대응 절차 확인.
  - **참고/개선 권고**: (1) 전략 명세 문구(`STEP2X`·`CAP6`·래칫 해제 조건) 정밀화, (2) `kiwoom_client.py:247-250` 토큰 내부 자료형(`str`) 검증 및 `_keys()` 오류 분류 보완, (3) `runner.py:705-716` 종목별 API 오류 카운터 분리, (4) `runner.py:841` 마감 `HALT` 반복 스로틀 및 장기 미마감 감시, (5) 텔레그램 명령 수신 루프 장애 별도 감시, (6) `DEPLOY.md`/`DEPLOY_CHECKLIST.md` 최신화 및 `VERIFY.md:2341-2344, 2365-2369` 줄 번호 갱신.



## Item 89 — 2026-12-15 검증 반려 수정 (1회차)

- 시작 시 원격 main 기준 일치 `6e73882b92cb88487c679af6749ac1c9da3de869`. 수정 코드·시험 커밋 `46c83a3fbc89e697fa798d2ea9f1a0ec456a3847`.
- P0 ① 매수·매도 수량 및 매수 가용액 검증 뒤 pending 해제. pending 없는 미반영 DONE은 HALT 후 연결과 미반영 상태 유지. ② 체결 반영 트랜잭션 실패 시 엔진 객체 내부 상태를 복원하고 재시도 시 한 번만 반영. ③ resume은 DB 저장 성공 후 차단 해제. PAUSE 저장 실패 시 DB 옆 빈 `.pause` 파일로 재시작 차단을 유지하고 명시적 resume에서 삭제. 종료 시 재저장 실패하면 정상 종료로 표시하지 않는다. DB와 파일시스템이 동시에 쓰기 불가하면 재시작 전 운영자 대조가 필요하다.
- P1 ① Telegram 생성 전 로그 중복 방지 상태 초기화. ② 종료 요청 후 신규 주문 판단·브로커·토큰 및 호출 간격 대기 후 전송 직전에 차단. 이미 전송 중인 요청은 완료를 기다리고 시세·감시 작업 종료 뒤 최종 heartbeat와 락 해제. ③ 위 S3~S6 및 확인 항목 정정. DEPLOY·DEPLOY_CHECKLIST 기준 모의 R4와 외부 웹훅 사람 수신 확인 필수, 우회 불가.
- Python 3.10.12 `python3 -m unittest discover -t . -s v29live/tests` 종료 0. 444.618초, 372건 중 통과 371, 실패·오류 0, V29_REPRO_CSV 미제공 재현 시험 1건 건너뜀. 신규 `test_item89.py` 5건 모두 통과. 가짜 전송 사용.
- 작업 트리와 /opt 엔진 SHA-256 모두 `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3` 무변경. /opt 수정 코드 적용 후 서비스 계정 --check 종료 0. 기존 감시견·매매 유닛 재시작 후 둘 다 enabled/active, healthy=true, RUNNING, incidents 0, 읽기 전용 조회 orders=0, mode=dryrun, real_confirm 비활성. 장중 재시작이 포함된 날은 S4 무중단 관측 완료로 간주하지 않는다.
- 실전 전환 승인 없음. 실제 모의 계좌 R4와 웹훅·dead-man 사람 수신 확인은 미완료다. 실전 주문·매직스플릿 변경 없음.

## Item 90 — 2026-12-16 실전 전환 승인 대기 (전환 차단 유지)

원격 main 및 fast-forward 후 기준은 item 89 최종 `6ffebe36fee0582c02c5f44a977cc8ad551a72c9`. 엔진 SHA-256은 item 89와 동일. 24시간 관찰 충족은 item 90 지시 기준이다.

- **알림** — 풀이님 진행 지시 item 90 §1에 따라 fallback webhook·watchdog ping 미설정 위험을 명시적으로 수용한다. 텔레그램 장애 시 외부 사용자 알림 경로가 없고 감시견 자체 중단도 외부에서 감지하지 못할 수 있다. DEPLOY R4 및 DEPLOY_CHECKLIST의 외부 수신 확인 요건, watchdog 수신증 검사와 우회 금지는 유지한다. 위험 수용만으로 실전 기동 조건을 충족하지 않는다.
- **현금** — 설정 유지. 시드 대비 입금 110% 가정에서 보존 50%를 빼면 60%까지 사용 가능하다. 매도·다른 지출 없이 매층 예산을 전액 쓰면 60% × 19% × 1.0007 = 11.40798%, 5층 누적 57.0399%, 잔여 2.9601%다. 6층 누적 68.44788%, 7층 79.85586%이므로 정상 크기 추매는 6층부터 막힌다. 정수 수량·체결가에 따라 달라진다. broker._checks는 보존액과 수수료 포함 필요액의 합이 주문가능액을 넘으면 매수를 차단한다. dryrun에는 이 검사가 없다.
- **R4** — test_cancel_watcher의 가짜 전송 시험에서 부분체결 합산·취소, 취소 직전 전량체결, 미체결 시간 초과, DONE 이후 재시작 단일 반영 통과. 별도 모의 자격증명이 확인되지 않아 키움 모의 서버 접수·취소 확인·settled_at/applied_at·보유 대조는 미실행이다. R4 미충족.
- **수동 PAUSE** — 허용된 텔레그램에서 ⚙️ 전술 제어반 → 🔴 매매 OFF 전환 → 제어반을 다시 열어 현재 OFF 확인. 신규 주문만 막으며 기존 주문 취소·체결 감시는 계속한다. 응답이 없으면 정지로 간주하지 않는다. 미체결·미반영·보유 및 장애 원인을 대조한 뒤 🟢 매매 ON 전환 → 현재 ON 확인. 종목 HALT·일일 손실 제한은 별도다. `python3 -m unittest v29live.tests.test_item90` 통과. 격리 dryrun에서 실제 버튼 처리기와 임시 DB로 허용 → paused 저장 및 차단 → 해제 및 허용 확인. 운영 채팅 송수신은 시험하지 않았다.
- **백업** — 장 마감 후 DEPLOY §3.3에 따라 매매 유닛 정지·inactive 확인 후 서비스 사용자로 legacy_check copy 실행(락 지정, 종료 0). `/var/lib/kiwoom-v29-live/backups/v29live-20261216-092527.db` 사본 SHA-256 `dfa440d4859ebd04fab1a1fdf89e75d0f1f366efb939727c116ae62e0b247790` 독립 대조 일치. integrity_check ok, orders 0, report 종료 0. 재기동 후 두 유닛 enabled/active, dryrun running, 감시견 활성 사고 0. 초기화·복원 없음. 승인 후에도 기존 DB와 백업은 보존하고 미정리 건과 계좌를 대조한 뒤 별도 빈 db_path로 신규 생성하며 runtime.json은 자동 승계하지 않는다.
- **회귀** — Python 3.10.12에서 `python3 -m unittest -v v29live.tests.test_{item89,cancel_watcher,engine_repro}` 31건 중 30 통과, 1 skip. test_item89의 test_ 이하 이름 순으로 P0① ledger_error_retry_and_missing_pending_never_acknowledge, ② failed_save_then_retry_exactly_once, ③ resume_failure_and_restart, P1① missing_telegram_file, ② stop_during_token_wait_drains_before_final_heartbeat 모두 통과. P1③은 item 89 S3~S6과 배포 문서의 R4·우회 금지 수동 대조. 전체 시험 근거는 item 89 기록이다. V29_REPRO_CSV 부재로 실제 분봉과 원본 체결 내역 일치 여부는 보증하지 못한다. 합성 재현은 통과했고 원본 CSV와 V29_REPRO_FILLS 확보 후 재검증한다.
- **매도세 수정안** — sell_tax에 2027년 날짜를 넣어 ETF 0 반환, 비-ETF KeyError 재현. 현재 ETF만 사용한다. 비-ETF 편입 전 시장·적용일별 확정 세율을 검증해 표에 추가하고 미지원 기간은 시작 검사에서 차단한다. 연도 경계·미지원 연도·ETF 회귀를 추가하며 전년도 세율을 임의 연장하지 않는다. 엔진 변경 없음.

**Muse 질문** — R4용 별도 모의 계좌의 안전한 설정 위치는 어디인가요? 알림 미설정 수용과 현행 실전 필수 수신 검사를 어떻게 조정할까요? 6층부터 추매가 제한될 수 있는 현금 보존 비율을 유지할까요?
