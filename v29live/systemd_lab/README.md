# item 71 — 격리 환경 systemd 실측 도구 (주문 없음)

감시견 배포 유닛 구조(Type=notify·WatchdogSec·OnFailure·Restart)가 **실제 systemd 에서** 동작하는지,
dead-man 경보와 대체 웹훅 수신이 실제로 닿는지 잰다. 실전 유닛·설정·DB·계좌·키는 쓰지 않는다.

## 격리 원칙

| 항목 | 이 도구 |
|---|---|
| 유닛 | 사용자 유닛(`systemctl --user`)만. 이름은 모두 `v29-item71-test-` 로 시작. 다른 이름이 들어가면 `sctl()` 이 거부한다 |
| 설치 위치 | `~/.config/systemd/user/v29-item71-test-*` (시험이 끝나면 지움) |
| 데이터 | `/tmp/v29-item71-test-lab-XXXX/` 임시 디렉터리: 설정·임시 DB·락·heartbeat·수신 기록 |
| 매매 프로세스 | **가짜**(`lab.py trader-stub`): 락과 heartbeat 만 쓴다. 키움 클라이언트·Runner·주문·매매 루프 없음 |
| 감시견 | 실제 `v29live.watchdog` 코드. 임시 설정(mode=dryrun, 텔레그램 비움, 키 파일 비움) |
| 웹훅·dead-man | `127.0.0.1` 가짜 수신기(`lab.py receiver`). 외부 네트워크 없음 |
| 실전 경로 차단 | `validate_lab()`: 경로가 임시 디렉터리 밖이거나 `/etc|/var/lib|/opt/kiwoom-v29-live`, 웹훅·ping 이 loopback 이 아님, 텔레그램·키움 키 설정 있음, mode=real 이면 중단 |
| 부하 | 프로세스 4개(수신기·가짜 매매·감시견·알림 oneshot), 점검 주기 1초. 부하 시험 아님 |

**왜 사용자 유닛인가**: 시스템 유닛은 root 권한과 `/etc/systemd/system` 수정이 필요하고, 같은 서버의 실전 봇 유닛과
같은 공간에 놓인다. 확인할 기능(Type=notify, WatchdogSec, OnFailure, Restart, 강제 종료)은 사용자 매니저에서도 같은
코드로 동작하므로 시스템 유닛은 쓰지 않는다. 사용자 매니저는 linger 로 이미 떠 있다(`lab.py check` 로 확인).

**운영 유닛과 다른 점** (결과를 운영에 옮길 때 감안):
- `User=` 없음(사용자 매니저는 자기 사용자로 실행), `StateDirectory=` 대신 임시 경로, `ProtectSystem=`·`PrivateTmp=`·
  `NoNewPrivileges=` 없음(사용자 매니저에서 네임스페이스 제약이 다름).
- 시험 시간을 줄이려고 `WatchdogSec=6`(운영 60), `RestartSec=2`(운영 10), `watchdog_poll_s=1`(운영 10),
  dead-man 판정 5초(외부 서비스에서는 보통 수 분).
- `After=network-online.target` 은 사용자 매니저에서 의미가 없어 뺐다.
- 시스템 매니저의 OnFailure/Restart 동작은 같은 systemd 249 코드지만 **시스템 유닛으로는 재지 않았다**.

## 사용법

```bash
cd <저장소>
python3 v29live/systemd_lab/lab.py check        # 설치 없이 사전 점검 (사용자 매니저·남은 시험 유닛·남은 임시 폴더)
python3 v29live/systemd_lab/lab.py selftest     # systemd 없이 같은 사슬을 자식 프로세스로 검증 (도구 점검용)

# 실측 (유닛 설치 → 측정 → 성공·실패와 무관하게 정리). 사람 확인 단계에서 코드를 입력받는다.
python3 v29live/systemd_lab/lab.py run --confirm v29-item71-test
#   --receipt human|auto|skip   대체 웹훅 수신 코드 확인 방법 (기본 human). auto 는 프로그램이 수신 기록에서
#                               코드를 읽어 확인한다: 수신 경로 확인이지 '사람 확인'이 아니다 (결과에 AUTO 로 표시)
#   --out <저장소 밖 폴더>       결과 저장 위치 (기본 ~/v29-item71-lab-results/<시각>/)

python3 v29live/systemd_lab/lab.py cleanup      # 중간에 끊겼을 때 남은 시험 유닛·임시 폴더 정리 (언제든 안전)
```

`run` 은 `atexit`·SIGINT/SIGTERM/SIGHUP 처리기에서 정리한다. SIGKILL 로 `run` 자체가 죽으면 `cleanup` 을 직접 실행한다.
정리 뒤 `v29-item71-test-*` 유닛 파일·로드된 유닛이 남지 않았는지 다시 확인해 결과에 `cleanup.ok` 로 남긴다.

## 측정 단계 (`run`)

| # | 단계 | 무엇을 재나 | 통과 기준 |
|---|---|---|---|
| 1 | install | 렌더링한 유닛 5개를 사용자 유닛 폴더에 쓰고 daemon-reload | 오류 없음 |
| 2 | webhook_receiver_start | 가짜 수신기 기동 | 시작 기록 |
| 3 | trader_stub_start | 가짜 매매 기동, heartbeat 생성 | heartbeat 파일 |
| 4 | watchdog_ready_notify | 감시견 `Type=notify` READY=1 까지 걸린 시간 | active |
| 4 | deadman_ping_received | 감시견 → 수신기 dead-man ping | ping 수신 |
| 5 | fallback_test_sent / human_code_check | `--fallback-test` 로 보낸 코드를 **사람이 수신 기록 파일에서 직접 읽어** 입력 → `--fallback-confirm` | 확인 기록 |
| 6 | trader_sigkill_* | 가짜 매매 SIGKILL → PROCESS_DOWN 대체 웹훅 수신 시간, Restart=on-failure 재시작 시간, PROCESS_RESTARTED 알림 | 셋 다 수신 |
| 6 | trader_onfailure_on_auto_restart | 자동 재시작되는 실패에서 OnFailure 가 불리는지 (관측값) | 기록만 |
| 7 | cancel_unconfirmed_alert | 임시 DB 에 '취소 결과 미기록' 주문을 넣었을 때 감시견 CANCEL_UNCONFIRMED 수신 시간 | 수신 |
| 8 | watchdogsec_hang_killed_restarted | 감시견 SIGSTOP(멈춤) → WatchdogSec 초과 → systemd 강제 종료·재시작 시간. `Result` 는 재시작 대기 중에 관측(재시작 뒤엔 success 로 돌아감) | `Result=watchdog` 관측 + 새 pid |
| 8 | watchdog_stoppost_alert_on_watchdog_timeout | 감시견 유닛 `ExecStopPost=… --notify-unit-stop %n` → `UNIT_STOPPED_ABNORMAL result=watchdog` 대체 웹훅 | 수신 |
| 8 | deadman_alarm_on_watchdog_hang | 멈춘 동안 ping 끊김 → 수신기 DEADMAN_ALARM 시간 | 경보 |
| 8 | watchdog_onfailure_on_watchdog_timeout | WatchdogSec 실패에서 OnFailure 가 불리는지 (관측값) | 기록만 |
| 9 | watchdog_sigkill_restart / _onfailure | 감시견 SIGKILL → Restart=always 재시작, OnFailure 관측 | 새 pid |
| 9 | watchdog_stoppost_alert_on_sigkill | ExecStopPost → `UNIT_STOPPED_ABNORMAL result=signal` | 수신 |
| 10 | deadman_alarm_on_watchdog_stop | 감시견 정지(서버·감시견 전체 중단 흉내) → DEADMAN_ALARM | 경보 |
| 10 | watchdog_clean_stop_no_stoppost_alert | 정상 stop(SERVICE_RESULT=success)에서 ExecStopPost 가 알리지 않음 | 오경보 없음 |
| 11 | onfailure_unit_alert_received | 곧바로 실패하는 유닛 → `alert@` 유닛 → `--notify-unit-failure` → 대체 웹훅 | 수신 |
| 12 | trader_clean_stop_distinguished | 가짜 매매 SIGTERM(정상 종료) → PROCESS_STOPPED, PROCESS_DOWN 아님 | 구분됨 |
| - | cleanup | 유닛·`alert@` 슬라이스·임시 폴더·이 시험의 apport 크래시 보고서 삭제, 남은 것 없음 확인 | clean |

**OnFailure 실측 결과 (2단계, systemd 249)**: 자동 재시작되는 실패(매매 SIGKILL, 감시견 WatchdogSec 타임아웃·SIGKILL)에서는
OnFailure 가 불리지 않았고, 곧바로 failed 가 되는 유닛(failer)에서만 불렸다. 그래서 감시견 유닛에 `ExecStopPost`
(`--notify-unit-stop %n`, `SERVICE_RESULT` 가 success 가 아니면 알림)를 넣었다. 운영 유닛(`v29live/systemd/`)도 같다.

**정리 대상이 더 있는 이유**
- `alert@` 템플릿 인스턴스를 시작하면 사용자 매니저가 `app-v29\x2ditem71\x2dtest\x2dalert.slice` 를 만들고 비어도 active 로
  남긴다. `cleanup` 이 서비스 정지 뒤 이 슬라이스를 멈춘다(이 이름만 접두사 예외로 허용).
- WatchdogSec 타임아웃은 SIGABRT 로 죽이므로(운영과 같은 기본값) Ubuntu apport 가 `/var/crash/_usr_bin_python3.*.crash` 를
  남긴다. `cleanup` 은 내 uid 소유이고 `ProcCmdline` 에 시험 임시 폴더 접두사가 든 보고서만 지운다. `check` 는 남은 것이
  있으면 실패한다.

"관측값" 단계(`expected_unknown`)는 systemd 버전에 따라 결과가 다를 수 있어 실패로 세지 않고 결과를 그대로 적는다.
OnFailure 가 자동 재시작에서 안 불리면, 그 경로의 감지는 dead-man ping 과 감시견 자신의 재시작 알림에 의존한다는 뜻이다.

결과: `--out` 폴더의 `results.json`, `summary.md`, `received.jsonl`(수신 원본). 로컬 경로가 들어가므로 저장소에 넣지 않는다.
