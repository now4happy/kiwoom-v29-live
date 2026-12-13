"""지속 가능한 알림 아웃박스, 텔레그램 전달 확인, 독립 대체 알림 경로(webhook·로그 파일·critical sink)."""
import json
import logging
import os
import sqlite3
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
alert_log_ = logging.getLogger("v29live.alert")


def _parse_ts(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
        return dt.replace(tzinfo=KST) if dt.tzinfo is None else dt.astimezone(KST)
    except ValueError:
        return None


def post_webhook(url, payload, transport=None, timeout=5):
    """Send JSON payload to fallback webhook and verify actual HTTP/JSON acceptance. -> None or error string."""
    try:
        if transport is not None:
            res = transport(url, payload)
            if isinstance(res, dict) and res.get("ok") is False:
                return "webhook:ok=false"
            return None
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            body = resp.read(65536).decode("utf-8", errors="replace").strip()
            if not (200 <= status < 300):
                return "webhook:HTTP%s" % status
            if body:
                try:
                    parsed = json.loads(body)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict) and parsed.get("ok") is False:
                    return "webhook:ok=false"
            return None
    except Exception as e:
        return "webhook:%s" % type(e).__name__


def deliver_fallback_channels(
    payload,
    fallback_webhook="",
    fallback_log_path="",
    fallback_transport=None,
    fallback_sink=None,
    logger=None,
):
    """Deliver fallback alert and distinguish true external user delivery from local logging.

    Returns (status_str, ext_delivered_bool, errors_list):
    - "SENT": external user channel (webhook and/or sink) succeeded with no errors.
    - "PARTIAL:...": external channel succeeded, another channel (e.g. local file) failed.
    - "LOGGED_ONLY": only local file / logger recorded the alert (NO external delivery configured).
    - "UNCONFIGURED": neither external webhook/sink nor fallback log file is configured.
    - "ERROR:...": configured channel(s) failed and no external channel delivered.
    """
    log = logger or alert_log_
    prefix = "[ALERT-ESCALATION]" if payload.get("escalated") else "[ALERT-FALLBACK]"
    log.critical(
        "%s tg_err=%s fail_streak=%s outage=%.0fs code=%s msg=%s",
        prefix,
        payload.get("error"),
        payload.get("consecutive_failures", 0),
        float(payload.get("outage_duration_s") or 0.0),
        payload.get("code") or "-",
        str(payload.get("msg") or "").replace("\n", " | ")[:300],
    )
    errors = []
    ext_ok = False
    file_ok = False

    if fallback_sink is not None:
        try:
            fallback_sink(payload)
            ext_ok = True
        except Exception as e:
            errors.append("sink:%s" % type(e).__name__)

    if fallback_log_path:
        try:
            parent = os.path.dirname(os.path.abspath(fallback_log_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(fallback_log_path, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
            file_ok = True
        except Exception as e:
            errors.append("file:%s" % type(e).__name__)

    if fallback_webhook:
        err = post_webhook(fallback_webhook, payload, transport=fallback_transport, timeout=5)
        if err:
            errors.append(err)
        else:
            ext_ok = True

    if errors:
        status = ("PARTIAL:" if ext_ok else "ERROR:") + ",".join(errors)
    elif ext_ok:
        status = "SENT"
    elif file_ok:
        status = "LOGGED_ONLY"
    else:
        status = "UNCONFIGURED"
    return status, ext_ok, errors


class AlertDispatcher:
    def __init__(self, tg, store, cfg, now, fallback_transport=None, fallback_sink=None):
        self.tg = tg
        self.s = store
        self.cfg = cfg
        self.now = now
        self.fallback_transport = fallback_transport
        self.fallback_sink = fallback_sink
        r = cfg.get("risk") or {}
        self.retry_interval_s = float(r.get("alert_retry_interval_s", 30))
        self.escalate_count = int(r.get("alert_failure_escalate_count", 3))
        self.query_failure_alert_s = float(r.get("query_failure_alert_s", 60))
        self.fallback_webhook = str(r.get("alert_fallback_webhook") or "").strip()
        self.fallback_log_path = str(r.get("alert_fallback_log_path") or "").strip()
        self._deliver_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._last_loop_epoch = None
        self._last_loop_at = None
        # 한 번 start() 되면(백그라운드 모드) 호출자 스레드에서 동기 전송하지 않는다.
        # 알림 스레드가 죽어도 아웃박스에만 쌓고, 감시견이 alerts.alive=False 로 감지한다.
        self.async_mode = False
        self.sync_fallback_refused = 0
        # DB 잠금 등으로 아웃박스에 적재하지 못한 알림. 알림 스레드(또는 flush)가 DB 가 풀리면 다시 적재한다.
        self._mem_lock = threading.Lock()
        self._mem_pending = []
        self._persist_lock = threading.Lock()

    def _has_external_fallback(self):
        return bool(self.fallback_webhook or self.fallback_sink)

    def _stats(self):
        # item 73: DB 읽기가 실패해도 알림 전달(텔레그램·대체 웹훅)을 끝까지 하도록 마지막으로 읽은 통계를 쓴다.
        try:
            st = self.s.get("alert_stats")
            self._last_stats = dict(st) if st else None
        except sqlite3.Error as e:
            alert_log_.error("alert_stats DB 읽기 실패(마지막 값 사용): %s: %s", type(e).__name__, e)
            st = getattr(self, "_last_stats", None)
        return dict(st or {
            "total_failures": 0,
            "consecutive_failures": 0,
            "first_failed_at": None,
            "last_failure_at": None,
            "last_delivered_at": None,
            "last_error": None,
            "escalated": False,
            "fallback_configured": self._has_external_fallback(),
            "last_fallback_status": None,
            "last_fallback_delivered": False,
            "last_fallback_delivered_at": None,
        })

    # ---------- 비동기 아웃박스 스레드 ----------
    def is_running(self):
        return bool(self._thread is not None and self._thread.is_alive() and not self._stop.is_set())

    def start(self):
        if self.is_running():
            return
        self._stop.clear()
        self._wake.clear()
        self.async_mode = True
        self._record_beat()
        self._thread = threading.Thread(target=self._run_loop, name="v29-alerts", daemon=True)
        self._thread.start()

    def stop(self, timeout=2.0):
        self._stop.set()
        self._wake.set()
        th = self._thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=timeout)
        self._thread = None
        # 의도적 정지 뒤에는 이전처럼 동기 전송을 허용한다 (종료 직전 알림). 스레드가 '죽은' 경우와 구분된다.
        self.async_mode = False

    def wake(self):
        self._wake.set()

    def _record_beat(self):
        now_dt = self.now()
        self._last_loop_epoch = now_dt.timestamp()
        self._last_loop_at = now_dt.isoformat(timespec="seconds")

    def _run_loop(self):
        interval = min(5.0, max(0.25, self.retry_interval_s / 2.0 if self.retry_interval_s > 0 else 1.0))
        while not self._stop.is_set():
            self._record_beat()
            try:
                self.flush()
            except Exception as e:
                alert_log_.warning("alert worker flush error: %s: %s", type(e).__name__, e)
            with self._mem_lock:
                has_mem = bool(self._mem_pending)
            if has_mem:
                self._wake.wait(min(interval, 1.0))
                self._wake.clear()
                continue
            self._wake.wait(interval)
            self._wake.clear()

    def liveness_snapshot(self):
        # item 72: heartbeat 스레드에서 부른다. 다른 스레드가 DB 잠금(busy timeout)을 기다리며 Store 잠금을 쥐고 있으면
        # 기다리지 않고 마지막으로 읽은 값을 쓴다 (store_busy=True). heartbeat 가 멈추면 감시견은 원인 대신 멈춤만 본다.
        busy = False
        st = None
        if self.s._lock.acquire(timeout=0.5):
            try:
                st = self.status_summary()
                self._last_status = dict(st)
            except sqlite3.Error:
                busy = True
            finally:
                self.s._lock.release()
        else:
            busy = True
        if st is None:
            st = dict(getattr(self, "_last_status", None) or {"pending_count": None})
        return {
            "store_busy": busy,
            "alive": self.is_running(),
            "async_mode": bool(self.async_mode),
            "sync_fallback_refused": int(self.sync_fallback_refused),
            "at": self._last_loop_at,
            "epoch": self._last_loop_epoch,
            "pending_count": st["pending_count"],
            "unpersisted_count": self.unpersisted_count(),
            "consecutive_failures": int(st.get("consecutive_failures") or 0),
            "last_delivered_at": st.get("last_delivered_at"),
            "last_error": st.get("last_error"),
            "escalated": bool(st.get("escalated")),
            "fallback_configured": bool(st.get("fallback_configured")),
            "last_fallback_status": st.get("last_fallback_status"),
            "last_fallback_delivered": bool(st.get("last_fallback_delivered")),
        }

    # ---------- 적재 / 전달 ----------
    def unpersisted_count(self):
        with self._mem_lock:
            return len(self._mem_pending)

    def _add_alert(self, at, code, level, msg, dedup_key=None, critical=False, keyboard=False):
        """아웃박스 적재. DB 가 잠겨 실패하면 메모리에 두고 None 을 돌려준다 (호출자에게 예외를 넘기지 않음)."""
        try:
            self._persist_mem_pending()
            return self.s.add_alert(at, code, level, msg, dedup_key=dedup_key, critical=critical, keyboard=keyboard)
        except sqlite3.Error as e:
            with self._mem_lock:
                self._mem_pending.append(dict(at=at, code=code, level=level, msg=msg, dedup_key=dedup_key,
                                              critical=critical, keyboard=keyboard))
            alert_log_.error("alert outbox write failed (%s: %s): kept in memory for retry: %s",
                             type(e).__name__, e, str(msg).replace("\n", " | ")[:200])
            return None

    def _persist_mem_pending(self):
        """메모리에 남은 알림을 순서대로 아웃박스에 적재한다. DB 오류는 호출자에게 넘긴다 (남은 것은 유지)."""
        with self._mem_lock:
            if not self._mem_pending:
                return
        with self._persist_lock:            # 두 스레드가 같은 항목을 두 번 적재하지 않게 한다
            while True:
                with self._mem_lock:
                    if not self._mem_pending:
                        return
                    item = self._mem_pending[0]
                self.s.add_alert(item["at"], item["code"], item["level"], item["msg"], dedup_key=item["dedup_key"],
                                 critical=item["critical"], keyboard=item["keyboard"])
                with self._mem_lock:
                    self._mem_pending.pop(0)

    def enqueue(self, level, msg, code=None, critical=False, dedup_key=None, keyboard=False):
        """Non-blocking outbox enqueue; wakes alert thread without waiting on HTTP I/O."""
        now = self.now()
        at = now.isoformat(timespec="seconds")
        aid = self._add_alert(
            at, code, level, msg, dedup_key=dedup_key, critical=critical, keyboard=keyboard
        )
        self._wake.set()
        return aid

    def enqueue_or_dispatch(self, level, msg, code=None, critical=False, dedup_key=None, keyboard=False):
        """백그라운드 모드에서는 항상 아웃박스 적재만 한다 (호출 스레드가 HTTP 를 기다리지 않음).

        알림 스레드가 죽은 경우에도 동기 전송으로 바꾸지 않는다: 그 경우 감시·시세 스레드가 텔레그램/웹훅
        타임아웃 동안 막혀 교착·지연이 생긴다. 대신 아웃박스에 남기고 감시견이 ALERT_WORKER_DOWN 을 낸다.
        """
        if self.async_mode:
            if not self.is_running() and not self._stop.is_set():
                self.sync_fallback_refused += 1
                alert_log_.error("alert worker not running: alert queued only (no synchronous send)")
            return self.enqueue(
                level, msg, code=code, critical=critical, dedup_key=dedup_key, keyboard=keyboard
            )
        return self.dispatch(
            level, msg, code=code, critical=critical, dedup_key=dedup_key, keyboard=keyboard
        )

    def dispatch(self, level, msg, code=None, critical=False, dedup_key=None, keyboard=False):
        now = self.now()
        at = now.isoformat(timespec="seconds")
        aid = self._add_alert(
            at, code, level, msg, dedup_key=dedup_key, critical=critical, keyboard=keyboard
        )
        if aid is None:
            return False
        with self._deliver_lock:
            row = self.s.get_alert(aid)
            if not row or row["status"] == "SENT":
                return True
            return self._deliver(row, critical=critical, keyboard=keyboard, now=now)

    def flush(self, now=None, limit=10):
        try:
            self._persist_mem_pending()
        except sqlite3.Error as e:
            alert_log_.warning("alert outbox still unavailable (%s: %s): %d alert(s) kept in memory",
                               type(e).__name__, e, self.unpersisted_count())
        with self._deliver_lock:
            now_dt = now or self.now()
            now_iso = now_dt.isoformat(timespec="seconds")
            rows = self.s.pending_alerts(now_iso, limit=limit)
            sent = 0
            for row in rows:
                if self._stop.is_set() and self._thread is threading.current_thread():
                    break
                if self._deliver(
                    row,
                    critical=bool(row.get("critical") or row["level"] == "error"),
                    keyboard=bool(row.get("keyboard")),
                    now=now_dt,
                ):
                    sent += 1
            return sent

    def _deliver(self, row, critical=False, keyboard=False, now=None):
        now = now or self.now()
        at = now.isoformat(timespec="seconds")
        attempts = int(row["attempts"] or 0) + 1
        if self.tg.enabled:
            ok, msg_id, err = self.tg.send_verified(row["msg"], keyboard=keyboard)
        else:
            ok, msg_id, err = False, None, "telegram disabled"

        if ok:
            self.s.update_alert(
                row["id"],
                status="SENT",
                attempts=attempts,
                last_attempt_at=at,
                delivered_at=at,
                message_id=msg_id,
                last_error=None,
            )
            st = self._stats()
            st["consecutive_failures"] = 0
            st["first_failed_at"] = None
            st["last_delivered_at"] = at
            st["last_error"] = None
            st["escalated"] = False
            st["fallback_configured"] = self._has_external_fallback()
            self.s.put("alert_stats", st)
            return True

        has_ext = self._has_external_fallback()
        st = self._stats()
        st["total_failures"] = int(st.get("total_failures") or 0) + 1
        st["consecutive_failures"] = int(st.get("consecutive_failures") or 0) + 1
        if not st.get("first_failed_at"):
            st["first_failed_at"] = at
        st["last_failure_at"] = at
        st["last_error"] = err
        first_dt = _parse_ts(st["first_failed_at"]) or now
        duration_s = max(0.0, (now - first_dt).total_seconds())
        escalated = bool(
            st.get("escalated")
            or critical
            or st["consecutive_failures"] >= self.escalate_count
            or duration_s >= self.query_failure_alert_s
        )
        st["escalated"] = escalated
        st["fallback_configured"] = has_ext

        if not self.tg.enabled and not has_ext:
            self.s.update_alert(
                row["id"],
                status="NO_CHANNEL",
                attempts=attempts,
                last_attempt_at=at,
                last_error=err,
            )
            fb_status, ext_delivered = self._send_fallback(row, st, duration_s, escalated, at)
            st["last_fallback_status"] = fb_status
            st["last_fallback_delivered"] = ext_delivered
            self.s.put("alert_stats", st)
            return False

        next_retry = (now + timedelta(seconds=self.retry_interval_s)).isoformat(timespec="seconds")
        self.s.update_alert(
            row["id"],
            status="FAILED",
            attempts=attempts,
            last_attempt_at=at,
            next_retry_at=next_retry,
            last_error=err,
        )
        fb_status, ext_delivered = self._send_fallback(row, st, duration_s, escalated, at)
        st["last_fallback_status"] = fb_status
        st["last_fallback_delivered"] = ext_delivered
        if ext_delivered:
            st["last_fallback_delivered_at"] = at
        self.s.put("alert_stats", st)
        return False

    def _send_fallback(self, row, stats, duration_s, escalated, at):
        payload = {
            "at": at,
            "alert_id": row["id"],
            "code": row["code"],
            "level": row["level"],
            "msg": row["msg"],
            "error": stats.get("last_error"),
            "consecutive_failures": stats.get("consecutive_failures", 0),
            "total_failures": stats.get("total_failures", 0),
            "outage_duration_s": round(duration_s, 1),
            "escalated": escalated,
        }
        fb_status, ext_delivered, _ = deliver_fallback_channels(
            payload,
            fallback_webhook=self.fallback_webhook,
            fallback_log_path=self.fallback_log_path,
            fallback_transport=self.fallback_transport,
            fallback_sink=self.fallback_sink,
            logger=alert_log_,
        )
        self.s.update_alert(
            row["id"],
            fallback_sent_at=at if ext_delivered else None,
            fallback_status=fb_status,
        )
        return fb_status, ext_delivered

    def status_summary(self):
        st = self._stats()
        with self.s._lock:
            pending = self.s.con.execute(
                "select count(*) from alerts where status in ('PENDING','FAILED')"
            ).fetchone()[0]
        st["pending_count"] = int(pending)
        st["has_telegram"] = bool(self.tg.enabled)
        st["has_external_fallback"] = self._has_external_fallback()
        st["has_fallback_log"] = bool(self.fallback_log_path)
        st["fallback_configured"] = self._has_external_fallback()
        return st
