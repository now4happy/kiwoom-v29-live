"""v29 실전 매매 실행기. 1분봉마다 엔진 판정 -> (모드에 따라) 가짜 체결 / 키움 모의 / 키움 실전 주문.

모드
- dryrun (기본): 시세만 읽고(quote_env), 주문은 보내지 않는다. 체결은 엔진 원본 규칙(다음 봉 시가)으로 가정.
- mock: mockapi.kiwoom.com 에 주문까지 보낸다.
- real: api.kiwoom.com 에 실전 주문. 설정에 mode="real" 과 real_confirm 을 함께 적어야 한다.
"""
import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from . import config as C
from . import engine_v29 as v29
from .alerts import AlertDispatcher
from .broker import DONE, HALT, WAIT, Broker
from .kiwoom_client import Client, KiwoomError
from .store import Store
from .telegram_bot import FIELDS, Telegram, fmt_value, fmt_won
from .trader import LedgerError, Trader, make_cfg
from .watcher import CancelWatcher

KST = timezone(timedelta(hours=9))
VERSION = "kiwoom-v29-live v1"
log_ = logging.getLogger("v29live")


def hm(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


class Runner:
    def __init__(self, cfg, client=None, tg_transport=None, now=None, sleep=time.sleep,
                 fallback_transport=None, fallback_sink=None):
        self.cfg = cfg
        self.mode = cfg["mode"]
        self.now = now or (lambda: datetime.now(KST))
        self.sleep = sleep
        self._lock = threading.RLock()
        self.store = Store(cfg["db_path"], cfg.get("db_synchronous", "FULL"))
        prefix = "" if self.mode == "real" else "[%s] " % self.mode.upper()
        self.tg = Telegram(cfg["telegram"], self.store, self.log, transport=tg_transport,
                           clock=lambda: self.now().timestamp(), prefix=prefix)
        self.tg.handlers = self
        self.alerts = AlertDispatcher(self.tg, self.store, cfg, self.now,
                                      fallback_transport=fallback_transport, fallback_sink=fallback_sink)
        self.client = client
        self.broker = Broker(client, self.store, cfg, self.log, self.now, lock=self._lock) if self.mode in ("mock", "real") else None
        self.specs = {s["code"]: s for s in cfg["symbols"] if s.get("enabled", True)}
        self.traders = {}
        self.errors = 0
        self._last_err = {}
        self.next_poll = {}
        self.watcher = CancelWatcher(
            self.broker, self.store, cfg, self.log, self.now, lock=self._lock,
            own_qty_fn=lambda code: self.traders[code].e.shares if code in self.traders else 0,
            on_settled=self.apply_order_result, on_halt=self.halt, alerts=self.alerts,
            quote_errors_fn=lambda: self.errors,
        )

    # ---------- 로그·알림 ----------
    def log(self, level, msg, code=None, notify=None, critical=False, dedup_key=None):
        getattr(log_, level)(msg)
        at = self.now().isoformat(timespec="seconds")
        if level in ("warning", "error"):
            self.store.event(at, code, level, msg)
        if notify or (notify is None and level == "error"):
            key = dedup_key or msg[:80]
            t = self.now().timestamp()
            if t - self._last_err.get(key, 0) > 600:        # 같은 오류는 10분에 한 번만
                self._last_err[key] = t
                tg_msg = ("⚠️ 오류: " if level == "error" else "") + msg
                self.alerts.dispatch(level, tg_msg, code=code, critical=critical or (level == "error"),
                                     dedup_key=dedup_key)

    # ---------- 상태 ----------
    def halts(self):
        return self.store.get("halts", {})

    def halt(self, code, reason):
        with self._lock:
            h = self.halts()
            if code not in h:
                h[code] = reason
                self.store.put("halts", h)
                self.log("error", "%s 주문 중지: %s" % (code, reason), code, notify=True,
                         critical=True, dedup_key="halt:%s" % code)

    def link(self, code):
        return self.store.get("link:" + code)

    def save(self, code, oid="keep"):
        with self._lock:
            t = self.traders[code]
            with self.store.tx():
                self.store.save_state(code, t.dump(), self.now().isoformat(timespec="seconds"))
                if oid != "keep":
                    self.store.put("link:" + code, oid)

    def apply_order_result(self, code, oid, qty, px, m=None, now_dt=None):
        """확정된 브로커 체결 결과를 Trader 원장에 최대 1회 원자적으로 반영한다."""
        with self._lock:
            t = self.traders.get(code)
            if t is None:
                return False
            o = self.store.order(oid) if oid is not None else None
            if o is not None and o.get("applied_at") is not None:
                if t.e.pending is None and self.link(code) == oid:
                    self.save(code, None)
                return False
            now_dt = now_dt or self.now()
            at = now_dt.isoformat(timespec="seconds")
            if t.e.pending is None:
                if oid is not None and o is not None and o.get("state") == "DONE":
                    self.store.mark_applied(oid, at)
                if self.link(code) == oid:
                    self.save(code, None)
                return False
            if m is None:
                if now_dt.date().isoformat() == t.e.day:
                    m = max((t.last_m or 0) + 1, now_dt.hour * 60 + now_dt.minute)
                else:
                    m = (t.last_m or 0) + 1
            with self.store.tx():
                if oid is not None and o is not None and o.get("state") == "DONE":
                    if not self.store.mark_applied(oid, at):
                        return False
                self._apply(code, m, qty, px)
                self.save(code, None)
            return True

    # ---------- 시작 ----------
    def start(self):
        with self._lock:
            for code, spec in self.specs.items():
                text = self.store.load_state(code)
                if text:
                    t = Trader.load(text)
                    if t.e.c.f_lock:
                        t.e.c.f_lock = False
                        t.e.lock_until, t.e.f_done = "", False
                        self.log("warning", "%s 저장 상태의 F 잠금을 끔 (F 개념 미사용)" % code, code)
                else:
                    t = Trader(make_cfg(spec))
                    self.log("info", "%s 새 상태: 시드 %s, 1층 %s" % (code, fmt_won(spec["seed"]), fmt_won(t.e.budget)), code)
                self.traders[code] = t
                for field, cur in (("seed", t.e.c.seed), ("core_ratio", t.e.c.ratio)):
                    if abs(float(spec[field]) - float(cur)) > 1e-9:
                        self.store.queue_setting(code, field, spec[field], self.now().isoformat(timespec="seconds"),
                                                 "config-file")
                        self.store.log_setting(self.now().isoformat(timespec="seconds"), code, field, cur, spec[field],
                                               "config-file", "restart", "QUEUED")
                self.apply_queued(code)
                self.save(code)
            if self.broker:
                for code, t in self.traders.items():
                    oid = self.link(code)
                    if oid is not None and not t.e.pending:
                        oid = None
                        self.save(code, None)
                    if oid is not None:
                        linked_order = self.store.order(oid)
                        if linked_order and linked_order.get("state") == "DONE" and linked_order.get("applied_at") is None:
                            self.apply_order_result(
                                code, oid, int(linked_order.get("filled_qty") or 0),
                                float(linked_order.get("avg_px") or 0.0), m=(t.last_m or 0) + 1,
                            )
                            if self.apply_queued(code):
                                self.save(code)
                            oid = self.link(code)
                    if t.e.pending and oid is None:
                        self.halt(code, "엔진에 주문이 있는데 기록장 연결이 없음(전송 전 종료 추정, 수동 확인)")
                        continue
                    try:
                        reason = self.broker.startup_check(code, t.e.shares, oid)
                    except KiwoomError as e:
                        reason = "시작 대조 조회 실패: %s" % e
                    if reason:
                        self.halt(code, reason)
            self.alerts.dispatch("info", "v29 시작 (%s)\n%s" % (self.mode, self.status_line()), keyboard=True)

    # ---------- 설정 변경 ----------
    def apply_queued(self, code):
        t = self.traders[code]
        q = self.store.take_settings(code)
        if not q or t.e.pending:
            return False
        seed = q.get("seed", (t.e.c.seed, None))[0]
        ratio = q.get("core_ratio", (t.e.c.ratio, None))[0]
        old = (t.e.c.seed, t.e.c.ratio, t.e.budget, t.e.core, t.e.reserve, t.e.vault)
        at = self.now().isoformat(timespec="seconds")
        try:
            d = t.apply_capital(seed, ratio)
        except LedgerError as e:
            self.store.clear_settings(code)
            self.store.log_setting(at, code, "seed/core_ratio", "%s/%s" % old[:2], "%s/%s" % (seed, ratio),
                                   "apply", "", "REFUSED")
            self.log("error", "%s 설정 반영 거부: %s" % (code, e), code)
            return False
        self.store.clear_settings(code)
        ref = self.store.get("day_ref:" + t.e.day) or {}
        if code in ref:                       # 시드 증감은 일일 손익에 넣지 않는다
            ref[code] += d
            self.store.put("day_ref:" + t.e.day, ref)
        self.store.log_setting(at, code, "seed/core_ratio", "%s/%s" % old[:2], "%s/%s" % (seed, ratio), "apply",
                               ",".join(r for _, r in q.values() if r), "APPLIED")
        msg = ("%s 설정 반영 완료\n시드 %s → %s\n코어비율 %.2f%% → %.2f%%\n1층 크기 %s → %s\n"
               "코어 %s / 현금 %s / 금고 %s (보유 %d주 %d층은 그대로)" % (
                   code, fmt_won(old[0]), fmt_won(seed), old[1] * 100, ratio * 100, fmt_won(old[2]),
                   fmt_won(t.e.budget), fmt_won(t.e.core), fmt_won(t.e.reserve), fmt_won(t.e.vault),
                   t.e.shares, len(t.e.stack)))
        self.log("info", msg.replace("\n", " | "), code, notify=True)
        return True

    def request(self, code, field, value, source, ref):
        """텔레그램 확인 버튼 -> 설정 파일에 영속 + 반영 대기열. 미체결 주문이 없으면 바로 반영."""
        at = self.now().isoformat(timespec="seconds")
        before = self.current(code, field)
        try:
            C.write_symbol_value(self.cfg["_path"], code, field, value)
        except (C.ConfigError, OSError) as e:
            self.store.log_setting(at, code, field, before, value, source, ref, "FILE_ERROR")
            return "설정 파일에 쓰지 못해 바꾸지 않았습니다: %s" % e
        self.specs[code][field] = value
        self.store.queue_setting(code, field, value, at, ref)
        self.store.log_setting(at, code, field, before, value, source, ref, "QUEUED")
        if self.apply_queued(code):
            self.save(code)
            return "✅ 설정 완료: %s %s\n이전 값 %s → 바뀐 값 %s\n현재 1층 크기 %s (다음 매수부터)" % (
                code, FIELDS[field], fmt_value(field, before), fmt_value(field, self.current(code, field)),
                fmt_won(self.traders[code].e.budget))
        return ("✅ 설정 저장: %s %s\n이전 값 %s → 바뀐 값 %s\n미체결 주문이 있어 정리 뒤 다음 1분봉 판정부터 반영하고, "
                "반영되면 다시 알립니다." % (code, FIELDS[field], fmt_value(field, before), fmt_value(field, value)))

    def check_new_symbol(self, spec):
        code = spec["code"]
        if code in self.specs or any(str(s.get("code")) == code for s in self.cfg["symbols"]):
            return "%s 는 이미 설정에 있음" % code
        if code in {str(x) for x in self.cfg.get("exclude_symbols") or []}:
            return "%s 는 exclude_symbols(다른 프로그램 종목)에 있음" % code
        return ""

    def add_symbol(self, spec, source, ref):
        at = self.now().isoformat(timespec="seconds")
        err = self.check_new_symbol(spec)
        if err:
            return "추가하지 않았습니다: " + err
        try:
            C.add_symbol(self.cfg["_path"], dict(spec, core_ratio=0.19, enabled=True))
        except (C.ConfigError, OSError) as e:
            self.store.log_setting(at, spec["code"], "add", "", json.dumps(spec), source, ref, "FILE_ERROR")
            return "설정 파일에 쓰지 못해 추가하지 않았습니다: %s" % e
        self.cfg["symbols"].append(dict(spec, core_ratio=0.19, enabled=False, pending_restart=True))
        self.store.log_setting(at, spec["code"], "add", "", json.dumps(spec), source, ref, "SAVED")
        self.log("warning", "종목 추가 저장: %s (다음 재시작 때 시작)" % spec["code"], spec["code"])
        return "✅ 종목 추가 저장: %s 시드 %s. 설정 파일에 넣었고 다음 재시작 때 키움 보유·미체결 대조 뒤 매매를 시작합니다." % (
            spec["code"], fmt_won(spec["seed"]))

    # ---------- 텔레그램 핸들러 ----------
    def symbols(self):
        return list(self.specs)

    def current(self, code, field):
        e = self.traders[code].e
        return e.c.seed if field == "seed" else e.c.ratio

    def trading_on(self):
        return not self.store.get("paused")

    def pause(self, who):
        self.store.put("paused", who)
        self.log("warning", "매매 OFF: 새 주문 멈춤 (%s)" % who)

    def resume(self, who):
        self.store.put("paused", None)
        self.log("info", "매매 ON: 새 주문 허용 (%s)" % who)
        h = self.halts()
        extra = ("\n종목 중지는 그대로입니다(점검 뒤 --clear-halt 로 해제): " +
                 "; ".join("%s %s" % kv for kv in h.items())) if h else ""
        return "🟢 매매 ON: 새 주문을 다시 허용했습니다." + extra

    def status_line(self):
        parts = []
        if self.store.get("paused"):
            parts.append("매매 OFF")
        if self.store.get("day_halt") == self.now().date().isoformat():
            parts.append("일일 손실 한도로 오늘 중단")
        for c, r in self.halts().items():
            parts.append("%s 중지: %s" % (c, r))
        ast = self.alerts.status_summary()
        if int(ast.get("consecutive_failures") or 0) > 0:
            parts.append("⚠️ 알림 전달 실패 %d회" % ast["consecutive_failures"])
        return "상태: " + ("; ".join(parts) if parts else "정상")

    def _today_pnl(self, code, px):
        ref = (self.store.get("day_ref:" + self.traders[code].e.day) or {}).get(code)
        return None if ref is None or px is None else self.traders[code].e.equity(px) - ref

    def radar(self):
        lines = ["🔫 스나이퍼 레이더 · %s · %s" % (self.mode, self.now().strftime("%m-%d %H:%M")), self.status_line()]
        for code, t in self.traders.items():
            e = t.e
            px = t.last
            vwap = t.pv / t.vv if t.vv else None
            n = len(e.stack)
            gauge = "■" * min(n, 7) + "□" * max(0, 7 - n)
            cost = sum(x.cost for x in e.stack)
            val = e.shares * px if px else 0.0
            lines.append("[%s %s] 현재가 %s · VWAP %s" % (code, self.specs[code].get("name", ""),
                                                      fmt_won(px) if px else "-", fmt_won(vwap) if vwap else "-"))
            lines.append("  층 %s %d/7 · %d주" % (gauge, n, e.shares))
            lines.append("  게이트: " + self._gate(t))
            pnl = self._today_pnl(code, px)
            lines.append("  오늘 수익 %s · 평가액 %s · 수익률 %s" % (
                fmt_won(pnl) if pnl is not None else "-", fmt_won(val),
                "%.2f%%" % ((val / cost - 1) * 100) if cost and px else "-"))
        return "\n".join(lines)

    def _gate(self, t):
        e = t.e
        if not e.stack:
            return "0주 진입: 장 시작 7분 뒤~14:00, 무머리 HA 음봉이 아니면 매수"
        l1 = e.l1
        parts = []
        if l1 is None:
            ceil = min(x.p for x in e.stack)
            ref = min(e.anchor, ceil) if e.anchor else ceil
            parts.append("1층 재장전 ≤ %s (기준 %s -1%%) + VWAP 이하" % (fmt_won(ref * 0.99), fmt_won(ref)))
        else:
            lots = max(e.lots, e.ratchet)
            ref = min(x for x in (l1.p, e.anchor, e.cmin) if x > 0)
            parts.append("10분 추매 ≤ %s (%+.1f%%)" % (fmt_won(ref * (1 + v29.ladder(lots) / 100)), v29.ladder(lots)))
            parts.append("1층 점화 ≥ %s (+1%%)" % fmt_won(e.target(l1.p)))
        return " · ".join(parts)

    def balance(self):
        lines = ["🔄 잔고 동기화 · %s" % self.now().strftime("%m-%d %H:%M")]
        held = cash = None
        if self.broker:
            try:
                held = self.client.holdings()
                cash = self.client.orderable_cash()
            except KiwoomError as e:
                lines.append("키움 조회 실패: %s" % e)
        for code, t in self.traders.items():
            e = t.e
            px = t.last
            cost = sum(x.cost for x in e.stack)
            avg = cost / e.shares if e.shares else 0
            val = e.shares * px if px else 0
            lines.append("[%s] 보유 %d주 · 평균단가 %s · 현재가 %s · 평가액 %s · 수익률 %s" % (
                code, e.shares, fmt_won(avg), fmt_won(px) if px else "-", fmt_won(val),
                "%.2f%%" % ((val / cost - 1) * 100) if cost and px else "-"))
            lines.append("  코어 현금 %s · 40%% 현금 %s · 수익 금고 %s" % (fmt_won(e.core), fmt_won(e.reserve), fmt_won(e.vault)))
            if held is not None:
                k = held.get(code, (0, 0))[0]
                lines.append("  키움 보유 %d주 / DB %d주 %s" % (k, e.shares, "일치" if k == e.shares else "⚠️ 불일치"))
        lines.append("예수금(100%%종목주문가능) %s" % (fmt_won(cash) if cash is not None else "조회 안 함(%s)" % self.mode))
        return "\n".join(lines)

    def system_info(self):
        import hashlib
        import os
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "engine_v29.py")
        with open(p, "rb") as f:
            h = hashlib.sha256(f.read()).hexdigest()[:12]
        return ("🚀 시스템 정보 (이 버튼은 코드 실행·업데이트·배포를 하지 않습니다)\n버전 %s · 엔진 sha256 %s…\n"
                "모드 %s · 종목 %s\n%s\n업데이트는 서버에서 사람이 배포·재시작합니다." % (
                    VERSION, h, self.mode, ", ".join(self.specs), self.status_line()))

    def symbol_list(self):
        lines = ["📋 종목 목록"]
        for s in self.cfg["symbols"]:
            code = s["code"]
            if code in self.traders:
                e = self.traders[code].e
                lines.append("• %s %s · %s · %s · 시드 %s · 코어 %.0f%% · %d주 %d층" % (
                    code, s.get("name", ""), "ETF" if s["etf"] else "주식", s.get("market", "KOSPI"),
                    fmt_won(e.c.seed), e.c.ratio * 100, e.shares, len(e.stack)))
            else:
                lines.append("• %s · 꺼짐/재시작 대기" % code)
        return "\n".join(lines)

    # ---------- 봉 ----------
    def session(self, day):
        sp = self.cfg["market"]["special_sessions"].get(day)
        return (hm(sp[0]), hm(sp[1])) if sp else v29.session(day)

    def label_mode(self, day, raw):
        mode = self.cfg["market"]["bar_label"]
        if mode != "auto":
            return mode
        key = "bar_label"
        known = self.store.get(key)
        if known:
            return known
        op, _ = self.session(day)
        mins = sorted(int(r[0][8:10]) * 60 + int(r[0][10:12]) for r in raw if r[0][:8] == day.replace("-", ""))
        if not mins:
            return None
        if mins[0] == op:
            found = "start"
        elif mins[0] == op + 1:
            found = "end"
        else:
            return None
        self.store.put(key, found)
        self.log("info", "분봉 시각 표기 판정: %s (첫 봉 %02d:%02d)" % (found, mins[0] // 60, mins[0] % 60))
        return found

    def engine_bars(self, day, raw, label):
        op, cl = self.session(day)
        lag = v29.AUCTION_LAG if day >= v29.NXT_START else 0
        out = []
        ymd = day.replace("-", "")
        d0 = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=KST)
        for ts, o, h, l, c, v in raw:
            if ts[:8] != ymd or v <= 0:
                continue
            m = int(ts[8:10]) * 60 + int(ts[10:12]) + (1 if label == "start" else 0)
            if op < m <= cl + lag:
                out.append(((m, o, h, l, c, v), d0 + timedelta(minutes=m)))
        return out

    def window(self, day):
        """루프 시간(분). 설정 start/end 와 그날 세션(수능일 10:00~16:30, 연초 10:00 개장 등) 중 넓은 쪽."""
        mk = self.cfg["market"]
        op, cl = self.session(day)
        lag = v29.AUCTION_LAG if day >= v29.NXT_START else 0
        return min(hm(mk["start"]), op - 2), max(hm(mk["end"]), cl + lag + 10)

    def watch_orders(self, force=False):
        """시세 폴링과 독립적으로 미정리 주문·미반영 체결을 1회 감시한다."""
        with self._lock:
            return self.watcher.poll_once(force=force)

    def tick(self):
        """한 번 돈다. 반환: 처리한 봉 수"""
        now = self.now()
        try:
            self.tg.poll(0)
        except Exception as e:
            self.log("warning", "텔레그램 수신 오류: %s" % e)
        self.alerts.flush(now=now)
        mk = self.cfg["market"]
        mins = now.hour * 60 + now.minute
        day = now.date().isoformat()
        n = 0
        lo, hi = self.window(day)
        if not lo <= mins < hi:
            if mins >= hi:
                self.close_day(day)
            if self.broker and (self.store.open_orders() or self.store.unapplied_orders()):
                self.watch_orders()
            return 0
        for code in self.traders:
            if now.timestamp() < self.next_poll.get(code, 0):
                continue
            try:
                raw = self.client.minute_bars(code)
                n += self.process(code, raw, day)
                self.errors = 0
            except KiwoomError as e:
                self.errors += 1
                self.log("error" if self.errors >= 2 else "warning", "%s 처리 오류(%d회 연속): %s" % (code, self.errors, e), code)
                if self.errors >= self.cfg["risk"]["max_consecutive_errors"]:
                    self.store.put("paused", "API 오류 %d회 연속" % self.errors)
                    self.log("error", "API 오류 %d회 연속 -> 새 주문 멈춤" % self.errors)
            except LedgerError as e:
                self.halt(code, "원장 오류: %s" % e)
            except Exception as e:                  # 예상 못 한 오류: 그 종목을 멈추고 알린다(프로세스는 유지)
                self.errors += 1
                self.halt(code, "예상 못 한 오류 %s: %s" % (type(e).__name__, e))
            # 다음 분 경계 + settle 초 뒤에 다시
            nxt = (now.replace(second=0, microsecond=0) + timedelta(minutes=1)
                   + timedelta(seconds=mk["bar_settle_s"]))
            self.next_poll[code] = nxt.timestamp()
        if self.broker:
            self.watch_orders()
        return n

    def close_day(self, day, only_code=None):
        with self._lock:
            for code, t in self.traders.items():
                if not t.day_open or (only_code is not None and code != only_code):
                    continue
                if t.e.pending:
                    oid = self.link(code)
                    if self.broker and oid is not None:
                        try:
                            res = self.broker.settle(oid, t.e.shares)
                        except KiwoomError as e:
                            self.log("warning", "%s 장 마감 주문 정리 조회 실패: %s" % (code, e), code)
                            continue
                        if res[0] != DONE:
                            if res[0] == HALT:
                                self.halt(code, res[1])
                            continue
                        self.apply_order_result(code, oid, res[1], res[2], m=(t.last_m or 0) + 1)
                    else:
                        t.e.pending = None
                t.end_day()
                self.save(code, None)
                self.log("info", "%s 장 마감 처리 %s: %d주 %d층" % (code, t.e.day, t.e.shares, len(t.e.stack)), code)

    def _apply(self, code, m, qty, px):
        t = self.traders[code]
        e = t.e
        r = t.apply_result(m, qty, px)
        if r:
            side, q, p, path = r
            self.log("info", "체결 %s %s %d주 @%s (%s) → %d주 %d층" % (
                code, "매수" if side == "B" else "매도", q, format(round(p, 2), ","), path, e.shares, len(e.stack)),
                code, notify=True)

    def process(self, code, raw, today):
        t = self.traders[code]
        label = self.label_mode(today, raw)
        if label is None:
            return 0
        bars = self.engine_bars(today, raw, label)
        now = self.now()
        done = [(b, end) for b, end in bars if now >= end]
        if t.e.day != today or not t.day_open:
            if not done:
                return 0
            if t.day_open:
                self.close_day(t.e.day, only_code=code)
                if t.day_open:
                    return 0
            t.begin_day(today, self.session(today))
        new = [(b, end) for b, end in done if t.last_m is None or b[0] > t.last_m]
        k = 0
        for i, (bar, end) in enumerate(new):
            latest = i == len(new) - 1
            self.step(code, bar, end, latest)
            k += 1
        return k

    def step(self, code, bar, end, latest):
        with self._lock:
            t = self.traders[code]
            e = t.e
            m = bar[0]
            # 1) 직전 주문 정리
            if e.pending:
                if self.broker is None:
                    before = len(e.fills)
                    t.settle_sim(bar)
                    if len(e.fills) > before:
                        f = e.fills[-1]
                        self.log("info", "체결(가정) %s %s %d주 @%s (%s) → %d주 %d층" % (
                            code, "매수" if f[2] == "B" else "매도", f[4], format(int(f[5]), ","), f[3], e.shares,
                            len(e.stack)), code, notify=True)
                else:
                    oid = self.link(code)
                    res = self.broker.settle(oid, t.e.shares) if oid is not None else (DONE, 0, 0.0)   # 연결 없음 = 보내지 않은 주문
                    if res[0] == DONE:
                        if oid is not None:
                            self.apply_order_result(code, oid, res[1], res[2], m=m)
                        else:
                            self._apply(code, m, res[1], res[2])
                            self.save(code, None)
                    else:
                        if res[0] == HALT:
                            self.halt(code, res[1])
                        t.observe(bar)
                        self.save(code)
                        return
            # 2) 설정 변경 반영(미체결 없을 때)
            if self.apply_queued(code):
                pass
            # 3) 판정
            self.check_daily_loss(code, bar)
            pend = t.decide(bar)
            if not pend:
                self.save(code, None)
                return
            if self.broker is None:
                self.save(code, None)
                return
            reason = self.block_reason(code, latest)
            oid, why = self.broker.prepare(code, pend, e.day, m, end, e.shares, reason)
            self.save(code, oid)
            if why:
                if why.startswith("CONFLICT:"):
                    self.halt(code, why[9:])
                return
            self.broker.send(oid)

    def block_reason(self, code, latest):
        if not latest:
            return "지난 봉(따라잡기 중) 판정이라 보내지 않음"
        if self.store.get("paused"):
            return "새 주문 멈춤 상태: %s" % self.store.get("paused")
        if self.store.get("day_halt") == self.now().date().isoformat():
            return "일일 손실 한도 초과로 오늘 중단"
        if self.store.unapplied_orders(code):
            return "체결 반영 대기 중인 주문 있음"
        h = self.halts().get(code)
        if h:
            return "종목 중지: %s" % h
        return None

    def check_daily_loss(self, code, bar):
        day = self.traders[code].e.day
        key = "day_ref:" + day
        ref = self.store.get(key)
        if ref is None or code not in ref:
            ref = dict(ref or {})
            ref[code] = self.traders[code].e.equity(bar[1])
            self.store.put(key, ref)
        price = {c: (t.last if t.last is not None else None) for c, t in self.traders.items()}
        price[code] = bar[4]
        marked = {c: px for c, px in price.items() if px is not None and c in ref
                  and self.traders[c].e.day == day}
        loss = sum(ref[c] - self.traders[c].e.equity(px) for c, px in marked.items())
        r = self.cfg["risk"]
        lims = []
        if r.get("daily_loss_limit_krw") is not None:
            lims.append(float(r["daily_loss_limit_krw"]))
        if r.get("daily_loss_limit_pct") is not None:
            lims.append(sum(self.traders[c].e.c.seed for c in ref) * float(r["daily_loss_limit_pct"]) / 100)
        lim = min(lims)
        if loss > lim and self.store.get("day_halt") != day:
            self.store.put("day_halt", day)
            self.log("error", "일일 손실 한도 초과: 오늘 손실 %s > 한도 %s -> 오늘 새 주문 중단" % (fmt_won(loss), fmt_won(lim)),
                     code)

    def run_forever(self):
        self.start()
        while True:
            self.tick()
            self.sleep(1.0)


def build_client(cfg, log):
    env = cfg["quote_env"] if cfg["mode"] == "dryrun" else cfg["mode"]
    k = cfg["kiwoom"]
    import os

    def keys():
        a = k.get("appkey_file") or os.environ.get("KIWOOM_APPKEY_FILE", "")
        s = k.get("secretkey_file") or os.environ.get("KIWOOM_SECRETKEY_FILE", "")
        return C.read_secret_file(a, "KIWOOM_APPKEY_FILE"), C.read_secret_file(s, "KIWOOM_SECRETKEY_FILE")

    allow_real = env == "real" and (cfg["mode"] == "real" or cfg["mode"] == "dryrun")
    return Client(env, keys, timeout=k["timeout_s"], retries=k["query_retries"], call_gap=k["call_gap_s"],
                  refresh_before=k["token_refresh_before_s"], allow_real=allow_real,
                  log=lambda m: log("info", m))
