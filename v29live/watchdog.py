"""외부 생존 감시기(Watchdog): 프로세스 중단·멈춤(hang/deadlock)·키움 장애·텔레그램 장애를 외부에서 감지·전파한다."""
import argparse
import json
import logging
import os
import secrets
import socket
import sqlite3
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta, timezone

from . import config as C
from .alerts import deliver_fallback_channels, post_webhook
from .store import OPEN_STATES
from .telegram_bot import Telegram

KST = timezone(timedelta(hours=9))
watchdog_log_ = logging.getLogger("v29live.watchdog")


def _parse_ts(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
        return dt.replace(tzinfo=KST) if dt.tzinfo is None else dt.astimezone(KST)
    except ValueError:
        return None


def _default_pid_alive(pid):
    if pid is None:
        return False
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    stat_path = "/proc/%d/stat" % pid
    if os.path.exists(stat_path):
        try:
            with open(stat_path, encoding="utf-8", errors="replace") as f:
                data = f.read()
            rparen = data.rfind(")")
            if rparen != -1 and len(data) > rparen + 2 and data[rparen + 2] == "Z":
                return False
        except OSError:
            pass
    return True


def _default_lock_held(lock_path):
    if not os.path.exists(lock_path):
        return False
    fd = None
    try:
        fd = os.open(lock_path, os.O_RDWR)
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, 0)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError:
                return True
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            return False
        import fcntl
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return False
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def sd_notify(message, env=None):
    """systemd Type=notify / WatchdogSec 용 최소 구현 (외부 의존성 없음). 소켓이 없으면 False."""
    env = os.environ if env is None else env
    addr = env.get("NOTIFY_SOCKET")
    if not addr or os.name == "nt":
        return False
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    sock = None
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        sock.settimeout(1.0)
        sock.connect(addr)
        sock.sendall(message.encode("utf-8"))
        return True
    except OSError:
        return False
    finally:
        if sock is not None:
            sock.close()


def http_ping(url, timeout=5):
    """dead-man 스위치 ping (healthchecks 류). 2xx 면 None, 아니면 오류 문자열."""
    try:
        req = urllib.request.Request(url, data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            resp.read(1024)
            return None if 200 <= status < 300 else "ping:HTTP%s" % status
    except Exception as e:
        return "ping:%s" % type(e).__name__


def _read_json(path):
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _atomic_write_json(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".wd-", dir=parent or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


PROCESS_KEYS = ("PROCESS_DOWN", "PROCESS_HANG")
WATCHDOG_OWN_KEYS = ("FALLBACK_OUTAGE", "DEADMAN_PING_FAIL")
DB_KEY = "DB_UNAVAILABLE"
# item 73: 매매 프로세스가 DB 오류로 상태를 확인하지 못한 주문 (heartbeat db.order_unverified). 신규 주문은 메모리에서 막혀
# 있다. DB 잠금 해제·감시견 읽기 정상만으로는 해제하지 않고, 매매 프로세스가 그 주문을 DB 오류 없이 다시 대조했다고
# 보고할 때(목록이 빔)만 해제한다.
UNVERIFIED_KEY = "ORDER_UNVERIFIED"
RECOVERY_DISCLAIMER = "이 알림은 프로세스 재가동이나 주문 정합성을 확정하지 않습니다"


class Watchdog:
    """매매 프로세스와 독립된 외부 프로세스/모듈로 생존·멈춤·조회장애·알림장애를 감시한다."""

    def __init__(
        self,
        cfg,
        now=None,
        tg_transport=None,
        fallback_transport=None,
        fallback_sink=None,
        pid_alive_fn=None,
        lock_held_fn=None,
        state_path=None,
        sleep=time.sleep,
        ping_transport=None,
        lock_authoritative=None,
        notify_fn=None,
        recover_confirm_checks=2,
    ):
        self.cfg = cfg
        self.now = now or (lambda: datetime.now(KST))
        self.sleep = sleep
        self.heartbeat_path = C.resolve_heartbeat_path(cfg)
        self.lock_path = os.path.abspath(str(cfg["lock_path"]))
        self.db_path = os.path.abspath(str(cfg["db_path"]))
        self.state_path = state_path or C.resolve_watchdog_state_path(cfg)
        self.receipt_path = C.resolve_fallback_receipt_path(cfg)
        self._pid_alive_fn = pid_alive_fn or _default_pid_alive
        self._lock_held_fn = lock_held_fn or (lambda: _default_lock_held(self.lock_path))
        # flock 은 SIGKILL 때 커널이 풀어 준다: 락 파일이 있으면 '락 보유'가 실행 여부의 기준이다.
        # pid 생존만 보면 재사용된 pid 를 살아 있는 매매 프로세스로 오판할 수 있다.
        if lock_authoritative is None:
            lock_authoritative = (lock_held_fn is not None) or os.name != "nt"
        self.lock_authoritative = bool(lock_authoritative)
        self.ping_transport = ping_transport
        self.notify_fn = notify_fn or sd_notify
        self.recover_confirm_checks = max(1, int(recover_confirm_checks))
        self.fallback_transport = fallback_transport
        self.fallback_sink = fallback_sink

        r = cfg.get("risk") or {}
        self.heartbeat_stale_s = float(r.get("heartbeat_stale_s", 30))
        self.watch_interval_s = float(r.get("watch_interval_s", 15))
        self.watch_stale_s = max(self.heartbeat_stale_s, self.watch_interval_s * 3.0)
        self.query_failure_alert_s = float(r.get("query_failure_alert_s", 60))
        self.max_consecutive_errors = int(r.get("max_consecutive_errors", 5))
        # 취소 전송(kt10003) 한 번이 끝날 시간(키움 timeout)보다 넉넉히 둔다: 전송 중인 취소를 경보로 오판하지 않게.
        self.cancel_unconfirmed_grace_s = max(30.0, 2.0 * float((cfg.get("kiwoom") or {}).get("timeout_s", 10)))
        self.escalate_count = int(r.get("alert_failure_escalate_count", 3))
        # item 72: DB 잠금·쓰기 실패가 이 시간 넘게 이어지면 DB_UNAVAILABLE. 매매 프로세스의 쓰기 실패 1회는 이미
        # busy timeout(10초)만큼 잠겨 있었다는 뜻이다. 잠금이 아닌 읽기 오류(손상·권한·파일 없음)는 바로 알린다.
        self.db_unavailable_alert_s = float(r.get("db_unavailable_alert_s", 30))
        # item 73: 매매 프로세스 보고의 실패가 '지금도' 이어지는지 보는 창. 마지막 실패가 이보다 오래됐고(쓰기는 그 뒤
        # 잠금 확인 성공도 있고) 아직 경보 전이면 새 경보를 내지 않는다 (실패 한 번 뒤 시도가 없는 idle 오탐 방지).
        # 이미 경보 중이면 실패 기록이 실제 성공으로 지워질 때까지 유지한다 (잠금 확인만으로 해제하지 않음).
        self.db_fail_recent_s = float(r.get("db_fail_recent_s", max(60.0, 2.0 * self.db_unavailable_alert_s)))
        self.poll_s = float(r.get("watchdog_poll_s", 10))
        self.cooldown_s = float(r.get("watchdog_alert_cooldown_s", 120))
        self.fallback_webhook = str(r.get("alert_fallback_webhook") or "").strip()
        self.fallback_log_path = str(r.get("alert_fallback_log_path") or "").strip()
        self.ping_url = str(r.get("watchdog_ping_url") or "").strip()
        self.ping_interval_s = float(r.get("watchdog_ping_interval_s", 60))
        self.probe_interval_s = float(r.get("fallback_probe_interval_s", 21600))
        self.receipt_max_age_h = float(r.get("fallback_receipt_max_age_h", 168))
        # 새 프로세스가 아직 heartbeat 를 쓰기 전(시작 대조 조회 중)에 PROCESS_HANG 으로 오판하지 않는 유예.
        self.start_grace_s = max(self.heartbeat_stale_s, 120.0)
        # 알림 스레드는 HTTP 대기(텔레그램 10초 + 웹훅 5초 × 여러 건) 동안 beat 를 못 쓴다.
        self.alert_stale_s = max(self.watch_stale_s, 180.0)
        prefix ="" if cfg["mode"] == "real" else "[%s] " % cfg["mode"].upper()
        self.tg = Telegram(
            cfg["telegram"],
            None,
            lambda lv, m: getattr(watchdog_log_, lv if hasattr(watchdog_log_, lv) else "info")(m),
            transport=tg_transport,
            clock=lambda: self.now().timestamp(),
            prefix=prefix,
        )
        self._state = self._load_state()

    @staticmethod
    def _empty_state():
        return {
            "active": {},
            "last_notified": {},
            "clearing": {},
            "run": None,
            "run_end": None,
            "watchdog": {},
            "ping": {},
            "fallback_probe": {},
            "db": {},
        }

    def _load_state(self):
        state = self._empty_state()
        data = _read_json(self.state_path)
        if data:
            for k in ("active", "last_notified", "clearing", "watchdog", "ping", "fallback_probe", "db"):
                state[k] = dict(data.get(k) or {})
            state["run"] = data.get("run") if isinstance(data.get("run"), dict) else None
            state["run_end"] = data.get("run_end")
        return state

    def _save_state(self):
        if not self.state_path:
            return
        _atomic_write_json(self.state_path, self._state)

    # ---------- 감시견 자신의 생존 신호 ----------
    def _beat_self(self, now_dt):
        wd = self._state.setdefault("watchdog", {})
        wd["pid"] = os.getpid()
        wd["at"] = now_dt.isoformat(timespec="seconds")
        wd["epoch"] = now_dt.timestamp()
        wd["seq"] = int(wd.get("seq") or 0) + 1

    def _maybe_ping(self, now_dt):
        """dead-man 스위치: 감시견이 정상 주기를 돌 때만 외부로 ping. 끊기면 외부 서비스가 사람에게 알린다."""
        if not self.ping_url:
            return None
        st = self._state.setdefault("ping", {})
        last = st.get("last_attempt_epoch")
        now_epoch = now_dt.timestamp()
        if last is not None and (now_epoch - float(last)) < self.ping_interval_s:
            return None
        st["last_attempt_epoch"] = now_epoch
        try:
            err = self.ping_transport(self.ping_url) if self.ping_transport else http_ping(self.ping_url)
        except Exception as e:
            err = "ping:%s" % type(e).__name__
        if err:
            st["consecutive_failures"] = int(st.get("consecutive_failures") or 0) + 1
            st["last_error"] = str(err)
        else:
            st["consecutive_failures"] = 0
            st["last_error"] = None
            st["last_ok_at"] = now_dt.isoformat(timespec="seconds")
        return err

    def _maybe_probe_fallback(self, now_dt, force=False):
        """대체 웹훅이 실제로 받는지 주기 점검. 실패가 이어지면 FALLBACK_OUTAGE 로 (텔레그램으로) 알린다."""
        if not self.fallback_webhook or (self.probe_interval_s <= 0 and not force):
            return None
        st = self._state.setdefault("fallback_probe", {})
        last = st.get("last_attempt_epoch")
        now_epoch = now_dt.timestamp()
        if not force and last is not None and (now_epoch - float(last)) < self.probe_interval_s:
            return None
        st["last_attempt_epoch"] = now_epoch
        payload = {
            "at": now_dt.isoformat(timespec="seconds"),
            "source": "watchdog",
            "type": "probe",
            "kind": "PROBE",
            "level": "info",
            "msg": "[WATCHDOG:PROBE] 대체 알림 경로 점검 (응답 불필요, 감시견 pid=%d)" % os.getpid(),
            "escalated": False,
        }
        err = post_webhook(self.fallback_webhook, payload, transport=self.fallback_transport, timeout=5)
        if err:
            st["consecutive_failures"] = int(st.get("consecutive_failures") or 0) + 1
            st["last_error"] = err
        else:
            st["consecutive_failures"] = 0
            st["last_error"] = None
            st["last_ok_at"] = payload["at"]
            st["last_ok_epoch"] = now_epoch
        return err

    # ---------- 대체 알림 수신 확인 (사람이 확인) ----------
    def fallback_receipt_status(self, now_dt=None):
        now_dt = now_dt or self.now()
        data = _read_json(self.receipt_path) or {}
        confirmed = _parse_ts(data.get("confirmed_at"))
        age_h = (now_dt - confirmed).total_seconds() / 3600.0 if confirmed else None
        ok = bool(
            self.fallback_webhook
            and confirmed is not None
            and data.get("webhook") == self.fallback_webhook
            and (self.receipt_max_age_h <= 0 or age_h <= self.receipt_max_age_h)
        )
        if not self.fallback_webhook:
            reason = "대체 웹훅 미설정"
        elif confirmed is None:
            reason = "수신 확인 기록 없음 (--fallback-test 후 받은 코드로 --fallback-confirm)"
        elif data.get("webhook") != self.fallback_webhook:
            reason = "수신 확인 뒤 웹훅 주소가 바뀜 (다시 확인 필요)"
        elif not ok:
            reason = "수신 확인이 %.0f시간 지남 (한도 %.0f시간)" % (age_h, self.receipt_max_age_h)
        else:
            reason = None
        return {
            "ok": ok,
            "reason": reason,
            "sent_at": data.get("sent_at"),
            "confirmed_at": data.get("confirmed_at"),
            "age_h": None if age_h is None else round(age_h, 1),
        }

    def send_fallback_test(self, now_dt=None):
        """수신 시험용 코드가 든 메시지를 대체 웹훅으로 보낸다. 사람이 받은 코드를 --fallback-confirm 으로 넣어야 확인."""
        now_dt = now_dt or self.now()
        if not self.fallback_webhook:
            return {"ok": False, "error": "risk.alert_fallback_webhook 미설정"}
        nonce = secrets.token_hex(4).upper()
        payload = {
            "at": now_dt.isoformat(timespec="seconds"),
            "source": "watchdog",
            "type": "receipt_test",
            "kind": "RECEIPT_TEST",
            "level": "info",
            "msg": "[WATCHDOG:RECEIPT_TEST] 대체 알림 수신 시험. 받으셨으면 서버에서 --fallback-confirm %s 를 실행하세요." % nonce,
            "escalated": False,
        }
        err = post_webhook(self.fallback_webhook, payload, transport=self.fallback_transport, timeout=5)
        prev = _read_json(self.receipt_path) or {}
        rec = {
            "webhook": self.fallback_webhook,
            "nonce": nonce,
            "sent_at": payload["at"],
            "send_error": err,
            "confirmed_at": prev.get("confirmed_at") if prev.get("webhook") == self.fallback_webhook else None,
        }
        _atomic_write_json(self.receipt_path, rec)
        return {"ok": err is None, "error": err, "sent_at": rec["sent_at"], "nonce": nonce}

    def confirm_fallback_receipt(self, nonce, now_dt=None):
        now_dt = now_dt or self.now()
        rec = _read_json(self.receipt_path) or {}
        if not rec.get("nonce") or str(nonce).strip().upper() != rec["nonce"]:
            return False, "수신 시험 코드가 맞지 않습니다 (최근 --fallback-test 의 코드를 넣으세요)"
        if rec.get("send_error"):
            return False, "마지막 수신 시험 전송이 실패했습니다: %s" % rec["send_error"]
        if rec.get("webhook") != self.fallback_webhook:
            return False, "수신 시험 뒤 웹훅 주소가 바뀌었습니다. 다시 --fallback-test 하세요"
        rec["confirmed_at"] = now_dt.isoformat(timespec="seconds")
        rec["nonce"] = None
        _atomic_write_json(self.receipt_path, rec)
        return True, "대체 알림 수신 확인 기록: %s" % rec["confirmed_at"]

    def _read_heartbeat(self):
        if not os.path.exists(self.heartbeat_path):
            return None, None
        try:
            with open(self.heartbeat_path, encoding="utf-8") as f:
                data = json.load(f)
            return (data, None) if isinstance(data, dict) else (None, "invalid heartbeat JSON")
        except (OSError, ValueError) as e:
            return None, "%s: %s" % (type(e).__name__, e)

    def _read_lock_pid(self):
        if not os.path.exists(self.lock_path):
            return None
        try:
            with open(self.lock_path, encoding="utf-8") as f:
                txt = f.read().strip()
            return int(txt) if txt.isdigit() else None
        except OSError:
            return None

    def _inspect_db(self, now_dt):
        out = {
            "exists": os.path.exists(self.db_path),
            "db_locked": False,
            "open_orders": 0,
            "overdue_orders": [],
            "query_failures": [],
            "alert_stats": None,
            "pending_alerts": 0,
            "halts": {},
            "cancel_unconfirmed": [],
        }
        if not out["exists"]:
            return out
        con = None
        try:
            con = sqlite3.connect("file:%s?mode=ro" % self.db_path, uri=True, timeout=0.5)
            con.row_factory = sqlite3.Row
            q_marks = ",".join("?" * len(OPEN_STATES))
            rows = con.execute(
                "select id, code, state, watch_deadline_at, query_fail_since, query_fail_count "
                "from orders where state in (%s)" % q_marks,
                list(OPEN_STATES),
            ).fetchall()
            out["open_orders"] = len(rows)
            for row in rows:
                dl = _parse_ts(row["watch_deadline_at"])
                if dl is not None and (now_dt - dl).total_seconds() > self.heartbeat_stale_s:
                    out["overdue_orders"].append((row["id"], row["code"], row["state"]))
                q_since = _parse_ts(row["query_fail_since"])
                q_cnt = int(row["query_fail_count"] or 0)
                if q_since is not None:
                    elapsed = (now_dt - q_since).total_seconds()
                    if q_cnt >= self.max_consecutive_errors or elapsed >= self.query_failure_alert_s:
                        out["query_failures"].append((row["id"], row["code"], q_cnt, elapsed))

            # item 71: 취소 의도는 기록됐는데 결과(정상·거부)가 기록되지 않은 주문 (전송 전 종료·응답 불명·기록 실패).
            # 매매 프로세스가 죽었거나 DB 쓰기가 막혀 자기 알림을 못 내도, 읽기만 하는 감시견이 밖으로 알린다.
            order_cols = {r[1] for r in con.execute("pragma table_info(orders)")}
            if "cancel_pending" in order_cols and "cancel_at" in order_cols:
                for row in con.execute(
                    "select id, code, ord_no, cancel_at from orders "
                    "where state='CANCELING' and cancel_pending=1 order by id"
                ):
                    ca = _parse_ts(row["cancel_at"])
                    if ca is not None and (now_dt - ca).total_seconds() >= self.cancel_unconfirmed_grace_s:
                        out["cancel_unconfirmed"].append(
                            (row["id"], row["code"], row["ord_no"], (now_dt - ca).total_seconds()))

            # 이전 버전·부분 스키마 DB 에 없는 표는 건너뛴다 (없는 표를 '읽기 불가'로 보지 않는다).
            tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
            if "kv" in tables:
                kv_alert = con.execute("select value from kv where key='alert_stats'").fetchone()
                if kv_alert:
                    out["alert_stats"] = json.loads(kv_alert["value"])
                kv_halts = con.execute("select value from kv where key='halts'").fetchone()
                if kv_halts:
                    out["halts"] = json.loads(kv_halts["value"])
            if "alerts" in tables:
                out["pending_alerts"] = int(
                    con.execute(
                        "select count(*) from alerts where status in ('PENDING','FAILED','NO_CHANNEL')"
                    ).fetchone()[0]
                )
        except sqlite3.Error as e:
            # item 72: 잠금뿐 아니라 손상(DatabaseError)·권한·열 수 없음도 '읽기 불가'로 돌려준다 (예외로 점검을 끝내지 않음).
            msg = str(e).lower()
            if "locked" in msg or "busy" in msg:
                out["db_locked"] = True
            else:
                out["db_error"] = "%s: %s" % (type(e).__name__, e)
        except ValueError as e:     # kv 의 JSON 손상
            out["db_error"] = "%s: %s" % (type(e).__name__, e)
        finally:
            if con is not None:
                try:
                    con.close()
                except sqlite3.Error:
                    pass
        return out

    def _db_unavailable(self, db, hb, use_hb, now_dt, start_failed_hb=None):
        """item 72: DB 를 읽을 수 없거나(감시견 관측) 매매 프로세스가 DB 쓰기·읽기 실패를 보고하면 경보 사건을 만든다.

        - 감시견 읽기: 잠금(busy)은 db_unavailable_alert_s 넘게 이어질 때, 손상·권한·파일 없음은 바로.
        - 매매 프로세스 보고(heartbeat 의 db): WAL 에서는 쓰기 잠금이 읽기를 막지 않아 감시견 읽기는 성공한다.
          그래서 매매 프로세스가 DbHealth 로 남긴 쓰기 실패 지속 시간을 본다 (heartbeat 가 신선할 때만).
        상태(state['db'])에 처음 관측 시각과 마지막 정상 읽기 요약을 둔다.
        """
        st = self._state.setdefault("db", {})
        now_epoch = now_dt.timestamp()
        # DB 파일이 없는 것은 감시견이 그 DB 를 한 번이라도 읽은 뒤에만 장애다 (첫 실행 전·DB 를 만들지 않는 시험 대역은 정상).
        # 매매 프로세스는 heartbeat 를 쓰기 전에 DB 를 만든다(Runner.__init__ 의 Store).
        vanished = not db["exists"] and bool(st.get("last_ok"))
        readable = (db["exists"] or not vanished) and not db["db_locked"] and not db.get("db_error")
        reasons = []
        if readable and not db["exists"]:
            st["read_fail_since"] = None
        elif readable:
            st["read_fail_since"] = None
            st["last_ok"] = {
                "at": now_dt.isoformat(timespec="seconds"),
                "open_orders": db["open_orders"],
                "cancel_unconfirmed": len(db["cancel_unconfirmed"]),
                "halts": sorted(db["halts"] or {}),
            }
        else:
            # item 73: 감시견이 멈췄다 다시 뜬 경우 상태 파일의 read_fail_since 는 관측하지 않은 공백을 포함한다.
            # 그대로 쓰면 재시작 직후 짧은 잠금도 바로 경보(오탐)가 되므로, 직전 점검이 오래전이면 지금부터 다시 센다.
            # 이미 경보 중이면(아래 already_db_active) 다시 세는 동안에도 경보를 유지한다.
            prev_beat = (self._state.get("watchdog") or {}).get("epoch")
            gap_limit = max(3.0 * self.poll_s, 60.0)
            if (st.get("read_fail_since") is not None and prev_beat is not None
                    and now_epoch - float(prev_beat) > gap_limit):
                st["read_fail_since"] = None
            if st.get("read_fail_since") is None:
                st["read_fail_since"] = now_epoch
            elapsed = now_epoch - float(st["read_fail_since"])
            already_db_active = DB_KEY in (self._state.get("active") or {})
            if vanished:
                reasons.append("감시견이 읽던 DB 파일이 없어짐 (%s)" % os.path.basename(self.db_path))
            elif db.get("db_error"):
                reasons.append("감시견 DB 읽기 오류 %.0f초째: %s" % (elapsed, db["db_error"]))
            elif elapsed >= self.db_unavailable_alert_s or already_db_active:
                reasons.append("감시견 DB 읽기 잠김 %.0f초째 (한도 %.0f초)" % (elapsed, self.db_unavailable_alert_s))
        hdb = (hb or {}).get("db") if use_hb else None
        already_active = DB_KEY in (self._state.get("active") or {})
        if isinstance(hdb, dict):
            for kind, label in (("write", "쓰기"), ("read", "읽기"), ("probe", "쓰기 잠금 확인")):
                since = hdb.get(kind + "_fail_since")
                if since is None:
                    continue
                try:
                    elapsed = now_epoch - float(since)
                except (TypeError, ValueError):
                    continue
                if elapsed < self.db_unavailable_alert_s:
                    continue
                ongoing, note = self._db_fail_ongoing(hdb, kind, now_epoch)
                if not ongoing and not already_active:
                    continue
                reasons.append("매매 프로세스 DB %s 실패 %.0f초째 (%d회, 마지막 오류 %s%s)" % (
                    label, elapsed, int(hdb.get(kind + "_fail_count") or 0), hdb.get("last_error") or "-",
                    "" if ongoing else "; " + note))
        if start_failed_hb is not None:
            sdb = start_failed_hb.get("db") if isinstance(start_failed_hb.get("db"), dict) else {}
            reasons.append("매매 프로세스가 시작 중 DB 오류로 종료 (pid=%s, %s, 시작 시각 %s). 재시작해도 같은 오류면 "
                           "신규 주문·취소 대조를 하지 못한다" % (
                               start_failed_hb.get("pid") or "-",
                               start_failed_hb.get("start_error") or sdb.get("last_error") or "-",
                               start_failed_hb.get("started_at") or "-"))
        if not reasons:
            return None, readable
        if st.get("episode_started") is None:
            # 경보 해제 때 '경보 뒤 실제 쓰기 성공'을 가리는 기준 (해제·대체될 때 지운다)
            st["episode_started"] = now_epoch
        last = st.get("last_ok") or {}
        tail = ("마지막 정상 읽기 %s: 미정리 주문 %s건, 취소 결과 미확정 %s건, HALT %s" % (
            last.get("at"), last.get("open_orders", "-"), last.get("cancel_unconfirmed", "-"),
            ",".join(last.get("halts") or []) or "없음") if last else "정상 읽기 기록 없음")
        inc = {
            "kind": DB_KEY,
            "key": DB_KEY,
            "severity": "critical",
            "msg": "DB 장애: %s. %s. 이 동안 감시견은 주문 상태를 확인할 수 없고, 매매 프로세스는 DB 기록이 필요한 "
                   "신규 주문·취소를 보내지 못한다. 계좌에서 미체결·체결을 직접 확인하세요" % ("; ".join(reasons), tail),
        }
        return inc, readable

    def _db_fail_ongoing(self, hdb, kind, now_epoch):
        """item 73: heartbeat 의 DB 실패가 지금도 이어지는가. -> (ongoing, 아니라면 설명).

        이전 형식 heartbeat(마지막 실패 시각 없음)는 이어지는 것으로 본다. Store 잠금이 붙잡혀 있으면(store_busy) 이어지는 것."""
        last = hdb.get(kind + "_last_fail_at")
        if last is None or hdb.get("store_busy"):
            return True, ""
        try:
            age = now_epoch - float(last)
        except (TypeError, ValueError):
            return True, ""
        if age <= self.db_fail_recent_s:
            return True, ""
        if kind == "write":
            probe_ok = hdb.get("last_probe_ok_at")
            if probe_ok is None or float(probe_ok) < float(last):
                return True, ""
            return False, "마지막 쓰기 실패 %.0f초 전, 그 뒤 쓰기 잠금 확인은 성공했지만 실제 쓰기 성공은 아직 없음" % age
        return False, "마지막 실패 %.0f초 전, 그 뒤 같은 종류의 시도 없음" % age

    def _unverified_incident(self, hb, use_hb, now_epoch):
        """item 73: 매매 프로세스가 DB 오류로 상태를 확인하지 못한 주문 (heartbeat db.order_unverified)."""
        hdb = (hb or {}).get("db") if use_hb else None
        items = (hdb or {}).get("order_unverified") if isinstance(hdb, dict) else None
        if not items:
            return None
        already = UNVERIFIED_KEY in (self._state.get("active") or {})
        oldest = None
        for it in items:
            dt = _parse_ts((it or {}).get("since"))
            if dt is not None and (oldest is None or dt.timestamp() < oldest):
                oldest = dt.timestamp()
        age = None if oldest is None else now_epoch - oldest
        # 한 번의 짧은 잠금으로 생긴 표시는 다음 감시에서 지워진다: DB 장애와 같은 기준 시간을 넘길 때만 새로 알린다.
        if not already and age is not None and age < self.db_unavailable_alert_s:
            return None
        sample = items[0] or {}
        return {
            "kind": UNVERIFIED_KEY,
            "key": UNVERIFIED_KEY,
            "severity": "critical",
            "msg": "DB 오류로 주문 상태 확인 불가 %d건: #%s(%s) %s부터 (%s). 매매 프로세스는 이 종목 신규 주문을 막고 있다. "
                   "DB 가 풀려도 매매 프로세스가 그 주문을 다시 대조했다고 보고하기 전에는 이 경보를 해제하지 않는다. "
                   "계좌에서 미체결·체결을 직접 확인하세요" % (
                       len(items), sample.get("id"), sample.get("code") or "-", sample.get("since") or "-",
                       sample.get("reason") or "-"),
        }

    def detect(self, now=None):
        now_dt = now or self.now()
        now_epoch = now_dt.timestamp()
        now_iso = now_dt.isoformat(timespec="seconds")

        hb, hb_err = self._read_heartbeat()
        db = self._inspect_db(now_dt)
        hb_pid = hb.get("pid") if hb else None
        lock_pid = self._read_lock_pid()
        lock_held = bool(self._lock_held_fn())
        if lock_held:
            running = True
            pid = lock_pid or hb_pid
        else:
            pid = hb_pid or lock_pid
            pid_alive = self._pid_alive_fn(pid) if pid is not None else False
            # 락이 풀려 있으면 매매 프로세스는 없다 (flock 은 SIGKILL 때도 커널이 푼다).
            # pid 만 살아 있는 것은 재사용된 pid 일 수 있으므로 실행 중으로 보지 않는다.
            running = False if self.lock_authoritative else bool(pid_alive)
        clean_shutdown = bool(hb.get("clean_shutdown")) if hb else False

        # 새 프로세스가 락을 잡았지만 heartbeat 가 아직 이전 프로세스 것이거나 '시작 중' 단계.
        starting = False
        if running and hb is not None and hb_err is None:
            if lock_pid is not None and hb_pid is not None and int(lock_pid) != int(hb_pid):
                starting = True
            elif hb.get("phase") == "starting":
                starting = True
        elif running and hb is None and hb_err is None and lock_pid is not None:
            starting = True
        start_age_s = None
        if starting:
            try:
                start_age_s = max(0.0, now_epoch - os.path.getmtime(self.lock_path))
            except OSError:
                start_age_s = None
            if hb is not None and hb.get("phase") == "starting" and hb_pid == lock_pid and hb.get("epoch"):
                start_age_s = max(0.0, now_epoch - float(hb["epoch"]))

        incidents = []
        process_hang = False

        # 1) 프로세스 중단 감지
        if not running and ((hb is not None and not clean_shutdown) or db["open_orders"] > 0):
            incidents.append({
                "kind": "PROCESS_DOWN",
                "key": "PROCESS_DOWN",
                "severity": "critical",
                "msg": "v29 프로세스 중단 감지 (pid=%s, 미정리 주문=%d건, clean_shutdown=%s)" % (
                    pid or "-", db["open_orders"], clean_shutdown
                ),
            })

        # 2) 프로세스 멈춤 / 교착 상태(hang/deadlock) 감지
        if running and starting:
            if start_age_s is not None and start_age_s > self.start_grace_s:
                process_hang = True
                incidents.append({
                    "kind": "PROCESS_HANG",
                    "key": "PROCESS_HANG",
                    "severity": "critical",
                    "msg": "v29 새 프로세스가 시작 단계에서 %.0f초째 진행 안 됨 (pid=%s, 유예 %.0f초)" % (
                        start_age_s, pid or "-", self.start_grace_s
                    ),
                })
        elif running:
            hb_epoch = hb.get("epoch") if hb else None
            if hb_epoch is None and hb and hb.get("at"):
                dt = _parse_ts(hb["at"])
                hb_epoch = dt.timestamp() if dt else None
            if hb_err is not None or hb is None:
                process_hang = True
                incidents.append({
                    "kind": "PROCESS_HANG",
                    "key": "PROCESS_HANG",
                    "severity": "critical",
                    "msg": "v29 프로세스 살아있으나 생존신호(heartbeat) 없음/손상 (pid=%s, err=%s)" % (
                        pid or "-", hb_err or "missing"
                    ),
                })
            elif hb_epoch is not None and (now_epoch - float(hb_epoch)) > self.heartbeat_stale_s:
                process_hang = True
                lag = now_epoch - float(hb_epoch)
                incidents.append({
                    "kind": "PROCESS_HANG",
                    "key": "PROCESS_HANG",
                    "severity": "critical",
                    "msg": "v29 프로세스 멈춤/교착 의심 (pid=%s, heartbeat %.0f초 정지 > 한도 %.0f초)" % (
                        pid or "-", lag, self.heartbeat_stale_s
                    ),
                })
            elif db["db_locked"]:
                process_hang = True
                incidents.append({
                    "kind": "PROCESS_HANG",
                    "key": "PROCESS_HANG",
                    "severity": "critical",
                    "msg": "v29 SQLite DB 잠금 정지 감지 (pid=%s)" % (pid or "-"),
                })

            # 2b) 감시 스레드 멈춤(watcher hang) 감지
            if not process_hang and hb is not None:
                w = hb.get("watcher") or {}
                w_epoch = w.get("epoch")
                if w_epoch is None and w.get("at"):
                    dt = _parse_ts(w["at"])
                    w_epoch = dt.timestamp() if dt else None
                oldest_inflight = float(w.get("oldest_in_flight_s") or 0.0)
                if w_epoch is not None and (now_epoch - float(w_epoch)) > self.watch_stale_s:
                    incidents.append({
                        "kind": "WATCHER_HANG",
                        "key": "WATCHER_HANG",
                        "severity": "critical",
                        "msg": "독립 감시기 스레드 정지 감지 (%.0f초 > 한도 %.0f초)" % (
                            now_epoch - float(w_epoch), self.watch_stale_s
                        ),
                    })
                elif oldest_inflight > self.watch_stale_s:
                    incidents.append({
                        "kind": "WATCHER_HANG",
                        "key": "WATCHER_HANG",
                        "severity": "critical",
                        "msg": "독립 감시기 주문 조회 작업 %.0f초 정지 (종목=%s)" % (
                            oldest_inflight, ",".join(w.get("in_flight_codes") or [])
                        ),
                    })
                elif db["overdue_orders"]:
                    sample = db["overdue_orders"][0]
                    incidents.append({
                        "kind": "WATCHER_HANG",
                        "key": "WATCHER_HANG",
                        "severity": "critical",
                        "msg": "미정리 주문 #%s(%s, %s) 기한 초과 미처리 감지" % sample,
                    })

        # 2c) 취소 결과 미확정 주문 (프로세스 생존 여부와 무관하게 DB 에서 직접 관측)
        if db["cancel_unconfirmed"]:
            oid, code, ord_no, age = db["cancel_unconfirmed"][0]
            incidents.append({
                "kind": "CANCEL_UNCONFIRMED",
                "key": "CANCEL_UNCONFIRMED",
                "severity": "critical",
                "msg": "취소 결과 미확정 주문 %d건: #%s(%s, 주문번호 %s) 취소 의도 뒤 %.0f초 동안 접수·거부 기록 없음 "
                       "(전송 전 종료·응답 불명·DB 기록 실패). 자동 재취소 안 함, 계좌에서 미체결·체결 수동 확인" % (
                           len(db["cancel_unconfirmed"]), oid, code, ord_no, age),
            })

        # 2d) DB 장애 (item 72): 감시견 읽기 불가, 또는 매매 프로세스가 보고한 DB 쓰기·읽기 실패 지속
        hb_fresh = running and not starting and hb is not None and hb_err is None and not (
            hb.get("epoch") is not None and (now_epoch - float(hb["epoch"])) > self.heartbeat_stale_s)
        # item 72 (2단계): 매매 프로세스가 시작 중 DB 오류로 죽었으면(마지막 heartbeat 가 phase=start_failed) 바로 알린다.
        # 시작 실패는 systemd 재시작마다 반복되고, 매 시도의 실패 지속 시간은 busy timeout 정도라 30초 기준에 닿지 않는다.
        start_failed_hb = hb if (not running and hb is not None and hb_err is None
                                 and hb.get("phase") == "start_failed") else None
        db_inc, db_readable = self._db_unavailable(db, hb, hb_fresh, now_dt, start_failed_hb=start_failed_hb)
        if db_inc is not None:
            incidents.append(db_inc)
        unv_inc = self._unverified_incident(hb, hb_fresh, now_epoch)
        if unv_inc is not None:
            incidents.append(unv_inc)

        # 3) 키움 조회 장애 및 시세 루프 정지 감지
        # 시작 중이면 heartbeat 는 이전 프로세스 것이므로 시세 루프 판단에 쓰지 않는다.
        q_loop = {} if starting else ((hb or {}).get("quote_loop") or {})
        q_errs = int(q_loop.get("errors") or 0)
        q_last_err = q_loop.get("last_error")
        q_ref = _parse_ts(q_loop.get("last_ok_at")) or _parse_ts((hb or {}).get("started_at"))
        q_epoch = q_loop.get("epoch")
        quote_hang_s = max(120.0, float((self.cfg.get("market") or {}).get("max_quote_age_s", 75)) * 2.0)
        if db["query_failures"]:
            oid, code, cnt, elapsed = db["query_failures"][0]
            incidents.append({
                "kind": "KIWOOM_OUTAGE",
                "key": "KIWOOM_OUTAGE",
                "severity": "error",
                "msg": "키움 주문 조회 장애 지속: #%s(%s) %d회, %.0f초 경과" % (oid, code, cnt, elapsed),
            })
        elif q_errs >= self.max_consecutive_errors or (
            q_errs > 0 and q_ref is not None and (now_dt - q_ref).total_seconds() >= self.query_failure_alert_s
        ):
            incidents.append({
                "kind": "KIWOOM_OUTAGE",
                "key": "KIWOOM_OUTAGE",
                "severity": "error",
                "msg": "키움 시세 조회 장애: 연속 %d회 실패 (%s)" % (q_errs, q_last_err or "unknown"),
            })
        elif running and not process_hang and not starting and q_epoch is not None and (now_epoch - float(q_epoch)) > quote_hang_s:
            incidents.append({
                "kind": "QUOTE_LOOP_HANG",
                "key": "QUOTE_LOOP_HANG",
                "severity": "error",
                "msg": "시세 폴링 루프 정지 감지 (%.0f초 > 한도 %.0f초)" % (now_epoch - float(q_epoch), quote_hang_s),
            })

        # 4) 텔레그램 알림 장애 감지
        ast = db["alert_stats"] or (hb or {}).get("alerts") or {}
        tg_fails = int(ast.get("consecutive_failures") or 0)
        tg_first = _parse_ts(ast.get("first_failed_at"))
        tg_outage_s = (now_dt - tg_first).total_seconds() if tg_first is not None else 0.0
        if tg_fails > 0 and (
            ast.get("escalated")
            or tg_fails >= self.escalate_count
            or tg_outage_s >= self.query_failure_alert_s
        ):
            incidents.append({
                "kind": "TELEGRAM_OUTAGE",
                "key": "TELEGRAM_OUTAGE",
                "severity": "error",
                "msg": "텔레그램 알림 장애 지속: 연속 %d회 실패 (%.0f초, last_err=%s, fallback=%s)" % (
                    tg_fails, tg_outage_s, ast.get("last_error") or "-", ast.get("last_fallback_status") or "-"
                ),
            })

        # 5) 알림 스레드 정지 감지 (백그라운드 모드에서는 동기 전송으로 바꾸지 않으므로 반드시 감지해야 함)
        if running and not process_hang and not starting and hb is not None:
            al = hb.get("alerts") or {}
            if al.get("async_mode"):
                a_epoch = al.get("epoch")
                a_lag = (now_epoch - float(a_epoch)) if a_epoch is not None else None
                if al.get("alive") is False or (a_lag is not None and a_lag > self.alert_stale_s):
                    incidents.append({
                        "kind": "ALERT_WORKER_DOWN",
                        "key": "ALERT_WORKER_DOWN",
                        "severity": "critical",
                        "msg": "알림 전송 스레드 정지 (alive=%s, 마지막 주기 %s초 전, 대기 알림 %s건). 알림이 쌓이기만 함" % (
                            al.get("alive"), "-" if a_lag is None else "%.0f" % a_lag, al.get("pending_count", "-")
                        ),
                    })

        # 6) 대체 알림 경로 중단 감지 (주기 점검 실패, 또는 실제 대체 전송 실패가 마지막 점검 성공보다 나중)
        probe = self._state.get("fallback_probe") or {}
        p_fail = int(probe.get("consecutive_failures") or 0)
        fb_status = str(ast.get("last_fallback_status") or "")
        fb_fail_at = _parse_ts(ast.get("last_failure_at"))
        probe_ok_at = _parse_ts(probe.get("last_ok_at"))
        alert_fb_failed = (
            self.fallback_webhook
            and fb_status.startswith("ERROR")
            and fb_fail_at is not None
            and (probe_ok_at is None or fb_fail_at > probe_ok_at)
        )
        if self.fallback_webhook and (p_fail > 0 or alert_fb_failed):
            incidents.append({
                "kind": "FALLBACK_OUTAGE",
                "key": "FALLBACK_OUTAGE",
                "severity": "error",
                "msg": "대체 알림 웹훅 전달 실패 (점검 연속 %d회 실패: %s, 최근 대체 전송: %s)" % (
                    p_fail, probe.get("last_error") or "-", fb_status or "-"
                ),
            })

        # 7) 감시견 dead-man ping 실패 (감시견 중단을 외부에서 감지하는 경로가 끊김)
        ping = self._state.get("ping") or {}
        ping_fail = int(ping.get("consecutive_failures") or 0)
        if self.ping_url and ping_fail >= self.escalate_count:
            incidents.append({
                "kind": "DEADMAN_PING_FAIL",
                "key": "DEADMAN_PING_FAIL",
                "severity": "error",
                "msg": "감시견 외부 생존 ping 연속 %d회 실패 (%s): 외부 dead-man 감시가 감시견 중단으로 오인하거나 "
                       "감시견 중단을 감지하지 못할 수 있음" % (ping_fail, ping.get("last_error") or "-"),
            })

        if running:
            proc_state = "HUNG" if process_hang else ("STARTING" if starting else "RUNNING")
        elif hb is None and db["open_orders"] == 0:
            proc_state = "NOT_STARTED"
        elif clean_shutdown:
            proc_state = "STOPPED_CLEAN"
        else:
            proc_state = "DOWN"
        identity_pid = pid if running else hb_pid
        receipt = self.fallback_receipt_status(now_dt)

        return {
            "at": now_iso,
            "process": {
                "state": proc_state,
                "pid": identity_pid,
                "started_at": None if starting else (hb or {}).get("started_at"),
                "start_age_s": start_age_s,
            },
            "fallback_receipt": receipt,
            "deploy_warnings": C.watchdog_warnings(self.cfg) + (
                [] if receipt["ok"] else ["대체 알림 수신 확인 안 됨: %s" % receipt["reason"]]
            ),
            "running": running,
            "pid": pid,
            "clean_shutdown": clean_shutdown,
            "fallback_configured": bool(self.fallback_webhook or self.fallback_sink),
            "fallback_warnings": C.alert_warnings(self.cfg),
            "incidents": incidents,
            "healthy": len(incidents) == 0,
            "db": {
                "open_orders": db["open_orders"],
                "pending_alerts": db["pending_alerts"],
                "db_locked": db["db_locked"],
                "db_error": db.get("db_error"),
                "readable": db_readable,
                "halts": db["halts"],
                "trader_db": dict((hb or {}).get("db") or {}) if hb_fresh else None,
            },
        }

    def _notify(self, kind, msg, now_dt, is_tg_outage=False, level="error", critical=True):
        at = now_dt.isoformat(timespec="seconds")
        full_msg = "[WATCHDOG:%s] %s" % (kind, msg)
        if not is_tg_outage and self.tg.enabled:
            ok, msg_id, tg_err = self.tg.send_verified(full_msg)
            if ok:
                return {
                    "kind": kind,
                    "channel": "telegram",
                    "status": "SENT",
                    "delivered": True,
                    "message_id": msg_id,
                    "error": None,
                }
        else:
            tg_err = "telegram outage active" if is_tg_outage else "telegram disabled"

        payload = {
            "at": at,
            "source": "watchdog",
            "alert_id": None,
            "code": None,
            "level": level,
            "kind": kind,
            "msg": full_msg,
            "error": tg_err,
            "consecutive_failures": 1,
            "total_failures": 1,
            "outage_duration_s": 0.0,
            "escalated": critical,
        }
        fb_status, ext_delivered, errors = deliver_fallback_channels(
            payload,
            fallback_webhook=self.fallback_webhook,
            fallback_log_path=self.fallback_log_path,
            fallback_transport=self.fallback_transport,
            fallback_sink=self.fallback_sink,
            logger=watchdog_log_,
        )
        if self.fallback_webhook and ext_delivered:
            channel = "webhook"
        elif self.fallback_sink is not None and ext_delivered:
            channel = "sink"
        elif fb_status == "LOGGED_ONLY":
            channel = "logged_only"
        elif fb_status == "UNCONFIGURED":
            channel = "unconfigured"
        else:
            channel = "error"
        return {
            "kind": kind,
            "channel": channel,
            "status": fb_status,
            "delivered": ext_delivered,
            "message_id": None,
            "error": ",".join(errors) if errors else tg_err,
        }

    def _identity(self, proc):
        return {"pid": proc.get("pid"), "started_at": proc.get("started_at")}

    def _track_lifecycle(self, report):
        """매매 프로세스의 실행 단위를 추적해 시작·재시작·정상 종료·중단을 구분한다.

        반환: (lifecycle_event or None, restarted_bool)
        - PROCESS_RESTARTED: 같은 실행이 정상 종료 기록 없이 다른 pid/시작 시각으로 바뀜 (SIGKILL·충돌 뒤 재가동 포함,
          폴링 사이에 중단과 재시작이 모두 지나간 경우 포함). 주문 정합성은 확정하지 않는다.
        - PROCESS_STARTED: 정상 종료 뒤(또는 처음) 새로 시작.
        - PROCESS_STOPPED: clean_shutdown 기록과 함께 종료.
        """
        proc = report["process"]
        st = proc["state"]
        run = self._state.get("run")
        event = None
        restarted = False
        if st in ("RUNNING", "HUNG"):
            ident = self._identity(proc)
            if run is None:
                self._state["run"] = ident
                self._state["run_end"] = None
            elif ident != {"pid": run.get("pid"), "started_at": run.get("started_at")}:
                prev_end = self._state.get("run_end")
                self._state["run"] = ident
                self._state["run_end"] = None
                restarted = True
                if prev_end == "STOPPED_CLEAN":
                    event = ("PROCESS_STARTED", "info", "v29 프로세스 시작 확인 (pid=%s, 시작 %s, 이전 실행은 정상 종료)" % (
                        ident["pid"], ident["started_at"] or "-"))
                else:
                    how = "중단(DOWN) 관측 뒤" if prev_end == "DOWN" else "정상 종료 기록 없이 (감시 주기 사이 중단·재가동 추정)"
                    event = ("PROCESS_RESTARTED", "error", "v29 프로세스 재가동 감지: 이전 pid=%s → 새 pid=%s, %s. "
                             "%s — 미정리 주문 %d건, HALT %d종목, 시작 대조 결과를 확인하세요." % (
                                 run.get("pid"), ident["pid"], how, RECOVERY_DISCLAIMER,
                                 report["db"]["open_orders"], len(report["db"]["halts"] or {})))
        elif st in ("DOWN", "STOPPED_CLEAN") and run is None:
            # 감시견이 이 실행의 '살아 있는 모습'을 본 적이 없어도 (감시견이 나중에 떴거나 상태 파일이 새것),
            # 죽은 실행의 식별자를 기록해 두어 다음 RUNNING 을 '재가동'으로 구분한다.
            self._state["run"] = self._identity(proc)
            self._state["run_end"] = st
        elif st in ("DOWN", "STOPPED_CLEAN") and run is not None and self._state.get("run_end") is None:
            self._state["run_end"] = st
            if st == "STOPPED_CLEAN" and proc.get("pid") == run.get("pid"):
                event = ("PROCESS_STOPPED", "info", "v29 프로세스 정상 종료 확인 (pid=%s, 미정리 주문 %d건)" % (
                    proc.get("pid"), report["db"]["open_orders"]))
            elif st == "STOPPED_CLEAN":
                self._state["run_end"] = "DOWN"
        return event, restarted

    def check_once(self, now=None, ping=True):
        """한 번 점검. ping=False 는 수동 1회 점검용: 감시견 상주 서비스가 죽어 있는데 수동 점검이 dead-man ping 을
        대신 보내 외부 감지를 가리는 일을 막는다."""
        now_dt = now or self.now()
        now_epoch = now_dt.timestamp()
        self._maybe_probe_fallback(now_dt)
        report = self.detect(now=now_dt)
        incidents = report["incidents"]
        proc_state = report["process"]["state"]
        is_tg_outage = any(i["kind"] == "TELEGRAM_OUTAGE" for i in incidents)
        current_keys = {i["key"]: i for i in incidents}
        notifications = []
        active = self._state["active"]
        clearing = self._state.setdefault("clearing", {})

        lifecycle, restarted = self._track_lifecycle(report)

        # 멈춤(HANG) 상태에서 강제 종료되면 PROCESS_HANG 은 '복구'가 아니라 '중단'으로 대체된다.
        if "PROCESS_DOWN" in current_keys and "PROCESS_HANG" in active:
            inc = current_keys["PROCESS_DOWN"]
            inc["msg"] += " (직전 멈춤/교착 상태에서 중단됨: PROCESS_HANG 은 복구가 아님)"

        for key, inc in current_keys.items():
            clearing.pop(key, None)
            prev_ts = self._state["last_notified"].get(key)
            if key not in active or prev_ts is None or (now_epoch - float(prev_ts)) >= self.cooldown_s:
                res = self._notify(
                    inc["kind"],
                    inc["msg"],
                    now_dt,
                    is_tg_outage=is_tg_outage,
                    level=inc["severity"],
                    critical=(inc["severity"] == "critical"),
                )
                notifications.append(res)
                self._state["last_notified"][key] = now_epoch
            active[key] = inc["msg"]

        if lifecycle is not None:
            kind, level, msg = lifecycle
            dropped = [k for k in active if k not in current_keys and k not in WATCHDOG_OWN_KEYS]
            if not report["db"]["readable"]:
                dropped = []    # DB 를 못 읽는 동안에는 이전 경보를 유지한다 (_clear_decision 의 keep)
            if restarted and dropped:
                msg += " 이전 실행의 경보 해제(복구 아님): %s" % ",".join(sorted(dropped))
            notifications.append(self._notify(
                kind, msg, now_dt, is_tg_outage=is_tg_outage, level=level, critical=(level != "info")))

        for old_key in list(active):
            if old_key in current_keys:
                continue
            decision = self._clear_decision(old_key, proc_state, restarted, current_keys,
                                            db_readable=report["db"]["readable"])
            if decision == "keep":
                clearing.pop(old_key, None)
                continue
            if decision == "drop":
                active.pop(old_key, None)
                self._state["last_notified"].pop(old_key, None)
                clearing.pop(old_key, None)
                continue
            # decision == "recover" / "cleared": 연속 관측으로 확인된 뒤에만 알림
            seen = int(clearing.get(old_key) or 0) + 1
            clearing[old_key] = seen
            if seen < self.recover_confirm_checks:
                continue
            db = report["db"]
            if decision == "recover":
                kind = "RECOVERED:" + old_key
                msg = "감지 조건 해소 관측: %s (같은 프로세스 pid=%s, %d회 연속 확인). %s — 미정리 주문 %d건, HALT %d종목." % (
                    old_key, report["process"]["pid"], seen, RECOVERY_DISCLAIMER,
                    db["open_orders"], len(db["halts"] or {}))
                evidence = self._recovery_evidence(old_key, db)
                if evidence:
                    msg += " " + evidence
            else:
                kind = "CLEARED:" + old_key
                msg = "중단 경보 해제: 정상 종료 기록(clean_shutdown)과 미정리 주문 0건 확인. 프로세스는 실행 중이 아님 (%s)." % (
                    RECOVERY_DISCLAIMER)
            notifications.append(self._notify(
                kind, msg, now_dt, is_tg_outage=is_tg_outage, level="info", critical=False))
            active.pop(old_key, None)
            self._state["last_notified"].pop(old_key, None)
            clearing.pop(old_key, None)
        if DB_KEY not in active:
            self._state.setdefault("db", {})["episode_started"] = None

        ping_err = self._maybe_ping(now_dt) if ping else None
        self._beat_self(now_dt)
        self._save_state()
        report["notifications"] = notifications
        report["lifecycle"] = lifecycle[0] if lifecycle else None
        report["ping_error"] = ping_err
        return report

    def _recovery_evidence(self, key, db):
        """item 73: DB 관련 경보 해제의 근거를 구분해 적는다. 감시견은 계좌를 조회하지 않으므로 계좌 대조는 확정하지 않는다."""
        if key not in (DB_KEY, UNVERIFIED_KEY):
            return ""
        tdb = db.get("trader_db") or {}
        parts = []
        if key == DB_KEY:
            ep = (self._state.get("db") or {}).get("episode_started")
            wok = tdb.get("last_write_ok_at")
            if wok is not None and (ep is None or float(wok) >= float(ep)):
                parts.append("근거: 감시견 읽기 정상 + 매매 프로세스 실제 DB 쓰기 성공 (%s)" % datetime.fromtimestamp(
                    float(wok), KST).isoformat(timespec="seconds"))
            elif tdb.get("last_probe_ok_at") is not None:
                parts.append("근거: 감시견 읽기 정상 + 쓰기 잠금 확인 성공뿐 (경보 뒤 실제 쓰기 성공은 관측 안 됨)")
            else:
                parts.append("근거: 감시견 읽기 정상뿐 (매매 프로세스 쓰기 확인 없음)")
            if tdb.get("order_unverified"):
                parts.append("상태 확인 불가 주문 %d건 남음 (ORDER_UNVERIFIED 유지)" % len(tdb["order_unverified"]))
        else:
            parts.append("근거: 매매 프로세스가 해당 주문을 DB 읽기·쓰기 오류 없이 키움 조회로 다시 대조했다고 보고")
        parts.append("계좌 대조는 이 알림으로 확정되지 않음 (계좌 미체결·체결·잔고는 직접 확인)")
        return "; ".join(parts) + "."

    @staticmethod
    def _clear_decision(key, proc_state, restarted, current_keys, db_readable=True):
        """감지 목록에서 사라진 경보 키를 어떻게 처리할지. 사라졌다는 사실만으로 RECOVERED 를 내지 않는다.

        - recover: 같은 프로세스가 RUNNING(생존신호 정상)인 상태에서 조건이 해소됨이 관측됨
        - cleared: PROCESS_DOWN 이 정상 종료 기록으로 해제됨 (재가동 아님)
        - drop: 재시작(새 실행)으로 대체됐거나, HANG 이 DOWN 으로 대체됨 — 별도 알림(재가동/중단)이 이미 나감
        - keep: 지금은 관측할 수 없음 (중단·멈춤·시작 중) — 경보 유지
        """
        if key in WATCHDOG_OWN_KEYS:
            # 감시견이 직접 관측하는 경로(대체 웹훅 점검·dead-man ping)는 매매 프로세스 상태와 무관하다.
            return "recover"
        if not db_readable and key != DB_KEY:
            # item 72: DB 를 못 읽으면 DB 에서 오는 조건(취소 미확정·조회 장애·기한 초과·미정리 주문)은 '사라진' 것이 아니라
            # 안 보이는 것이다. 재시작으로 대체됐더라도 해제·복구 알림을 내지 않고 유지한다.
            return "keep"
        if restarted:
            return "drop"
        if key == "PROCESS_HANG" and "PROCESS_DOWN" in current_keys:
            return "drop"
        if proc_state == "RUNNING":
            return "recover"
        if key == "PROCESS_DOWN" and proc_state == "STOPPED_CLEAN":
            return "cleared"
        if key == "PROCESS_HANG" and proc_state in ("DOWN", "STOPPED_CLEAN", "NOT_STARTED"):
            return "drop"
        return "keep"

    def run_forever(self, max_cycles=None):
        """systemd Type=notify: 첫 점검 뒤 READY=1, 매 점검 성공 뒤 WATCHDOG=1.

        점검이 예외로 끝나면 WATCHDOG=1 을 보내지 않는다 → WatchdogSec 초과 시 systemd 가 감시견을 강제 종료·재시작하고
        유닛의 ExecStopPost(--notify-unit-stop)가 알린다. 감시견이 멈춘(hang) 경우도 같은 경로로 감지된다.
        (OnFailure 는 자동 재시작에서 불리지 않는다: item 71 실측, systemd 249. 재시작을 포기해 failed 가 될 때만 불린다.)
        """
        cycles = 0
        ready_sent = False
        while max_cycles is None or cycles < max_cycles:
            try:
                self.check_once()
                if not ready_sent:
                    self.notify_fn("READY=1")
                    ready_sent = True
                self.notify_fn("WATCHDOG=1")
            except Exception as e:
                watchdog_log_.error("watchdog check failed: %s: %s", type(e).__name__, e)
            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                break
            self.sleep(self.poll_s)


def unit_stop_event(unit, env=None):
    """systemd ExecStopPost 용 판정: 정상 종료(SERVICE_RESULT=success)가 아니면 알릴 문구를 돌려준다.

    item 71 실측(systemd 249, 사용자 매니저): Restart= 로 자동 재시작되는 실패(WatchdogSec 타임아웃·SIGKILL·
    비정상 종료)에서는 유닛이 failed 상태를 거치지 않아 OnFailure 가 불리지 않았다. ExecStopPost 는 자동 재시작
    때도 매번 실행되고 SERVICE_RESULT·EXIT_CODE·EXIT_STATUS 를 받으므로 이 경로로 감시견 자신의 중단을 알린다.
    SERVICE_RESULT 가 없으면(systemd 밖에서 실행 등) 판정할 수 없으므로 알린다(놓치는 쪽보다 낫다).
    """
    env = os.environ if env is None else env
    result = env.get("SERVICE_RESULT", "")
    if result == "success":
        return None
    return ("systemd 유닛 비정상 종료: %s (result=%s, exit=%s/%s). 자동 재시작되면 OnFailure 는 불리지 않으므로 "
            "이 알림이 중단 기록이다. 감시견이면 재시작까지 매매 프로세스 감시가 없었음"
            % (unit, result or "unknown", env.get("EXIT_CODE", "") or "-", env.get("EXIT_STATUS", "") or "-"))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="v29live.watchdog")
    ap.add_argument("--config", required=True)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--status", action="store_true",
                    help="읽기 전용 점검: 알림을 보내지 않고 감시견 상태 파일도 쓰지 않는다 (상주 감시견과 경합 없음)")
    ap.add_argument("--fallback-test", action="store_true",
                    help="대체 웹훅으로 수신 시험 코드를 보낸다 (받은 사람이 --fallback-confirm 으로 확인)")
    ap.add_argument("--fallback-confirm", metavar="CODE", help="받은 수신 시험 코드를 기록한다")
    ap.add_argument("--notify-unit-failure", metavar="UNIT",
                    help="systemd OnFailure 용: 감시견/매매 유닛 실패를 텔레그램·대체 경로로 직접 알린다")
    ap.add_argument("--notify-unit-stop", metavar="UNIT",
                    help="systemd ExecStopPost 용: SERVICE_RESULT 가 success 가 아니면(자동 재시작 포함) 알린다")
    a = ap.parse_args(argv)
    try:
        cfg = C.load(a.config)
    except (C.ConfigError, OSError, ValueError) as e:
        print("설정 오류: %s" % e, file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for w in C.alert_warnings(cfg):
        watchdog_log_.warning(w)
    for w in C.watchdog_warnings(cfg):
        watchdog_log_.warning(w)
    wd = Watchdog(cfg)
    if a.fallback_test:
        res = wd.send_fallback_test()
        if res["ok"]:
            print("수신 시험 메시지를 보냈습니다 (%s). 대체 채널에서 받은 코드를 --fallback-confirm 으로 넣으세요." % res["sent_at"])
            return 0
        print("수신 시험 전송 실패: %s" % res["error"], file=sys.stderr)
        return 1
    if a.fallback_confirm:
        ok, msg = wd.confirm_fallback_receipt(a.fallback_confirm)
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if a.notify_unit_failure:
        res = wd._notify(
            "UNIT_FAILED",
            "systemd 유닛 실패/재시작: %s (감시견 자체 중단이면 그동안 매매 프로세스 감시가 없었음)" % a.notify_unit_failure,
            wd.now(),
            level="critical",
            critical=True,
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res["delivered"] else 1
    if a.notify_unit_stop:
        msg = unit_stop_event(a.notify_unit_stop)
        if msg is None:
            print(json.dumps({"kind": "UNIT_STOPPED_ABNORMAL", "skipped": "SERVICE_RESULT=success"}))
            return 0
        res = wd._notify("UNIT_STOPPED_ABNORMAL", msg, wd.now(), level="critical", critical=True)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res["delivered"] else 1
    if a.status:
        res = wd.detect()
        res["watchdog_self"] = dict(wd._state.get("watchdog") or {})
        res["active_alerts"] = sorted(wd._state.get("active") or {})
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["healthy"] else 1
    if a.once:
        res = wd.check_once(ping=False)
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print("healthy=%s incidents=%d" % (res["healthy"], len(res["incidents"])))
            for inc in res["incidents"]:
                print("- [%s] %s" % (inc["kind"], inc["msg"]))
        return 0 if res["healthy"] else 1
    try:
        wd.run_forever()
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
