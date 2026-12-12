#!/usr/bin/env python3
"""Item 71 할 일 1: 격리 환경 systemd 실측 도구 (주문 없음).

이 스크립트는 '시험 전용' 사용자 유닛(systemctl --user, 이름 접두사 v29-item71-test-)만 설치·조작·삭제한다.
실전 유닛·서비스·프로세스, 실전 설정·DB·계좌·키는 읽지도 바꾸지도 않는다.

구성 (모두 임시 디렉터리 안, 127.0.0.1 만 사용):
- v29-item71-test-webhook.service : 로컬 가짜 웹훅 수신기 (대체 알림 웹훅 + dead-man ping 수신, dead-man 경보 판정)
- v29-item71-test-trader.service  : 가짜 매매 프로세스 (락·heartbeat 만 씀. 키움 클라이언트·매매 루프·주문 없음)
- v29-item71-test-watchdog.service: 실제 감시견(v29live.watchdog) Type=notify + WatchdogSec + OnFailure
- v29-item71-test-alert@.service  : OnFailure 알림 유닛 (실제 --notify-unit-failure 경로)
- v29-item71-test-failer.service  : 곧바로 실패하는 유닛 (OnFailure 단독 확인용)

하위 명령:
  check     설치 없이 사전 점검만 (사용자 매니저 연결·이름 충돌·포트)
  selftest  systemd 없이 같은 사슬(수신기·가짜 매매·감시견)을 자식 프로세스로 돌려 도구 자체를 검증
  run       유닛을 설치하고 실측한 뒤, 성공·실패와 무관하게 정리 (결과 JSON·요약 MD 를 --out 에 저장)
  cleanup   남은 v29-item71-test-* 유닛과 임시 디렉터리를 지운다 (언제 실행해도 안전)
  receiver / trader-stub   유닛이 실행하는 내부 명령
"""
import argparse
import atexit
import glob
import http.server
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

PREFIX = "v29-item71-test-"
UNITS = ("webhook", "trader", "watchdog", "failer")
TEMPLATE_UNIT = PREFIX + "alert@.service"
LAB_TMP_PREFIX = PREFIX + "lab-"
# 템플릿 인스턴스(alert@)를 시작하면 사용자 매니저가 이 슬라이스를 만든다. 비어도 active 로 남으므로 정리 대상이다.
ALERT_SLICE = "app-" + (PREFIX + "alert").replace("-", "\\x2d") + ".slice"
KST = timezone(timedelta(hours=9))
# 실전 경로로 보이면 거부한다 (이 도구는 임시 디렉터리만 쓴다)
FORBIDDEN_PATH_PARTS = ("/etc/kiwoom-v29-live", "/var/lib/kiwoom-v29-live", "/opt/kiwoom-v29-live")


def now_iso():
    return datetime.now(KST).isoformat(timespec="milliseconds")


def user_unit_dir():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "systemd", "user")


def user_env():
    env = dict(os.environ)
    if not env.get("XDG_RUNTIME_DIR"):
        cand = "/run/user/%d" % os.getuid()
        if os.path.isdir(cand):
            env["XDG_RUNTIME_DIR"] = cand
    if not env.get("DBUS_SESSION_BUS_ADDRESS") and env.get("XDG_RUNTIME_DIR"):
        bus = os.path.join(env["XDG_RUNTIME_DIR"], "bus")
        if os.path.exists(bus):
            env["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=" + bus
    return env


def unit_name(short):
    return PREFIX + short + ".service"


def assert_test_unit(name):
    if not (name.startswith(PREFIX) or name == ALERT_SLICE):
        raise SystemExit("거부: 시험 전용 접두사(%s)가 아닌 유닛 %r" % (PREFIX, name))


def sctl(*args, check=False, capture=True, timeout=30):
    """systemctl --user. 유닛 이름 인자는 반드시 시험 접두사여야 한다."""
    for a in args:
        if a.endswith((".service", ".target", ".slice")):
            assert_test_unit(a)
    cmd = ["systemctl", "--user"] + list(args)
    r = subprocess.run(cmd, env=user_env(), capture_output=capture, text=True, timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError("%s -> %s %s" % (" ".join(cmd), r.returncode, (r.stderr or "").strip()))
    return r


def daemon_reload():
    r = subprocess.run(["systemctl", "--user", "daemon-reload"], env=user_env(), capture_output=True, text=True,
                       timeout=60)
    if r.returncode != 0:
        raise RuntimeError("daemon-reload 실패: %s" % r.stderr.strip())


def show(name, *props):
    assert_test_unit(name)
    r = sctl("show", name, "-p", ",".join(props))
    out = {}
    for line in (r.stdout or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# ---------------------------------------------------------------- 수신기 (receiver)
class _Recv:
    def __init__(self, out_path, deadman_timeout_s):
        self.out_path = out_path
        self.deadman_timeout_s = deadman_timeout_s
        self.lock = threading.Lock()
        self.last_ping = None
        self.alarmed = False

    def write(self, rec):
        rec.setdefault("recv_at", now_iso())
        rec.setdefault("recv_epoch", time.time())
        with self.lock:
            with open(self.out_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())

    def deadman_loop(self):
        while True:
            time.sleep(0.5)
            with self.lock:
                last, alarmed = self.last_ping, self.alarmed
            if last is None:
                continue
            gap = time.time() - last
            if gap > self.deadman_timeout_s and not alarmed:
                with self.lock:
                    self.alarmed = True
                self.write({"kind": "DEADMAN_ALARM", "gap_s": round(gap, 2), "last_ping_epoch": last,
                            "timeout_s": self.deadman_timeout_s})


def cmd_receiver(a):
    """127.0.0.1 전용 가짜 웹훅. POST /webhook (대체 알림), POST /ping (dead-man), GET /health."""
    st = _Recv(a.out, a.deadman_timeout_s)

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *x):
            pass

        def _reply(self, code, body=b'{"ok":true}'):
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._reply(200 if self.path == "/health" else 404)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            if self.path == "/ping":
                with st.lock:
                    resumed = st.alarmed
                    st.last_ping = time.time()
                    st.alarmed = False
                st.write({"kind": "PING"})
                if resumed:
                    st.write({"kind": "DEADMAN_RESUMED"})
                return self._reply(200)
            if self.path == "/webhook":
                try:
                    payload = json.loads(raw.decode("utf-8") or "{}")
                except ValueError:
                    payload = {"raw": raw.decode("utf-8", "replace")}
                st.write({"kind": "WEBHOOK", "payload": payload})
                return self._reply(200)
            self._reply(404)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", a.port), H)
    threading.Thread(target=st.deadman_loop, daemon=True).start()
    st.write({"kind": "RECEIVER_START", "pid": os.getpid(), "port": a.port})
    signal.signal(signal.SIGTERM, lambda *x: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


# ---------------------------------------------------------------- 가짜 매매 프로세스 (trader-stub)
def cmd_trader_stub(a):
    """락을 잡고 heartbeat 만 쓴다. 키움 클라이언트·Runner·주문·매매 루프 없음. SIGTERM 이면 clean_shutdown 기록."""
    from v29live import config as C
    from v29live.lock import AlreadyRunning, SingleInstance

    cfg = C.load(a.config)
    try:
        lk = SingleInstance(cfg["lock_path"]).acquire()
    except AlreadyRunning as e:
        print(str(e), file=sys.stderr)
        return 3
    hb_path = C.resolve_heartbeat_path(cfg)
    started = datetime.now(KST).isoformat(timespec="seconds")
    stop = {"v": False}
    seq = [0]

    def write(clean=False):
        seq[0] += 1
        n = datetime.now(KST)
        ep = n.timestamp()
        payload = {
            "pid": os.getpid(), "mode": cfg["mode"], "at": n.isoformat(timespec="seconds"), "epoch": ep,
            "seq": seq[0], "started_at": started, "phase": "stopped" if clean else "running",
            "clean_shutdown": clean, "lab_stub": True,
            "watcher": {"epoch": ep, "at": n.isoformat(timespec="seconds"), "oldest_in_flight_s": 0.0},
            "quote_loop": {"epoch": ep, "at": n.isoformat(timespec="seconds"), "errors": 0,
                           "last_ok_at": n.isoformat(timespec="seconds"), "last_error": None},
            "alerts": {}, "open_orders": None, "halts": {},
        }
        tmp = hb_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, hb_path)

    signal.signal(signal.SIGTERM, lambda *x: stop.update(v=True))
    while not stop["v"]:
        write()
        time.sleep(a.interval)
    write(clean=True)
    lk.release()
    return 0


# ---------------------------------------------------------------- 임시 환경
def make_lab(base=None, port=None):
    lab = tempfile.mkdtemp(prefix=LAB_TMP_PREFIX, dir=base)
    port = port or free_port()
    cfg = {
        "mode": "dryrun",
        "quote_env": "mock",
        "account_no": "",
        "account_label": "lab",
        "kiwoom": {"appkey_file": "", "secretkey_file": "", "timeout_s": 10},
        "db_path": os.path.join(lab, "v29lab.db"),
        "lock_path": os.path.join(lab, "v29lab.lock"),
        "log_path": os.path.join(lab, "v29lab.log"),
        "heartbeat_path": os.path.join(lab, "v29lab.heartbeat.json"),
        "telegram": {"token": "", "token_file": "", "chat_id": "", "poll": False},
        "risk": {
            "daily_loss_limit_pct": 5.0,
            "heartbeat_stale_s": 6,
            "watch_interval_s": 2,
            "watchdog_poll_s": 1,
            "watchdog_alert_cooldown_s": 5,
            "watchdog_ping_url": "http://127.0.0.1:%d/ping" % port,
            "watchdog_ping_interval_s": 1,
            "alert_fallback_webhook": "http://127.0.0.1:%d/webhook" % port,
            "fallback_probe_interval_s": 0,
            "query_failure_alert_s": 10,
        },
        "symbols": [{"code": "475050", "name": "LAB", "seed": 1000000, "core_ratio": 0.19,
                     "market": "KOSPI", "etf": True}],
    }
    cfg_path = os.path.join(lab, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    # 임시 DB 스키마 생성 (주문 없음)
    from v29live.store import Store
    Store(cfg["db_path"]).close()
    meta = {"lab": lab, "port": port, "config": cfg_path, "received": os.path.join(lab, "received.jsonl"),
            "created_at": now_iso()}
    with open(os.path.join(lab, "lab.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)
    validate_lab(meta)
    return meta


def validate_lab(meta):
    """격리 확인: 모든 경로가 임시 디렉터리 안, 웹훅·ping 은 127.0.0.1, 텔레그램 비어 있음, 실전 아님."""
    from v29live import config as C
    cfg = C.load(meta["config"])
    lab = os.path.realpath(meta["lab"])
    problems = []
    if not os.path.basename(lab).startswith(LAB_TMP_PREFIX):
        problems.append("lab dir name")
    for k in ("db_path", "lock_path", "log_path", "heartbeat_path"):
        p = os.path.realpath(cfg[k])
        if not p.startswith(lab + os.sep):
            problems.append("%s outside lab: %s" % (k, p))
        if any(x in p for x in FORBIDDEN_PATH_PARTS):
            problems.append("%s looks like production" % k)
    if cfg["mode"] == "real":
        problems.append("mode=real")
    for k in ("alert_fallback_webhook", "watchdog_ping_url"):
        if not cfg["risk"][k].startswith("http://127.0.0.1:"):
            problems.append("%s not loopback" % k)
    t = cfg.get("telegram") or {}
    if t.get("token") or t.get("token_file") or t.get("chat_id"):
        problems.append("telegram configured")
    if (cfg.get("kiwoom") or {}).get("appkey_file") or (cfg.get("kiwoom") or {}).get("secretkey_file"):
        problems.append("kiwoom key files configured")
    if problems:
        raise SystemExit("격리 확인 실패: %s" % problems)
    return True


def render_units(meta, py=sys.executable):
    src = os.path.join(HERE, "units")
    out = {}
    for path in sorted(glob.glob(os.path.join(src, PREFIX + "*.service.in"))):
        name = os.path.basename(path)[:-3]
        assert_test_unit(name)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        for k, v in (("@PY@", py), ("@REPO@", REPO), ("@LAB@", meta["lab"]), ("@CFG@", meta["config"]),
                     ("@PORT@", str(meta["port"])), ("@LABPY@", os.path.join(HERE, "lab.py")),
                     ("@RECEIVED@", meta["received"])):
            text = text.replace(k, v)
        if re.search(r"@[A-Z]+@", text):
            raise RuntimeError("치환되지 않은 자리표시자: %s" % name)
        out[name] = text
    return out


# ---------------------------------------------------------------- 수신 기록 읽기
def read_received(path):
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
    except FileNotFoundError:
        pass
    return out


def wait_for(pred, timeout, step=0.2):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        v = pred()
        if v:
            return v, time.monotonic() - t0
        time.sleep(step)
    return None, None


def webhook_kind(rec):
    p = rec.get("payload") or {}
    return p.get("kind") or ""


def find_webhook(path, since_epoch, needle):
    """since_epoch 이후 받은 대체 웹훅 중 kind 나 msg 에 needle 이 든 첫 기록."""
    for r in read_received(path):
        if r.get("kind") != "WEBHOOK" or r.get("recv_epoch", 0) < since_epoch:
            continue
        p = r.get("payload") or {}
        if needle in str(p.get("kind") or "") or needle in str(p.get("msg") or ""):
            return r
    return None


def find_alert(path, since_epoch, kind, unit):
    """since_epoch 이후 받은 대체 웹훅 중 payload kind 가 정확히 kind 이고 msg 에 unit 이 든 첫 기록.

    OnFailure(UNIT_FAILED)와 ExecStopPost(UNIT_STOPPED_ABNORMAL)는 둘 다 유닛 이름을 담으므로 kind 로 구분한다.
    """
    for r in read_received(path):
        if r.get("kind") != "WEBHOOK" or r.get("recv_epoch", 0) < since_epoch:
            continue
        p = r.get("payload") or {}
        if p.get("kind") == kind and unit in str(p.get("msg") or ""):
            return r
    return None


def find_kind(path, since_epoch, kind):
    for r in read_received(path):
        if r.get("kind") == kind and r.get("recv_epoch", 0) >= since_epoch:
            return r
    return None


def seed_cancel_unconfirmed(cfg_path, age_s=60):
    """임시 DB 에 '취소 의도 기록 뒤 결과 미기록' 주문 1건을 넣는다 (CANCELING, cancel_pending=1)."""
    from v29live import config as C
    from v29live.store import Store
    cfg = C.load(cfg_path)
    s = Store(cfg["db_path"])
    try:
        n = datetime.now(KST)
        at = (n - timedelta(seconds=age_s)).isoformat(timespec="seconds")
        oid = s.new_order("475050", "B", 1, 1000, "SENDING", at, n.date().isoformat(), 600, "dryrun", "lab")
        s.update_order(oid, state="ACCEPTED", ord_no="0000001", submitted_at=at)
        s.claim_cancel(oid, at)
        return oid
    finally:
        s.close()


def resolve_seeded(cfg_path, oid):
    from v29live import config as C
    from v29live.store import Store
    cfg = C.load(cfg_path)
    s = Store(cfg["db_path"])
    try:
        s.mark_done(oid, 0, 0.0, datetime.now(KST).isoformat(timespec="seconds"))
    finally:
        s.close()


# ---------------------------------------------------------------- check / cleanup
def existing_test_units():
    files = sorted(glob.glob(os.path.join(user_unit_dir(), PREFIX + "*")))
    r = sctl("list-units", "--all", "--plain", "--no-legend", PREFIX + "*")
    loaded = [ln.split()[0] for ln in (r.stdout or "").splitlines() if ln.strip()]
    r = sctl("list-units", "--all", "--plain", "--no-legend", ALERT_SLICE)
    loaded += [ln.split()[0] for ln in (r.stdout or "").splitlines() if ln.strip()]
    return files, [u for u in loaded if u.startswith(PREFIX) or u == ALERT_SLICE]


def cmd_check(a=None):
    res = {"at": now_iso(), "ok": True, "notes": []}
    env = user_env()
    res["xdg_runtime_dir"] = bool(env.get("XDG_RUNTIME_DIR"))
    r = subprocess.run(["systemctl", "--version"], capture_output=True, text=True)
    res["systemd_version"] = (r.stdout or "").splitlines()[0] if r.stdout else None
    r = subprocess.run(["systemctl", "--user", "is-system-running"], env=env, capture_output=True, text=True)
    res["user_manager"] = (r.stdout or r.stderr or "").strip()
    if r.returncode not in (0, 1) or "Failed to connect" in (r.stderr or ""):
        res["ok"] = False
        res["notes"].append("사용자 systemd 매니저에 연결할 수 없음 (loginctl enable-linger 또는 로그인 세션 필요)")
    else:
        files, loaded = existing_test_units()
        res["leftover_files"] = files
        res["leftover_units"] = loaded
        if files or loaded:
            res["ok"] = False
            res["notes"].append("이전 시험 유닛이 남아 있음: lab.py cleanup 먼저 실행")
    res["leftover_lab_dirs"] = sorted(glob.glob(os.path.join(tempfile.gettempdir(), LAB_TMP_PREFIX + "*")))
    res["leftover_crash_reports"] = lab_crash_reports()
    if res["leftover_lab_dirs"] or res["leftover_crash_reports"]:
        res["ok"] = False
        res["notes"].append("이전 시험 임시 폴더·크래시 보고서가 남아 있음: lab.py cleanup 먼저 실행")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


CRASH_DIR = "/var/crash"


def lab_crash_reports():
    """이 시험(임시 lab 경로가 명령줄에 든 프로세스)이 남긴 apport 크래시 보고서만 찾는다.

    WatchdogSec 타임아웃은 systemd 가 SIGABRT 로 죽이므로(운영과 같은 기본값) Ubuntu 에서는 apport 가
    /var/crash 에 보고서를 남긴다. 내 uid 소유이고 ProcCmdline 에 시험 임시 폴더 접두사가 든 것만 대상이다.
    """
    out = []
    for f in sorted(glob.glob(os.path.join(CRASH_DIR, "*.crash"))):
        try:
            if os.stat(f).st_uid != os.getuid():
                continue
            with open(f, "rb") as fh:
                head = fh.read(65536)
        except OSError:
            continue
        for line in head.split(b"\n"):
            if line.startswith(b"ProcCmdline:") and LAB_TMP_PREFIX.encode() in line:
                out.append(f)
                break
    return out


def cleanup(lab=None, quiet=False):
    """시험 접두사 유닛만 멈추고 지운다. 실패해도 계속 진행하고 남은 것을 보고한다."""
    report = {"at": now_iso(), "stopped": [], "removed_files": [], "removed_dirs": [], "errors": []}
    try:
        _, loaded = existing_test_units()
    except Exception as e:
        loaded = []
        report["errors"].append("list-units: %s" % e)
    names = sorted(set(loaded) | {unit_name(u) for u in UNITS})
    for n in names:
        if n == ALERT_SLICE:
            continue   # 서비스가 모두 멈춘 뒤 맨 끝에 멈춘다
        try:
            sctl("stop", n, timeout=60)
            sctl("disable", n)
            report["stopped"].append(n)
        except Exception as e:
            report["errors"].append("stop %s: %s" % (n, e))
    try:
        r = sctl("stop", ALERT_SLICE, timeout=60)
        if r.returncode == 0:
            report["stopped"].append(ALERT_SLICE)
    except Exception as e:
        report["errors"].append("stop %s: %s" % (ALERT_SLICE, e))
    for n in names:
        try:
            sctl("reset-failed", n)
        except Exception:
            pass
    for f in sorted(glob.glob(os.path.join(user_unit_dir(), PREFIX + "*"))):
        try:
            if os.path.isdir(f):
                shutil.rmtree(f)
            else:
                os.remove(f)
            report["removed_files"].append(f)
        except OSError as e:
            report["errors"].append("rm %s: %s" % (f, e))
    try:
        daemon_reload()
    except Exception as e:
        report["errors"].append(str(e))
    dirs = [lab] if lab else []
    dirs += glob.glob(os.path.join(tempfile.gettempdir(), LAB_TMP_PREFIX + "*"))
    for d in sorted(set(x for x in dirs if x)):
        if os.path.basename(os.path.realpath(d)).startswith(LAB_TMP_PREFIX) and os.path.isdir(d):
            shutil.rmtree(d, ignore_errors=True)
            report["removed_dirs"].append(d)
    report["removed_crash_reports"] = []
    for f in lab_crash_reports():
        try:
            os.remove(f)
            report["removed_crash_reports"].append(f)
        except OSError as e:
            report["errors"].append("rm %s: %s" % (f, e))
    try:
        files, loaded = existing_test_units()
        report["left_files"], report["left_units"] = files, loaded
    except Exception as e:
        report["errors"].append("verify: %s" % e)
    report["left_lab_dirs"] = sorted(glob.glob(os.path.join(tempfile.gettempdir(), LAB_TMP_PREFIX + "*")))
    report["left_crash_reports"] = lab_crash_reports()
    report["clean"] = not (report.get("left_files") or report.get("left_units") or report["left_lab_dirs"]
                           or report["left_crash_reports"])
    if not quiet:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return report


def cmd_cleanup(a):
    rep = cleanup()
    return 0 if rep["clean"] else 1


# ---------------------------------------------------------------- run (실측)
class Recorder:
    def __init__(self):
        self.steps = []

    def step(self, name, ok, **kw):
        rec = {"step": name, "ok": bool(ok), "at": now_iso()}
        rec.update(kw)
        self.steps.append(rec)
        print("[%s] %-28s %s" % ("OK " if ok else "BAD", name,
                                 json.dumps({k: v for k, v in kw.items() if k != "detail"}, ensure_ascii=False)),
              flush=True)
        return rec


def main_pid(name):
    try:
        return int(show(name, "MainPID").get("MainPID") or 0)
    except ValueError:
        return 0


def human_receipt_check(meta, rec, mode):
    """대체 웹훅 수신 확인: 사람이 수신기 기록에서 코드를 직접 읽어 입력한다 (자동 모드는 '사람 확인 아님'으로 표시)."""
    from v29live import config as C  # noqa: F401
    py = sys.executable
    t0 = time.time()
    r = subprocess.run([py, "-X", "utf8", "-m", "v29live.watchdog", "--config", meta["config"], "--fallback-test"],
                       cwd=REPO, capture_output=True, text=True, timeout=60)
    got, dt = wait_for(lambda: find_webhook(meta["received"], t0, "RECEIPT_TEST"), 15)
    rec.step("fallback_test_sent", r.returncode == 0 and got is not None, latency_s=dt,
             detail=(r.stdout + r.stderr)[-400:])
    if got is None:
        return
    if mode == "skip":
        rec.step("human_code_check", False, status="SKIPPED (사람 확인 안 함)")
        return
    if mode == "auto":
        m = re.search(r"--fallback-confirm (\S+)", str((got.get("payload") or {}).get("msg") or ""))
        code = m.group(1) if m else ""
        status = "AUTO (사람 확인 아님)"
    else:
        print("\n=== 사람 확인 단계 ===")
        print("수신기 기록 파일을 직접 열어 RECEIPT_TEST 의 code 값을 읽어 입력하세요:")
        print("  %s" % meta["received"])
        print("(이 프로그램은 코드를 화면에 출력하지 않습니다)")
        code = input("받은 코드: ").strip()
        status = "HUMAN"
    r2 = subprocess.run([py, "-X", "utf8", "-m", "v29live.watchdog", "--config", meta["config"],
                         "--fallback-confirm", code], cwd=REPO, capture_output=True, text=True, timeout=60)
    rec.step("human_code_check", r2.returncode == 0, status=status, detail=(r2.stdout + r2.stderr)[-300:])


def cmd_run(a):
    if a.confirm != "v29-item71-test":
        raise SystemExit("실측은 유닛을 설치합니다. --confirm v29-item71-test 를 붙여 실행하세요.")
    if cmd_check() != 0:
        raise SystemExit("사전 점검 실패 (위 notes 참고)")
    rec = Recorder()
    meta = make_lab(port=a.port)
    state = {"cleaned": False}
    out_dir = os.path.abspath(a.out or os.path.join(os.path.expanduser("~"), "v29-item71-lab-results",
                                                    datetime.now(KST).strftime("%Y%m%d-%H%M%S")))
    if out_dir.startswith(REPO + os.sep):
        raise SystemExit("--out 은 저장소 밖이어야 합니다 (결과에 로컬 경로가 들어감)")
    os.makedirs(out_dir, exist_ok=True)

    def do_cleanup(*_):
        if state["cleaned"]:
            return
        state["cleaned"] = True
        # 정리 전에 수신 기록을 결과 폴더로 복사
        try:
            shutil.copy(meta["received"], os.path.join(out_dir, "received.jsonl"))
        except OSError:
            pass
        rep = cleanup(lab=meta["lab"], quiet=True)
        rec.step("cleanup", rep["clean"], left_files=rep.get("left_files"), left_units=rep.get("left_units"),
                 left_lab_dirs=rep.get("left_lab_dirs"), left_crash_reports=rep.get("left_crash_reports"),
                 removed_crash_reports=len(rep.get("removed_crash_reports") or []), errors=rep["errors"])
        write_results(out_dir, rec, meta)

    atexit.register(do_cleanup)
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *x: (do_cleanup(), os._exit(130)))
    try:
        run_steps(a, meta, rec)
    except Exception as e:
        rec.step("aborted", False, error="%s: %s" % (type(e).__name__, e))
    finally:
        do_cleanup()
    bad = [s for s in rec.steps if not s["ok"] and not s.get("expected_unknown")]
    print("\n결과: %s (실패 %d건)  -> %s" % ("PASS" if not bad else "CHECK", len(bad), out_dir))
    return 0 if not bad else 1


def run_steps(a, meta, rec):
    W, T, D, F = (unit_name(u) for u in ("webhook", "trader", "watchdog", "failer"))
    got_path = meta["received"]
    # 1) 설치
    t0 = time.monotonic()
    units = render_units(meta)
    os.makedirs(user_unit_dir(), exist_ok=True)
    for name, text in units.items():
        path = os.path.join(user_unit_dir(), name)
        if os.path.exists(path):
            raise RuntimeError("이미 있음: %s" % path)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    daemon_reload()
    rec.step("install", True, units=sorted(units), seconds=round(time.monotonic() - t0, 2))

    # 2) 수신기
    sctl("start", W, check=True)
    ok, dt = wait_for(lambda: find_kind(got_path, 0, "RECEIVER_START"), 10)
    rec.step("webhook_receiver_start", ok is not None, latency_s=dt)

    # 3) 가짜 매매
    sctl("start", T, check=True)
    from v29live import config as C
    cfg = C.load(meta["config"])
    ok, dt = wait_for(lambda: os.path.exists(C.resolve_heartbeat_path(cfg)), 10)
    rec.step("trader_stub_start", bool(ok), latency_s=dt, pid=main_pid(T))

    # 4) 감시견 (Type=notify: start 는 READY=1 까지 기다린다)
    t = time.monotonic()
    r = sctl("start", D, timeout=60)
    rec.step("watchdog_ready_notify", r.returncode == 0 and show(D, "ActiveState")["ActiveState"] == "active",
             latency_s=round(time.monotonic() - t, 2), pid=main_pid(D))
    ok, dt = wait_for(lambda: find_kind(got_path, 0, "PING"), 10)
    rec.step("deadman_ping_received", ok is not None, latency_s=dt)
    time.sleep(3)
    rec.step("baseline_no_incident", find_webhook(got_path, 0, "PROCESS_") is None
             and find_webhook(got_path, 0, "UNIT_FAILED") is None)

    # 5) 대체 웹훅 수신 확인 (사람 코드 확인)
    human_receipt_check(meta, rec, a.receipt)

    # 6) 매매 SIGKILL -> PROCESS_DOWN 경보, Restart=on-failure 재시작, PROCESS_RESTARTED, OnFailure 여부
    pid0 = main_pid(T)
    nr0 = int(show(T, "NRestarts").get("NRestarts") or 0)
    e0 = time.time()
    sctl("kill", "--signal=SIGKILL", T, check=True)
    down, dt_down = wait_for(lambda: find_webhook(got_path, e0, "PROCESS_DOWN"), 20)
    new, dt_restart = wait_for(lambda: (main_pid(T) not in (0, pid0)) and main_pid(T), 30)
    rest, dt_rest_alert = wait_for(lambda: find_webhook(got_path, e0, "PROCESS_RESTARTED"), 30)
    onf, _ = wait_for(lambda: find_alert(got_path, e0, "UNIT_FAILED", T), 8)
    rec.step("trader_sigkill_process_down_alert", down is not None, latency_s=dt_down)
    rec.step("trader_sigkill_restart", bool(new), latency_s=dt_restart, old_pid=pid0, new_pid=new,
             nrestarts=int(show(T, "NRestarts").get("NRestarts") or 0) - nr0)
    rec.step("trader_restart_alert", rest is not None, latency_s=dt_rest_alert)
    rec.step("trader_onfailure_on_auto_restart", onf is not None, expected_unknown=True,
             note="systemd 버전에 따라 자동 재시작 실패에서 OnFailure 가 안 불릴 수 있음 (관측값 기록)")

    # 7) 취소 결과 미확정 주문 -> CANCEL_UNCONFIRMED 외부 경보 (item 71 할 일 2 와 연결)
    e0 = time.time()
    oid = seed_cancel_unconfirmed(meta["config"])
    got, dt = wait_for(lambda: find_webhook(got_path, e0, "CANCEL_UNCONFIRMED"), 20)
    rec.step("cancel_unconfirmed_alert", got is not None, latency_s=dt)
    resolve_seeded(meta["config"], oid)

    # 8) WatchdogSec: 감시견을 SIGSTOP 으로 멈춘다 -> systemd watchdog 타임아웃 -> 강제 종료·재시작, OnFailure?
    #    같은 구간에 dead-man ping 이 끊기므로 수신기의 dead-man 경보도 잰다.
    #    Result 는 재시작이 끝나면 success 로 돌아가므로, 재시작 대기(RestartSec) 동안 관측한 값을 모은다.
    #    통과 조건: 재시작 전 Result=watchdog 관측 + 새 pid (다른 이유로 죽고 재시작된 것과 구분).
    pid0 = main_pid(D)
    nr0 = int(show(D, "NRestarts").get("NRestarts") or 0)
    e0 = time.time()
    t_stop = time.monotonic()
    sctl("kill", "--signal=SIGSTOP", D, check=True)
    seen_results = []
    t_wd = [None]

    def _hang_restarted():
        p = show(D, "MainPID", "Result")
        res = p.get("Result")
        if res and res not in seen_results:
            seen_results.append(res)
        if res == "watchdog" and t_wd[0] is None:
            t_wd[0] = time.monotonic() - t_stop
        try:
            mp = int(p.get("MainPID") or 0)
        except ValueError:
            mp = 0
        return (mp not in (0, pid0)) and mp

    new, dt_new = wait_for(_hang_restarted, 60, step=0.1)
    dm = find_kind(got_path, e0, "DEADMAN_ALARM")
    dt_dm = None if dm is None else round(dm["recv_epoch"] - e0, 3)
    if dm is None:
        dm, dt_dm = wait_for(lambda: find_kind(got_path, e0, "DEADMAN_ALARM"), 10)
    props = show(D, "NRestarts", "Result", "ActiveState")
    onf, _ = wait_for(lambda: find_alert(got_path, e0, "UNIT_FAILED", D), 10)
    stp = find_alert(got_path, e0, "UNIT_STOPPED_ABNORMAL", D)
    resumed, dt_res = wait_for(lambda: find_kind(got_path, e0, "DEADMAN_RESUMED"), 20)
    rec.step("watchdogsec_hang_killed_restarted", bool(new) and "watchdog" in seen_results, latency_s=dt_new,
             old_pid=pid0, new_pid=new, nrestarts=int(props.get("NRestarts") or 0) - nr0,
             result_seen=seen_results, watchdog_result_after_s=None if t_wd[0] is None else round(t_wd[0], 2),
             result_after_restart=props.get("Result"))
    rec.step("deadman_alarm_on_watchdog_hang", dm is not None, latency_s=dt_dm)
    rec.step("watchdog_onfailure_on_watchdog_timeout", onf is not None, expected_unknown=True)
    rec.step("watchdog_stoppost_alert_on_watchdog_timeout",
             stp is not None and "result=watchdog" in str((stp.get("payload") or {}).get("msg")),
             latency_s=None if stp is None else round(stp["recv_epoch"] - e0, 3),
             note="ExecStopPost --notify-unit-stop (SERVICE_RESULT=watchdog)")
    rec.step("deadman_resumed_after_restart", resumed is not None, latency_s=dt_res)

    # 9) 감시견 SIGKILL -> Restart=always
    pid0 = main_pid(D)
    e0 = time.time()
    sctl("kill", "--signal=SIGKILL", D, check=True)
    new, dt_new = wait_for(lambda: (main_pid(D) not in (0, pid0)) and main_pid(D), 30)
    stp, _ = wait_for(lambda: find_alert(got_path, e0, "UNIT_STOPPED_ABNORMAL", D), 15)
    onf, _ = wait_for(lambda: find_alert(got_path, e0, "UNIT_FAILED", D), 8)
    rec.step("watchdog_sigkill_restart", bool(new), latency_s=dt_new)
    rec.step("watchdog_stoppost_alert_on_sigkill",
             stp is not None and "result=signal" in str((stp.get("payload") or {}).get("msg")),
             latency_s=None if stp is None else round(stp["recv_epoch"] - e0, 3),
             note="ExecStopPost --notify-unit-stop (SERVICE_RESULT=signal)")
    rec.step("watchdog_onfailure_on_sigkill", onf is not None, expected_unknown=True)

    # 10) 감시견 정지(stop) -> dead-man 경보 (서버·감시견 전체 중단 흉내)
    time.sleep(2)
    e0 = time.time()
    sctl("stop", D, check=True)
    dm, dt_dm = wait_for(lambda: find_kind(got_path, e0, "DEADMAN_ALARM"), 40)
    rec.step("deadman_alarm_on_watchdog_stop", dm is not None, latency_s=dt_dm)
    # 정상 stop(SERVICE_RESULT=success)은 ExecStopPost 가 알리지 않아야 한다 (오경보 없음)
    rec.step("watchdog_clean_stop_no_stoppost_alert",
             find_alert(got_path, e0, "UNIT_STOPPED_ABNORMAL", D) is None)
    sctl("start", D, timeout=60)

    # 11) OnFailure 단독: 곧바로 실패하는 유닛 -> alert@ 유닛 -> --notify-unit-failure -> 대체 웹훅
    e0 = time.time()
    sctl("start", F)
    got, dt = wait_for(lambda: find_alert(got_path, e0, "UNIT_FAILED", F), 30)
    rec.step("onfailure_unit_alert_received", got is not None, latency_s=dt,
             failer_state=show(F, "ActiveState", "Result"))

    # 12) 매매 정상 종료(SIGTERM) -> clean_shutdown -> PROCESS_STOPPED (DOWN 경보 아님)
    e0 = time.time()
    sctl("stop", T, check=True)
    stopped, dt = wait_for(lambda: find_webhook(got_path, e0, "PROCESS_STOPPED"), 20)
    false_down = find_webhook(got_path, e0, "PROCESS_DOWN")
    rec.step("trader_clean_stop_distinguished", stopped is not None and false_down is None, latency_s=dt)


def write_results(out_dir, rec, meta):
    res = {"at": now_iso(), "systemd": subprocess.run(["systemctl", "--version"], capture_output=True,
                                                     text=True).stdout.splitlines()[:1],
           "steps": rec.steps, "port": meta.get("port")}
    with open(os.path.join(out_dir, "results.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    lines = ["# item 71 systemd 격리 실측 결과", "", "- 시각: %s" % res["at"], "- systemd: %s" % res["systemd"], "",
             "| 단계 | 결과 | 지연(초) | 비고 |", "|---|---|---|---|"]
    for s in rec.steps:
        note = {k: v for k, v in s.items() if k not in ("step", "ok", "at", "latency_s", "detail")}
        lat = s.get("latency_s")
        lines.append("| %s | %s | %s | %s |" % (
            s["step"], "OK" if s["ok"] else ("관측: 아니오" if s.get("expected_unknown") else "실패"),
            "-" if lat is None else "%.2f" % lat, json.dumps(note, ensure_ascii=False)))
    with open(os.path.join(out_dir, "summary.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


# ---------------------------------------------------------------- selftest (systemd 없이)
def cmd_selftest(a):
    """유닛 설치 없이 같은 사슬을 자식 프로세스로 실행해 도구를 검증한다 (systemd 기능 자체는 재지 않음)."""
    rec = Recorder()
    meta = make_lab()
    py = sys.executable
    procs = {}

    def spawn(key, args):
        procs[key] = subprocess.Popen([py, "-X", "utf8"] + args, cwd=REPO, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL)

    try:
        render_units(meta)   # 템플릿 치환 검증
        rec.step("render_units", True)
        spawn("recv", [os.path.join(HERE, "lab.py"), "receiver", "--port", str(meta["port"]), "--out",
                       meta["received"], "--deadman-timeout-s", "4"])
        ok, dt = wait_for(lambda: find_kind(meta["received"], 0, "RECEIVER_START"), 10)
        rec.step("receiver", ok is not None, latency_s=dt)
        spawn("trader", [os.path.join(HERE, "lab.py"), "trader-stub", "--config", meta["config"]])
        time.sleep(1.0)
        spawn("wd", ["-m", "v29live.watchdog", "--config", meta["config"]])
        ok, dt = wait_for(lambda: find_kind(meta["received"], 0, "PING"), 15)
        rec.step("deadman_ping", ok is not None, latency_s=dt)
        human_receipt_check(meta, rec, "auto")
        e0 = time.time()
        procs["trader"].kill()
        procs["trader"].wait()
        got, dt = wait_for(lambda: find_webhook(meta["received"], e0, "PROCESS_DOWN"), 20)
        rec.step("process_down_alert", got is not None, latency_s=dt)
        e0 = time.time()
        oid = seed_cancel_unconfirmed(meta["config"])
        got, dt = wait_for(lambda: find_webhook(meta["received"], e0, "CANCEL_UNCONFIRMED"), 20)
        rec.step("cancel_unconfirmed_alert", got is not None, latency_s=dt)
        resolve_seeded(meta["config"], oid)
        e0 = time.time()
        procs["wd"].kill()
        procs["wd"].wait()
        got, dt = wait_for(lambda: find_kind(meta["received"], e0, "DEADMAN_ALARM"), 20)
        rec.step("deadman_alarm", got is not None, latency_s=dt)
        r = subprocess.run([py, "-X", "utf8", "-m", "v29live.watchdog", "--config", meta["config"],
                            "--notify-unit-failure", unit_name("failer")], cwd=REPO, capture_output=True,
                           text=True, timeout=60)
        got, dt = wait_for(lambda: find_webhook(meta["received"], e0, unit_name("failer")), 10)
        rec.step("notify_unit_failure_path", r.returncode == 0 and got is not None, latency_s=dt)
        # ExecStopPost 경로: SERVICE_RESULT=watchdog 이면 알리고, success 면 알리지 않는다
        wd_unit = unit_name("watchdog")
        for result, want in (("watchdog", True), ("success", False)):
            e1 = time.time()
            env = dict(os.environ, SERVICE_RESULT=result, EXIT_CODE="dumped", EXIT_STATUS="ABRT")
            r = subprocess.run([py, "-X", "utf8", "-m", "v29live.watchdog", "--config", meta["config"],
                                "--notify-unit-stop", wd_unit], cwd=REPO, env=env, capture_output=True,
                               text=True, timeout=60)
            got, dt = wait_for(lambda: find_alert(meta["received"], e1, "UNIT_STOPPED_ABNORMAL", wd_unit),
                               5 if want else 2)
            rec.step("notify_unit_stop_%s" % result, r.returncode == 0 and (got is not None) == want, latency_s=dt)
    finally:
        for p in procs.values():
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
        shutil.rmtree(meta["lab"], ignore_errors=True)
        rec.step("selftest_tmp_removed", not os.path.exists(meta["lab"]))
    bad = [s for s in rec.steps if not s["ok"]]
    print("selftest: %s" % ("PASS" if not bad else "FAIL %d" % len(bad)))
    return 0 if not bad else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="lab.py")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("check")
    sp.add_parser("cleanup")
    sp.add_parser("selftest")
    r = sp.add_parser("run")
    r.add_argument("--confirm", default="")
    r.add_argument("--out", default=None, help="결과 폴더 (저장소 밖). 기본 ~/v29-item71-lab-results/<시각>")
    r.add_argument("--port", type=int, default=None)
    r.add_argument("--receipt", choices=("human", "auto", "skip"), default="human",
                   help="대체 웹훅 수신 코드 확인: human=사람이 수신 기록을 보고 입력 (기본)")
    rv = sp.add_parser("receiver")
    rv.add_argument("--port", type=int, required=True)
    rv.add_argument("--out", required=True)
    rv.add_argument("--deadman-timeout-s", type=float, default=5.0)
    ts = sp.add_parser("trader-stub")
    ts.add_argument("--config", required=True)
    ts.add_argument("--interval", type=float, default=1.0)
    a = ap.parse_args(argv)
    return {"check": cmd_check, "cleanup": cmd_cleanup, "selftest": cmd_selftest, "run": cmd_run,
            "receiver": cmd_receiver, "trader-stub": cmd_trader_stub}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
