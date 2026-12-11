"""시세 폴링(minute_bars)과 독립적인 미정리 주문·취소 감시기."""
import threading

from .broker import DONE, HALT, RECOVERY_CONFLICT, parse_ts


class CancelWatcher:
    """시세 조회 장애·지연과 무관하게 미정리 주문을 실제 경과 시간(초) 기준으로 감시·취소·중단한다."""

    def __init__(self, broker, store, cfg, log, now, lock=None, own_qty_fn=None,
                 on_settled=None, on_halt=None, alerts=None, quote_errors_fn=None):
        self.broker = broker
        self.s = store
        self.cfg = cfg
        self.log = log
        self.now = now
        self._lock = lock or (broker._lock if broker is not None else threading.RLock())
        self._own_qty_fn = own_qty_fn or (lambda code: 0)
        self._on_settled = on_settled
        self._on_halt = on_halt
        self.alerts = alerts
        self._quote_errors_fn = quote_errors_fn or (lambda: 0)
        self._last_query_alert = {}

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
        last_alert = self._last_query_alert.get(oid)
        if last_alert is not None and (now_dt - last_alert).total_seconds() < alert_s:
            return
        self._last_query_alert[oid] = now_dt
        msg = "미정리 주문 #%s (%s) 조회 실패 지속 (%d회, %.0f초 경과): %s" % (
            oid, code, cnt, elapsed, reason
        )
        self.log("error", msg, code, notify=True)

    def poll_once(self, now=None, force=False):
        """현재 미정리 주문과 미반영 체결을 1회 감시한다. 반환: 처리 결과 요약 리스트."""
        with self._lock:
            now_dt = now or self.now()
            if self.alerts is not None:
                self.alerts.flush(now=now_dt)
            if self.broker is None:
                return []

            results = []
            # 1) 이미 브로커에서 DONE 이지만 아직 Trader 원장에 미반영된 주문 복구
            for o in self.s.unapplied_orders():
                if self._on_settled is not None:
                    self._on_settled(o["code"], o["id"], int(o["filled_qty"] or 0),
                                     float(o["avg_px"] or 0.0), now_dt=now_dt)
                results.append((o["id"], o["code"], DONE))

            risk = self.cfg["risk"]
            watch_interval_s = float(risk.get("watch_interval_s", 15))
            cancel_after_s = self._effective_cancel_after_s()

            # 2) 미정리 주문 감시
            for o in self.s.open_orders():
                oid = o["id"]
                code = o["code"]
                st = o["state"]
                if st == "HALT" and (o.get("note") or "").startswith(RECOVERY_CONFLICT):
                    if self._on_halt is not None:
                        self._on_halt(code, o["note"][len(RECOVERY_CONFLICT):])
                    results.append((oid, code, HALT))
                    continue

                unknown = st in ("SENDING", "UNKNOWN", "NOT_FOUND") or (st == "HALT" and not o.get("ord_no"))
                deadline = self.broker.unknown_deadline(o) if unknown else self.broker.cancel_deadline(o)
                if not o.get("watch_deadline_at") and deadline is not None:
                    self.s.update_order(oid, watch_deadline_at=deadline.isoformat(timespec="seconds"))
                    o = self.s.order(oid)

                if not force and not self._is_due(o, now_dt, watch_interval_s, cancel_after_s, deadline):
                    continue

                own_qty = self._own_qty_fn(code)
                if st == "ACCEPTED":
                    sub_dt = parse_ts(o.get("submitted_at")) or parse_ts(o.get("created_at"))
                    elapsed_sub = (now_dt - sub_dt).total_seconds() if sub_dt is not None else cancel_after_s
                    deadline_hit = deadline is not None and now_dt >= deadline
                    if elapsed_sub < cancel_after_s and not deadline_hit:
                        res = self.broker.check_accepted_before_cancel(oid, own_qty)
                        if res is None:
                            continue
                        if res[0] == DONE:
                            if self._on_settled is not None:
                                self._on_settled(code, oid, res[1], res[2], now_dt=now_dt)
                            results.append((oid, code, DONE))
                        elif res[0] == HALT:
                            if self._on_halt is not None:
                                self._on_halt(code, res[1])
                            results.append((oid, code, HALT))
                        else:
                            self._check_query_failure_alert(oid, code, res[1], now_dt)
                            results.append((oid, code, res[0]))
                        continue

                res = self.broker.settle(oid, own_qty, increment_checks=False)
                if res[0] == DONE:
                    self._last_query_alert.pop(oid, None)
                    if self._on_settled is not None:
                        self._on_settled(code, oid, res[1], res[2], now_dt=now_dt)
                elif res[0] == HALT:
                    self._check_query_failure_alert(oid, code, res[1], now_dt)
                    if self._on_halt is not None:
                        self._on_halt(code, res[1])
                else:
                    self._check_query_failure_alert(oid, code, res[1], now_dt)
                results.append((oid, code, res[0]))
            return results
