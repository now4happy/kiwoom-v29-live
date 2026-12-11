"""지속 가능한 알림 아웃박스, 텔레그램 전달 확인, 독립 대체 알림 경로(webhook·로그 파일·critical sink)."""
import json
import logging
import os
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

    def _has_external_fallback(self):
        return bool(self.fallback_webhook or self.fallback_log_path or self.fallback_transport or self.fallback_sink)

    def _stats(self):
        return dict(self.s.get("alert_stats") or {
            "total_failures": 0,
            "consecutive_failures": 0,
            "first_failed_at": None,
            "last_failure_at": None,
            "last_delivered_at": None,
            "last_error": None,
            "escalated": False,
        })

    def dispatch(self, level, msg, code=None, critical=False, dedup_key=None, keyboard=False):
        now = self.now()
        at = now.isoformat(timespec="seconds")
        aid = self.s.add_alert(at, code, level, msg, dedup_key=dedup_key)
        row = self.s.get_alert(aid)
        return self._deliver(row, critical=critical, keyboard=keyboard, now=now)

    def flush(self, now=None, limit=10):
        now = now or self.now()
        now_iso = now.isoformat(timespec="seconds")
        rows = self.s.pending_alerts(now_iso, limit=limit)
        sent = 0
        for row in rows:
            if self._deliver(row, critical=(row["level"] == "error"), now=now):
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
            self.s.put("alert_stats", st)
            return True

        has_ext = self._has_external_fallback()
        if not self.tg.enabled and not has_ext:
            self.s.update_alert(
                row["id"],
                status="NO_CHANNEL",
                attempts=attempts,
                last_attempt_at=at,
                last_error=err,
            )
            return False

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
        self.s.put("alert_stats", st)

        next_retry = (now + timedelta(seconds=self.retry_interval_s)).isoformat(timespec="seconds")
        self.s.update_alert(
            row["id"],
            status="FAILED",
            attempts=attempts,
            last_attempt_at=at,
            next_retry_at=next_retry,
            last_error=err,
        )
        self._send_fallback(row, st, duration_s, escalated, at)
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
        prefix = "[ALERT-ESCALATION]" if escalated else "[ALERT-FALLBACK]"
        alert_log_.critical(
            "%s tg_err=%s fail_streak=%s outage=%.0fs code=%s msg=%s",
            prefix,
            payload["error"],
            payload["consecutive_failures"],
            duration_s,
            row["code"] or "-",
            row["msg"].replace("\n", " | ")[:300],
        )
        errors = []
        if self.fallback_sink is not None:
            try:
                self.fallback_sink(payload)
            except Exception as e:
                errors.append("sink:%s" % type(e).__name__)
        if self.fallback_log_path:
            try:
                parent = os.path.dirname(os.path.abspath(self.fallback_log_path))
                if parent:
                    os.makedirs(parent, exist_ok=True)
                with open(self.fallback_log_path, "a", encoding="utf-8", newline="\n") as f:
                    f.write(json.dumps(payload, ensure_ascii=False) + "\n")
            except Exception as e:
                errors.append("file:%s" % type(e).__name__)
        if self.fallback_webhook:
            try:
                if self.fallback_transport is not None:
                    self.fallback_transport(self.fallback_webhook, payload)
                else:
                    req = urllib.request.Request(
                        self.fallback_webhook,
                        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        if getattr(resp, "status", 200) >= 400:
                            errors.append("webhook:HTTP%s" % resp.status)
            except Exception as e:
                errors.append("webhook:%s" % type(e).__name__)
        fb_status = "ERROR:" + ",".join(errors) if errors else "SENT"
        self.s.update_alert(row["id"], fallback_sent_at=at, fallback_status=fb_status)

    def status_summary(self):
        st = self._stats()
        with self.s._lock:
            pending = self.s.con.execute(
                "select count(*) from alerts where status in ('PENDING','FAILED')"
            ).fetchone()[0]
        st["pending_count"] = int(pending)
        return st
