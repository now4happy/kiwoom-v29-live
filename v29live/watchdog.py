"""외부 생존 감시기(Watchdog): 프로세스 중단·멈춤(hang/deadlock)·키움 장애·텔레그램 장애를 외부에서 감지·전파한다."""
import argparse
import json
import logging
import os
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

from . import config as C
from .alerts import deliver_fallback_channels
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
    ):
        self.cfg = cfg
        self.now = now or (lambda: datetime.now(KST))
        self.sleep = sleep
        self.heartbeat_path = C.resolve_heartbeat_path(cfg)
        self.lock_path = os.path.abspath(str(cfg["lock_path"]))
        self.db_path = os.path.abspath(str(cfg["db_path"]))
        self.state_path = state_path or (self.heartbeat_path + ".watchdog.json")
        self._pid_alive_fn = pid_alive_fn or _default_pid_alive
        self._lock_held_fn = lock_held_fn or (lambda: _default_lock_held(self.lock_path))
        self.fallback_transport = fallback_transport
        self.fallback_sink = fallback_sink

        r = cfg.get("risk") or {}
        self.heartbeat_stale_s = float(r.get("heartbeat_stale_s", 30))
        self.watch_interval_s = float(r.get("watch_interval_s", 15))
        self.watch_stale_s = max(self.heartbeat_stale_s, self.watch_interval_s * 3.0)
        self.query_failure_alert_s = float(r.get("query_failure_alert_s", 60))
        self.max_consecutive_errors = int(r.get("max_consecutive_errors", 5))
        self.escalate_count = int(r.get("alert_failure_escalate_count", 3))
        self.poll_s = float(r.get("watchdog_poll_s", 10))
        self.cooldown_s = float(r.get("watchdog_alert_cooldown_s", 120))
        self.fallback_webhook = str(r.get("alert_fallback_webhook") or "").strip()
        self.fallback_log_path = str(r.get("alert_fallback_log_path") or "").strip()
        prefix = "" if cfg["mode"] == "real" else "[%s] " % cfg["mode"].upper()
        self.tg = Telegram(
            cfg["telegram"],
            None,
            lambda lv, m: getattr(watchdog_log_, lv if hasattr(watchdog_log_, lv) else "info")(m),
            transport=tg_transport,
            clock=lambda: self.now().timestamp(),
            prefix=prefix,
        )
        self._state = self._load_state()

    def _load_state(self):
        if not self.state_path or not os.path.exists(self.state_path):
            return {"active": {}, "last_notified": {}}
        try:
            with open(self.state_path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {
                    "active": dict(data.get("active") or {}),
                    "last_notified": dict(data.get("last_notified") or {}),
                }
        except (OSError, ValueError):
            pass
        return {"active": {}, "last_notified": {}}

    def _save_state(self):
        if not self.state_path:
            return
        parent = os.path.dirname(os.path.abspath(self.state_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".wd-", dir=parent or ".")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                json.dump(self._state, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(tmp, self.state_path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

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

            kv_alert = con.execute("select value from kv where key='alert_stats'").fetchone()
            if kv_alert:
                out["alert_stats"] = json.loads(kv_alert["value"])
            kv_halts = con.execute("select value from kv where key='halts'").fetchone()
            if kv_halts:
                out["halts"] = json.loads(kv_halts["value"])
            out["pending_alerts"] = int(
                con.execute(
                    "select count(*) from alerts where status in ('PENDING','FAILED','NO_CHANNEL')"
                ).fetchone()[0]
            )
        except sqlite3.OperationalError as e:
            msg = str(e).lower()
            if "locked" in msg or "busy" in msg:
                out["db_locked"] = True
            else:
                out["db_error"] = str(e)
        finally:
            if con is not None:
                con.close()
        return out

    def detect(self, now=None):
        now_dt = now or self.now()
        now_epoch = now_dt.timestamp()
        now_iso = now_dt.isoformat(timespec="seconds")

        hb, hb_err = self._read_heartbeat()
        db = self._inspect_db(now_dt)
        pid = (hb.get("pid") if hb else None) or self._read_lock_pid()
        lock_held = self._lock_held_fn()
        pid_alive = self._pid_alive_fn(pid) if pid is not None else False
        running = bool(lock_held or pid_alive)
        clean_shutdown = bool(hb.get("clean_shutdown")) if hb else False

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
        if running:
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

        # 3) 키움 조회 장애 및 시세 루프 정지 감지
        q_loop = (hb or {}).get("quote_loop") or {}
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
        elif running and not process_hang and q_epoch is not None and (now_epoch - float(q_epoch)) > quote_hang_s:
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

        return {
            "at": now_iso,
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
                "halts": db["halts"],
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

    def check_once(self, now=None):
        now_dt = now or self.now()
        now_epoch = now_dt.timestamp()
        report = self.detect(now=now_dt)
        incidents = report["incidents"]
        is_tg_outage = any(i["kind"] == "TELEGRAM_OUTAGE" for i in incidents)
        current_keys = {i["key"]: i for i in incidents}
        notifications = []

        for key, inc in current_keys.items():
            prev_ts = self._state["last_notified"].get(key)
            if key not in self._state["active"] or prev_ts is None or (now_epoch - float(prev_ts)) >= self.cooldown_s:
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
            self._state["active"][key] = inc["msg"]

        for old_key in list(self._state["active"]):
            if old_key not in current_keys:
                res = self._notify(
                    "RECOVERED:" + old_key,
                    "복구 확인: %s 해소" % old_key,
                    now_dt,
                    is_tg_outage=is_tg_outage,
                    level="info",
                    critical=False,
                )
                notifications.append(res)
                self._state["active"].pop(old_key, None)
                self._state["last_notified"].pop(old_key, None)

        self._save_state()
        report["notifications"] = notifications
        return report

    def run_forever(self, max_cycles=None):
        cycles = 0
        while max_cycles is None or cycles < max_cycles:
            self.check_once()
            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                break
            self.sleep(self.poll_s)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="v29live.watchdog")
    ap.add_argument("--config", required=True)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        cfg = C.load(a.config)
    except (C.ConfigError, OSError, ValueError) as e:
        print("설정 오류: %s" % e, file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for w in C.alert_warnings(cfg):
        watchdog_log_.warning(w)
    wd = Watchdog(cfg)
    if a.once:
        res = wd.check_once()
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
