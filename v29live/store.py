"""상태 DB(sqlite). 엔진 상태, 주문 기록장, 이벤트, 설정 변경 기록, 텔레그램 대기 입력, 알림 아웃박스."""
import json
import re
import sqlite3
import threading
import time
from contextlib import closing

SCHEMA = """
create table if not exists engine_state (code text primary key, state text not null, updated_at text);
create table if not exists orders (
  id integer primary key, code text, side text, qty integer, price real, state text, ord_no text,
  created_at text, submitted_at text, bar_day text, bar_m integer, filled_qty integer default 0, avg_px real, note text,
  checks integer default 0, mode text, cancel_at text, last_watch_at text, watch_deadline_at text,
  settled_at text, applied_at text, query_fail_since text, query_fail_count integer default 0,
  cancel_pending integer default 0);
create table if not exists events (id integer primary key, at text, code text, kind text, msg text);
create table if not exists settings_log (id integer primary key, at text, code text, field text, old text,
  new text, source text, ref text, state text);
create table if not exists kv (key text primary key, value text);
create table if not exists tg_wait (chat text, user text, code text, field text, expires real,
  primary key (chat, user));
create table if not exists tg_confirm (nonce text primary key, chat text, user text, code text, field text,
  old text, new text, expires real, state text);
create table if not exists pending_settings (code text, field text, value text, at text, ref text,
  primary key (code, field));
create table if not exists alerts (
  id integer primary key, created_at text not null, code text, level text not null, dedup_key text,
  msg text not null, status text not null default 'PENDING', attempts integer not null default 0,
  last_attempt_at text, next_retry_at text, delivered_at text, message_id text, last_error text,
  fallback_sent_at text, fallback_status text, critical integer not null default 0,
  keyboard integer not null default 0);
"""
OPEN_STATES = ("SENDING", "ACCEPTED", "UNKNOWN", "CANCELING", "HALT")
ORDER_MIGRATIONS = (
    ("submitted_at", "text"),
    ("cancel_at", "text"),
    ("last_watch_at", "text"),
    ("watch_deadline_at", "text"),
    ("settled_at", "text"),
    ("applied_at", "text"),
    ("query_fail_since", "text"),
    ("query_fail_count", "integer default 0"),
    # item 71: 1 = 취소 의도를 기록했고 취소 결과(정상·거부)는 아직 기록되지 않음.
    # 전송 전 종료·응답 불명·결과 기록 실패를 모두 '취소 상태 불명'으로 남겨 재시작 뒤에도 즉시 HALT 한다.
    ("cancel_pending", "integer default 0"),
)
ALERT_MIGRATIONS = (
    ("critical", "integer not null default 0"),
    ("keyboard", "integer not null default 0"),
)


_WRITE_VERBS = ("insert", "update", "delete", "replace", "begin", "commit", "create", "alter", "drop")
_READ_VERBS = ("select", "pragma", "with")


class DbHealth:
    """item 72: 이 프로세스의 SQLite 읽기·쓰기 실패를 기록한다 (DB 를 거치지 않는 메모리 상태).

    매매 프로세스는 heartbeat 파일(DB 아님)에 이 값을 실어 보내고, 외부 감시견은 그것으로 'DB 쓰기 불가 지속'을
    경보한다. WAL 에서는 다른 프로세스의 쓰기 잠금이 읽기를 막지 않으므로, 감시견의 읽기 전용 조회만으로는
    쓰기 잠금을 볼 수 없다.
    """

    def __init__(self, clock=None):
        self._clock = clock or time.time
        self._lock = threading.Lock()
        self._s = {
            "write_fail_since": None, "write_fail_count": 0,
            "read_fail_since": None, "read_fail_count": 0,
            "probe_fail_since": None, "probe_fail_count": 0,
            "last_error": None, "last_error_at": None, "last_write_ok_at": None,
            # item 73: 종류별 마지막 실패 시각과 마지막 잠금 확인 성공 시각. 감시견은 'since 이후 한 번도 성공하지 않음'만이
            # 아니라 '지금도 실패하고 있음'(마지막 실패가 최근)을 함께 보고 경보한다. 실패 한 번 뒤 그 종류의 시도가
            # 없는 경우(장외·idle)를 30초 뒤 DB_UNAVAILABLE 로 오탐하지 않게.
            "write_last_fail_at": None, "read_last_fail_at": None, "probe_last_fail_at": None,
            "last_probe_ok_at": None, "last_read_ok_at": None,
            # item 73 교차 검증: 읽기 실패가 난 표 {표: 처음 실패 시각}. 한 표(예: orders)만 손상되고 다른 표(kv)는 읽히는
            # 경우, 다른 표의 읽기 성공이 그 표의 실패 기록을 지우지 않게 한다. 표를 알 수 없는 읽기(pragma 등)의 실패는
            # '*' 로 두고, 어떤 읽기든 성공하면 지운다(이전 동작).
            "read_fail_tables": {},
        }

    def _now(self):
        try:
            return float(self._clock())
        except Exception:
            return time.time()

    def record(self, kind, error=None, tables=None):
        """kind: 'write' / 'read' / 'probe'. error 가 None 이면 성공.

        'probe' 는 Store.probe_write 의 쓰기 잠금 확인이다. 그 성공은 probe 실패만 지운다: 잠금은 잡히지만 실제 쓰기가
        다른 이유(디스크·I/O)로 실패하는 경우를 가리지 않게 write 실패는 실제 쓰기 성공만 지운다.
        실제 쓰기 성공은 잠금도 잡혔다는 뜻이므로 probe 실패도 지운다."""
        now = self._now()
        with self._lock:
            s = self._s
            if error is None:
                if kind == "write":
                    s["write_fail_since"] = None
                    s["write_fail_count"] = 0
                    s["probe_fail_since"] = None
                    s["probe_fail_count"] = 0
                    s["last_write_ok_at"] = now
                elif kind == "probe":
                    s["probe_fail_since"] = None
                    s["probe_fail_count"] = 0
                    s["last_probe_ok_at"] = now
                else:
                    failing = s["read_fail_tables"]
                    failing.pop("*", None)
                    for t in tables or ():
                        failing.pop(t, None)
                    if failing:
                        # 다른 표의 읽기 실패가 남아 있다: 그 표를 다시 읽어 성공할 때까지 실패로 둔다.
                        s["read_fail_since"] = min(failing.values())
                    else:
                        s["read_fail_since"] = None
                        s["read_fail_count"] = 0
                    s["last_read_ok_at"] = now
                return
            key = kind if kind in ("write", "probe") else "read"
            if key == "read":
                for t in (tables or ("*",)):
                    s["read_fail_tables"].setdefault(t, now)
            if s[key + "_fail_since"] is None:
                s[key + "_fail_since"] = now
            s[key + "_fail_count"] += 1
            s[key + "_last_fail_at"] = now
            s["last_error"] = "%s: %s" % (type(error).__name__, error)
            s["last_error_at"] = now

    def snapshot(self):
        with self._lock:
            d = dict(self._s)
            d["read_fail_tables"] = dict(self._s["read_fail_tables"])
            return d


def _verb(sql):
    head = sql.lstrip()[:16].lower()
    for v in _WRITE_VERBS:
        if head.startswith(v):
            return "write"
    for v in _READ_VERBS:
        if head.startswith(v):
            return "read"
    return None     # rollback·savepoint·release: 성공해도 회복으로 보지 않는다


_TABLE_RE = re.compile(r"\b(?:from|join)\s+([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)


def _read_tables(sql):
    """읽기 SQL 이 읽는 표 이름 (from/join 뒤). 없으면 () -> 표를 모르는 읽기."""
    return tuple(sorted({m.lower() for m in _TABLE_RE.findall(sql)}))


class _TrackedConnection:
    """sqlite3.Connection 대리 객체: execute/executescript 의 성공·실패를 DbHealth 에 남긴다. 나머지는 그대로 넘긴다."""

    def __init__(self, con, health):
        object.__setattr__(self, "_con", con)
        object.__setattr__(self, "_health", health)

    def execute(self, sql, *args):
        kind = _verb(sql)
        tables = _read_tables(sql) if kind == "read" else None
        try:
            cur = self._con.execute(sql, *args)
        except sqlite3.Error as e:
            self._health.record(kind or "write", e, tables=tables)
            raise
        if kind is not None:
            self._health.record(kind, tables=tables)
        return cur

    def executescript(self, script):
        try:
            cur = self._con.executescript(script)
        except sqlite3.Error as e:
            self._health.record("write", e)
            raise
        return cur

    def __getattr__(self, name):
        return getattr(self._con, name)

    def __setattr__(self, name, value):
        setattr(self._con, name, value)


class Store:
    def __init__(self, path, synchronous="FULL", clock=None):
        if synchronous not in ("FULL", "NORMAL"):
            raise ValueError("synchronous 는 FULL/NORMAL")
        self._lock = threading.RLock()
        self._tx_depth = 0
        self.health = DbHealth(clock)
        self.con = _TrackedConnection(
            sqlite3.connect(path, isolation_level=None, timeout=self.BUSY_TIMEOUT_MS / 1000.0,
                            check_same_thread=False), self.health)
        self.con.execute("pragma journal_mode=wal")
        self.con.execute("pragma synchronous=" + synchronous)
        self.con.executescript(SCHEMA)
        columns = {row[1] for row in self.con.execute("pragma table_info(orders)")}
        for col, col_type in ORDER_MIGRATIONS:
            if col not in columns:
                self.con.execute("alter table orders add column %s %s" % (col, col_type))
        alert_columns = {row[1] for row in self.con.execute("pragma table_info(alerts)")}
        for col, col_type in ALERT_MIGRATIONS:
            if col not in alert_columns:
                self.con.execute("alter table alerts add column %s %s" % (col, col_type))

    def close(self):
        with self._lock:
            self.con.close()

    BUSY_TIMEOUT_MS = 10000
    PROBE_TIMEOUT_MS = 200

    def probe_write(self, lock_wait_s=0.5):
        """item 72 (2단계): 쓰기 잠금을 잡을 수 있는지 짧게 확인한다 (BEGIN IMMEDIATE -> ROLLBACK, 데이터 변경 없음).

        매매 프로세스는 쓰기를 시도해야만 DbHealth 에 쓰기 실패가 남는다. 미정리 주문이 없거나 장외라 쓰기가 없는 동안에도
        다른 프로세스의 긴 쓰기 잠금을 heartbeat 로 알리기 위해 heartbeat 스레드가 부른다. 결과는 DbHealth 에 남는다
        ('probe' 종류). Store 잠금을 lock_wait_s 안에 못 잡거나 트랜잭션 중이면 건너뛴다(None).
        busy timeout 을 PROBE_TIMEOUT_MS 로 줄여 heartbeat 를 붙잡지 않고, 끝나면 되돌린다.
        """
        if not self._lock.acquire(timeout=lock_wait_s):
            return None
        try:
            if self._tx_depth:
                return None
            raw = self.con._con      # 추적 대리 객체를 거치지 않는다: 결과는 'probe' 로만 남긴다
            raw.execute("pragma busy_timeout=%d" % self.PROBE_TIMEOUT_MS)
            try:
                raw.execute("begin immediate")
            except sqlite3.Error as e:
                self.health.record("probe", e)
                return False
            else:
                raw.execute("rollback")
                self.health.record("probe")
                return True
            finally:
                raw.execute("pragma busy_timeout=%d" % self.BUSY_TIMEOUT_MS)
        except sqlite3.Error as e:
            self.health.record("probe", e)
            return False
        finally:
            self._lock.release()

    WRITE_CHECK_KEY = "db_write_check"

    def write_check(self, at_iso, lock_wait_s=0.5):
        """item 73: 실패한 쓰기 뒤 '실제 쓰기 성공'을 확인한다. kv 의 db_write_check 한 행만 바꾼다 (주문·원장·HALT 무관).

        잠금 확인(probe_write)만으로는 디스크·권한·I/O 로 쓰기가 실패하는 경우를 가리지 못하므로, DbHealth 의 write 실패는
        실제 쓰기 성공으로만 지운다. 쓰기가 없는 동안(장외·idle) 실패 기록이 남아 경보가 풀리지 않는 일을 막으려고
        heartbeat 스레드가 write 실패가 남아 있을 때만 부른다. busy timeout 은 PROBE_TIMEOUT_MS 로 짧게.
        -> True(성공) / False(실패) / None(건너뜀: Store 잠금·트랜잭션 중)."""
        if not self._lock.acquire(timeout=lock_wait_s):
            return None
        try:
            if self._tx_depth:
                return None
            raw = self.con._con
            raw.execute("pragma busy_timeout=%d" % self.PROBE_TIMEOUT_MS)
            try:
                self.con.execute("insert into kv(key,value) values(?,?) on conflict(key) do update set "
                                 "value=excluded.value", (self.WRITE_CHECK_KEY, json.dumps(at_iso)))
                return True
            except sqlite3.Error:
                return False         # _TrackedConnection 이 write 실패로 남겼다
            finally:
                raw.execute("pragma busy_timeout=%d" % self.BUSY_TIMEOUT_MS)
        except sqlite3.Error as e:
            self.health.record("write", e)
            return False
        finally:
            self._lock.release()

    # kv
    def get(self, key, default=None):
        with self._lock:
            r = self.con.execute("select value from kv where key=?", (key,)).fetchone()
            return json.loads(r[0]) if r else default

    def put(self, key, value):
        with self._lock:
            self.con.execute("insert into kv(key,value) values(?,?) on conflict(key) do update set value=excluded.value",
                             (key, json.dumps(value, ensure_ascii=False)))

    # engine
    def load_state(self, code):
        with self._lock:
            r = self.con.execute("select state from engine_state where code=?", (code,)).fetchone()
            return r[0] if r else None

    def save_state(self, code, text, at):
        with self._lock:
            self.con.execute("insert into engine_state(code,state,updated_at) values(?,?,?) on conflict(code) do update"
                             " set state=excluded.state, updated_at=excluded.updated_at", (code, text, at))

    # orders
    def new_order(self, code, side, qty, price, state, at, day, m, mode, note=""):
        with self._lock:
            return self.con.execute(
                "insert into orders(code,side,qty,price,state,created_at,bar_day,bar_m,mode,note) values(?,?,?,?,?,?,?,?,?,?)",
                (code, side, qty, price, state, at, day, m, mode, note)).lastrowid

    def mark_submitting(self, oid, at):
        with self._lock:
            cursor = self.con.execute(
                "update orders set submitted_at=? where id=? and state='SENDING' and submitted_at is null",
                (at, oid))
            return cursor.rowcount == 1

    def finish_sending(self, oid, state, ord_no=None, note=None, watch_deadline_at=None):
        """Atomically transition SENDING -> ACCEPTED/REJECTED/UNKNOWN if still SENDING."""
        with self.tx():
            cursor = self.con.execute(
                "update orders set state=?, ord_no=coalesce(?, ord_no), note=coalesce(?, note), "
                "watch_deadline_at=coalesce(?, watch_deadline_at) "
                "where id=? and state='SENDING'",
                (state, ord_no, note, watch_deadline_at, oid))
            return cursor.rowcount == 1

    def claim_cancel(self, oid, at, deadline_at=None):
        """Atomically transition ACCEPTED -> CANCELING with cancel_at persisted before cancel POST."""
        with self.tx():
            cursor = self.con.execute(
                "update orders set state='CANCELING', cancel_at=?, cancel_pending=1, "
                "watch_deadline_at=coalesce(?, watch_deadline_at), last_watch_at=? "
                "where id=? and state='ACCEPTED' and cancel_at is null",
                (at, deadline_at, at, oid))
            return cursor.rowcount == 1

    def record_cancel_response(self, oid, outcome, note=None):
        """취소 응답을 기록한다. outcome: OK/REJECTED(결과 확정 -> cancel_pending=0) / UNKNOWN(불명 유지)."""
        if outcome not in ("OK", "REJECTED", "UNKNOWN"):
            raise ValueError(outcome)
        pending = 1 if outcome == "UNKNOWN" else 0
        with self.tx():
            cursor = self.con.execute(
                "update orders set cancel_pending=?, note=coalesce(?, note) where id=? and cancel_at is not null",
                (pending, note, oid))
            return cursor.rowcount == 1

    def mark_done(self, oid, filled_qty, avg_px, settled_at):
        """Atomically finalize an open order as DONE."""
        with self.tx():
            cursor = self.con.execute(
                "update orders set state='DONE', filled_qty=?, avg_px=?, settled_at=?, "
                "last_watch_at=?, query_fail_since=null, query_fail_count=0, cancel_pending=0 "
                "where id=? and state in ('SENDING','ACCEPTED','UNKNOWN','CANCELING','HALT')",
                (filled_qty, avg_px, settled_at, settled_at, oid))
            return cursor.rowcount == 1

    def mark_applied(self, oid, at):
        """Atomically record that a DONE order's result was applied to the engine ledger."""
        with self.tx():
            cursor = self.con.execute(
                "update orders set applied_at=? where id=? and state='DONE' and applied_at is null",
                (at, oid))
            return cursor.rowcount == 1

    def claim_halt(self, oid, note, at, set_order_state=True):
        """Atomically update order note/state on HALT without re-opening finalized orders."""
        with self.tx():
            if set_order_state:
                cursor = self.con.execute(
                    "update orders set state='HALT', note=?, last_watch_at=? "
                    "where id=? and state in ('SENDING','ACCEPTED','UNKNOWN','CANCELING','HALT')",
                    (note, at, oid))
            else:
                cursor = self.con.execute(
                    "update orders set note=?, last_watch_at=? "
                    "where id=? and state in ('SENDING','ACCEPTED','UNKNOWN','CANCELING','HALT')",
                    (note, at, oid))
            return cursor.rowcount == 1

    def update_order(self, oid, **kw):
        keys = sorted(kw)
        with self._lock:
            self.con.execute("update orders set %s where id=?" % ",".join("%s=?" % k for k in keys),
                             [kw[k] for k in keys] + [oid])

    def order(self, oid):
        with self._lock:
            self.con.row_factory = sqlite3.Row
            try:
                r = self.con.execute("select * from orders where id=?", (oid,)).fetchone()
            finally:
                self.con.row_factory = None
            return dict(r) if r else None

    def open_orders(self, code=None):
        with self._lock:
            q = "select id from orders where state in (%s)" % ",".join("?" * len(OPEN_STATES))
            args = list(OPEN_STATES)
            if code:
                q += " and code=?"
                args.append(code)
            return [self.order(r[0]) for r in self.con.execute(q + " order by id", args).fetchall()]

    def unapplied_orders(self, code=None):
        with self._lock:
            q = "select id from orders where state='DONE' and settled_at is not null and applied_at is null"
            args = []
            if code:
                q += " and code=?"
                args.append(code)
            return [self.order(r[0]) for r in self.con.execute(q + " order by id", args).fetchall()]

    def known_ord_nos(self):
        with self._lock:
            return {str(r[0]).lstrip("0") for r in self.con.execute("select ord_no from orders where ord_no is not null")}

    # alerts outbox
    def add_alert(self, at, code, level, msg, dedup_key=None, critical=False, keyboard=False):
        with self._lock:
            return self.con.execute(
                "insert into alerts(created_at,code,level,dedup_key,msg,status,critical,keyboard) "
                "values(?,?,?,?,?,'PENDING',?,?)",
                (at, code, level, dedup_key, msg, int(bool(critical)), int(bool(keyboard)))).lastrowid

    def get_alert(self, aid):
        with self._lock:
            self.con.row_factory = sqlite3.Row
            try:
                r = self.con.execute("select * from alerts where id=?", (aid,)).fetchone()
            finally:
                self.con.row_factory = None
            return dict(r) if r else None

    def update_alert(self, aid, **kw):
        keys = sorted(kw)
        with self._lock:
            self.con.execute("update alerts set %s where id=?" % ",".join("%s=?" % k for k in keys),
                             [kw[k] for k in keys] + [aid])

    def pending_alerts(self, now_iso, limit=20):
        with self._lock:
            rows = self.con.execute(
                "select id from alerts where status in ('PENDING','FAILED') "
                "and (next_retry_at is null or next_retry_at <= ?) order by id limit ?",
                (now_iso, limit)).fetchall()
            return [self.get_alert(r[0]) for r in rows]

    def recent_alerts(self, limit=50):
        with self._lock:
            rows = self.con.execute("select id from alerts order by id desc limit ?", (limit,)).fetchall()
            return [self.get_alert(r[0]) for r in rows]

    # events / settings
    def event(self, at, code, kind, msg):
        with self._lock:
            self.con.execute("insert into events(at,code,kind,msg) values(?,?,?,?)", (at, code, kind, msg))

    def log_setting(self, at, code, field, old, new, source, ref, state):
        with self._lock:
            return self.con.execute(
                "insert into settings_log(at,code,field,old,new,source,ref,state) values(?,?,?,?,?,?,?,?)",
                (at, code, field, str(old), str(new), source, ref, state)).lastrowid

    def queue_setting(self, code, field, value, at, ref):
        with self._lock:
            self.con.execute("insert into pending_settings(code,field,value,at,ref) values(?,?,?,?,?) on conflict(code,field)"
                             " do update set value=excluded.value, at=excluded.at, ref=excluded.ref",
                             (code, field, json.dumps(value), at, ref))

    def take_settings(self, code):
        with self._lock:
            rows = self.con.execute("select field, value, ref from pending_settings where code=?", (code,)).fetchall()
            return {f: (json.loads(v), ref) for f, v, ref in rows}

    def clear_settings(self, code):
        with self._lock:
            self.con.execute("delete from pending_settings where code=?", (code,))

    def tx(self):
        return _Tx(self)


class _Tx:
    def __init__(self, store):
        self.store = store
        self.con = store.con
        self.lock = store._lock
        self._sp = None

    def __enter__(self):
        self.lock.acquire()
        try:
            if self.store._tx_depth == 0:
                self.con.execute("begin immediate")
            else:
                self._sp = "sp_%d" % self.store._tx_depth
                self.con.execute("savepoint " + self._sp)
            self.store._tx_depth += 1
        except BaseException:
            self.lock.release()
            raise
        return self.con

    def __exit__(self, et, ev, tb):
        try:
            self.store._tx_depth -= 1
            if self.store._tx_depth == 0:
                self.con.execute("commit" if et is None else "rollback")
            elif self._sp is not None:
                if et is None:
                    self.con.execute("release savepoint " + self._sp)
                else:
                    self.con.execute("rollback to savepoint " + self._sp)
                    self.con.execute("release savepoint " + self._sp)
        finally:
            self.lock.release()
        return False


__all__ = ["Store", "DbHealth", "closing", "OPEN_STATES"]
