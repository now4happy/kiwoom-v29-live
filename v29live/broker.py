"""키움 주문 수명주기: 주문 전 확인 -> 기록장 SENDING -> 전송 -> (다음 봉) 잔량 취소 -> 체결 확인.

규칙
- 주문 응답 불명(타임아웃 등)은 다시 보내지 않는다. 미체결(ka10075)·주문내역(kt00007)에서 같은 주문을 찾는다.
- 체결 수량·평균가는 체결(ka10076)의 해당 주문번호 합계. 주문내역(kt00007)의 체결수량과 다르면 확정하지 않는다.
- 주문가능수량(매도: 매매가능수량, 매수: 100%종목주문가능금액)을 넘는 주문은 보내지 않는다.
- 계좌 보유수량이 이 프로그램 DB 수량과 다르거나, 같은 종목에 이 프로그램 것이 아닌 미체결이 있으면
  다른 프로그램(매직스플릿)·수동 주문과 겹친 것으로 보고 그 종목 주문을 멈춘다.
"""
import logging
import re
import sqlite3
import threading
from datetime import datetime, timedelta
from math import isfinite

from .kiwoom_client import KST, KiwoomError, OrderRejected, OrderUnknown
from .trader import FEE

# DB 쓰기 실패를 알리는 로그는 DB(이벤트 행·알림 아웃박스)를 거치지 않는다: 잠금 중에 busy timeout 을 더 쌓지 않게.
db_fail_log_ = logging.getLogger("v29live")

DONE, WAIT, HALT = "done", "wait", "halt"
SUBMIT_WINDOW_S = 10
RECOVERY_CONFLICT = "CONFLICT:"
REST_CHANNELS = {"REST API", "RESTAPI"}


def parse_ts(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
        return dt.replace(tzinfo=KST) if dt.tzinfo is None else dt.astimezone(KST)
    except ValueError:
        return None


def candidate_time(ymd, value):
    value = value.replace(":", "")
    try:
        if re.fullmatch(r"[0-9]{6}", value):
            value = ymd + value
        if re.fullmatch(r"[0-9]{14}", value):
            return datetime.strptime(value, "%Y%m%d%H%M%S").replace(tzinfo=KST)
    except ValueError:
        pass
    return None


class _EarlyResult(Exception):
    """_settle 안에서 대조를 일찍 끝낼 때 결과를 들고 나온다 (뒤의 로그 처리는 그대로 거친다)."""

    def __init__(self, result):
        super().__init__("early result")
        self.result = result


def _join(a, b):
    return "%s | %s" % (a, b) if a else b


def _no(x):
    return str(x or "").strip().lstrip("0")


class Broker:
    def __init__(self, client, store, cfg, log, now, lock=None, lock_for_code=None):
        self.c, self.s, self.cfg, self.log, self.now = client, store, cfg, log, now
        self.mode = cfg["mode"]
        self.stop_orders = None
        self.account_no = (cfg.get("account_no") or "").replace("-", "")
        self.account = "%s(%s)" % (cfg.get("account_label") or "계좌", "real" if self.mode == "real" else "mock")
        self._lock = lock or threading.RLock()
        self._lock_for_code = lock_for_code
        # item 71: DB 에 아직 기록하지 못한 취소 응답 {oid: (outcome, note)}. 같은 프로세스 안에서는 이 값이 우선하고
        # 다음 settle() 에서 다시 기록한다. 프로세스가 죽으면 사라지며, 그때는 DB 의 cancel_pending=1 이 남아 '불명'이 된다.
        self._cancel_resp = {}
        # item 73: 마지막으로 DB 에서 읽은 주문 행 {oid: dict}. DB 읽기가 실패해도 기한·취소 상태를 이 값으로 판정한다
        # (읽기 실패 + 메모리 취소 응답 없음 + 기한 경과에서 WAIT 를 반복하지 않게).
        self._last_seen = {}
        # item 73: DB 오류로 대조를 끝내지 못한 주문 {oid: {"code","since","reason"}} (메모리). 이 목록에 있는 종목은
        # 신규 주문을 DB 를 거치지 않고 막는다. 같은 주문의 대조가 DB 오류 없이 끝까지 돈 뒤에만 지운다
        # (DB 읽기·쓰기 성공 + 키움 조회 대조). 프로세스가 죽으면 사라지며, 그때는 시작 대조와 DB 의 미정리 행이 막는다.
        self._unverified_lock = threading.Lock()
        self._db_unverified = {}

    # ---------- item 73: DB 확인 불가 주문의 실패 폐쇄 ----------
    def _remember(self, o):
        if o and o.get("id") is not None:
            self._last_seen[o["id"]] = dict(o)

    def mark_db_unverified(self, oid, code, reason):
        with self._unverified_lock:
            cur = self._db_unverified.get(oid)
            since = cur["since"] if cur else self.now().isoformat(timespec="seconds")
            self._db_unverified[oid] = {"code": code, "since": since, "reason": reason}

    def clear_db_unverified(self, oid):
        with self._unverified_lock:
            return self._db_unverified.pop(oid, None) is not None

    def release_closed_unverified(self, open_ids):
        """item 73: DB 를 다시 읽을 수 있게 된 뒤, 미정리 목록에 없는 '상태 확인 불가' 주문을 DB 행으로 확인한다.
        행이 정리 상태(DONE·BLOCKED·REJECTED)면 지운다 (DONE 은 키움 대조 뒤에만 기록되고, 미반영 체결은 별도 경로가
        반영한다). 미정리 주문은 여기서 지우지 않는다: 그 주문의 감시(settle)가 DB 오류 없이 끝나야 지운다.
        -> 지운 oid 목록. DB 오류는 그대로 둔다(다음 기회)."""
        released = []
        for oid in list(self.db_unverified()):
            if oid in open_ids:
                continue
            try:
                row = self.s.order(oid)
            except sqlite3.Error:
                continue
            if row is not None and row.get("state") in ("DONE", "BLOCKED", "REJECTED"):
                if self.clear_db_unverified(oid):
                    released.append(oid)
                self._last_seen.pop(oid, None)
        return released

    def db_unverified(self):
        """-> {oid: {...}} 복사본 (heartbeat·상태 표시용)."""
        with self._unverified_lock:
            return {k: dict(v) for k, v in self._db_unverified.items()}

    def db_block_reason(self, code):
        """DB 오류로 주문 상태를 확인하지 못한 주문이 이 종목(또는 종목 불명)에 있으면 사유. DB 를 읽지 않는다."""
        with self._unverified_lock:
            for oid, v in sorted(self._db_unverified.items(), key=lambda kv: str(kv[0])):
                if v.get("code") in (code, None):
                    return "DB 오류로 주문 #%s 상태 확인 불가 (%s부터): 신규 주문 차단" % (oid, v["since"])
        return None

    def _cancel_unconfirmed(self, o):
        """취소를 의도(기록)했는데 결과가 확정되지 않았는가 (전송 전 종료·응답 불명·결과 기록 실패)."""
        if o.get("state") != "CANCELING" or not o.get("cancel_at"):
            return False
        mem = self._cancel_resp.get(o["id"])
        if mem is not None:
            return mem[0] == "UNKNOWN"
        return bool(o.get("cancel_pending"))

    def _persist_cancel_resp(self, oid):
        """메모리의 취소 응답을 DB 에 기록한다. -> 기록 성공 여부 (실패해도 예외를 내지 않는다)."""
        mem = self._cancel_resp.get(oid)
        if mem is None:
            return True
        try:
            self.s.record_cancel_response(oid, mem[0], note=mem[1])
        except sqlite3.Error as e:
            db_fail_log_.error("[CANCEL-RECORD-FAIL] #%s 취소 응답(%s) DB 기록 실패: %s: %s",
                               oid, mem[0], type(e).__name__, e)
            return False
        self._cancel_resp.pop(oid, None)
        return True

    def _code_lock(self, code):
        return self._lock_for_code(code) if self._lock_for_code is not None else self._lock

    def _ts(self):
        return self.now().isoformat(timespec="seconds")

    def unknown_deadline(self, o):
        risk = self.cfg["risk"]
        timeout_s = float(risk.get("unknown_order_timeout_s", 180))
        ref = parse_ts(o.get("submitted_at")) or parse_ts(o.get("created_at"))
        cands = []
        if ref is not None:
            cands.append(ref + timedelta(seconds=timeout_s))
        persisted = parse_ts(o.get("watch_deadline_at"))
        if persisted is not None:
            cands.append(persisted)
        return min(cands) if cands else None

    def cancel_deadline(self, o):
        risk = self.cfg["risk"]
        cancel_wait_s = float(risk.get("cancel_wait_timeout_s", 180))
        total_budget_s = float(risk.get("unknown_order_timeout_s", 180)) + cancel_wait_s
        sub = parse_ts(o.get("submitted_at")) or parse_ts(o.get("created_at"))
        can = parse_ts(o.get("cancel_at"))
        cands = []
        if can is not None:
            cands.append(can + timedelta(seconds=cancel_wait_s))
        if sub is not None:
            cands.append(sub + timedelta(seconds=total_budget_s))
        persisted = parse_ts(o.get("watch_deadline_at"))
        if persisted is not None:
            cands.append(persisted)
        return min(cands) if cands else None

    def _total_budget_deadline_iso(self, o, base_dt):
        risk = self.cfg["risk"]
        cancel_wait_s = float(risk.get("cancel_wait_timeout_s", 180))
        total_budget_s = float(risk.get("unknown_order_timeout_s", 180)) + cancel_wait_s
        sub = parse_ts(o.get("submitted_at")) or parse_ts(o.get("created_at")) or base_dt
        dl = min(base_dt + timedelta(seconds=cancel_wait_s), sub + timedelta(seconds=total_budget_s))
        return dl.isoformat(timespec="seconds")

    # ---------- 주문 전 ----------
    def prepare(self, code, od, day, m, quote_end, own_qty, blocked_reason=None):
        """-> (order_id, None) 보낼 준비 완료 / (order_id, 사유) 보내지 않음(BLOCKED 로 기록)."""
        side = od[0]
        price = int(od[1])
        qty = od[2] if side == "B" else sum(x.q for x in od[2])
        lock = self._code_lock(code)
        db_block = self.db_block_reason(code)
        if db_block:
            # item 73: DB 를 거치지 않고 막는다 (BLOCKED 행 기록도 DB 쓰기라 실패할 수 있다). 주문 연결 없음(None)으로 돌려준다.
            self.log("warning", "[ORDER-SKIP] %s %s: %s" % (code, side, db_block))
            return None, db_block
        with lock:
            reason = blocked_reason or self.s.get("halts", {}).get(code)
            if not reason and self.s.open_orders(code):
                reason = "미정리 주문이 남아 있음"
            if not reason and self.s.unapplied_orders(code):
                reason = "체결 반영 대기 중인 주문이 남아 있음"
            if not reason:
                age = (self.now() - quote_end).total_seconds()
                if age > self.cfg["market"]["max_quote_age_s"] or age < -5:
                    reason = "오래된 시세 (%.0f초)" % age
            if reason:
                oid = self.s.new_order(code, side, qty, price, "BLOCKED", self._ts(), day, m, self.mode, reason)
                log_call = ("warning", "[ORDER-SKIP] %s %s %s주 @%s: %s" % (code, side, qty, price, reason))
                reason_out = reason
            else:
                oid = None
                reason_out = None
                log_call = None
        if oid is not None:
            self.log(*log_call)
            return oid, reason_out

        info = ""
        try:
            reason, info = self._checks(code, side, qty, price, own_qty)
        except KiwoomError as e:
            reason = "주문 전 조회 실패: %s" % e

        with lock:
            if not reason:
                reason = self.db_block_reason(code)
            if not reason:
                reason = blocked_reason or self.s.get("halts", {}).get(code)
            if not reason and self.s.open_orders(code):
                reason = "미정리 주문이 남아 있음"
            if not reason and self.s.unapplied_orders(code):
                reason = "체결 반영 대기 중인 주문이 남아 있음"
            if not reason:
                # Broker reads (and their retries) take time: the quote must still be fresh when the order is sent.
                age = (self.now() - quote_end).total_seconds()
                if age > self.cfg["market"]["max_quote_age_s"]:
                    reason = "주문 전 조회 중 시세가 오래됨 (%.0f초)" % age
            state = "BLOCKED" if reason else "SENDING"
            ts = self._ts()
            oid = self.s.new_order(code, side, qty, price, state, ts, day, m, self.mode, reason or info)
            if reason:
                log_call = ("warning", "[ORDER-SKIP] %s %s %s주 @%s: %s" % (code, side, qty, price, reason))
            else:
                log_call = ("info", "[ORDER-PRE] mode=%s 계좌=%s 종목=%s %s %s주 지정가 %s원 봉=%s %02d:%02d 시각=%s %s" % (
                    self.mode, self.account, code, "매수" if side == "B" else "매도", qty, format(price, ","),
                    day, m // 60, m % 60, ts, info))
        self.log(*log_call)
        return oid, reason

    def _checks(self, code, side, qty, price, own_qty):
        opens = [o for o in self.c.open_orders() if o["code"] == code]
        if opens:
            mine = self.s.known_ord_nos()
            foreign = [o for o in opens if _no(o["ord_no"]) not in mine]
            return ("CONFLICT:같은 종목에 이 프로그램 것이 아닌 미체결 %d건" % len(foreign) if foreign
                    else "같은 종목 미체결 %d건 남음" % len(opens)), ""
        hold = self.c.holdings()
        rq, able = hold.get(code, (0, 0))
        if rq != own_qty:
            return "CONFLICT:계좌 보유 %s주 != DB %s주 (다른 프로그램·수동 거래 의심)" % (rq, own_qty), ""
        if side == "S":
            if able is None:
                return "매매가능수량(trde_able_qty) 누락 또는 형식 오류", ""
            if qty > able or qty > own_qty:
                return "매도 %s주 > 매매가능 %s주 / DB %s주" % (qty, able, own_qty), ""
            return "", "매매가능 %s주 미체결 0 보유(계좌/DB) %s/%s" % (able, rq, own_qty)
        cash = self.c.orderable_cash()
        need = qty * price * (1 + FEE)
        reserve = float(self.cfg["risk"].get("min_cash_reserve_krw") or 0)
        if need + reserve > cash:
            return "주문가능금액 부족 %.0f < %.0f(+보존 %.0f)" % (cash, need, reserve), ""
        return "", "주문가능금액 %s원 미체결 0 보유(계좌/DB) %s/%s" % (format(int(cash), ","), rq, own_qty)

    # ---------- 전송 ----------
    def send(self, oid):
        o = self.s.order(oid)
        if not o:
            return None
        code = o["code"]
        lock = self._code_lock(code)
        with lock:
            now_dt = self.now()
            now_ts = now_dt.isoformat(timespec="seconds")
            if not self.s.mark_submitting(oid, now_ts):
                return self.s.order(oid)["state"]
            o = self.s.order(oid)
            self._remember(o)

        ord_no = None
        err = None
        target = "ACCEPTED"
        try:
            if self.stop_orders is not None and self.stop_orders.is_set():
                raise OrderRejected("종료 중 신규 주문 차단")
            ord_no = self.c.limit_order(o["side"], o["code"], int(o["qty"]), int(o["price"]))
        except OrderRejected as e:
            target = "REJECTED"
            err = e
        except OrderUnknown as e:
            target = "UNKNOWN"
            err = e

        with lock:
            now_dt = self.now()
            if target == "REJECTED":
                changed = self.s.finish_sending(oid, "REJECTED", note=str(err))
                cur = self.s.order(oid)
                log_call = ("error", "[ORDER-REJECTED] #%s %s: %s" % (oid, o["code"], err))
            elif target == "UNKNOWN":
                dl = (now_dt + timedelta(seconds=float(self.cfg["risk"].get("unknown_order_timeout_s", 180)))).isoformat(
                    timespec="seconds"
                )
                changed = self.s.finish_sending(oid, "UNKNOWN", note=str(err), watch_deadline_at=dl)
                cur = self.s.order(oid)
                self._remember(cur)
                log_call = ("error", "[ORDER-UNKNOWN] #%s %s: %s (재전송하지 않고 조회로 확인)" % (oid, o["code"], err))
            else:
                dl = self._total_budget_deadline_iso(o, now_dt)
                changed = self.s.finish_sending(oid, "ACCEPTED", ord_no=ord_no, watch_deadline_at=dl)
                cur = self.s.order(oid)
                self._remember(cur)
                if not changed and cur and cur["state"] == "HALT":
                    self.s.update_order(
                        oid,
                        ord_no=ord_no,
                        note=_join(cur.get("note"), "지연 응답 후 주문번호 확인: %s" % ord_no),
                    )
                    log_call = ("error", "[ORDER-LATE-ACCEPT] #%s %s 이미 HALT됨, 지연 주문번호 %s" % (oid, o["code"], ord_no))
                else:
                    log_call = ("info", "[ORDER-ACCEPTED] #%s %s 주문번호 %s" % (oid, o["code"], ord_no))
            final_state = cur["state"] if cur else target
        self.log(*log_call)
        return final_state

    def _unknown_candidates(self, order, ymd, opens, hist, mine):
        """Match by order number, requiring consistent identity across all available observations.

        Field evidence (Kiwoom REST spec): ka10075 rows carry acnt_no/stex_tp/stex_tp_txt/sor_yn and kt00007 rows
        carry dmst_stex_tp/comm_ord_tp but no account number. Both queries are scoped to the token's account.
        - account: every observed acnt_no must equal account_no; an observed acnt_no with no configured
          account_no cannot be verified -> conflict. Absent everywhere -> token account scope only.
        - exchange: at least one row must state the exchange and every stated exchange must be KRX.
        - channel: the kt00007 row must state comm_ord_tp and it must be a REST channel.
        A missing exchange or channel is missing evidence and is treated as a conflict (HALT, no link).
        """
        at = order["submitted_at"]
        if not at:
            return {}, set()
        submitted = datetime.fromisoformat(at).astimezone(KST)
        grouped = {}
        history_ids = {_no(r["ord_no"]) for r in hist}
        for row in opens + hist:
            no = _no(row["ord_no"])
            if no and no not in mine:
                grouped.setdefault(no, []).append(row)

        candidates, conflicts = {}, set()
        for no, rows in grouped.items():
            same_order = [r["code"] == order["code"] and r["side"] == order["side"]
                          and r["qty"] == order["qty"] and r["price"] == order["price"]
                          and not _no(r.get("orig")) for r in rows]
            if not any(same_order):
                continue
            observed_times = [candidate_time(ymd, r["order_time"]) for r in rows if r["order_time"]]
            in_window = [t is not None and -1 <= (t - submitted).total_seconds() <= SUBMIT_WINDOW_S
                         for t in observed_times]
            if not observed_times or any(t is None for t in observed_times):
                conflicts.add(no)
                continue
            if not any(in_window):
                continue
            accounts = {r["account"] for r in rows if r["account"]}
            wrong_account = bool(accounts) and (len(accounts) > 1 or accounts != {self.account_no})
            exchanges = {ex for r in rows for ex in r["exchanges"]}
            channels = [r["channel"] for r in hist if _no(r["ord_no"]) == no]
            not_rest = any(ch not in REST_CHANNELS for ch in channels)     # '' (missing) is not REST either
            if (not all(same_order) or not all(in_window) or wrong_account
                    or exchanges != {"KRX"} or not_rest):
                conflicts.add(no)
            elif no in history_ids:
                candidates[no] = rows[0]["ord_no"]
        return candidates, conflicts

    # ---------- 다음 봉: 정리 ----------
    def check_accepted_before_cancel(self, oid, own_qty):
        """60초 만료 전 ACCEPTED 주문 비파괴 감시: 완전체결 확인 시만 DONE, 아니면 ACCEPTED 유지.

        item 73: DB 오류(읽기 포함)는 예외로 내보내지 않는다. 그 주문을 '상태 확인 불가'로 두어 신규 주문을 막고 WAIT.
        취소 전 단계라 취소는 보내지 않았다 (기한 판정은 settle 몫)."""
        try:
            res = self._check_accepted_before_cancel(oid, own_qty)
        except sqlite3.Error as e:
            db_fail_log_.error("[ORDER-DB-FAIL] #%s 취소 전 감시 중 DB 오류: %s: %s", oid, type(e).__name__, e)
            self.mark_db_unverified(oid, (self._last_seen.get(oid) or {}).get("code"),
                                    "취소 전 감시 중 DB 오류 (%s)" % type(e).__name__)
            return WAIT, "취소 전 감시 DB 오류 (%s): 신규 주문 차단, 다음 감시에서 다시" % type(e).__name__
        if res is not None and not (res[0] == WAIT and str(res[1]).startswith("감시 시작 DB 기록 실패")):
            self.clear_db_unverified(oid)
            if res[0] == DONE:
                self._last_seen.pop(oid, None)
        elif res is not None:
            self.mark_db_unverified(oid, (self._last_seen.get(oid) or {}).get("code"), res[1])
        return res

    def _check_accepted_before_cancel(self, oid, own_qty):
        o = self.s.order(oid)
        if not o or o["state"] != "ACCEPTED":
            return None
        self._remember(o)
        log_call = None
        with self._code_lock(o["code"]):
            o = self.s.order(oid)
            if not o or o["state"] != "ACCEPTED":
                return None
            self._remember(o)
            now_dt = self.now()
            now_ts = now_dt.isoformat(timespec="seconds")
            try:
                self.s.update_order(oid, last_watch_at=now_ts)
            except sqlite3.Error as e:
                # item 72: 취소 전 비파괴 감시. DB 쓰기가 막히면 이 주기는 조회 없이 넘긴다(취소 시각·기한 판정은 settle 몫).
                db_fail_log_.error("[ORDER-DB-FAIL] #%s 감시 시작 기록 실패: %s: %s", oid, type(e).__name__, e)
                return WAIT, "감시 시작 DB 기록 실패 (%s)" % type(e).__name__
            no = _no(o["ord_no"])
            ymd = (o["bar_day"] or o["created_at"][:10]).replace("-", "")
            try:
                opens = self.c.open_orders()
                if any(_no(r["ord_no"]) == no for r in opens):
                    self.s.update_order(oid, query_fail_count=0, query_fail_since=None)
                    return WAIT, "체결 대기 중 (주문번호 %s)" % o["ord_no"]
                fills = [f for f in self.c.fills() if _no(f["ord_no"]) == no]
                if any(f["code"] != o["code"] or not f["qty"] or not isfinite(f["price"]) or f["price"] <= 0
                       for f in fills):
                    self.s.update_order(oid, query_fail_count=0, query_fail_since=None)
                    return WAIT, "유효하지 않은 체결 내역 확인 대기"
                qty = sum(f["qty"] for f in fills)
                amt = sum(f["qty"] * f["price"] for f in fills)
                hist = [h for h in self.c.order_history(ymd) if _no(h["ord_no"]) == no]
                if not hist or any(h["code"] != o["code"] or h["side"] != o["side"] or h["qty"] != o["qty"]
                                   or h["remain"] != 0 or h["filled"] != qty for h in hist):
                    self.s.update_order(oid, query_fail_count=0, query_fail_since=None)
                    return WAIT, "주문이력 확정 대기 (주문번호 %s)" % o["ord_no"]
                if qty > o["qty"]:
                    return HALT, "주문 수량을 초과한 체결 내역"
                holding, _ = self.c.holdings().get(o["code"], (0, None))
                expected = own_qty + (qty if o["side"] == "B" else -qty)
                if holding != expected:
                    self.s.update_order(oid, query_fail_count=0, query_fail_since=None)
                    return WAIT, "보유수량 반영 대기 (%d/%d)" % (expected, holding)
            except KiwoomError as e:
                fail_count = int(o.get("query_fail_count") or 0) + 1
                fail_since = o.get("query_fail_since") or now_ts
                self.s.update_order(oid, query_fail_count=fail_count, query_fail_since=fail_since)
                return WAIT, "주문 감시 조회 실패: %s" % e
            avg = amt / qty if qty else 0.0
            self.s.mark_done(oid, qty, avg, now_ts)
            if 0 < qty < o["qty"]:
                log_call = ("warning", "[PARTIAL] #%s %s %s/%s주 체결 @%.2f" % (oid, o["code"], qty, o["qty"], avg))
        if log_call is not None:
            self.log(*log_call)
        return DONE, qty, avg

    def settle(self, oid, own_qty, increment_checks=True, snapshot=None):
        """-> (DONE, qty, avg_px) / (WAIT, 사유) / (HALT, 사유)

        item 72: DB 오류(잠금이 busy timeout 보다 길게 유지 등)가 대조 중 어디서 나도 예외로 끝내지 않는다.
        감시 주기 시작 때의 기록(last_watch_at)이 실패해도 대조는 계속하고, 그 밖의 DB 오류는 _settle_db_error 가
        아는 사실(취소 상태 불명·기한 초과)로 HALT/WAIT 를 정한다. 취소는 다시 보내지 않는다.

        item 73: 대조가 DB 오류로 끝나지 못하면(예외·부수 기록 실패) 그 주문을 '상태 확인 불가'로 메모리에 두어 같은 종목
        신규 주문을 DB 없이 막고 heartbeat 로 감시견에 알린다. DB 오류 없이 끝까지 대조된 뒤에만 지운다.
        snapshot: 호출자가 방금 DB 에서 읽은 주문 행 (감시기). DB 읽기가 실패할 때 기한 판정에 쓴다.
        """
        if snapshot is not None and oid not in self._last_seen:
            self._remember(snapshot)
        flags = []
        try:
            res = self._settle(oid, own_qty, increment_checks, _db_flags=flags)
        except sqlite3.Error as e:
            return self._settle_db_error(oid, e)
        if flags:
            code = (self._last_seen.get(oid) or {}).get("code")
            self.mark_db_unverified(oid, code, "주문 대조 중 DB 기록 실패 (%s)" % flags[0])
        else:
            self.clear_db_unverified(oid)
            if res and res[0] == DONE:
                self._last_seen.pop(oid, None)
        return res

    def _settle_db_error(self, oid, err):
        """DB 오류로 대조를 끝내지 못했을 때의 판정. DB 읽기도 실패하면 메모리의 취소 응답과
        마지막으로 읽은 주문 행(item 73)을 본다. 어느 경우든 그 주문을 '상태 확인 불가'로 표시해 신규 주문을 막는다."""
        db_fail_log_.error("[ORDER-DB-FAIL] #%s 주문 대조 중 DB 오류: %s: %s", oid, type(err).__name__, err)
        mem = self._cancel_resp.get(oid)
        o = None
        read_failed = False
        try:
            o = self.s.order(oid)
        except sqlite3.Error as e2:
            read_failed = True
            db_fail_log_.error("[ORDER-DB-FAIL] #%s 주문 읽기 실패: %s: %s", oid, type(e2).__name__, e2)
        if o is not None:
            self._remember(o)
        seen = o if o is not None else self._last_seen.get(oid)
        why = "DB 오류로 주문 대조 중단 (%s)" % type(err).__name__
        self.mark_db_unverified(oid, (seen or {}).get("code"), why + (", 주문 읽기 실패" if read_failed else ""))
        if o is not None and o.get("state") in ("DONE", "BLOCKED", "REJECTED"):
            return WAIT, "%s: 이미 %s 로 기록됨, 다음 감시에서 다시 확인" % (why, o["state"])
        src = "" if o is not None else " (주문 읽기 실패: 마지막으로 읽은 행 %s 기준)" % ("있음" if seen else "없음")
        if (mem is not None and mem[0] == "UNKNOWN") or (seen is not None and self._cancel_unconfirmed(seen)):
            return HALT, "%s, 취소 상태 불명%s (자동 재취소 안 함, 수동 확인)" % (why, src)
        if seen is not None:
            unknown = seen.get("state") in ("SENDING", "UNKNOWN", "NOT_FOUND") or (
                seen.get("state") == "HALT" and not seen.get("ord_no"))
            deadline = self.unknown_deadline(seen) if unknown else self.cancel_deadline(seen)
            if deadline is not None and self.now() >= deadline:
                return HALT, "%s (경과 시간 초과)%s" % (why, src)
            if o is None:
                return WAIT, "%s, 주문 읽기 실패%s: 기한 전, 다음 감시에서 다시 (신규 주문 차단)" % (why, src)
        elif mem is None:
            return WAIT, "%s, 주문 읽기도 실패: 다음 감시에서 다시 (신규 주문 차단)" % why
        return WAIT, "%s: 다음 감시에서 다시" % why

    def _settle(self, oid, own_qty, increment_checks=True, _db_flags=None):
        o = self.s.order(oid)
        if not o:
            return DONE, 0, 0.0
        self._remember(o)
        pending_logs = []
        result = None
        with self._code_lock(o["code"]):
            o = self.s.order(oid)
            if not o:
                return DONE, 0, 0.0
            self._remember(o)
            st = o["state"]
            if st in ("BLOCKED", "REJECTED"):
                return DONE, 0, 0.0
            if st == "HALT" and (o["note"] or "").startswith(RECOVERY_CONFLICT):
                return HALT, o["note"][len(RECOVERY_CONFLICT):]
            if st == "DONE":
                self._cancel_resp.pop(oid, None)
                return DONE, int(o["filled_qty"] or 0), float(o["avg_px"] or 0)
            if oid in self._cancel_resp and self._persist_cancel_resp(oid):
                o = self.s.order(oid)
            now_dt = self.now()
            now_ts = now_dt.isoformat(timespec="seconds")
            checks = int(o["checks"] or 0) + (1 if increment_checks else 0)
            risk = self.cfg["risk"]
            unknown = st in ("SENDING", "UNKNOWN", "NOT_FOUND") or (st == "HALT" and not o["ord_no"])
            deadline = self.unknown_deadline(o) if unknown else self.cancel_deadline(o)
            db_failed = []     # 이 호출에서 DB 쓰기가 한 번 실패했으면 부수 기록은 건너뛴다 (busy timeout 누적 방지)

            def bookkeeping(fn, *a, **kw):
                if db_failed:
                    return None
                try:
                    return fn(*a, **kw)
                except sqlite3.Error as e:
                    db_failed.append(e)
                    db_fail_log_.error("[ORDER-DB-FAIL] #%s 주문 감시 기록 실패: %s: %s", oid, type(e).__name__, e)
                    return None

            upd = {"last_watch_at": now_ts}
            if increment_checks:
                upd["checks"] = checks
            if not o.get("watch_deadline_at") and deadline is not None:
                upd["watch_deadline_at"] = deadline.isoformat(timespec="seconds")
            # item 72: 감시 시작 기록은 부수 기록이다. DB 가 잠겨 실패해도 이 주기의 대조(키움 조회·HALT 판정)는 계속한다.
            # (기한은 submitted_at/cancel_at 으로 메모리에서 다시 계산하므로 기록 실패가 기한을 늦추지 않는다.)
            bookkeeping(self.s.update_order, oid, **upd)
            timed_out = deadline is not None and now_dt >= deadline
            limit = risk["unknown_order_grace_bars"]
            if not unknown:
                limit += risk["cancel_wait_bars"]

            def unresolved(reason, force_halt=False, query_err=False):
                if not query_err:
                    bookkeeping(self.s.update_order, oid, query_fail_count=0, query_fail_since=None)
                if force_halt or timed_out or checks >= limit:
                    cur = self.s.order(oid)
                    full_reason = reason if not timed_out else "%s (경과 시간 초과)" % reason
                    if unknown and not cur["ord_no"]:
                        bookkeeping(self.s.claim_halt, oid, full_reason, now_ts, set_order_state=True)
                    return HALT, full_reason
                return WAIT, reason

            ymd = (o["bar_day"] or o["created_at"][:10]).replace("-", "")
            # 재시작 뒤·이전 호출에서 취소 결과가 확정되지 않은 채 남았으면(전송 전 종료·응답 불명·기록 실패) 처음부터 불명.
            cancel_unknown = self._cancel_unconfirmed(o)
            restored_unknown = cancel_unknown and oid not in self._cancel_resp
            try:
                if unknown:
                    opens = self.c.open_orders()
                    hist = self.c.order_history(ymd)
                    mine = self.s.known_ord_nos()
                    cand, conflicts = self._unknown_candidates(o, ymd, opens, hist, mine)
                    foreign_opens = {_no(row["ord_no"]) for row in opens
                                     if row["code"] == o["code"] and _no(row["ord_no"]) not in mine}
                    # Any other order of this account on the managed symbol today (not ours, not a cancel of ours)
                    # breaks the operating rule that managed symbols are not shared, so ownership cannot be inferred.
                    foreign_hist = {_no(row["ord_no"]) for row in hist
                                    if row["code"] == o["code"] and _no(row["ord_no"]) not in mine
                                    and _no(row.get("orig")) not in mine}
                    # Unconfirmed open rows may represent an order missing from history.
                    # Wait for history if a single plausible open row is still propagating.
                    overlap = len(cand.keys() | foreign_opens | foreign_hist) > 1
                    if conflicts or overlap:
                        reason = "응답 불명 주문의 식별 정보 불일치·누락 또는 외부 주문 중복"
                        self.s.claim_halt(oid, RECOVERY_CONFLICT + reason, now_ts, set_order_state=True)
                        self.s.update_order(oid, query_fail_count=0, query_fail_since=None)
                        return HALT, reason
                    if cand and self.cfg["risk"].get("unknown_order_link", "halt") == "halt":
                        reason = ("응답 불명 주문 후보 1건(주문번호 %s): 자동 연결 꺼짐(risk.unknown_order_link=halt), "
                                  "수동 확인" % next(iter(cand.values())))
                        self.s.claim_halt(oid, RECOVERY_CONFLICT + reason, now_ts, set_order_state=True)
                        self.s.update_order(oid, query_fail_count=0, query_fail_since=None)
                        return HALT, reason
                    if len(cand) != 1:
                        fills = self.c.fills()
                        holding, _ = self.c.holdings().get(o["code"], (0, None))
                        unmatched = sum(f["code"] == o["code"] and _no(f["ord_no"]) not in mine for f in fills)
                        return unresolved("응답 불명 주문 후보 %d건, 미연결 체결 %d건, 보유 %d/DB %d주"
                                          % (len(cand), unmatched, holding, own_qty),
                                          force_halt=holding != own_qty or unmatched > 0 or not o["submitted_at"])
                    ord_no = next(iter(cand.values()))
                    dl_iso = self._total_budget_deadline_iso(o, now_dt)
                    self.s.update_order(oid, state="ACCEPTED", ord_no=ord_no, watch_deadline_at=dl_iso,
                                        note="응답 불명 -> 조회로 주문번호 확인",
                                        query_fail_count=0, query_fail_since=None)
                    pending_logs.append(("warning", "[ORDER-FOUND] #%s 주문번호 %s" % (oid, ord_no)))
                    o = self.s.order(oid)
                    deadline = self.cancel_deadline(o)
                    timed_out = deadline is not None and now_dt >= deadline

                if o["state"] == "ACCEPTED":
                    dl_iso = self._total_budget_deadline_iso(o, now_dt)
                    if db_failed:
                        # 이 호출의 감시 시작 기록이 이미 DB 잠금으로 실패: 취소 의도 기록도 busy timeout 만큼 기다린 뒤
                        # 실패할 것이므로 시도하지 않는다. 취소는 보류, 기한이 지났으면 HALT.
                        raise _EarlyResult(unresolved("DB 쓰기 실패 중이라 취소 보류 (주문번호 %s)" % o["ord_no"],
                                                      query_err=True))
                    try:
                        claimed = self.s.claim_cancel(oid, now_ts, dl_iso)
                    except sqlite3.Error as e:
                        # 취소 의도를 기록하지 못하면 취소를 보내지 않는다 (기록 없는 취소는 재시작 뒤 추적 불가).
                        db_fail_log_.error("[ORDER-DB-FAIL] #%s 취소 의도 기록 실패, 취소 보류: %s: %s",
                                           oid, type(e).__name__, e)
                        db_failed.append(e)
                        raise _EarlyResult(unresolved("취소 의도 DB 기록 실패로 취소 보류 (주문번호 %s, %s)" % (
                            o["ord_no"], type(e).__name__), query_err=True))
                    if claimed:
                        pending_logs.append(("info", "[CANCEL-SEND] #%s %s 주문번호 %s 시각=%s 제출=%s" % (
                            oid, o["code"], o["ord_no"], now_ts, o["submitted_at"])))
                        try:
                            self.c.cancel(o["code"], o["ord_no"])
                            resp = ("OK", None)
                        except OrderUnknown as e:
                            resp = ("UNKNOWN", _join(o["note"], str(e)))
                        except OrderRejected as e:
                            resp = ("REJECTED", _join(o["note"], str(e)))
                        # 응답을 먼저 메모리에 둔다: DB 기록이 실패해도(잠금) 이 호출과 다음 호출이 응답을 안다.
                        # 기록 전 프로세스가 죽으면 claim_cancel 의 cancel_pending=1 이 남아 재시작 뒤 '불명'으로 본다.
                        self._cancel_resp[oid] = resp
                        cancel_unknown = resp[0] == "UNKNOWN"
                        restored_unknown = False
                        if not self._persist_cancel_resp(oid):
                            db_failed.append("cancel-record")
                    o = self.s.order(oid)
                    deadline = self.cancel_deadline(o)
                    timed_out = deadline is not None and now_dt >= deadline

                no = _no(o["ord_no"])
                opens = self.c.open_orders()
                if any(_no(r["ord_no"]) == no for r in opens):
                    if restored_unknown:
                        msg = "취소 결과 미기록(전송 전 종료·응답 불명·기록 실패) 후 미체결 잔존 (주문번호 %s)" % o["ord_no"]
                    elif cancel_unknown:
                        msg = "취소 응답 불명 후 미체결 잔존 (주문번호 %s)" % o["ord_no"]
                    else:
                        msg = "취소 확인 대기 (주문번호 %s)" % o["ord_no"]
                    result = unresolved(msg, force_halt=cancel_unknown)
                else:
                    fills = [f for f in self.c.fills() if _no(f["ord_no"]) == no]
                    if any(f["code"] != o["code"] or not f["qty"] or not isfinite(f["price"]) or f["price"] <= 0
                           for f in fills):
                        result = unresolved("유효하지 않은 체결 내역", force_halt=True)
                    else:
                        qty = sum(f["qty"] for f in fills)
                        amt = sum(f["qty"] * f["price"] for f in fills)
                        hist = [h for h in self.c.order_history(ymd) if _no(h["ord_no"]) == no]
                        if not hist:
                            result = unresolved("주문이력(kt00007)에 일치하는 주문 없음", force_halt=cancel_unknown)
                        elif any(h["code"] != o["code"] or h["side"] != o["side"] or h["qty"] != o["qty"]
                                 or h["remain"] != 0 or h["filled"] != qty for h in hist):
                            result = unresolved("주문이력 잔량·체결수량 대조 대기 (ka10076 %s주)" % qty,
                                                force_halt=cancel_unknown)
                        elif qty > o["qty"]:
                            result = unresolved("주문 수량을 초과한 체결 내역", force_halt=True)
                        else:
                            holding, _ = self.c.holdings().get(o["code"], (0, None))
                            expected = own_qty + (qty if o["side"] == "B" else -qty)
                            if holding != expected:
                                result = unresolved("체결 반영 후 예상 보유 %d주 / 키움 보유 %d주" % (expected, holding),
                                                    force_halt=cancel_unknown)
                            else:
                                avg = amt / qty if qty else 0.0
                                try:
                                    self.s.mark_done(oid, qty, avg, now_ts)
                                except sqlite3.Error as e:
                                    # 정리는 확인됐지만 기록하지 못함: 원장 반영 없이 다음 감시에서 다시 확인·기록한다.
                                    db_fail_log_.error("[ORDER-DB-FAIL] #%s 정리(DONE) 기록 실패: %s: %s",
                                                       oid, type(e).__name__, e)
                                    db_failed.append(e)
                                    result = (WAIT, "정리 확인(%s주) 뒤 DB 기록 실패, 다음 감시에서 다시 기록" % qty)
                                else:
                                    self._cancel_resp.pop(oid, None)
                                    if 0 < qty < o["qty"]:
                                        pending_logs.append(("warning", "[PARTIAL] #%s %s %s/%s주 체결 @%.2f" % (
                                            oid, o["code"], qty, o["qty"], avg)))
                                    result = (DONE, qty, avg)
            except KiwoomError as e:
                cur = self.s.order(oid)
                fail_count = int(cur.get("query_fail_count") or 0) + 1
                fail_since = cur.get("query_fail_since") or now_ts
                bookkeeping(self.s.update_order, oid, query_fail_count=fail_count, query_fail_since=fail_since)
                result = unresolved("주문 대조 조회 실패: %s" % e, force_halt=cancel_unknown, query_err=True)
            except _EarlyResult as er:
                result = er.result
        if db_failed and _db_flags is not None:
            e0 = db_failed[0]
            _db_flags.append(e0 if isinstance(e0, str) else type(e0).__name__)
        for lc in pending_logs:
            self.log(*lc)
        return result

    # ---------- 시작 시 대조 ----------
    def startup_check(self, code, own_qty, linked_oid):
        """-> 사유('' 이면 정상). 미체결이 이 프로그램 것인지, 보유수량이 DB와 같은지."""
        with self._code_lock(code):
            db_open = [o for o in self.s.open_orders(code) if o["id"] != linked_oid]
            if db_open:
                return "DB에 엔진과 연결되지 않은 미정리 주문 #%s (수동 확인 필요)" % db_open[0]["id"]
            opens = [o for o in self.c.open_orders() if o["code"] == code]
            mine = self.s.known_ord_nos()
            foreign = [o for o in opens if _no(o["ord_no"]) not in mine]
            linked = self.s.order(linked_oid) if linked_oid is not None else None
            recovering = linked and linked["submitted_at"] and not linked["ord_no"]
            if foreign and not recovering:
                return "CONFLICT:이 프로그램 것이 아닌 미체결 %d건" % len(foreign)
            if linked_oid is None:
                rq, _ = self.c.holdings().get(code, (0, 0))
                if rq != own_qty:
                    return "CONFLICT:계좌 보유 %s주 != DB %s주" % (rq, own_qty)
            return ""


def kst_now_factory(tz):
    return lambda: datetime.now(tz)
