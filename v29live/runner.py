"""v29 실전 매매 실행기. 1분봉마다 엔진 판정 -> (모드에 따라) 가짜 체결 / 키움 모의 / 키움 실전 주문.

모드
- dryrun (기본): 시세만 읽고(quote_env), 주문은 보내지 않는다. 체결은 엔진 원본 규칙(다음 봉 시가)으로 가정.
- mock: mockapi.kiwoom.com 에 주문까지 보낸다.
- real: api.kiwoom.com 에 실전 주문. 설정에 mode="real" 과 real_confirm 을 함께 적어야 한다.
"""
import copy
import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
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
        # item 71: DB 에 아직 기록하지 못한 HALT {code: reason}. DB 쓰기 잠금 중에도 신규 주문을 즉시 막는다.
        self._unpersisted_halts = {}
        self._pause_marker = os.fspath(cfg["db_path"]) + ".pause"
        self._unpersisted_pause = "DB 장애 후 중지 복구" if os.path.exists(self._pause_marker) else None
        self._close_retry_at = {}
        self._symbol_locks_guard = threading.Lock()
        self._symbol_locks = {}
        self.store = Store(cfg["db_path"], cfg.get("db_synchronous", "FULL"),
                           clock=lambda: self.now().timestamp())
        self._last_err = {}
        self.alerts = None
        prefix = "" if self.mode == "real" else "[%s] " % self.mode.upper()
        self.tg = Telegram(cfg["telegram"], self.store, self.log, transport=tg_transport,
                           clock=lambda: self.now().timestamp(), prefix=prefix)
        self.tg.handlers = self
        self.alerts = AlertDispatcher(self.tg, self.store, cfg, self.now,
                                      fallback_transport=fallback_transport, fallback_sink=fallback_sink)
        self.client = client
        self.broker = Broker(
            client, self.store, cfg, self.log, self.now, lock=self._lock, lock_for_code=self.symbol_lock
        ) if self.mode in ("mock", "real") else None
        self.specs = {s["code"]: s for s in cfg["symbols"] if s.get("enabled", True)}
        self.traders = {}
        self.errors = 0
        self.next_poll = {}
        self.watcher = CancelWatcher(
            self.broker, self.store, cfg, self.log, self.now, lock=self._lock, lock_for_code=self.symbol_lock,
            own_qty_fn=lambda code: self.traders[code].e.shares if code in self.traders else 0,
            on_settled=self.apply_order_result, on_halt=self.halt, alerts=self.alerts,
            quote_errors_fn=lambda: self.errors,
        )
        self._stop_event = threading.Event()
        self._stop_requested = False
        if self.broker is not None:
            self.broker.stop_orders = self._stop_event
        if isinstance(client, Client):
            client.stop_orders = self._stop_event
        self._tg_thread = None
        self._hb_thread = None
        self._quote_thread = None
        self._quote_pool = None
        self._quote_inflight_lock = threading.Lock()
        self._quote_inflight = set()
        self._started_at = None
        self._phase = "init"
        self._start_error = None
        self._hb_seq = 0
        self._watchdog_seen = {"checked_at": None, "ok": None, "age_s": None, "reason": None}
        self._quote_seq = 0
        self._quote_loop_epoch = None
        self._quote_loop_at = None
        self._last_quote_ok_at = None
        self._last_quote_error = None
        self._tg_poll_epoch = None
        self._tg_poll_at = None
        self._tg_poll_error = None

    def symbol_lock(self, code):
        with self._symbol_locks_guard:
            lk = self._symbol_locks.get(code)
            if lk is None:
                lk = threading.RLock()
                self._symbol_locks[code] = lk
            return lk

    # ---------- 로그·알림 ----------
    def log(self, level, msg, code=None, notify=None, critical=False, dedup_key=None):
        getattr(log_, level)(msg)
        at = self.now().isoformat(timespec="seconds")
        if level in ("warning", "error"):
            try:
                self.store.event(at, code, level, msg)
            except sqlite3.Error as e:      # DB 잠금(busy timeout 초과) 등: 이벤트 행은 포기하고 알림은 계속 낸다
                log_.error("event 기록 실패(DB): %s: %s", type(e).__name__, e)
        if notify or (notify is None and level == "error"):
            key = dedup_key or msg[:80]
            t = self.now().timestamp()
            with self._lock:
                should_send = t - self._last_err.get(key, 0) > 600        # 같은 오류는 10분에 한 번만
                if should_send:
                    self._last_err[key] = t
            if should_send and self.alerts is not None:
                tg_msg = ("⚠️ 오류: " if level == "error" else "") + msg
                try:
                    self.alerts.enqueue_or_dispatch(
                        level, tg_msg, code=code, critical=critical or (level == "error"), dedup_key=dedup_key
                    )
                except sqlite3.Error as e:
                    # item 73: 동기 전송 경로(백그라운드 알림 스레드 전)의 DB 기록·읽기 실패가 호출자(HALT 등)를 끝내지 않게
                    # 한다. 차단은 이미 메모리에 있고, 외부 경보는 감시견(DB_UNAVAILABLE·ORDER_UNVERIFIED) 몫이다.
                    log_.error("알림 처리 중 DB 오류(알림 일부 실패): %s: %s | %s", type(e).__name__, e, msg[:120])

    # ---------- 상태 ----------
    def halts(self):
        """DB 의 HALT + 메모리에만 있는 HALT. item 73: DB 읽기가 실패해도 예외를 내지 않고 마지막으로 읽은 값과 메모리
        HALT 를 돌려준다 (halt() 가 DB 오류 처리 중에 불려도 차단·알림이 끝까지 가게)."""
        try:
            h = dict(self.store.get("halts", {}))
            self._hb_last_halts = dict(h)
        except sqlite3.Error as e:
            log_.error("HALT 목록 DB 읽기 실패(마지막 값·메모리 HALT 사용): %s: %s", type(e).__name__, e)
            h = dict(getattr(self, "_hb_last_halts", None) or {})
        with self._lock:
            for code, reason in self._unpersisted_halts.items():
                h.setdefault(code, reason)
        return h

    def halt(self, code, reason):
        """종목 중지. 메모리에 먼저 올려 신규 주문을 즉시 막고, 알린 뒤 DB 에 기록한다.

        DB 쓰기가 잠금(busy timeout 초과) 등으로 실패해도 HALT 는 사라지지 않는다: 메모리에 남아 차단을 유지하고
        다음 halt()/tick()/watch_orders() 에서 다시 기록한다. 알림은 AlertDispatcher 가 메모리에 보관한다(item 70).
        """
        notify_msg = None
        with self._lock:
            if code not in self.halts():
                self._unpersisted_halts[code] = reason
                notify_msg = "%s 주문 중지: %s" % (code, reason)
        if notify_msg is not None:
            self.log("error", notify_msg, code, notify=True, critical=True, dedup_key="halt:%s" % code)
        self.persist_halts()

    def persist_halts(self):
        """메모리에만 있는 HALT 와 PAUSED 를 DB 에 기록한다. -> 남은 미기록 HALT 건수 (실패해도 예외를 내지 않는다)."""
        with self._lock:
            pause_pending = self._unpersisted_pause
            if not self._unpersisted_halts and pause_pending is None:
                return 0
            try:
                with self.store.tx():
                    if self._unpersisted_halts:
                        h = self.store.get("halts", {})
                        for code, reason in self._unpersisted_halts.items():
                            h.setdefault(code, reason)
                        self.store.put("halts", h)
                    if pause_pending is not None:
                        self.store.put("paused", pause_pending)
            except sqlite3.Error as e:
                log_.error("HALT/PAUSE DB 기록 실패(메모리 차단 유지, 다시 시도): %s: %s | %s",
                           type(e).__name__, e, sorted(self._unpersisted_halts))
                return len(self._unpersisted_halts)
            self._unpersisted_halts.clear()
            if self._unpersisted_pause == pause_pending:
                self._unpersisted_pause = None
            return 0

    def link(self, code):
        return self.store.get("link:" + code)

    def save(self, code, oid="keep"):
        with self.symbol_lock(code):
            t = self.traders[code]
            with self.store.tx():
                self.store.save_state(code, t.dump(), self.now().isoformat(timespec="seconds"))
                if oid != "keep":
                    self.store.put("link:" + code, oid)

    def apply_order_result(self, code, oid, qty, px, m=None, now_dt=None):
        """확정된 브로커 체결 결과를 Trader 원장에 최대 1회 원자적으로 반영한다."""
        fill_msg = None
        with self.symbol_lock(code):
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
                if o is not None and o.get("state") == "DONE":
                    self.halt(code, "미반영 DONE 주문의 pending 없음")
                return False
            if m is None:
                if now_dt.date().isoformat() == t.e.day:
                    m = max((t.last_m or 0) + 1, now_dt.hour * 60 + now_dt.minute)
                else:
                    m = (t.last_m or 0) + 1
            before = copy.deepcopy(vars(t.e))
            try:
                with self.store.tx():
                    if oid is not None and o is not None and o.get("state") == "DONE":
                        if not self.store.mark_applied(oid, at):
                            return False
                    fill_msg = self._apply(code, m, qty, px, emit_notify=False)
                    self.save(code, None)
            except BaseException:
                vars(t.e).clear()
                vars(t.e).update(before)
                raise
        if fill_msg:
            self.log("info", fill_msg, code, notify=True)
        return True

    # ---------- 시작 ----------
    def start(self):
        """item 72 (2단계): 시작 중 DB 오류(쓰기 잠금이 busy timeout 보다 길게 유지·손상 등)로 끝나면, 예외를 그대로
        내보내기 전에 phase=start_failed 와 DbHealth 를 heartbeat 파일에 남긴다. 프로세스는 죽고 감시견 쪽에서는
        WAL 읽기가 되므로, 이 기록이 없으면 감시견은 PROCESS_DOWN 만 보고 원인이 DB 라는 것을 알 수 없다."""
        try:
            return self._start()
        except sqlite3.Error as e:
            self._phase = "start_failed"
            self._start_error = "%s: %s" % (type(e).__name__, e)
            log_.critical("[START-DB-FAIL] 시작 중 DB 오류로 시작 실패 (신규 주문·취소 없음): %s", self._start_error)
            try:
                self.write_heartbeat(clean_shutdown=False)
            except Exception as e2:
                log_.warning("start-failed heartbeat write error: %s: %s", type(e2).__name__, e2)
            raise

    def _start(self):
        pending_halts = []
        self._started_at = self.now().isoformat(timespec="seconds")
        self._phase = "starting"
        try:
            # 시작 대조 조회가 길어도 감시견이 이전 프로세스의 heartbeat 로 PROCESS_HANG/재시작을 오판하지 않도록
            # 새 pid·시작 시각·phase=starting 을 먼저 남긴다.
            self.write_heartbeat(clean_shutdown=False)
        except Exception as e:
            log_.warning("starting heartbeat write error: %s: %s", type(e).__name__, e)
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
                        if linked_order:
                            self.broker._remember(linked_order)     # item 73: DB 읽기 실패 때 기한 판정용
                        if linked_order and linked_order.get("state") == "DONE" and linked_order.get("applied_at") is None:
                            self.apply_order_result(
                                code, oid, int(linked_order.get("filled_qty") or 0),
                                float(linked_order.get("avg_px") or 0.0), m=(t.last_m or 0) + 1,
                            )
                            if self.apply_queued(code):
                                self.save(code)
                            oid = self.link(code)
                    if t.e.pending and oid is None:
                        pending_halts.append((code, "엔진에 주문이 있는데 기록장 연결이 없음(전송 전 종료 추정, 수동 확인)"))
                        continue
                    try:
                        reason = self.broker.startup_check(code, t.e.shares, oid)
                    except KiwoomError as e:
                        reason = "시작 대조 조회 실패: %s" % e
                    if reason:
                        pending_halts.append((code, reason))
        for code, reason in pending_halts:
            self.halt(code, reason)
        for warn in C.alert_warnings(self.cfg):
            self.log("warning", warn, notify=False)
        self._phase = "running"
        self.write_heartbeat(clean_shutdown=False)
        self.alerts.enqueue_or_dispatch("info", "v29 시작 (%s)\n%s" % (self.mode, self.status_line()), keyboard=True)

    # ---------- 설정 변경 ----------
    def apply_queued(self, code, on_log=None):
        t = self.traders[code]
        q = self.store.take_settings(code)
        if not q or t.e.pending:
            return False
        seed = q.get("seed", (t.e.c.seed, None))[0]
        ratio = q.get("core_ratio", (t.e.c.ratio, None))[0]
        old = (t.e.c.seed, t.e.c.ratio, t.e.budget, t.e.core, t.e.reserve, t.e.vault)
        at = self.now().isoformat(timespec="seconds")
        emit = on_log or (lambda lv, m, c, n: self.log(lv, m, c, notify=n))
        try:
            d = t.apply_capital(seed, ratio)
        except LedgerError as e:
            self.store.clear_settings(code)
            self.store.log_setting(at, code, "seed/core_ratio", "%s/%s" % old[:2], "%s/%s" % (seed, ratio),
                                   "apply", "", "REFUSED")
            emit("error", "%s 설정 반영 거부: %s" % (code, e), code, None)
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
        emit("info", msg.replace("\n", " | "), code, True)
        return True

    def _symbol_spec(self, code):
        if code in self.specs:
            return self.specs[code]
        for s in self.cfg.get("symbols") or []:
            if str(s.get("code")) == code:
                return s
        return None

    def request(self, code, field, value, source, ref):
        """텔레그램 확인 버튼 -> 설정 파일에 영속 + 반영 대기열. 미체결 주문이 없으면 바로 반영."""
        at = self.now().isoformat(timespec="seconds")
        before = self.current(code, field)
        try:
            C.write_symbol_value(
                self.cfg["_path"], code, field, value,
                runtime_path=self.cfg.get("_runtime_path") or C.resolve_runtime_path(self.cfg),
            )
        except (C.ConfigError, OSError) as e:
            self.store.log_setting(at, code, field, before, value, source, ref, "FILE_ERROR")
            return "설정 파일에 쓰지 못해 바꾸지 않았습니다: %s" % e
        spec = self._symbol_spec(code)
        if spec is not None:
            spec[field] = value
        if code not in self.traders:
            seed = value if field == "seed" else self.current(code, "seed")
            ratio = value if field == "core_ratio" else self.current(code, "core_ratio")
            self.store.log_setting(at, code, field, before, value, source, ref, "SAVED")
            return ("✅ 설정 저장: %s %s\n이전 값 %s → 바뀐 값 %s\n"
                    "재시작 대기 중인 종목입니다. 다음 재시작 때 1층 크기 %s 로 매매를 시작합니다." % (
                        code, FIELDS[field], fmt_value(field, before), fmt_value(field, value),
                        fmt_won(seed * 0.6 * ratio)))
        self.store.queue_setting(code, field, value, at, ref)
        self.store.log_setting(at, code, field, before, value, source, ref, "QUEUED")
        if self.apply_queued(code):
            self.save(code)
            return "✅ 설정 완료: %s %s\n이전 값 %s → 바뀐 값 %s\n현재 1층 크기 %s (다음 매수부터)" % (
                code, FIELDS[field], fmt_value(field, before), fmt_value(field, self.current(code, field)),
                fmt_won(self.traders[code].e.budget))
        return ("✅ 설정 저장: %s %s\n이전 값 %s → 바뀐 값 %s\n미체결 주문이 있어 정리 뒤 다음 1분봉 판정부터 반영하고, "
                "반영되면 다시 알립니다." % (code, FIELDS[field], fmt_value(field, before), fmt_value(field, value)))

    def is_excluded_symbol(self, code):
        return str(code) in {str(x) for x in self.cfg.get("exclude_symbols") or []}

    def lookup_symbol(self, code):
        """추가 전 종목명·현재가·시장·ETF 여부를 조회한다. 실패 시 예외 대신 안전하게 실패 정보를 반환한다."""
        code = str(code).strip().upper()
        if self.client is None:
            return {
                "ok": False, "code": code, "name": None, "price": None,
                "market": "KOSPI", "etf": False, "error": "시세 클라이언트 없음",
            }
        try:
            info = self.client.stock_info(code)
            return {
                "ok": True,
                "code": info.get("code") or code,
                "name": info.get("name") or code,
                "price": info.get("price"),
                "market": info.get("market") or "KOSPI",
                "etf": bool(info.get("etf")),
                "error": None,
            }
        except Exception as e:
            err = "%s: %s" % (type(e).__name__, e) if str(e) else type(e).__name__
            self.log("warning", "종목 추가 시세 조회 실패(%s): %s" % (code, err), code, notify=False)
            return {
                "ok": False, "code": code, "name": None, "price": None,
                "market": "KOSPI", "etf": False, "error": str(e) or type(e).__name__,
            }

    def check_new_symbol(self, spec):
        code = str(spec["code"])
        if code in self.specs or any(str(s.get("code")) == code for s in self.cfg["symbols"]):
            return "%s 는 이미 설정에 있음 (중복 종목)" % code
        return ""

    def add_symbol(self, spec, source, ref):
        at = self.now().isoformat(timespec="seconds")
        err = self.check_new_symbol(spec)
        if err:
            return "추가하지 않았습니다: " + err
        code = str(spec["code"])
        is_excluded = self.is_excluded_symbol(code)
        entry = {
            "code": code,
            "seed": int(spec["seed"]),
            "core_ratio": float(spec.get("core_ratio", 0.19)),
            "market": spec.get("market", "KOSPI"),
            "etf": bool(spec["etf"]),
            "enabled": True,
        }
        if spec.get("name"):
            entry["name"] = str(spec["name"])
        if is_excluded or spec.get("allow_excluded"):
            entry["allow_excluded"] = True
        try:
            C.add_symbol(
                self.cfg["_path"], entry,
                runtime_path=self.cfg.get("_runtime_path") or C.resolve_runtime_path(self.cfg),
                allow_excluded=True,
            )
        except (C.ConfigError, OSError) as e:
            self.store.log_setting(at, code, "add", "", json.dumps(spec, ensure_ascii=False), source, ref, "FILE_ERROR")
            return "설정 파일에 쓰지 못해 추가하지 않았습니다: %s" % e
        self.cfg["symbols"].append(dict(entry, enabled=False, pending_restart=True))
        self.store.log_setting(at, code, "add", "", json.dumps(entry, ensure_ascii=False), source, ref, "SAVED")
        excl_note = " (매직스플릿 제외 목록 포함 확인)" if is_excluded else ""
        self.log("warning", "종목 추가 저장: %s%s (다음 재시작 때 시작)" % (code, excl_note), code)
        name_part = (" (%s)" % entry["name"]) if entry.get("name") and entry["name"] != code else ""
        return ("✅ 종목 추가 저장: %s%s 시드 %s%s.\n"
                "설정에 저장했고 다음 재시작 때 키움 보유·미체결 대조 뒤 매매를 시작합니다.\n"
                "시드는 종목별 설정에서 언제든 조절할 수 있습니다." % (
                    code, name_part, fmt_won(entry["seed"]), excl_note))

    # ---------- 텔레그램 핸들러 ----------
    def symbols(self):
        out = []
        seen = set()
        for code in self.specs:
            if code not in seen:
                out.append(code)
                seen.add(code)
        for s in self.cfg.get("symbols") or []:
            code = str(s.get("code", ""))
            if code and code not in seen and s.get("pending_restart"):
                out.append(code)
                seen.add(code)
        return out

    def symbol_label(self, code):
        spec = self._symbol_spec(code)
        name = str((spec or {}).get("name") or "").strip()
        return "%s %s" % (code, name) if name and name != code else code

    def current(self, code, field):
        if code in self.traders:
            e = self.traders[code].e
            return e.c.seed if field == "seed" else e.c.ratio
        spec = self._symbol_spec(code)
        if spec is None:
            raise KeyError(code)
        return spec["seed"] if field == "seed" else spec.get("core_ratio", 0.19)

    def _paused_reason(self):
        with self._lock:
            mem = self._unpersisted_pause
        if mem:
            return mem
        return self.store.get("paused")

    def trading_on(self):
        return not self._paused_reason()

    def _set_pause(self, who):
        with self._lock:
            self._unpersisted_pause = who
            try:
                self.store.put("paused", who)
            except sqlite3.Error as e:
                log_.error("paused DB 기록 실패(메모리 차단 유지): %s", e)
                # DB 잠금이 재시작까지 이어져도 명시적인 resume 전에는 차단한다.
                with open(self._pause_marker, "wb") as marker:
                    os.fsync(marker.fileno())
            else:
                self._unpersisted_pause = None

    def pause(self, who):
        self._set_pause(who)
        self.log("warning", "매매 OFF: 새 주문 멈춤 (%s)" % who)

    def resume(self, who):
        with self._lock:
            self.store.put("paused", None)
            try:
                os.unlink(self._pause_marker)
            except FileNotFoundError:
                pass
            except OSError:
                self._unpersisted_pause = "PAUSE 파일 삭제 실패"
                raise
            self._unpersisted_pause = None
        self.log("info", "매매 ON: 새 주문 허용 (%s)" % who)
        h = self.halts()
        extra = ("\n종목 중지는 그대로입니다(점검 뒤 --clear-halt 로 해제): " +
                 "; ".join("%s %s" % kv for kv in h.items())) if h else ""
        return "🟢 매매 ON: 새 주문을 다시 허용했습니다." + extra

    def status_line(self):
        parts = []
        if self._paused_reason():
            parts.append("매매 OFF")
        if self.store.get("day_halt") == self.now().date().isoformat():
            parts.append("일일 손실 한도로 오늘 중단")
        for c, r in self.halts().items():
            parts.append("%s 중지: %s" % (c, r))
        ast = self.alerts.status_summary()
        if int(ast.get("consecutive_failures") or 0) > 0:
            fb = ast.get("last_fallback_status") or "UNCONFIGURED"
            if ast.get("last_fallback_delivered"):
                parts.append("⚠️ 알림 전달 실패 %d회 (대체 전달됨)" % ast["consecutive_failures"])
            elif fb == "LOGGED_ONLY":
                parts.append("⚠️ 알림 전달 실패 %d회 (로그만 기록됨, 외부 미전달)" % ast["consecutive_failures"])
            elif fb == "UNCONFIGURED":
                parts.append("⚠️ 알림 전달 실패 %d회 (대체 경로 미설정)" % ast["consecutive_failures"])
            else:
                parts.append("⚠️ 알림 전달 실패 %d회 (대체 전달 실패: %s)" % (ast["consecutive_failures"], fb))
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
        pending = [s["code"] for s in self.cfg.get("symbols") or [] if s.get("pending_restart")]
        if pending:
            lines.append("⏳ 재시작 대기 종목: %s (다음 재시작 때 매매 시작)" % ", ".join(pending))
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
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "engine_v29.py")
        with open(p, "rb") as f:
            h = hashlib.sha256(f.read()).hexdigest()[:12]
        warns = C.alert_warnings(self.cfg)
        warn_line = ("\n⚠️ " + " / ".join(warns)) if warns else ""
        return ("🚀 시스템 정보 (이 버튼은 코드 실행·업데이트·배포를 하지 않습니다)\n버전 %s · 엔진 sha256 %s…\n"
                "모드 %s · 종목 %s\n%s%s\n업데이트는 서버에서 사람이 배포·재시작합니다." % (
                    VERSION, h, self.mode, ", ".join(self.specs), self.status_line(), warn_line))

    def symbol_list(self):
        lines = ["📋 종목 목록"]
        for s in self.cfg["symbols"]:
            code = s["code"]
            if code in self.traders:
                e = self.traders[code].e
                lines.append("• %s %s · %s · %s · 시드 %s · 코어 %.0f%% · %d주 %d층" % (
                    code, s.get("name", ""), "ETF" if s["etf"] else "주식", s.get("market", "KOSPI"),
                    fmt_won(e.c.seed), e.c.ratio * 100, e.shares, len(e.stack)))
            elif s.get("pending_restart"):
                excl = " · 매직스플릿" if s.get("allow_excluded") else ""
                lines.append("• %s %s · %s · %s · 시드 %s · 코어 %.0f%% · 재시작 대기%s" % (
                    code, s.get("name", ""), "ETF" if s.get("etf") else "주식", s.get("market", "KOSPI"),
                    fmt_won(s["seed"]), float(s.get("core_ratio", 0.19)) * 100, excl))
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
        self.persist_halts()
        return self.watcher.poll_once(force=force)

    def _poll_one_symbol_quote(self, code, day, now):
        mk = self.cfg["market"]
        n = 0
        try:
            raw = self.client.minute_bars(code)
            n += self.process(code, raw, day)
            with self._lock:
                self.errors = 0
                self._last_quote_ok_at = self.now().isoformat(timespec="seconds")
                self._last_quote_error = None
        except KiwoomError as e:
            with self._lock:
                self.errors += 1
                err_cnt = self.errors
                self._last_quote_error = str(e)
            self.log("error" if err_cnt >= 2 else "warning", "%s 처리 오류(%d회 연속): %s" % (code, err_cnt, e), code)
            if err_cnt >= self.cfg["risk"]["max_consecutive_errors"]:
                pause_reason = "API 오류 %d회 연속" % err_cnt
                self._set_pause(pause_reason)
                self.log("error", "API 오류 %d회 연속 -> 새 주문 멈춤" % err_cnt)
        except LedgerError as e:
            self.halt(code, "원장 오류: %s" % e)
        except Exception as e:                  # 예상 못 한 오류: 그 종목을 멈추고 알린다(프로세스는 유지)
            with self._lock:
                self.errors += 1
                self._last_quote_error = "%s: %s" % (type(e).__name__, e)
            self.halt(code, "예상 못 한 오류 %s: %s" % (type(e).__name__, e))
        # 다음 분 경계 + settle 초 뒤에 다시
        nxt = (now.replace(second=0, microsecond=0) + timedelta(minutes=1)
               + timedelta(seconds=mk["bar_settle_s"]))
        with self._lock:
            self.next_poll[code] = nxt.timestamp()
        return n

    def tick_quotes(self, now=None, nonblocking_multi=False):
        """시세 폴링 및 봉 판정 1회 실행. 반환: 처리한 봉 수."""
        self.persist_halts()
        now = now or self.now()
        self._quote_loop_epoch = now.timestamp()
        self._quote_loop_at = now.isoformat(timespec="seconds")
        self._quote_seq += 1
        mins = now.hour * 60 + now.minute
        day = now.date().isoformat()
        lo, hi = self.window(day)
        if not lo <= mins < hi:
            if mins >= hi:
                self.close_day(day, throttle=True)
            return 0

        with self._lock:
            due_codes = [code for code in self.traders if now.timestamp() >= self.next_poll.get(code, 0)]

        if nonblocking_multi and len(due_codes) > 1 and self._quote_pool is not None:
            for code in due_codes:
                with self._quote_inflight_lock:
                    if code in self._quote_inflight:
                        continue
                    self._quote_inflight.add(code)

                def run_q(c=code):
                    try:
                        self._poll_one_symbol_quote(c, day, now)
                    finally:
                        with self._quote_inflight_lock:
                            self._quote_inflight.discard(c)

                self._quote_pool.submit(run_q)
            return 0

        n = 0
        for code in due_codes:
            n += self._poll_one_symbol_quote(code, day, now)
        return n

    def tick(self):
        """한 번 돈다. 반환: 처리한 봉 수"""
        now = self.now()
        if self._tg_thread is None or not self._tg_thread.is_alive():
            try:
                self.tg.poll(0)
                tg_now = self.now()
                self._tg_poll_epoch = tg_now.timestamp()
                self._tg_poll_at = tg_now.isoformat(timespec="seconds")
                self._tg_poll_error = None
            except Exception as e:
                self._tg_poll_error = str(e)
                self.log("warning", "텔레그램 수신 오류: %s" % e)
        if not self.alerts.async_mode:
            self.alerts.flush(now=now)
        n = self.tick_quotes(now=now)
        if self.broker and not self.watcher.is_running():
            mins = now.hour * 60 + now.minute
            lo, hi = self.window(now.date().isoformat())
            if lo <= mins < hi or self.store.open_orders() or self.store.unapplied_orders():
                self.watch_orders()
        return n

    def close_day(self, day, only_code=None, throttle=False):
        with self._lock:
            codes = list(self.traders) if only_code is None else ([only_code] if only_code in self.traders else [])
        watch_interval_s = float((self.cfg.get("risk") or {}).get("watch_interval_s", 15))
        for code in codes:
            halt_reason = None
            info_msg = None
            warn_msg = None
            with self.symbol_lock(code):
                t = self.traders[code]
                if not t.day_open:
                    continue
                if t.e.pending:
                    if throttle and self.now().timestamp() < self._close_retry_at.get(code, 0):
                        continue
                    try:
                        oid = self.link(code)
                        if self.broker and oid is not None:
                            try:
                                res = self.broker.settle(oid, t.e.shares, increment_checks=False)
                            except KiwoomError as e:
                                warn_msg = "%s 장 마감 주문 정리 조회 실패: %s" % (code, e)
                                res = None
                            if res is None:
                                pass
                            elif res[0] != DONE:
                                if res[0] == HALT:
                                    halt_reason = res[1]
                            else:
                                self.apply_order_result(code, oid, res[1], res[2], m=(t.last_m or 0) + 1)
                        else:
                            t.e.pending = None
                    except LedgerError as e:
                        halt_reason = "원장 오류: %s" % e
                    except sqlite3.Error as e:
                        warn_msg = "%s 장 마감 주문 정리 DB 오류: %s: %s" % (code, type(e).__name__, e)
                    if t.e.pending and halt_reason is None:
                        self._close_retry_at[code] = self.now().timestamp() + watch_interval_s
                if warn_msg is None and halt_reason is None and not t.e.pending:
                    save_key = (code, "save")
                    if throttle and self.now().timestamp() < self._close_retry_at.get(save_key, 0):
                        continue
                    prev_pending, prev_slot, prev_curve_len, prev_open = (
                        t.e.pending, t.e.slot, len(t.e.curve), t.day_open
                    )
                    t.end_day()
                    try:
                        self.save(code, None)
                    except sqlite3.Error as e:
                        t.e.pending, t.e.slot, t.day_open = prev_pending, prev_slot, prev_open
                        del t.e.curve[prev_curve_len:]
                        self._close_retry_at[save_key] = self.now().timestamp() + watch_interval_s
                        warn_msg = "%s 장 마감 상태 저장 DB 오류: %s: %s" % (code, type(e).__name__, e)
                    else:
                        self._close_retry_at.pop(code, None)
                        self._close_retry_at.pop(save_key, None)
                        info_msg = "%s 장 마감 처리 %s: %d주 %d층" % (code, t.e.day, t.e.shares, len(t.e.stack))
            if warn_msg is not None:
                self.log("warning", warn_msg, code, notify=True)
            if halt_reason is not None:
                self.halt(code, halt_reason)
            if info_msg is not None:
                self.log("info", info_msg, code)

    def _apply(self, code, m, qty, px, emit_notify=True):
        t = self.traders[code]
        e = t.e
        r = t.apply_result(m, qty, px)
        if r:
            side, q, p, path = r
            msg = "체결 %s %s %d주 @%s (%s) → %d주 %d층" % (
                code, "매수" if side == "B" else "매도", q, format(round(p, 2), ","), path, e.shares, len(e.stack))
            if emit_notify:
                self.log("info", msg, code, notify=True)
            return msg
        return None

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
        deferred_logs = []
        halt_reason = None
        with self.symbol_lock(code):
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
                        deferred_logs.append(("info", "체결(가정) %s %s %d주 @%s (%s) → %d주 %d층" % (
                            code, "매수" if f[2] == "B" else "매도", f[4], format(int(f[5]), ","), f[3], e.shares,
                            len(e.stack)), code, True))
                else:
                    oid = self.link(code)
                    res = self.broker.settle(oid, t.e.shares) if oid is not None else (DONE, 0, 0.0)   # 연결 없음 = 보내지 않은 주문
                    if res[0] == DONE:
                        if oid is not None:
                            self.apply_order_result(code, oid, res[1], res[2], m=m)
                        else:
                            msg = self._apply(code, m, res[1], res[2], emit_notify=False)
                            if msg:
                                deferred_logs.append(("info", msg, code, True))
                            self.save(code, None)
                    else:
                        if res[0] == HALT:
                            halt_reason = res[1]
                        t.observe(bar)
                        self.save(code)
                        pend = None
            if halt_reason is None and not e.pending:
                # 2) 설정 변경 반영(미체결 없을 때)
                self.apply_queued(code, on_log=lambda lv, msg, c, n: deferred_logs.append((lv, msg, c, n)))
                # 3) 판정
                self.check_daily_loss(code, bar, on_log=lambda lv, msg, c, n: deferred_logs.append((lv, msg, c, n)))
                pend = t.decide(bar)
                if not pend or self.broker is None:
                    self.save(code, None)
                    pend = None
                else:
                    reason = self.block_reason(code, latest)
                    e_day = e.day
                    own_qty = e.shares
            else:
                pend = None

        for lv, msg, c, n in deferred_logs:
            self.log(lv, msg, c, notify=n)
        if halt_reason is not None:
            self.halt(code, halt_reason)
            return
        if not pend:
            return

        # 네트워크 조회·주문 전송 중에는 종목 잠금을 풀고 브로커 내부에서 원자적으로 전이한다.
        oid, why = self.broker.prepare(code, pend, e_day, m, end, own_qty, reason)
        self.save(code, oid)
        if why:
            if why.startswith("CONFLICT:"):
                self.halt(code, why[9:])
            return
        state = self.broker.send(oid)
        if state in ("ACCEPTED", "UNKNOWN"):
            self.watcher.wake()

    def block_reason(self, code, latest):
        if self._stop_requested or self._stop_event.is_set():
            return "종료 중"
        if not latest:
            return "지난 봉(따라잡기 중) 판정이라 보내지 않음"
        if self.broker is not None:
            db_block = self.broker.db_block_reason(code)     # item 73: 메모리만 본다 (DB 읽기 불가여도 차단)
            if db_block:
                return db_block
        paused = self._paused_reason()
        if paused:
            return "새 주문 멈춤 상태: %s" % paused
        if self.store.get("day_halt") == self.now().date().isoformat():
            return "일일 손실 한도 초과로 오늘 중단"
        if self.store.unapplied_orders(code):
            return "체결 반영 대기 중인 주문 있음"
        h = self.halts().get(code)
        if h:
            return "종목 중지: %s" % h
        return None

    def check_daily_loss(self, code, bar, on_log=None):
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
            msg = "일일 손실 한도 초과: 오늘 손실 %s > 한도 %s -> 오늘 새 주문 중단" % (fmt_won(loss), fmt_won(lim))
            if on_log is not None:
                on_log("error", msg, code, None)
            else:
                self.log("error", msg, code)

    # ---------- 생존 신호(heartbeat) 및 백그라운드 실행 ----------
    def heartbeat_payload(self, clean_shutdown=False):
        now_dt = self.now()
        self._hb_seq += 1
        with self._lock:
            q_errors = self.errors
            q_last_ok = self._last_quote_ok_at
            q_last_err = self._last_quote_error
        # item 72: 다른 스레드가 DB 잠금(busy timeout 10초)을 기다리며 Store 잠금을 쥐고 있어도 heartbeat 는 멈추지 않는다.
        # 그때는 DB 값 대신 마지막으로 읽은 값과 메모리 HALT 를 싣고, DB 상태는 DbHealth(메모리)로 알린다.
        # 잠금 순서: Store 잠금을 쥔 채 Runner 잠금을 잡지 않는다 (다른 경로는 Runner/종목 잠금 -> Store 잠금 순서).
        open_cnt = None
        db_busy = False
        db_halts = None
        if self.store._lock.acquire(timeout=0.5):
            try:
                open_cnt = len(self.store.open_orders())
                db_halts = dict(self.store.get("halts", {}))
                self._hb_last_halts = dict(db_halts)
            except Exception:
                db_busy = True
            finally:
                self.store._lock.release()
        else:
            db_busy = True
        halts = dict(db_halts if db_halts is not None else (getattr(self, "_hb_last_halts", None) or {}))
        with self._lock:
            for code, reason in self._unpersisted_halts.items():
                halts.setdefault(code, reason)
        db_health = self.store.health.snapshot()
        db_health["store_busy"] = db_busy
        # item 73: DB 오류로 상태를 확인하지 못한 주문 (메모리). 감시견은 이것이 비어 있다고 보고될 때까지 경보를 유지한다.
        # 비는 조건은 그 주문의 대조가 DB 읽기·쓰기 오류 없이 키움 조회까지 끝난 것이다 (DB 잠금 해제만으로는 비지 않는다).
        unverified = self.broker.db_unverified() if self.broker is not None else {}
        db_health["order_unverified"] = [
            {"id": k, "code": v.get("code"), "since": v.get("since"), "reason": v.get("reason")}
            for k, v in sorted(unverified.items(), key=lambda kv: str(kv[0]))]
        db_health["open_read_fail"] = getattr(self.watcher, "_open_read_fail", None)
        return {
            "pid": os.getpid(),
            "mode": self.mode,
            "at": now_dt.isoformat(timespec="seconds"),
            "epoch": now_dt.timestamp(),
            "seq": self._hb_seq,
            "started_at": self._started_at,
            "phase": "stopped" if clean_shutdown else self._phase,
            "start_error": self._start_error,
            "clean_shutdown": bool(clean_shutdown),
            "watchdog_seen": dict(self._watchdog_seen),
            "watcher": self.watcher.liveness_snapshot(),
            "quote_loop": {
                "at": self._quote_loop_at,
                "epoch": self._quote_loop_epoch,
                "seq": self._quote_seq,
                "errors": q_errors,
                "last_ok_at": q_last_ok,
                "last_error": q_last_err,
            },
            "alerts": self.alerts.liveness_snapshot(),
            "telegram_poll": {
                "alive": bool(self._tg_thread is not None and self._tg_thread.is_alive()),
                "at": self._tg_poll_at,
                "epoch": self._tg_poll_epoch,
                "last_error": self._tg_poll_error,
            },
            "open_orders": open_cnt,
            "halts": halts,
            "db": db_health,
        }

    def write_heartbeat(self, clean_shutdown=False):
        hb_path = C.resolve_heartbeat_path(self.cfg)
        parent = os.path.dirname(hb_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        payload = self.heartbeat_payload(clean_shutdown=clean_shutdown)
        fd, tmp = tempfile.mkstemp(prefix=".hb-", dir=parent or ".")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                json.dump(payload, f, ensure_ascii=False)
                f.write("\n")
            os.replace(tmp, hb_path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        return hb_path

    def _tg_loop(self):
        while not self._stop_event.is_set():
            try:
                self.tg.poll(0)
                tg_now = self.now()
                self._tg_poll_epoch = tg_now.timestamp()
                self._tg_poll_at = tg_now.isoformat(timespec="seconds")
                self._tg_poll_error = None
            except Exception as e:
                self._tg_poll_error = str(e)
                self.log("warning", "텔레그램 수신 오류: %s" % e)
            self._stop_event.wait(1.0)

    def check_watchdog_alive(self, now=None):
        """감시견이 살아 있는지 매매 프로세스 쪽에서도 확인한다 (상호 감시).

        감시견 상태 파일(감시견만 씀)의 watchdog.epoch 가 risk.watchdog_stale_s 보다 오래되면 알림을 아웃박스에 넣는다.
        알림은 비동기 적재만 하므로 이 확인이 heartbeat 스레드를 막지 않는다. expect_watchdog 가 꺼져 있으면 건너뛴다.
        """
        if not C.expect_watchdog(self.cfg):
            return None
        now_dt = now or self.now()
        stale_s = float(self.cfg["risk"].get("watchdog_stale_s", 120))
        path = C.resolve_watchdog_state_path(self.cfg)
        epoch = None
        reason = None
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            epoch = ((data or {}).get("watchdog") or {}).get("epoch")
        except FileNotFoundError:
            reason = "감시견 상태 파일 없음"
        except (OSError, ValueError) as e:
            reason = "감시견 상태 파일 읽기 오류: %s" % type(e).__name__
        age = None if epoch is None else now_dt.timestamp() - float(epoch)
        if reason is None and age is None:
            reason = "감시견 생존 기록 없음"
        elif reason is None and age > stale_s:
            reason = "감시견 생존 기록 %.0f초 정지 (한도 %.0f초)" % (age, stale_s)
        started = None
        if self._started_at:
            try:
                started = datetime.fromisoformat(self._started_at)
            except ValueError:
                started = None
        in_grace = started is not None and (now_dt - started).total_seconds() < stale_s
        ok = reason is None
        self._watchdog_seen = {
            "checked_at": now_dt.isoformat(timespec="seconds"),
            "ok": ok,
            "age_s": None if age is None else round(age, 1),
            "reason": reason,
        }
        if not ok and not in_grace:
            self.log("error", "감시견(watchdog) 정지 의심: %s. 외부 생존 감시가 꺼져 있을 수 있습니다." % reason,
                     notify=True, critical=True, dedup_key="WATCHDOG_DOWN")
        return ok

    def heartbeat_once(self):
        """heartbeat 스레드 한 주기: 감시견 생존 확인 -> DB 쓰기 잠금 확인 -> heartbeat 파일. 어느 것도 예외를 내지 않는다."""
        try:
            self.check_watchdog_alive()
        except Exception as e:
            log_.warning("watchdog liveness check error: %s: %s", type(e).__name__, e)
        try:
            # item 72 (2단계): 쓰기를 시도하지 않는 동안(미정리 주문 없음·장외)에도 다른 프로세스의 긴 쓰기 잠금이
            # heartbeat(db.probe_fail_since)로 드러나게 한다. 잠금 확인은 0.2초만 기다린다.
            probed = self.store.probe_write()
        except Exception as e:
            probed = None
            log_.warning("db write probe error: %s: %s", type(e).__name__, e)
        try:
            # item 73: 실패한 쓰기 뒤 쓰기가 없으면(장외·idle) write 실패 기록이 지워지지 않는다. 잠금이 잡히면 실제 쓰기
            # 한 번(kv db_write_check)으로 확인한다: 경보 해제를 '잠금 확인'이 아닌 '실제 쓰기 성공'으로 구분하기 위해.
            if probed and self.store.health.snapshot().get("write_fail_since") is not None:
                res = self.store.write_check(self.now().isoformat(timespec="seconds"))
                if res is not None:
                    self._note_write_check("ok" if res else "fail")
        except Exception as e:
            self._note_write_check("error", "%s: %s" % (type(e).__name__, e))
        try:
            self.write_heartbeat(clean_shutdown=False)
        except Exception as e:
            log_.warning("heartbeat write error: %s: %s", type(e).__name__, e)

    def _note_write_check(self, state, detail=None):
        """item 73: heartbeat 의 실제 쓰기 확인(write_check) 결과는 상태가 바뀔 때만 로그에 남긴다 (5초마다 반복 기록 방지).
        결과는 DbHealth(heartbeat db.*)에 이미 있고, HALT·차단과는 무관하다 (이 확인이 성공해도 HALT 를 풀지 않는다)."""
        prev = getattr(self, "_write_check_state", None)
        self._write_check_state = state
        if state == prev:
            return
        if state == "ok":
            log_.info("DB 실제 쓰기 확인 성공 (db_write_check): 쓰기 실패 기록 해제. HALT·미확인 주문 차단은 그대로")
        elif state == "fail":
            log_.warning("DB 실제 쓰기 확인 실패 (db_write_check): 쓰기 실패 기록 유지")
        else:
            log_.warning("DB 실제 쓰기 확인 오류 (db_write_check): %s", detail)

    def _hb_loop(self):
        interval = float(self.cfg["risk"].get("heartbeat_interval_s", 5))
        while not self._stop_event.is_set():
            self.heartbeat_once()
            self._stop_event.wait(interval)

    def _quote_loop(self):
        while not self._stop_event.is_set():
            try:
                self.tick_quotes(nonblocking_multi=True)
            except Exception as e:
                log_.warning("quote loop error: %s: %s", type(e).__name__, e)
            self._stop_event.wait(1.0)

    def start_background(self, start_telegram=False, start_quotes=False):
        if self._stop_requested:
            self._stop_event.set()
            return
        self._stop_event.clear()
        if self._stop_requested:
            self._stop_event.set()
            return
        if self._quote_pool is None:
            self._quote_pool = ThreadPoolExecutor(
                max_workers=max(2, min(8, len(self.traders) + 1)), thread_name_prefix="v29-quote"
            )
        self.alerts.start()
        self.watcher.start()
        if self._hb_thread is None or not self._hb_thread.is_alive():
            self._hb_thread = threading.Thread(target=self._hb_loop, name="v29-heartbeat", daemon=True)
            self._hb_thread.start()
        if start_telegram and (self._tg_thread is None or not self._tg_thread.is_alive()):
            self._tg_thread = threading.Thread(target=self._tg_loop, name="v29-telegram", daemon=True)
            self._tg_thread.start()
        if start_quotes and (self._quote_thread is None or not self._quote_thread.is_alive()):
            self._quote_thread = threading.Thread(target=self._quote_loop, name="v29-quotes", daemon=True)
            self._quote_thread.start()

    def request_stop(self):
        self._stop_requested = True
        self._stop_event.set()

    def stop(self, timeout=2.0, clean_shutdown=True):
        self._stop_event.set()
        self.watcher.stop(timeout=None)
        self.alerts.stop(timeout=timeout)
        for attr in ("_quote_thread", "_tg_thread", "_hb_thread"):
            th = getattr(self, attr)
            if th is not None and th.is_alive() and th is not threading.current_thread():
                th.join()
            setattr(self, attr, None)
        pool = self._quote_pool
        self._quote_pool = None
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)
        self.persist_halts()
        if self._unpersisted_pause is not None:
            clean_shutdown = False
        try:
            self.write_heartbeat(clean_shutdown=clean_shutdown)
        except Exception:
            pass

    def run_forever(self):
        clean = True
        try:
            if not self._stop_requested:
                self.start()
            if not self._stop_requested:
                self.start_background(start_telegram=True, start_quotes=False)
            while not self._stop_event.is_set() and not self._stop_requested:
                try:
                    self.tick_quotes(nonblocking_multi=True)
                except Exception as e:
                    log_.exception("메인 시세 루프 오류: %s: %s", type(e).__name__, e)
                    try:
                        self.log("error", "메인 시세 루프 오류 %s: %s" % (type(e).__name__, e))
                    except Exception:
                        pass
                if self.sleep is time.sleep:
                    self._stop_event.wait(1.0)
                else:
                    self.sleep(1.0)
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException:
            clean = False
            raise
        finally:
            self.stop(clean_shutdown=clean)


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
