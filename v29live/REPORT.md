# REPORT — kiwoom-v29-live v1 (키움 REST 국내주식 v29 실전 매매 프로그램)

방: 하이브리드 백테스트

> 이번 범위: **로컬 구현 + 가짜 키움 서버·가짜 텔레그램 시험까지.** 실전 키움 API 호출(조회 포함), 실전 주문, 실전 텔레그램 전송,
> SSH 서버 접속·적용, 커밋·push 는 하지 않았습니다. 키 파일·비밀값은 읽거나 출력하지 않았습니다.
> 기존 매직스플릿 체크아웃·실행 중 프로세스·DB 는 건드리지 않았습니다(이 작업 폴더의 kiwoom.py·run.py 를 읽기만 함).

## 0. 요약

| 항목 | 결과 |
|---|---|
| 매매 로직 | 원본 엔진 `src/v29.py` 를 **바이트 그대로** `v29live/engine_v29.py` 로 복사(sha256 `b8397fec…ad6b3`). 판정은 엔진 함수(`place_sell`·`place_buy`·`fill_buy`·`fill_sell`·`relabel` 등)를 그대로 부르고, `run_day` 의 봉 루프만 한 봉씩 나눔(`trader.py`) |
| F 1년 잠금 | **쓰지 않음.** 엔진 인자 `f_lock=False`(원작자 v29 코드와 같은 동작). 7층이 차도 매매 계속, F 알림 없음 |
| 바벨 | 없음. 코어 60% + 현금 40% 고정, 모드 전환·바벨 관제보드 없음 |
| 재현 | 실제 475050 1분봉(2024-01-30~2026-11-26)에서 한 봉씩 진행 결과가 엔진과 **체결·거래·일별자산·카운터 모두 동일**, 원본 ZIP 의 `out/fills_475050.csv` 와 **바이트 일치**. 실행기 전체(가짜 키움 분봉→판정→모의 주문→취소→체결조회→반영) 결과는 §6 |
| 첫 종목 | 475050, 시드 1,000,000원 → 코어 600,000 / 현금 400,000 / 1층 114,000원 |
| 시험 | 단위·통합 시험 63개(실제 데이터 1개는 환경변수 있을 때) — 전부 통과 |
| 기본 모드 | `dryrun`(주문 없음). 실전은 설정에 `mode="real"` 과 `real_confirm="REAL-ORDERS-ON"` 을 **둘 다** 적고 `account_no`(10자리)도 채워야 함 |

## 1. 구조

```
v29live/
  engine_v29.py      원본 v29.py 무수정 사본 (판정 규칙 전부)
  trader.py          엔진을 한 봉씩: begin_day / decide / apply_result / end_day, 상태 JSON 저장·복원, 시드 변경
  runner.py          1분 루프: 분봉 조회 → 직전 주문 정리 → 설정 변경 반영 → 판정 → 주문 전 확인 → 전송
  broker.py          주문 수명주기: 확인 → 기록장 SENDING → 전송 → 다음 봉에 잔량 취소 → 체결 조회 → 확정
  kiwoom_client.py   키움 REST (브라우저 UA, 토큰, 연속조회, 주문·취소). 주문은 재시도 없음
  telegram_bot.py    알림 + 메뉴(하단 2x2 + 전술 제어반) + 숫자 입력 설정
  store.py           sqlite 상태 DB (엔진 상태, 주문 기록장, 이벤트, 설정 변경 기록, 텔레그램 대기)
  config.py          설정 검증·한 값 원자적 쓰기
  lock.py            중복 실행 방지 락(flock / msvcrt)
  replay.py          CSV 를 한 봉씩 돌리는 가짜 체결 재생기
  verify_real_data.py 실제 데이터 재현 검증 스크립트
  __main__.py        실행 진입점 (--check, --clear-halt)
  config.example.json, requirements.txt, systemd/kiwoom-v29-live.service
  tests/             fake_kiwoom.py(가짜 키움 서버), helpers.py, test_engine_repro.py, test_safety.py, test_telegram.py
```

### 1분 처리 순서 (runner.step)
1. 키움 분봉(ka10080) 조회 → 오늘 정규장 봉만, 거래량 0 봉 버림, 엔진 라벨(봉 끝 분)로 변환. 엔진 `read_days` 와 같은 범위(`op < m ≤ cl + 5`(2025-03-04 이후)).
2. 직전 봉에서 낸 주문이 있으면: **잔량 취소(kt10003) → 미체결(ka10075)에서 사라졌는지 → 체결(ka10076) 합계 = 주문내역(kt00007) 체결수량** 일 때만 확정, `trader.apply_result` 로 엔진에 넣음(엔진 `execute` 의 체결 뒷부분과 같은 코드 경로: `fill_buy`/`fill_sell`).
   확정이 안 되면 그 봉은 HA·VWAP 만 갱신하고 판정하지 않음(`observe`). 한도를 넘으면 종목 중지 + 알림.
3. 텔레그램·설정 파일로 바뀐 시드·코어비율 반영(미체결이 없을 때만).
4. 엔진 판정(`place_sell` → 없으면 `place_buy`). 주문이 나오면 주문 전 확인 후 **지정가**(엔진이 정한 가격) 전송.
5. 엔진 상태와 주문 연결을 DB 에 한 트랜잭션으로 저장.

엔진의 '60초 유효 지정가, 다음 거래 봉에서 체결 또는 취소'를 실전에서는 **다음 봉이 들어올 때 잔량 취소**로 구현했습니다. 실제 거래소에서는 60초 안의 어떤 체결도 반영되므로 백테스트의 'open' 규칙(다음 봉 시가만)보다 더 잘 체결될 수 있습니다(§8).

## 2. 설정 (`config.example.json`)

| 키 | 뜻 | 기본 |
|---|---|---|
| `mode` | `dryrun`(주문 없음, 체결은 엔진 규칙으로 가정) / `mock`(모의서버 주문) / `real`(실전 주문) | dryrun |
| `real_confirm` | `mode=real` 일 때 `"REAL-ORDERS-ON"` 이어야 시작 | "" |
| `quote_env` | dryrun 의 시세 서버(mock/real). mock 모드는 mock 만 | mock |
| `account_label` | 로그에 쓰는 계좌 별칭(계좌번호를 쓰지 않음) | "" |
| `kiwoom.appkey_file`, `kiwoom.secretkey_file` | 키 파일 경로. 비우면 환경변수 `KIWOOM_APPKEY_FILE`, `KIWOOM_SECRETKEY_FILE` | "" |
| `kiwoom.query_retries` / `call_gap_s` / `token_refresh_before_s` | 조회 재시도 횟수 / 호출 간격 / 만료 몇 초 전 토큰 재발급 | 3 / 0.4 / 600 |
| `db_path`, `lock_path`, `log_path`, `db_synchronous` | 상태 DB·락·로그, sqlite 동기화(FULL 권장) | |
| `market.start` / `end` | 루프 시작·끝(KST) | 08:58 / 15:40 |
| `market.bar_label` | 키움 분봉 시각이 봉 시작(`start`)인지 끝(`end`)인지. `auto` 는 첫 봉이 09:00 이면 start, 09:01 이면 end | auto |
| `market.max_quote_age_s` | 봉이 끝난 뒤 이 초가 지나면 주문하지 않음 | 75 |
| `market.special_sessions` | 엔진 표에 없는 해의 특수 개장(수능·연초) `{"YYYY-MM-DD": ["10:00","15:30"]}` | {} |
| `risk.daily_loss_limit_krw` / `daily_loss_limit_pct` | 일일 손실 한도(둘 다 있으면 작은 값). pct 는 전체 시드 대비 | null / 5.0 |
| `risk.max_consecutive_errors` | API 오류 연속 횟수 → 새 주문 멈춤 | 5 |
| `risk.min_cash_reserve_krw` | 매수 후 남길 예수금(매직스플릿 몫 보호용) | 0 |
| `risk.unknown_order_grace_bars` / `cancel_wait_bars` | 응답 불명 주문 조회 횟수 / 취소 확인 대기 봉 수 | 3 / 3 |
| `risk.unknown_order_link` | 응답 불명 주문 처리. `halt`(기본): 후보가 1건이어도 연결·취소하지 않고 HALT(수동 확인). `sole_candidate`: 명시했을 때만, 운영 조건 전제로 단독 후보에 자동 연결 | halt |
| `account_no` | 응답 불명 주문의 계좌 대조. **`mode=real`에서는 필수**(비우면 시작 거부). `dryrun`·`mock`은 비워도 됨. 실제 값은 로컬 설정에만 입력 | 빈 값 |
| `exclude_symbols` | 다른 프로그램(매직스플릿)이 다루는 종목. 여기 있는 종목은 시작 거부 | [] |
| `telegram.token_file`, `chat_id`, `allowed_user_ids` | **비워 둠.** 전용 봇 토큰 파일, 방, 허용 사용자 id | 비움 |
| `symbols[]` | `code`, `name`, `seed`(원), `core_ratio`(기본 0.19), `market`(KOSPI/KOSDAQ), `etf`(true/false 필수), `enabled` | 475050 · 1,000,000 · 0.19 · KOSPI · true |

검증: 시드 비면 시작 거부, **최소 500,000원**, 최대 10억, 코어비율 5~40%, 종목코드 6자리, 같은 종목 중복 거부, `exclude_symbols` 와 겹치면 거부, `etf` 미기재 거부.

### 시드 1,000,000원 확인 (475050)
| 항목 | 값 | 엔진 근거 |
|---|---|---|
| 코어(60%) / 현금(40%) | 600,000 / 400,000원 | `engine_v29.py:134-136` |
| 1층 크기 = 시드 × 60% × 19% | **114,000원** (지시문 값과 같음) | `engine_v29.py:135` |
| 주수 = min(114,000÷기준가, 114,000÷현재가) 내림 | 8,195원이면 13주, 8,140원 이하면 14주 ('약 14주' 맞음) | `engine_v29.py:333` |
| 0주가 되는가 | 가격이 114,000원 미만이면 최소 1주(`max(1, …)`). 475050(약 6,000~13,000원)에서는 0주 없음 (시험 `test_order_qty_never_zero_at_475050_prices`) | `engine_v29.py:333` |
| 매수 안 하는 금액 | 가용(코어+현금+금고)이 1층의 30%(34,200원) 미만이면 매수 안 함 | `engine_v29.py:336-338` |
| 수수료 영향 | 엔진 0.07% 양쪽. 13주×8,195원 매수 수수료 약 75원, 매도 수수료 약 75원(ETF 매도세 0). 1% 익절 약 1,065원 중 약 14% 가 수수료. 키움 실제 수수료율은 계좌 조건에 따라 다르며 엔진 원장은 0.07% 로 계산(실제 현금은 키움 예수금으로 따로 확인) | `engine_v29.py:7` |
| 7층 이상 매수 | 7층을 넘으면 8층을 만들지 않고 2번째·맨 위 층을 병합해 7층 유지(L2_L7_MERGE_SORT), 매수는 계속. 코어가 바닥나면 40% 현금 → 금고 순 | `engine_v29.py:102-119, 381-388` |

시드 1,000,000원, F 끔으로 같은 475050 데이터를 돌린 결과는 §6.

## 3. 시드·코어비율 변경 (설정 파일 또는 텔레그램)

- **설정 파일**: 고친 뒤 **재시작하면 반영**(다시 빌드 필요 없음). 시작할 때 DB 의 엔진 값과 설정 값이 다르면 변경 대기열에 넣고 반영(`runner.py:85` start → `apply_queued`).
- **텔레그램**: 💵/📊 버튼 → 숫자 입력 → ✅ 적용 → 설정 파일에 원자적으로 기록(`config.write_symbol_value`) + DB `settings_log` 기록 → 그 종목에 미체결 주문이 없으면 **바로** 엔진에 반영, 있으면 정리 뒤 **다음 1분봉 판정 직전**에 반영. 반영되면 다시 알림. 재시작해도 파일에 남아 유지.
- **보유 중 변경 규칙** (`trader.apply_capital`, `trader.py:155`):
  - 보유 층(수량·단가·층 번호)은 그대로. 매도·매수 판정 기준도 그대로.
  - 1층 크기 = 새 시드 × 60% × 새 코어비율. **다음 매수부터** 적용.
  - 시드 차액 Δ: 코어 += 0.6Δ, 40% 현금 += 0.4Δ. 줄일 때 코어가 음수면 현금에서, 현금도 음수면 금고(실현 수익)에서 메움. 금고까지 모자라면(이미 투입한 돈보다 작게 줄이면) **거부**하고 아무것도 바꾸지 않음.
  - 0주 졸업 때 60/40 복원(`engine_v29.py:450-453`)은 새 시드 기준.
  - 일일 손실 계산 기준값에도 Δ 를 더해 시드 변경이 손실로 잡히지 않게 함.
  - 시험: `test_increase_seed_while_holding`, `test_decrease_seed_refused_when_below_invested`, `test_ratio_change_changes_next_layer_only`, `test_change_refused_with_pending_order`, `test_config_seed_change_applies_at_restart`, `test_seed_flow_persists_and_applies`, `test_pending_order_defers_application`.

## 4. 안전장치

| 요구 | 구현 | 위치 |
|---|---|---|
| 주문 전 로그 | `[ORDER-PRE] mode=real 계좌=<별칭>(real) 종목 매수/매도 수량 지정가 봉 시각 + 주문가능금액/매매가능수량·미체결 0·보유(계좌/DB)` | `broker.py:36-60` |
| 시세 시각 확인 | 봉 끝 시각에서 `max_quote_age_s`(75초) 넘으면 주문 안 함. 따라잡기 중 지난 봉 판정도 안 보냄 | `broker.py:43-46`, `runner.py` block_reason |
| 미체결 확인 | 같은 종목 미체결이 있으면 안 보냄. 이 프로그램 것이 아닌 미체결이면 종목 중지 | `broker.py:62-68` |
| 주문가능수량 초과 금지 | 매도: kt00018 `trde_able_qty` 와 DB 수량 이하. 누락·빈 값·형식 오류면 매도 차단. 매수: 수량×가격×(1+0.07%) + 보존금 ≤ `100stk_ord_alow_amt` | `broker.py:69-83` |
| 재시도 제한 + 알림 | 조회는 `query_retries`(3)회까지, 토큰 오류 재발급 1회. **주문·취소는 재시도 없음**. 연속 오류 5회면 새 주문 멈춤. error 로그는 텔레그램(같은 내용 10분 1회) | `kiwoom_client.py:135-156, 232-249`, `runner.py` tick |
| 응답 불명(타임아웃) | `OrderUnknown` → 재전송 안 함. 다음 봉부터 미체결·주문내역에서 종목·방향·수량·가격·제출 시간·계좌·거래소로 대조. 주문이력에서 확인된 단일 후보만 연결하며 충돌은 HALT로 유지 | `broker.py:85-135` |
| 부분 체결 | 체결 수량·평균가 그대로 기록. 매도 부분 체결은 주문 층 순서(1층 먼저)로 배분, 남은 층은 줄어든 수량으로 유지 | `trader.py:109-153` |
| 일일 손실 한도 | 오늘 첫 봉 시가 기준 자산 대비 손실(평가 포함)이 한도를 넘으면 그날 새 주문 중단 + 알림. 주문 정리·체결 확인은 계속 | `runner.py` check_daily_loss |
| 상태 DB | 엔진 상태(층·자금·HA·VWAP·게이트·래칫 슬롯)를 봉마다 저장, 주문 기록장, 이벤트, 설정 기록 | `store.py` |
| 재시작 복원 | DB 상태를 읽고 키움 보유·미체결과 대조. 보유≠DB, 모르는 미체결, 연결 없는 주문이 있으면 **그 종목 주문 중지 + 알림**. 미정리 주문은 다음 봉에 취소·조회로 정리 | `runner.py:85-121`, `broker.py:168-183` |
| 같은 계좌·매직스플릿 | 이 프로그램은 **자기가 산 수량(DB)만** 팔고, 매 주문 전 계좌 보유수량 = DB 수량인지 확인. 다르면(같은 종목을 다른 프로그램·수동으로 거래) 중지. `exclude_symbols` 에 매직스플릿 종목을 적으면 시작 거부 | `broker.py:69-72`, `config.py` validate |
| 중복 실행 | 락 파일(flock). 실행 중이면 종료 코드 3 | `lock.py` |
| 실전 기본 꺼짐 | 기본 dryrun. real 은 두 설정 모두 필요. `Client("real")` 은 명시 허용 없으면 생성 거부 | `config.py:78`, `kiwoom_client.py:81` |
| 텔레그램 | 발신자+채팅 인증, 버튼 뒤 5분 입력, 범위 검증, 1회용 확인 버튼(120초), update offset 저장, 변경 기록, 409 충돌 감지 | `telegram_bot.py` |

### 토큰 재발급이 매직스플릿과 서로 영향을 주는지 (확인 가능한 범위)
- 이 프로그램은 **au10002(토큰 폐기)를 부르지 않습니다.** 그래서 폐기로 매직스플릿 토큰을 지우는 일은 없습니다(시험 `test_browser_ua_on_every_call_and_token_reuse` 가 au10002 미호출 확인).
- 이 작업 폴더의 매직스플릿 코드(`kiwoom.py`, `bot_office/kiwoom_minute_probe.py`)도 au10002 를 부르지 않고, 실행마다 au10001 로 새 토큰을 받습니다(`expires_dt` 를 쓰지 않음).
- **같은 앱키로 새 토큰을 발급하면 이전 토큰이 무효가 되는지는 미확인**입니다(실전 호출 금지). 무효가 된다면 두 프로그램이 번갈아 재발급하며 서로의 호출을 한 번씩 실패시킬 수 있습니다. 대비: 이 프로그램은 토큰 오류(return_code 8005/8001/8003 또는 메시지에 '토큰')를 받으면 **조회만** 1회 재발급·재시도하고, 주문은 재시도하지 않습니다. 확인된 사전 인증 거부만 거부로 기록하고 불명확한 결과는 조회로 확인합니다. 매직스플릿 쪽 영향은 그쪽 코드가 오류 처리합니다.
- 키움 호출 한도도 같은 앱키로 공유될 수 있습니다(미확인). 이 프로그램은 1종목당 분당 약 1회(분봉), 주문이 있으면 +5~7회 호출입니다.
- 같은 계좌의 **예수금도 공유**합니다. 엔진의 시드는 가상 장부라 키움 예수금을 따로 떼어 두지 않습니다. 매수 전 `100stk_ord_alow_amt` 를 확인하고 `min_cash_reserve_krw` 만큼 남길 수 있습니다.

## 5. 텔레그램 (승인 시안)

- 하단 고정 2x2: **🔫 스나이퍼 레이더 | 🔄 잔고 동기화 / ⚙️ 전술 제어반 | 🚀 시스템 업데이트** (`telegram_bot.py:29`, 시작 메시지에 띄움).
- 🔫 스나이퍼 레이더: 종목·현재가·VWAP·층 게이지(■□ 7칸)·게이트 조건(0주 진입 조건 / 재장전 가격·VWAP / 10분 추매 가격·1층 점화 가격)·오늘 수익·평가액·수익률.
- 🔄 잔고 동기화: 보유 주식 수·평균 단가·현재가·평가액·수익률·코어 현금·40% 현금·수익 금고·예수금(100%종목주문가능), 키움 보유 vs DB 일치 여부. 읽기만 함.
- ⚙️ 전술 제어반(인라인): `🔴 매매 OFF 전환`(ON 일 때) / `🟢 매매 ON 전환`(OFF 일 때), `💵 기준 시드머니(원) 설정`, `📊 코어 비율 설정`, `➕ 종목 추가`, `📋 종목 목록`. 종목이 여러 개면 시드·코어비율 버튼 뒤 종목 버튼 한 줄이 더 나옴.
- 숫자 설정: 버튼 → "5분 이내에 숫자를 입력하세요" → 숫자 → ✅ 적용 확인 → "설정 완료 … 이전 값 → 바뀐 값". 버튼 없이 친 숫자는 받지 않음.
- ➕ 종목 추가: `코드 시드 ETF|주식 KOSPI|KOSDAQ` 한 줄 → 확인 → 설정 파일에 추가, **다음 재시작 때** 키움 보유·미체결 대조 후 시작(실행 중에 바로 매매하지 않음).
- 🚀 시스템 업데이트: 지시문에 동작 정의가 없어 **버전·엔진 해시·모드·상태만 보여 주고, 코드 실행·다운로드·배포·재시작을 하지 않음**(§9 질문).
- 매매 OFF 는 새 주문만 멈추고, 이미 낸 주문의 취소·체결 확인은 계속합니다. 종목 중지(불일치 등)는 ON 버튼으로 풀리지 않고 점검 뒤 `--clear-halt` 로만 풉니다.
- 알림: 매수·매도 체결, 설정 반영, 오류·중지. F 알림 없음. mock/dryrun 은 메시지 앞에 `[MOCK]`/`[DRYRUN]`.
- **전용 봇 토큰 필요**: 같은 토큰으로 다른 봇이 getUpdates 를 하면 409 Conflict 로 서로 업데이트를 뺏습니다. 409 를 받으면 메뉴 수신을 끄고 알림만 보냅니다.
- 원작자 `tg_ui_plugin.py` 는 로컬(원본 ZIP·이 저장소)에서 찾지 못했습니다. **지시문 시안대로 만들었고 원작자 파일과의 일치는 미확인**입니다.

## 6. 시험 결과

전부 가짜 키움 서버(`tests/fake_kiwoom.py`, 실전·모의 호스트 접속 없음, 호스트가 mockapi 가 아니면 실패)와 가짜 텔레그램으로 실행했습니다.

```
python -X utf8 -m unittest discover -s v29live/tests -t .
Ran 62 tests … OK (skipped=1)                       # 실제 데이터 시험은 환경변수 없으면 건너뜀
V29_REPRO_CSV=… V29_REPRO_FILLS=… python -X utf8 -m unittest v29live.tests.test_engine_repro
                                                    # 결과: VERIFY.md §2
```

실제 475050 데이터 검증 (`verify_real_data.py`, 결과 원문은 VERIFY.md §3):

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

**처음 실행에서 찾아 고친 결함**: 첫 전체 실행에서는 체결 수는 같았지만 2026-11-19(수능일, 16:30 마감)의 15:53 매도 1건부터 달랐습니다. 실행기 루프가 설정 `market.end`(15:40)에 끝나 늦은 세션을 놓친 탓입니다. 루프 시간을 그날 세션에 맞춰 넓히도록 고쳤고(`runner.py` `window`), 수능일·연초 시험(`test_special_sessions_csat_and_late_open`)을 추가했습니다. 위 표는 고친 뒤 결과입니다.

## 7. 요청서 요약과 엔진 코드가 다른 점 (임의로 고르지 않고 엔진대로 둠)

| # | 요청서 요약 | 엔진 코드 (그대로 사용) | 근거 |
|---|---|---|---|
| 1 | 기준가 ±1.00% 데드존 무매매 | 데드존이라는 별도 규칙은 없음. 매수는 재장전 -1%, 추매는 **보유 회차에 따라 -1/-2/-3.5/-5.5%**, 매도 점화 +1%. **0주 첫 진입은 가격 조건 없음** | `engine_v29.py:49-50, 302-322` |
| 2 | 매수에 세션 VWAP 이하 | VWAP 조건은 **1층 공석 재장전에만**. 0주 진입·10분 추매에는 없음 | `engine_v29.py:311` |
| 3 | 개장 7분 쉴드 09:00~09:06 | 봉 끝 라벨 ≤ 09:06 매수 금지(첫 판정 09:07 봉). **매도는 쉴드 없음**. 수능일·연초는 개장 시각 기준으로 밀림 | `engine_v29.py:299, 315` |
| 4 | 0주 신규진입 14:00 이후 차단 | 봉 라벨 ≥ 14:00(개장이 늦은 날은 그만큼 늦춤) | `engine_v29.py:303` |
| 5 | 기준가 = min(직전 매도가, 최하단 상단층) | 재장전 기준 = min(앵커, 최하단 상단층). 앵커는 마지막 체결가(매수 체결이면 매수가, 1층이 남는 매도면 1층 단가). 추매 기준은 min(1층, 앵커, 사이클 최저) | `engine_v29.py:307-308, 321, 408, 445` |
| 6 | 매도는 +1% 점화 후 T4 래칫 | 그 외에 **점화 다음 봉부터 '무밑꼬리 HA 양봉'이 아니면 매도(HA_EXIT)**, 매도 시점 종가가 +1% 밑이면 주문 없이 해제, 3~7층 가중평균 +1% 전량(WMA), 2층 +1% 개별 매도가 있음 | `engine_v29.py:203-279` |
| 7 | F 7층 1년 정지·재잠금 (요청서) → **최신 지시: F 없음** | 엔진은 `f_lock` 인자로 켜고 끔. 실전은 `f_lock=False`(원본 ZIP 의 '끔 = 원본 v29 코드') | `engine_v29.py:421`, `trader.py:22` |
| 8 | 7층이 차면 (추가 매수 없음?) | 엔진은 8층을 만들지 않고 2번째·맨 위 층을 **병합**해 7층을 유지하며 **매수를 계속**함. 자금이 1층의 30% 미만이면 매수 안 함 | `engine_v29.py:102-119, 336-338` |
| 9 | 자금 코어 60% + 현금 40%, 부족분만 현금에서 | 같음. 그리고 현금도 바닥나면 **수익 금고**에서 가져옴. 0주 졸업 때 60/40 복원, 초과 수익은 금고(복리 아님) | `engine_v29.py:381-388, 450-453` |
| 10 | 매도세 0.15%(2025)/0.20%(2026) | 2022~2026 표만 있음. **2027년 이후 개별주 매도는 KeyError**(ETF 는 0 이라 영향 없음). 호가표·수능일·연초 개장도 2026 까지 | `engine_v29.py:17-20, 10-11` |
| 11 | (요약에 없음) | STEP2X(-15% 해금) 추매 경로, 지정가 계산(매수 = 종가 호가 내림, 매도 = 하한선 또는 종가×0.997), 7층 초과 병합 | `engine_v29.py:281-293, 324-326, 343` |
| 12 | (요약에 없음) | HA 는 날을 넘어 이어서 계산(매일 초기화 안 함), 거래량 0 봉은 버림 | `engine_v29.py:179-185, 69-71` |

실전에서 엔진과 달라질 수밖에 없는 점(엔진 코드는 바꾸지 않음): 체결 규칙(§8), 주문이 막힌 봉(시세 오래됨·매매 OFF·한도 등)은 엔진에 '미체결'로 들어감, 주문 정리가 안 끝난 봉은 판정 생략, 2027년 이후 개별주 매도세 표 없음(현재 475050 은 ETF 라 해당 없음, 개별주를 추가하기 전에 표가 필요).

## 8. 한계·미확인

- **주문 수명주기 실검증 없음 (item 70 기준 유지)**: 실제 키움(모의·실전)에서 주문 접수·부분체결·취소·취소 확인을 한 번도 확인하지 않았습니다. 모의 자격증명이 없어 item 68~70 모두 가짜 키움으로만 시험했습니다. 실전 첫 주문 전에 `mode=mock` 모의 계좌로 확인해야 합니다 (§16, `DEPLOY_CHECKLIST.md`).
- **키움 실서버 미검증**: 필드명·경로(ka10080 `stk_min_pole_chart_qry`, kt00018 `trde_able_qty`, ka10075 `oso_qty`, kt00007 `cntr_uv`/`ord_remnq`/`ori_ord`, kt10003 `orig_ord_no`/`cncl_qty`, 토큰 오류 코드)는 키움 문서 기준이며 모의 서버로도 확인하지 않았습니다. 처음엔 `mode=mock` 으로 모의 서버에서 확인해야 합니다.
- **분봉 시각 표기**(봉 시작인지 끝인지) 미확인 → `bar_label=auto` 가 첫 봉 시각으로 판정·저장, 설정으로 고정 가능.
- 키움 ka10080 이 KRX 단독 시세인지 통합(KRX+NXT)인지 미확인. 백테스트 데이터(토스)는 2025-03-04 이후 통합 시세입니다.
- 체결 규칙: 백테스트는 '다음 봉 시가가 지정가 이내일 때만 체결'(open). 실전은 60초 지정가 주문이므로 봉 안에서 지정가에 도달했을 때 체결 기회가 생깁니다. 체결 빈도는 `open`보다 높을 수 있으며 백테스트의 `reach` 민감도에 가까워질 수 있습니다.
- 장 마감 단일가(15:20~15:30) 동안 낸 주문의 취소 시점, VI·상하한가는 따로 다루지 않았습니다.
- **60초 지정가를 엄격한 최대 주문 유지시간으로 보장한다고 해석하지 않는다.** 잔량 취소는 다음 완성 봉을 처리할 때 실행되므로 폴링 주기(분 경계 + `bar_settle_s`), 네트워크 지연·조회 실패, 시세 결측에 따라 늦어집니다. 시험에서 63초 지연 뒤 첫 폴링이면 63초, 폴링 2회 실패 뒤면 180초, 새 봉이 오지 않거나 폴링이 계속 실패하면 취소 없이 주문이 계속 살아 있었습니다(아래 'Round 3 검증 1·3·4' 3번).
- 일일 손실 한도는 평가손실을 포함합니다. 이 전략은 하락 때 추매하므로, 한도가 낮으면 백테스트와 달리 그날 추매를 멈춥니다(기본 시드의 5%).
- 서버(Python 3.10) 실행 미확인. 로컬은 Python 3.12.10, 3.10 문법은 `ast.parse(feature_version=(3,10))` 로만 확인. 외부 패키지 없음.
- 텔레그램 실제 전송 미확인(가짜 전송만).

## 9. 실행 방법 (서버, 사람이 할 일 — 이번 작업에서는 하지 않음)

```bash
# 코드: /opt/kiwoom-v29-live/v29live/  설정: /etc/kiwoom-v29-live/config.json (config.example.json 복사)
python3 -X utf8 -m v29live --config /etc/kiwoom-v29-live/config.json --check     # 네트워크·키 없이 설정·층 크기 확인
python3 -X utf8 -m unittest discover -s v29live/tests -t .                       # 가짜 서버 시험
# 1단계 dryrun(기본) → 2단계 mode=mock 모의 계좌 → 3단계 mode=real + real_confirm + account_no
sudo cp v29live/systemd/kiwoom-v29-live.service /etc/systemd/system/ && sudo systemctl daemon-reload
sudo systemctl enable --now kiwoom-v29-live
python3 -X utf8 -m v29live --config … --clear-halt 475050   # 점검 뒤 종목 중지 해제(서비스를 멈춘 상태에서)
```

## 10. 공개 게시 준비 (게시·커밋·push 는 하지 않음)

- 비밀값·계좌번호·IP·사용자명·개인 경로·이메일: `v29live/` 소스·예시 설정·문서에서 검색해 **없음**(VERIFY.md §5). 키·토큰은 파일 경로(설정 또는 환경변수 `KIWOOM_APPKEY_FILE`/`KIWOOM_SECRETKEY_FILE`, `telegram.token_file`)로만 받음. 예시 설정의 키·토큰·채팅 칸은 비어 있음. systemd 유닛의 사용자는 `CHANGE_ME_USER`.
- `저장소 루트의 .gitignore`: 실제 `config.json`, `*.db*`, `*.log`, `*.lock`, 키·토큰 파일 이름, `__pycache__`, CSV, `verify_out/` 제외. 예시 설정 `config.example.json` 만 포함.
- 원작자 코드: `engine_v29.py`(원본 v29.py 무수정 사본, 1~2행에 원작자 저장소·커밋 표기). **라이선스 파일 없음** → `NOTICE.md` 에 출처와 '게시 전 라이선스 확인 필요'를 적음. 텔레그램은 원작자 `tg_ui_plugin.py` 구조(버튼 이름·배치)만 따랐고 그 코드는 보지도 가져오지도 않음.

## 11. 매직스플릿 코드에서 가져온 부분 (공개 판단용)

새 파일에 다시 썼고 매직스플릿 파일을 import 하지 않습니다. 그대로 옮기거나 거의 같게 쓴 부분:

| 이 프로그램 | 매직스플릿 출처 | 범위 |
|---|---|---|
| `kiwoom_client.py` `USER_AGENT` 문자열 | `kiwoom.py:33`, `bot_office/kiwoom_minute_probe.py:44` | 1줄 그대로 |
| `kiwoom_client.py` `_NoRedirect` | `bot_office/kiwoom_minute_probe.py:31-33` | 3줄 그대로 |
| `kiwoom_client.py` `BASES`, API 경로 표, `CASH_FIELD` | `kiwoom.py:18-30` | 값 그대로 + kt10003·ka10080 추가 |
| `kiwoom_client.py` 토큰 요청 본문 `grant_type/appkey/secretkey` | `kiwoom_minute_probe.py:51-56` (`get_token`) | 형태 같음, 만료 처리 추가 |
| `kiwoom_client.py` `query_all` 연속조회(cont-yn/next-key, 키 반복 검사, 최대 50쪽) | `kiwoom.py:217-238` (`call_all`) | 구조 같음 |
| `kiwoom_client.py` 잔고·미체결·체결·주문내역 요청 본문 | `kiwoom.py:265-290` | 본문 값 그대로 |
| `kiwoom_client.py` `code6` (A/J/Q 접두어 제거) | `kiwoom.py:269-271`, `fills.py:20-22` | 2줄 같음 |
| `kiwoom_client.py` `minute_bars` 봉 검증(가격 부호 제거, 고저 검사) | `kiwoom_minute_probe.py:59-72` (`to_row`) | 같은 규칙 |
| `kiwoom_client.py` 주문 응답 불명 규칙(`OrderUnknown`, return_code·ord_no 없음) | `kiwoom.py:40-41, 316-325` | 같은 규칙 |
| `broker.py` 주문 기록장 SENDING→전송→상태 갱신, 주문번호 비교(앞 0 제거) | `orders.py:102-142`, `fills.py:25-28` | 같은 방식, 코드 새로 씀 |

## 12. Muse에게 묻는 질문

1. **서버의 v29-r2 원본과 로컬 round 2가 같은가**: 지시문의 소스는 서버 `src/v29.py` 와 `REPORT_server.md` 입니다. 저는 로컬 `v29-domestic3_v1_hybrid-backtest.zip`(sha256 `91aafca6…8028b`)의 `src/v29.py`(sha256 `b8397fec…ad6b3`)를 썼고, 서버 파일은 접속 금지라 대조하지 못했습니다. 서버에서 `sha256sum src/v29.py` 결과가 `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3` 인지, `REPORT_server.md` 의 475050 기준안 수치·`out/fills_475050.csv` sha256(`5423a144…fa46f`)이 로컬과 같은지 확인해 주시겠습니까?
2. **🚀 시스템 업데이트 버튼의 동작**: 지시문에 정의가 없어 버전·상태 안내만 합니다. 원작자처럼 git pull·재시작을 하게 할지, 그렇다면 승인 절차를 어떻게 할지 정해 주십시오(현재는 임의 코드 실행·자동 배포 불가).
3. **원작자 `tg_ui_plugin.py`**: 로컬에 없어 시안대로 만들었습니다. 원본 파일을 주시면 문구·버튼 배치를 대조하겠습니다.
4. **요청서 요약과 엔진 차이(§7)**: 특히 VWAP 조건 범위(재장전만), 0주 진입 무가격조건, 매도 쉴드 없음, 7층 초과 병합 후 매수 계속, 금고 사용을 엔진대로 두었습니다. 요약대로 바꿀 항목이 있습니까?
5. **일일 손실 한도 기준**: 평가 포함 시드의 5% 로 두었습니다. 실현 손실만으로 할지, 값을 얼마로 할지 정해 주십시오.
6. **같은 앱키 토큰 재발급 영향**: 키움이 새 토큰 발급 때 이전 토큰을 무효로 하는지 모의 서버에서 확인해도 되겠습니까(두 번 발급 후 첫 토큰으로 조회 1회)? 무효라면 두 프로그램이 토큰을 공유하는 방식을 따로 정해야 합니다.
7. **예수금 공유**: 매직스플릿과 같은 계좌 예수금을 씁니다. `min_cash_reserve_krw`(매수 뒤 남길 돈)를 얼마로 둘지, 매직스플릿이 다루는 종목 목록(`exclude_symbols`)을 알려 주십시오.
8. **분봉 시각 표기·통합시세**: 모의 서버에서 ka10080 첫 봉 시각(09:00 인지 09:01 인지)과 NXT 포함 여부를 확인하는 조회 1회를 허락해 주시겠습니까?
9. **체결 규칙 차이**: 실전은 60초 지정가라 백테스트(open 규칙)보다 체결이 많을 수 있습니다. 백테스트 민감도의 reach 결과를 실전 기대치로 볼지 정해 주십시오.

## 13. Round 2 — 세라핀 검토 반영

| 검토 항목 | 변경과 결과 |
|---|---|
| 응답 불명 | 조회가 소진되면 주문을 `HALT`로 남기고 종목 중지를 SQLite에 저장합니다. 재시작 뒤에도 원장 연결을 유지하고 `ka10075` 미체결, `kt00007` 주문이력, `ka10076` 체결과 `kt00018` 보유를 대조합니다. 후보 부재만으로 미접수 확정이나 신규 주문을 진행하지 않습니다. |
| 체결 확정 | 미체결 목록에 주문이 없고 주문번호가 일치하는 이력에서 잔량 0 및 체결수량 일치가 확인되고, 원장에 체결을 반영했을 때 예상되는 보유수량도 일치해야 `DONE`입니다. 빈 이력·조회 지연·응답 불명 취소는 `WAIT` 또는 `HALT`로 남습니다. 취소 요청 의도를 전송 전에 기록하므로 재시작해도 같은 취소를 다시 전송하지 않습니다. |
| 매도 가능 수량 | `kt00018`의 `rmnd_qty`는 보유수량, `trde_able_qty`는 매매가능수량입니다. 공식 응답 정의상 두 필드는 별도이며 `trde_able_qty`의 필수 여부는 `N`입니다. 따라서 누락 가능성이 있으며 빈 값 또는 유효한 정수 수량이 아닌 값도 처리합니다. 동일 종목 잔고 행 중 하나라도 값이 없거나 유효하지 않으면 해당 종목의 매도 주문을 차단합니다. [키움 REST API 공식 가이드](https://openapi.kiwoom.com/guide/apiGuideContents/08/kt00018) |
| 일일 손실 한도 | 기본 5% 한도는 실현손익과 미실현 평가손익을 포함해 계산하며, 초과 시 해당일 신규 매수·매도 주문만 차단합니다. 보유 포지션의 추가 손실이나 급격한 가격 갭으로 인한 5% 초과 손실에는 상한이 없습니다. 기존 주문의 취소·체결 대조는 계속합니다. |
| 평가 주기 | 해소되지 않은 종목은 연결된 주문을 유지합니다. 세션이 바뀌어도 미정리 주문을 먼저 대조하며, 같은 실행의 다른 종목은 자체 폴링 일정으로 평가합니다. 일일 손익의 평가 대상은 당일 시세가 있는 종목으로 제한됩니다. |

중지된 주문에 대해 거래소의 일치 증거가 뒤늦게 나타나면 주문과 엔진을 먼저 정리합니다. 종목 중지는 운영자가 확인한 뒤 기존 `--clear-halt`로 해제합니다. 원래 접수되지 않은 주문도 조회 결과만으로는 구별할 수 없으므로 운영 확인이 필요합니다. 이전 버전에서 이미 확정돼 엔진 링크가 사라진 `NOT_FOUND` 행은 자동 복구할 수 없습니다. 이전 DB를 가져오는 경우 해당 행을 별도로 대조해야 합니다.

### 원본 자료

- `src/v29.py`의 Round 2 **로컬 대조 SHA-256**은 `b8397fecc0952ac7be36e3cca4adffe98ac489d06c7f5a56bef02d341a4ad6b3`입니다. 보존된 로컬 추출본과 이 저장소의 `v29live/engine_v29.py`에서 같은 값을 다시 계산했습니다. 서버 원본은 아래의 Muse 확인 항목에 남겼습니다.
- 이슈 #425의 공개 원문 및 Case 113 규칙은 원작자의 본문에서 볼 수 있습니다. §1은 8개 폐기 항목, §2는 운용 비율·진입 방어·T4 규칙, §3은 메뉴 표출, §4는 모듈과 검증 명령의 원문입니다. 본문 전문은 원작자 게시 위치로 연결했습니다. [이슈 #425 · Case 113 원문](https://github.com/pipios4006-boop/KIS-API-Python-Trading-Bot-Example/issues/425)
- 원작 메뉴 `tg_ui_plugin.py`는 `engine_v29.py`가 가리키는 공개 커밋 `23a16d5fe35bd40163e478d378aa61ab342787bc`의 원본입니다. 검토용 출처 링크로 제공하고 Kiwoom 실행 코드에는 편입하지 않았습니다. [원본 메뉴 보기](https://github.com/pipios4006-boop/pipiosToss_bot/blob/23a16d5fe35bd40163e478d378aa61ab342787bc/tg_ui_plugin.py), [원본 메뉴 raw](https://raw.githubusercontent.com/pipios4006-boop/pipiosToss_bot/23a16d5fe35bd40163e478d378aa61ab342787bc/tg_ui_plugin.py)

### Muse에게 묻는 질문

1. GCP의 `~/workspace/backtest-hybrid-domestic/v29-r2/extracted/src/v29.py`에 대해 `sha256sum`을 실행하여 위 로컬 SHA-256과 같은지 확인해 주시겠습니까? Hanam PC에서 해당 SSH 대상으로 사용할 개인 키를 확인하지 못해 서버 파일을 읽지 않았습니다.
2. GCP의 `python3.10 --version` 및 `python3.10 -X utf8 -m unittest discover -s v29live/tests -t .` 결과를 공유해 주시겠습니까? Hanam PC의 `py -3.10`에는 사용할 런타임이 없습니다.
3. 별도 Kiwoom 모의 자격증명과 `env == "mock"` 설정을 확인한 뒤 `mockapi.kiwoom.com`의 조회 응답, 특히 취소 후 `kt00007` 원주문 잔량과 `ka10076` 체결 지연·날짜 범위를 검증해 주시겠습니까? Hanam PC에서 모의 자격증명을 확인하지 못했으며 로컬 시험은 인프로세스 전송 함수로 수행했습니다.

## 14. GCP Round 2 token expiry follow-up

Muse confirmed the engine source hash against the local extract. The UTC GCP run on Python 3.10.12 exposed a token refresh failure. The client now converts Kiwoom's KST expiry to epoch seconds using an explicit UTC+09:00 offset. The UTC regression check exercises the ten-minute refresh boundary with the fake server. See [VERIFY.md](VERIFY.md#6-round-2-gcp-confirmation-and-kst-token-expiry) for local results and the pending GCP re-test.


## Round 3 주문 복구와 체결 모델

- SQLite는 주문 요청 직전 KST 제출 시각을 기록하고 동일 원장 행의 재전송을 차단합니다. `ka10075.tm`과 `kt00007.ord_tm`을 제출 시각의 -1초~+10초 범위에서 대조합니다. 앞의 1초는 초 단위 시계 차이를 허용합니다. 해당 종목·방향·가격·수량과 원주문 여부를 확인하고, 설정된 `account_no` 및 주문 거래소 KRX와 대조합니다(필드 누락 처리는 아래 'Round 3 검증 1·3·4' 참고). 동일 주문번호의 조회 행이 서로 모순되거나 다른 채널 또는 복수 주문이 겹치면 연결과 취소 없이 HALT로 유지합니다. 제출 시각이 없는 이전 원장의 미확인 주문도 HALT 대상으로 남깁니다. 동일 계좌·종목에서 다른 REST 클라이언트가 동일 조건으로 제출할 경우 채널만으로는 앱을 식별할 수 없으므로 관리 종목을 공유하지 않는 운영 조건은 계속 적용됩니다. [키움 REST API 명세와 오류코드](https://github.com/Kiwoom-Securities/Kiwoom-REST-API/blob/main/kiwoom/_data/kiwoom_api_spec.json)
- HTTP 400/401/403/404/422에서는 주문번호가 없고 키움 JSON의 사전 라우팅·입력 검증·인증 거부 코드가 확인될 때만 `REJECTED`로 처리합니다. 알 수 없는 코드, 일반 오류 응답, 비정상 JSON, 상충하는 주문번호, 408/409/429 및 기타 상태는 `OrderUnknown`입니다. 타임아웃·충돌·유량 제한 응답은 주문 원장에서 접수를 배제할 증거가 부족하며 자동 재발급·재전송을 수행하지 않습니다. 2xx에서도 유효한 주문번호와 성공 코드 또는 명시된 사전 거부 코드가 필요합니다. [RFC 9110](https://www.rfc-editor.org/rfc/rfc9110.html), [RFC 6585](https://www.rfc-editor.org/rfc/rfc6585.html), [키움 REST API 명세와 오류코드](https://github.com/Kiwoom-Securities/Kiwoom-REST-API/blob/main/kiwoom/_data/kiwoom_api_spec.json)
- ACE KPOP(475050) 백테스트에서 거래량 제약을 적용하자 성과가 크게 달라졌습니다. 이는 거래량과 체결 가정에 대한 백테스트 모델의 한계이며 실전 프로그램 검증과 별개입니다. 실전 프로그램의 60초 지정가 주문에는 봉의 시가 이후에도 체결 기회가 있으므로, 실제 체결은 `open` 규칙보다 많을 수 있고 `reach` 민감도에 가까워질 수 있습니다. 거래량과 호가 대기 순서에 따라 실제 체결률은 달라집니다.


## Round 3 검증 1·3·4 (2026-12-11)

모의 자격증명·모의 서버 주문(2번)은 하지 않았습니다. 실전·모의 주문 0건, 서버 적용 없음. 모든 시험은 `FakeKiwoom`과 임시 SQLite만 씁니다(`tests/test_round3_items134.py`).

### 1. 동일 REST 단독 후보 — 연결 경계

| 경우 | 동작 |
|---|---|
| 내 요청이 **전송 전 연결 실패**(연결 거부·DNS 실패)로 확실히 미접수 + 같은 계좌·조건의 외부 REST 주문 1건 | `OrderRejected`(접수 안 됨)로 기록, 후보 검색 자체를 하지 않음. 다음 봉 주문 전 확인에서 외부 미체결을 보고 `CONFLICT` HALT. 외부 주문 취소 0건, 신규 주문 0건 |
| 내 요청이 **응답 불명**(타임아웃 등) + 같은 계좌·조건·시각(−1~+10초)·KRX·REST 외부 주문 1건 | 키움 조회 결과가 "내 주문이 접수되고 응답만 유실된 경우"와 **필드 단위로 같습니다**(시험으로 확인). 키움 REST 응답에는 앱·클라이언트 식별자가 없으므로 프로그램이 둘을 구분할 수 없습니다. **기본값 `risk.unknown_order_link="halt"`**(2026-12-11 결정)는 후보가 1건이어도 연결·취소하지 않고 HALT(수동 확인)합니다. 정상적인 응답 유실도 HALT가 됩니다 |
| 위와 같으나 `risk.unknown_order_link="sole_candidate"`를 **명시** | '관리 종목을 계좌 내 다른 주문과 공유하지 않는다'는 운영 조건을 전제로 단독 후보에 연결·취소합니다. 이 조건이 깨지면 외부 주문 오연결이 가능합니다(시험에서 재현) |
| 같은 종목에 오늘 이 프로그램 것이 아닌 주문 이력이 하나라도 있음(취소·전량체결 포함, 내 주문의 취소 행 제외) | 운영 조건 위반 증거로 보고 연결 없이 HALT (이번에 추가) |
| 후보 2건 이상, 시각·계좌·거래소·채널 불일치 | 기존대로 연결 없이 HALT |

필드 누락(키움 명세: `ka10075`는 `acnt_no`·`stex_tp`·`stex_tp_txt`·`sor_yn`을 주고 `kt00007`은 `dmst_stex_tp`·`comm_ord_tp`를 주며 계좌번호는 주지 않음. 두 조회 모두 토큰의 계좌 범위):

- 계좌(`acnt_no`) 없음: 토큰 계좌 범위만으로 판단해 연결합니다(`kt00007`에는 원래 계좌 필드가 없음). 값이 있으면 설정 `account_no`와 같아야 하고, 값이 있는데 `account_no`가 비어 있으면 확인할 수 없으므로 HALT입니다. `mode=real`에서는 `account_no`가 비어 있으면 시작을 거부합니다(2026-12-11).
- 거래소 없음: 미체결·주문이력 어느 쪽에도 거래소 값이 없으면 HALT(이번 수정 전에는 통과). 한쪽에라도 KRX가 있고 다른 값이 없으면 연결합니다. `sor_yn=Y`는 SOR로 보고 HALT.
- 채널(`comm_ord_tp`) 없음: HALT(이번 수정 전에는 통과). REST 채널 값(`REST API`/`RESTAPI`)은 실서버 미확인이며, 값이 다르면 모든 자동 복구가 HALT 쪽으로 실패합니다.

### 3. 지연·취소 시계

- 주문 전 조회(`kt00018`·`kt00001`·`ka10075`)와 그 재시도 중 시세가 `max_quote_age_s`를 넘으면 이제 주문하지 않습니다(`주문 전 조회 중 시세가 오래됨`). 이전에는 조회 시작 전에만 시세 나이를 확인했습니다.
- 원장에 `cancel_at`(취소 의도 기록 시각) 열을 추가하고 `[CANCEL-SEND]` 로그에 취소 시각과 제출 시각을 남깁니다. 기존 DB는 시작 시 열만 추가됩니다.
- 위 §8 한계: 60초 지정가는 최대 유지시간 보장이 아닙니다.

### 4. 재시작·배포

- 설정 검증 추가: `db_path`는 `.db`이고 매직스플릿의 `orders.db`나 계좌 DB 이름(`R<숫자>….db`)이면 시작을 거부합니다. `db_path`·`lock_path`·`log_path`는 서로 달라야 합니다.
- 각 주문 단계에서 강제 종료 후 재시작해도 신규 주문 중복·취소 중복은 0건입니다. 취소 의도를 기록한 뒤 `kt10003` 전송 전에 종료되면, 전송 여부를 알 수 없어 다시 취소하지 않고 HALT합니다. 이때 주문은 키움에 살아 있을 수 있어 사람이 확인해야 합니다.

### Muse에게 묻는 질문 (해결: 2026-12-11 풀이님 결정)

- ~~응답 불명 주문의 기본 처리를 `sole_candidate`로 둘지 `halt`로 바꿀지~~ → **해결: 기본값 `halt`.** `sole_candidate`는 설정에 명시했을 때만 씁니다. 아래 "정책 결정 2개" 참고.
- ~~취소 의도 기록 후 전송 전 종료에서 HALT를 유지할지, 1회 재취소를 허용할지~~ → **해결: HALT + 즉시 알림 유지, 자동 재취소 없음.** 코드 변경 없음.

## 정책 결정 2개 (2026-12-11)

1. **응답 불명 주문 기본값 `halt`.** `config.py`·`broker.py`·`config.example.json`의 `risk.unknown_order_link` 기본값을 `sole_candidate`에서 `halt`로 바꿨습니다. 기본 설정에서는 `OrderUnknown`(응답 불명) 주문의 같은 조건 후보가 1건이어도(외부 REST 주문이 정확히 같은 조건이어도) 연결·취소하지 않고 그 종목을 HALT합니다. 정상적인 응답 유실도 HALT가 되며 사람이 키움 화면에서 확인해야 합니다. `sole_candidate`는 설정에 명시했을 때만 동작합니다. 같은 결정으로 **`mode=real`은 `account_no`(10자리)가 비어 있거나 공백이면 시작을 거부**합니다. `dryrun`·`mock`은 비워도 시작합니다.
2. **취소 의도 기록 뒤 `kt10003` 전송 전 종료: HALT + 즉시 알림 유지, 자동 재취소 안 함.** 중복 취소가 오류로만 끝나는지는 실제 키움 모의 서버에서 확인되지 않았습니다. 코드 변경 없음. 기존 시험(`partial_fill_cancel_intent_before_post`)과 기본 설정 시험으로 확인했습니다.

시험 근거는 VERIFY.md "정책 결정 2개 (2026-12-11)"에 있습니다.

## 15. 독립 취소 감시 및 알림 전달 감시 (2026-12-11, item 68)

시세 조회(`ka10080` `minute_bars()`) 장애·지연·결측과 무관하게 미정리 주문을 실제 경과 시간 기준으로 감시·취소·중단하고, 텔레그램 전달 실패를 추적·대체 전파하도록 구조를 확장했습니다.

### 구조 및 모듈

- **`v29live/watcher.py` (`CancelWatcher`)**: `Runner.tick()` 내부(시세 폴링 뒤, 장외 미정리 주문 잔존 시 포함) 및 단독 메서드(`Runner.watch_orders()`, `CancelWatcher.poll_once()`)로 실행됩니다. 시세 폴링 주기(`next_poll`)나 `minute_bars()` 성공 여부에 의존하지 않고 `ka10075`(미체결), `ka10076`(체결), `kt00007`(주문이력), `kt00018`(보유)를 직접 대조합니다.
- **`v29live/alerts.py` (`AlertDispatcher`) + `v29live/telegram_bot.py` (`verify_tg_response`, `send_verified`)**:
  - 텔레그램 HTTP 200 응답이라도 `{"ok": true}` 및 `result.message_id` 존재 여부를 모두 검증합니다(`ok: false`, 빈 응답, 비정상 JSON, `message_id` 누락은 전달 실패로 기록).
  - SQLite `alerts` 아웃박스 테이블에 모든 알림을 영속 저장하고 실패 횟수·연속 실패·최초 실패 시각(`kv.alert_stats`)을 추적해 주기적으로 재시도(`alerts.flush()`)합니다.
  - 전달 실패 또는 임계치 도달 시 독립 대체 경로(`CRITICAL` 로그 싱크 `v29live.alert`, 설정 가능한 `risk.alert_fallback_webhook`, `risk.alert_fallback_log_path`, 테스트용 `fallback_sink`)로 즉시/상향 전파하고 `Runner.status_line()`에 경고를 노출합니다.

### 설정 항목 (`config.py` / `config.example.json` `risk.*`)

| 키 | 뜻 | 기본값 |
|---|---|---|
| `watch_interval_s` | 독립 감시기 폴링 간격(초) | 15 |
| `order_cancel_after_s` | 시세 정상일 때 `ACCEPTED` 주문 취소 대기 상한(초, 거래량 0 공백 흡수) | 180 |
| `quote_error_cancel_after_s` | `minute_bars()` 오류 발생 시 `ACCEPTED` 주문 취소 기준(초) | 60 |
| `unknown_order_timeout_s` | `SENDING`/`UNKNOWN`/`HALT`(주문번호 없음) 경과 시간 한도(초) | 180 |
| `cancel_wait_timeout_s` | `CANCELING` 취소 확인 경과 시간 한도(초) | 180 |
| `query_failure_alert_s` | 주문 조회 연속 실패 알림 임계 시간(초) | 60 |
| `alert_retry_interval_s` | 실패 알림 재시도 간격(초) | 30 |
| `alert_failure_escalate_count` | 연속 알림 실패 시 상향 경고 기준 횟수 | 3 |
| `alert_fallback_webhook` | 텔레그램 실패 시 호출할 대체 Webhook URL (`http://`/`https://`) | `""` |
| `alert_fallback_log_path` | 텔레그램 실패 시 JSONL 기록할 대체 로그 파일 경로 | `""` |

### SQLite 스키마 추가 및 마이그레이션 (`v29live/store.py`)

- `orders` 추가 열(`Store.__init__`에서 기존 DB 무손실 자동 마이그레이션):
  `last_watch_at`, `watch_deadline_at`, `settled_at`, `applied_at`, `query_fail_since`, `query_fail_count`
- `alerts` 테이블 신설:
  `id`, `created_at`, `code`, `level`, `dedup_key`, `msg`, `status`, `attempts`, `last_attempt_at`, `next_retry_at`, `delivered_at`, `message_id`, `last_error`, `fallback_sent_at`, `fallback_status`
- 프로세스 재시작 시 `submitted_at`, `cancel_at`, `watch_deadline_at`, `query_fail_since`, `halts`, `alerts` 아웃박스를 모두 DB에서 복원하므로 재시작으로 경과 시간이나 기한이 초기화되지 않습니다.

### 단일 소유권·원자적 상태 전이 및 원장 불일치 방지

- **프로세스 내 상호배제**: `Runner._lock` (`threading.RLock`)을 `Broker`, `CancelWatcher`, `Store`(`check_same_thread=False` + 재진입 `_Tx` savepoint)가 공유해 `Runner.step()`, `Runner.close_day()`, `CancelWatcher.poll_once()`가 동일 주문을 동시에 정리하거나 중복 취소하지 못합니다.
- **원자적 SQLite CAS 전이**:
  - `Store.mark_submitting`: `SENDING` → `submitted_at` 기록(1회만 전송).
  - `Store.claim_cancel`: `ACCEPTED` + `cancel_at is null` → `CANCELING` + `cancel_at` 기록 후에만 `kt10003` 취소 전송.
  - `Store.mark_done`: 미정리 상태에서 `DONE` + `filled_qty` + `avg_px` + `settled_at` 원자 확정.
  - `Store.mark_applied` + `Runner.apply_order_result`: `DONE` & `applied_at is null`일 때만 `Trader.apply_result()`를 최대 1회 반영하고 동일 트랜잭션으로 `link:<code>`를 해제합니다.
- **불명 시 자동 재취소 금지 및 HALT**: `client.cancel()`이 `OrderUnknown`을 내거나 취소·체결 상태가 불명확하거나 벽시계 기한(`watch_deadline_at` / 총 미정리 예산 ≤ 360초)이 만료되면 자동 재취소 없이 즉시 `HALT`로 전환하고 해당 종목 신규 주문을 차단하며 즉시 경보를 발송합니다.

## 16. 감시견 실배포·복구 알림 정확성·교착 대비 (2026-12-12, item 70 구현)

기준 커밋 `fb5f95d`. 실전 주문·서버 적용·systemd 설치/enable/start 는 하지 않았습니다. 유닛은 파일만 만들었습니다.

> **주문 수명주기는 미검증입니다.** 실제 키움 접수·부분체결·취소 검증은 모의 자격증명이 없어 이번에도 하지 않았습니다.
> 아래 시험은 모두 가짜 키움·가짜 텔레그램·127.0.0.1 loopback 웹훅·실제 자식 프로세스(flock, SIGKILL)로만 했습니다.

### 1) 감시견 배포·수신·중단 감지

- **배포 유닛** (`v29live/systemd/`):
  - `kiwoom-v29-live-watchdog.service`: `Type=notify`, `WatchdogSec=60`, `Restart=always`, `StartLimitIntervalSec=0`, `OnFailure=kiwoom-v29-live-alert@%n.service`. 매매 유닛과 `Requires/BindsTo/PartOf` 로 묶지 않아 서로 독립적으로 시작·재시작됩니다.
  - `kiwoom-v29-live-alert@.service`: OnFailure 용 oneshot. `python3 -m v29live.watchdog --notify-unit-failure %i` 로 텔레그램(가능하면)·대체 웹훅에 직접 알립니다.
  - 매매 유닛에도 같은 `OnFailure=` 를 추가했습니다. 세 파일 모두 `systemd-analyze verify` 로 문법만 확인했습니다 (설치 안 함).
- **감시견 자신의 중단 감지 (3중)**:
  1. systemd `WatchdogSec`: 감시견은 점검이 **성공한 뒤에만** `WATCHDOG=1` 을 보냅니다 (`sd_notify`, 외부 의존성 없음). 멈추거나 점검이 계속 실패하면 systemd 가 재시작합니다.
  2. dead-man ping `risk.watchdog_ping_url`: 외부 서비스가 ping 끊김을 사람에게 알립니다. 서버 전체 중단도 이 경로로만 감지됩니다. 비어 있으면 경고(`config.watchdog_warnings`). ping 이 `alert_failure_escalate_count` 회 연속 실패하면 `DEADMAN_PING_FAIL`. 수동 `--watchdog-once` 는 ping 을 보내지 않습니다 (죽은 상주 감시견을 가리지 않도록).
  3. 매매 프로세스 쪽 상호 확인 `Runner.check_watchdog_alive`: 감시견 상태 파일의 생존 기록이 `risk.watchdog_stale_s`(기본 120초)보다 오래되면 알림을 아웃박스에 넣습니다. `risk.expect_watchdog` 기본값 `null` = 실전만 켬.
- **대체 알림 채널**:
  - 주기 점검 `risk.fallback_probe_interval_s`(기본 6시간, 0=끔, 감시견 시작 때 1회): 웹훅으로 `type=probe` 를 보내 실패하면 `FALLBACK_OUTAGE` 를 텔레그램으로 알립니다. 실제 알림의 대체 전송이 마지막 점검 성공 뒤 `ERROR` 로 끝나도 같은 장애로 봅니다.
  - **수신 확인**: `--fallback-test` 가 무작위 코드가 든 메시지를 웹훅으로 보내고, 사람이 받은 코드를 `--fallback-confirm <코드>` 로 넣어야 확인으로 기록됩니다. 보냈다는 것만으로는 확인이 아닙니다. 웹훅 주소가 바뀌거나 `risk.fallback_receipt_max_age_h`(기본 168시간)가 지나면 다시 해야 합니다. 상태는 `--watchdog-status` 의 `fallback_receipt`, `deploy_warnings` 에 나옵니다.
  - **빈 웹훅으로 실전 시작 거부**: `mode=real` 이고 `risk.alert_fallback_webhook` 이 비어 있으면 `python3 -m v29live` 가 락·네트워크 전에 종료 코드 2 로 거부하고 (`RestartPreventExitStatus=2`), `--check` 는 `BLOCKED:` 와 종료 코드 1 을 냅니다. 위험을 알고 진행하려면 `risk.allow_real_without_fallback_webhook=true` 를 명시해야 합니다.
- **읽기 전용 점검** `--watchdog-status`: 알림을 보내지 않고 감시견 상태 파일도 쓰지 않습니다. 상주 감시견이 도는 동안 수동 점검은 이것만 씁니다.

### 2) 복구 알림 정확성 (SIGKILL)

이전 검증에서 확인된 결함: 멈춤(`PROCESS_HANG`) 중 강제 종료하면 `PROCESS_DOWN` 과 함께 `RECOVERED:PROCESS_HANG` 이 나갔습니다. 감지 목록에서 키가 사라졌다는 것만으로 복구로 판단했기 때문입니다.

- **실행 판정**: 락 파일이 있으면 flock 보유가 기준입니다 (SIGKILL 때 커널이 풉니다). pid 만 살아 있는 것은 재사용된 pid 일 수 있어 실행 중으로 보지 않습니다.
- **프로세스 상태**: `RUNNING`, `HUNG`, `STARTING`(새 프로세스가 락은 잡았지만 heartbeat 가 아직 이전 것이거나 `phase=starting`; 유예 `max(heartbeat_stale_s, 120초)` 뒤엔 `PROCESS_HANG`), `DOWN`, `STOPPED_CLEAN`, `NOT_STARTED`. 매매 프로세스는 시작 대조 전에 `phase=starting` heartbeat 를 먼저 씁니다.
- **실행 단위 추적**: (pid, started_at) 으로 실행을 구분해 알림 종류를 나눕니다.
  - `PROCESS_RESTARTED`: 정상 종료 기록 없이 새 실행으로 바뀜. SIGKILL 과 재시작이 감시 주기 사이에 다 지나간 경우도 잡습니다.
  - `PROCESS_STARTED`: 정상 종료 뒤 새로 시작.
  - `PROCESS_STOPPED`: `clean_shutdown` 기록과 함께 종료.
- **사라진 경보 키 처리** (`Watchdog._clear_decision`):
  - `RECOVERED:*` 는 같은 프로세스가 `RUNNING`(생존신호 정상)인 상태에서 해소가 **연속 2회** 관측될 때만 냅니다.
  - 중단·멈춤·시작 중에는 관측할 수 없으므로 경보를 유지합니다.
  - `PROCESS_HANG` → `PROCESS_DOWN` 은 대체로 처리합니다. 복구 알림을 내지 않고, 중단 메시지에 "직전 멈춤 상태에서 중단됨" 을 붙입니다.
  - 재가동으로 사라진 키는 재가동 알림에 "이전 실행의 경보 해제(복구 아님)" 로 적습니다.
  - 정상 종료로 풀린 `PROCESS_DOWN` 은 `CLEARED:PROCESS_DOWN` 입니다.
- 복구·재가동·해제 알림에는 모두 "이 알림은 프로세스 재가동이나 주문 정합성을 확정하지 않습니다" 와 미정리 주문 수·HALT 수를 붙입니다.

### 3) 교착·지연 대비 코드 정리

- **알림 동기 전송 금지**: `AlertDispatcher` 는 `start()` 이후(백그라운드 모드) `enqueue_or_dispatch` 를 항상 아웃박스 적재로만 처리합니다. 알림 스레드가 죽어도 호출 스레드(감시기·시세·heartbeat)에서 동기 전송으로 바꾸지 않고, `sync_fallback_refused` 를 세고 heartbeat 의 `alerts.alive=false` 를 감시견이 `ALERT_WORKER_DOWN` 으로 알립니다. `Runner.tick()` 도 백그라운드 모드에서는 호출 스레드에서 `flush` 하지 않습니다. 의도적 `stop()` 뒤에는 예전처럼 동기 전송을 허용합니다 (종료 직전 알림).
- 시세 루프 판단은 시작 중 이전 heartbeat 값을 쓰지 않습니다 (`QUOTE_LOOP_HANG` 오판 방지).
- 남은 일 (다음 워커): 공유 DB 잠금·작업자 포화·실제 네트워크 장시간 지연을 **운영 설정 값**으로 시험하고 단축 시간값 시험과 구분해 기록.

### 4) 배포 준비

- `v29live/DEPLOY_CHECKLIST.md`: 최종 커밋·설정·계좌·`unknown_order_link=halt`·DB 경로·기존 백업 보존·유닛·수신 확인 대조표. 계좌번호·토큰·개인 경로는 적지 않았습니다.

### 새 설정 (`risk.*`)

| 키 | 뜻 | 기본값 |
|---|---|---|
| `watchdog_ping_url` | 감시견 dead-man ping URL (http/https) | `""` (경고) |
| `watchdog_ping_interval_s` | ping 간격 | 60 |
| `watchdog_stale_s` | 매매 프로세스가 감시견 정지로 판단하는 한도 | 120 |
| `expect_watchdog` | 매매 프로세스가 감시견 생존을 확인 | `null` (실전만 true) |
| `fallback_probe_interval_s` | 대체 웹훅 주기 점검 (0=끔) | 21600 |
| `fallback_receipt_max_age_h` | 수신 확인 유효 시간 (0=무기한) | 168 |
| `allow_real_without_fallback_webhook` | 빈 웹훅으로 실전 시작 허용 | `false` |

### 시험 (`v29live/tests/test_item70.py`, 가짜 객체만)

| 묶음 | 확인한 것 |
|---|---|
| `TestSigkillRecoveryClassification` | 실제 자식 프로세스 + flock + SIGKILL. 멈춤 중 SIGKILL → `PROCESS_DOWN` 만, `RECOVERED:PROCESS_HANG` 없음 (이전 결함 재현 시험). pid 재사용 모사에도 DOWN. 재시작 → `PROCESS_RESTARTED`. 감시 주기 사이 재시작 감지. 정상 종료 → `PROCESS_STOPPED` → `PROCESS_STARTED`. 정상 종료 기록 해제 → `CLEARED`. 시작 중 이전 heartbeat → `STARTING`(유예 뒤 HANG) |
| `TestRecoveryNeedsPositiveEvidence` | 멈춤·중단 중 사라진 `KIWOOM_OUTAGE` 는 유지, 같은 프로세스에서 2회 연속 관측 뒤에만 RECOVERED |
| `TestAlertsNeverSynchronousInBackground` | 텔레그램 전송이 막힌 동안 메인·감시기 이름 스레드의 알림 호출이 즉시 반환. `sendMessage` 는 `v29-alerts` 스레드에서만. 알림 스레드 사망 시 동기 전송 0건, `tick()` 동기 flush 0건, 감시견 `ALERT_WORKER_DOWN` |
| `TestFallbackChannelProbeAndReceipt` | 점검 실패 → 텔레그램으로 `FALLBACK_OUTAGE`, 복구. 수신 확인 코드 흐름(오답·재사용·만료·주소 변경·전송 실패) |
| `TestWatchdogOwnLiveness` | `READY=1`/`WATCHDOG=1` 은 점검 성공 때만, 실제 AF_UNIX 소켓 수신, ping 간격·실패·수동 점검 무 ping, 매매 프로세스의 감시견 정지 감지 |
| `TestRealStartBlockedWithoutFallbackWebhook` | 실전 + 빈 웹훅 → 락·네트워크 전에 종료 코드 2, `--check` 1 |
| `TestSystemdUnitFiles` | 유닛 독립성·감독 설정·개인정보 없음, `--watchdog-status` 읽기 전용, `--notify-unit-failure` 대체 전달 |

기존 시험 3곳은 새 의미에 맞게 고쳤습니다 (`test_independent_monitoring.py`):
- 정상 종료 해제는 `CLEARED:PROCESS_DOWN` 입니다.
- 중단 뒤 새 실행은 `PROCESS_RESTARTED` 입니다.
- 같은 pid 의 HANG 해소는 2회째 관측에서 `RECOVERED` 를 냅니다.
