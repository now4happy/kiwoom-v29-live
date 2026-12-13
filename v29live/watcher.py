"""시세 폴링(minute_bars)·텔레그램과 독립적인 미정리 주문·취소 감시기 (전용 스레드·종목별 잠금)."""
from concurrent.futures import ThreadPoolExecutor
import logging
import sqlite3
import threading
import time

from .broker import DONE, HALT, RECOVERY_CONFLICT, parse_ts


class CancelWatcher:
    """시세·텔레그램·타 종목 지연과 무관하게 미정리 주문을 실제 경과 시간(초) 기준으로 독립 감시한다."""

    def __init__(self, broker, store, cfg, log, now, lock=None, lock_for_code=None, own_qty_fn=None,
                 on_settled=None, on_halt=None, alerts=None, quote_errors_fn=None):
        self.broker = broker
        self.s = store
        self.cfg = cfg
        self.log = log
        self.now = now
        self._lock = lock or (broker._lock if broker is not None else threading.RLock())
        self._lock_for_code = lock_for_code
        self._own_qty_fn = own_qty_fn or (lambda code: 0)
        self._on_settled = on_settled
        self._on_halt = on_halt
        self.alerts = alerts
        self._quote_errors_fn = quote_errors_fn or (lambda: 0)
        self._last_query_alert = {}
        self._alert_state_lock = threading.Lock()
        self._inflight_lock = threading.Lock()
        self._in_flight = {}  # {oid: (code, started_monotonic)}
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._pool = None
        self._last_loop_epoch = None
        self._last_loop_at = None
        self._loop_seq = 0

    def _safe_log(self, level, msg, code=None):
        """오류 처리 중의 기록이 또 실패해도(DB 잠금 등) 감시 스레드·작업자가 죽지 않게 한다."""
        try:
            self.log(level, msg, code)
        except Exception as e:
            logging.getLogger("v29live").error("watcher log failed: %s: %s | %s", type(e).__name__, e, msg)

    def _try_write(self, oid, **kw):
        """item 72: 감시 시작 때의 부수 기록(기한 저장). DB 잠금으로 실패해도 이 주기 감시는 계속한다.
        기한은 submitted_at/cancel_at 으로 메모리에서 다시 계산되므로 저장 실패가 기한을 늦추지 않는다."""
        try:
            self.s.update_order(oid, **kw)
            return True
        except sqlite3.Error as e:
            logging.getLogger("v29live").error("[ORDER-DB-FAIL] #%s 감시 기한 기록 실패(감시는 계속): %s: %s",
                                               oid, type(e).__name__, e)
            return False

    def _code_lock(self, code):
        return self._lock_for_code(code) if self._lock_for_code is not None else self._lock

    # ---------- 전용 백그라운드 감시 스레드 ----------
    def is_running(self):
        return bool(self._thread is not None and self._thread.is_alive() and not self._stop.is_set())

    def start(self, tick_s=None):
        if self.is_running():
            return
        self._stop.clear()
        self._wake.clear()
        max_workers = max(4, min(16, len(self.cfg.get("symbols") or []) + 2))
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="v29-watch-worker")
        self._record_beat()
        self._thread = threading.Thread(
            target=self._run_loop, args=(tick_s,), name="v29-watcher", daemon=True
        )
        self._thread.start()

    def stop(self, timeout=2.0):
        self._stop.set()
        self._wake.set()
        th = self._thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=timeout)
        self._thread = None
        pool = self._pool
        self._pool = None
        if pool is not None:
            pool.shutdown(wait=False)

    def wake(self):
        self._wake.set()

    def _record_beat(self):
        now_dt = self.now()
        self._last_loop_epoch = now_dt.timestamp()
        self._last_loop_at = now_dt.isoformat(timespec="seconds")
        self._loop_seq += 1

    def liveness_snapshot(self):
        now_m = time.monotonic()
        with self._inflight_lock:
            codes = sorted({code for code, _ in self._in_flight.values()})
            oldest = max((now_m - started for _, started in self._in_flight.values()), default=0.0)
        return {
            "alive": self.is_running(),
            "at": self._last_loop_at,
            "epoch": self._last_loop_epoch,
            "seq": self._loop_seq,
            "in_flight_codes": codes,
            "oldest_in_flight_s": round(oldest, 2),
        }

    def _run_loop(self, tick_s=None):
        watch_interval_s = float(self.cfg["risk"].get("watch_interval_s", 15))
        step_s = float(tick_s) if tick_s is not None else min(0.5, max(0.1, watch_interval_s / 10.0))
        while not self._stop.is_set():
            self._record_beat()
            if self.broker is not None:
                try:
                    self._dispatch_background_cycle()
                except Exception as e:
                    self._safe_log("warning", "독립 감시기 주기 오류: %s: %s" % (type(e).__name__, e))
            self._wake.wait(step_s)
            self._wake.clear()

    def _dispatch_background_cycle(self):
        now_dt = self.now()
        risk = self.cfg["risk"]
        watch_interval_s = float(risk.get("watch_interval_s", 15))
        cancel_after_s = self._effective_cancel_after_s()

        for o in self.s.unapplied_orders():
            if self._stop.is_set():
                return
            self._submit_bg_task(("unapplied", o["id"]), o["code"], self._apply_unapplied_order, o, now_dt)

        for o in self.s.open_orders():
            if self._stop.is_set():
                return
            oid = o["id"]
            code = o["code"]
            with self._inflight_lock:
                if any(c == code for c, _ in self._in_flight.values()):
                    continue
            st = o["state"]
            if st == "HALT" and (o.get("note") or "").startswith(RECOVERY_CONFLICT):
                if self._on_halt is not None:
                    self._on_halt(code, o["note"][len(RECOVERY_CONFLICT):])
                continue
            unknown = st in ("SENDING", "UNKNOWN", "NOT_FOUND") or (st == "HALT" and not o.get("ord_no"))
            deadline = self.broker.unknown_deadline(o) if unknown else self.broker.cancel_deadline(o)
            if not o.get("watch_deadline_at") and deadline is not None:
                with self._code_lock(code):
                    cur = self.s.order(oid)
                    if cur and not cur.get("watch_deadline_at"):
                        if self._try_write(oid, watch_deadline_at=deadline.isoformat(timespec="seconds")):
                            o = self.s.order(oid)
            if not self._is_due(o, now_dt, watch_interval_s, cancel_after_s, deadline):
                continue
            self._submit_bg_task(
                oid, code, self._watch_one, o, now_dt, watch_interval_s, cancel_after_s, False
            )

    def _submit_bg_task(self, key, code, fn, *args):
        pool = self._pool
        if pool is None or self._stop.is_set():
            return
        with self._inflight_lock:
            if key in self._in_flight or any(c == code for c, _ in self._in_flight.values()):
                return
            self._in_flight[key] = (code, time.monotonic())

        def run_guarded():
            try:
                fn(*args)
            except Exception as e:
                self._safe_log("warning", "%s 독립 감시 작업 오류: %s: %s" % (code, type(e).__name__, e), code)
            finally:
                with self._inflight_lock:
                    self._in_flight.pop(key, None)

        pool.submit(run_guarded)

    # ---------- 감시 규칙 ----------
    def _effective_cancel_after_s(self):
        risk = self.cfg["risk"]
        base = float(risk.get("order_cancel_after_s", 180))
        if self._quote_errors_fn() > 0:
            q_err = float(risk.get("quote_error_cancel_after_s", 60))
            return min(base, q_err)
        return base

    def _is_due(self, o, now_dt, watch_interval_s, cancel_after_s, deadline):
        if deadline is not None and now_dt >= deadline:
            return True
        last_dt = parse_ts(o.get("last_watch_at"))
        if last_dt is not None:
            return (now_dt - last_dt).total_seconds() >= watch_interval_s
        st = o["state"]
        sub_dt = parse_ts(o.get("submitted_at")) or parse_ts(o.get("created_at"))
        if st == "ACCEPTED" and sub_dt is not None and (now_dt - sub_dt).total_seconds() >= cancel_after_s:
            return True
        ref_dt = (parse_ts(o.get("cancel_at")) or sub_dt) if st == "CANCELING" else sub_dt
        if ref_dt is None:
            return True
        return (now_dt - ref_dt).total_seconds() >= watch_interval_s

    def _check_query_failure_alert(self, oid, code, reason, now_dt):
        cur = self.s.order(oid)
        if not cur or not cur.get("query_fail_since"):
            with self._alert_state_lock:
                self._last_query_alert.pop(oid, None)
            return
        since_dt = parse_ts(cur["query_fail_since"])
        if since_dt is None:
            return
        risk = self.cfg["risk"]
        alert_s = float(risk.get("query_failure_alert_s", 60))
        elapsed = (now_dt - since_dt).total_seconds()
        cnt = int(cur.get("query_fail_count") or 0)
        if elapsed < alert_s and cnt < int(risk.get("max_consecutive_errors", 5)):
            return
        with self._alert_state_lock:
            last_alert = self._last_query_alert.get(oid)
            if last_alert is not None and (now_dt - last_alert).total_seconds() < alert_s:
                return
            self._last_query_alert[oid] = now_dt
        msg = "미정리 주문 #%s (%s) 조회 실패 지속 (%d회, %.0f초 경과): %s" % (
            oid, code, cnt, elapsed, reason
        )
        self.log("error", msg, code, notify=True)

    def _apply_unapplied_order(self, o, now_dt):
        if self._on_settled is not None:
            self._on_settled(
                o["code"], o["id"], int(o["filled_qty"] or 0), float(o["avg_px"] or 0.0), now_dt=now_dt
            )
        return (o["id"], o["code"], DONE)

    def _watch_one(self, o, now_dt, watch_interval_s, cancel_after_s, force=False):
        oid = o["id"]
        code = o["code"]
        halt_reason = None
        settled_args = None
        query_fail_reason = None
        clear_alert = False
        result_tuple = None

        with self._code_lock(code):
            cur = self.s.order(oid)
            if not cur or cur["state"] in ("DONE", "BLOCKED", "REJECTED"):
                return None
            o = cur
            st = o["state"]
            if st == "HALT" and (o.get("note") or "").startswith(RECOVERY_CONFLICT):
                halt_reason = o["note"][len(RECOVERY_CONFLICT):]
                result_tuple = (oid, code, HALT)
            else:
                unknown = st in ("SENDING", "UNKNOWN", "NOT_FOUND") or (st == "HALT" and not o.get("ord_no"))
                deadline = self.broker.unknown_deadline(o) if unknown else self.broker.cancel_deadline(o)
                if not o.get("watch_deadline_at") and deadline is not None:
                    if self._try_write(oid, watch_deadline_at=deadline.isoformat(timespec="seconds")):
                        o = self.s.order(oid)

                if not force and not self._is_due(o, now_dt, watch_interval_s, cancel_after_s, deadline):
                    return None

                own_qty = self._own_qty_fn(code)
                if st == "ACCEPTED":
                    sub_dt = parse_ts(o.get("submitted_at")) or parse_ts(o.get("created_at"))
                    elapsed_sub = (now_dt - sub_dt).total_seconds() if sub_dt is not None else cancel_after_s
                    deadline_hit = deadline is not None and now_dt >= deadline
                    if elapsed_sub < cancel_after_s and not deadline_hit:
                        res = self.broker.check_accepted_before_cancel(oid, own_qty)
                        if res is None:
                            return None
                        if res[0] == DONE:
                            settled_args = (code, oid, res[1], res[2])
                        elif res[0] == HALT:
                            halt_reason = res[1]
                        else:
                            query_fail_reason = res[1]
                        result_tuple = (oid, code, res[0])

                if result_tuple is None:
                    res = self.broker.settle(oid, own_qty, increment_checks=False)
                    if res[0] == DONE:
                        clear_alert = True
                        settled_args = (code, oid, res[1], res[2])
                    elif res[0] == HALT:
                        query_fail_reason = res[1]
                        halt_reason = res[1]
                    else:
                        query_fail_reason = res[1]
                    result_tuple = (oid, code, res[0])

        # 콜백·알림은 종목 잠금 밖에서 실행한다.
        if clear_alert:
            with self._alert_state_lock:
                self._last_query_alert.pop(oid, None)
        if settled_args is not None and self._on_settled is not None:
            self._on_settled(*settled_args, now_dt=now_dt)
        if query_fail_reason is not None:
            self._check_query_failure_alert(oid, code, query_fail_reason, now_dt)
        if halt_reason is not None and self._on_halt is not None:
            self._on_halt(code, halt_reason)
        return result_tuple

    def poll_once(self, now=None, force=False):
        """현재 미정리 주문과 미반영 체결을 1회 감시한다. 반환: 처리 결과 요약 리스트."""
        now_dt = now or self.now()
        if self.alerts is not None and self.alerts.is_running():
            self.alerts.wake()
        if self.broker is None:
            return []

        results = []
        # 1) 이미 브로커에서 DONE 이지만 아직 Trader 원장에 미반영된 주문 복구
        for o in self.s.unapplied_orders():
            results.append(self._apply_unapplied_order(o, now_dt))

        risk = self.cfg["risk"]
        watch_interval_s = float(risk.get("watch_interval_s", 15))
        cancel_after_s = self._effective_cancel_after_s()

        # 2) 미정리 주문 감시 (종목이 여럿이면 병렬 감시해 한 종목 조회 지연이 다른 종목을 막지 않게 한다)
        opens = self.s.open_orders()
        if len(opens) <= 1:
            for o in opens:
                res = self._watch_one(o, now_dt, watch_interval_s, cancel_after_s, force=force)
                if res is not None:
                    results.append(res)
            return results

        with ThreadPoolExecutor(max_workers=min(8, len(opens)), thread_name_prefix="v29-poll") as pool:
            futs = [
                pool.submit(self._watch_one, o, now_dt, watch_interval_s, cancel_after_s, force)
                for o in opens
            ]
            for fut in futs:
                res = fut.result()
                if res is not None:
                    results.append(res)
        return results
