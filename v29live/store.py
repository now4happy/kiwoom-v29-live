"""상태 DB(sqlite). 엔진 상태, 주문 기록장, 이벤트, 설정 변경 기록, 텔레그램 대기 입력."""
import json
import sqlite3
from contextlib import closing

SCHEMA = """
create table if not exists engine_state (code text primary key, state text not null, updated_at text);
create table if not exists orders (
  id integer primary key, code text, side text, qty integer, price real, state text, ord_no text,
  created_at text, submitted_at text, bar_day text, bar_m integer, filled_qty integer default 0, avg_px real, note text,
  checks integer default 0, mode text, cancel_at text);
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
"""
OPEN_STATES = ("SENDING", "ACCEPTED", "UNKNOWN", "CANCELING", "HALT")


class Store:
    def __init__(self, path, synchronous="FULL"):
        if synchronous not in ("FULL", "NORMAL"):
            raise ValueError("synchronous 는 FULL/NORMAL")
        self.con = sqlite3.connect(path, isolation_level=None, timeout=10.0)
        self.con.execute("pragma journal_mode=wal")
        self.con.execute("pragma synchronous=" + synchronous)
        self.con.executescript(SCHEMA)
        columns = {row[1] for row in self.con.execute("pragma table_info(orders)")}
        if "submitted_at" not in columns:
            self.con.execute("alter table orders add column submitted_at text")
        if "cancel_at" not in columns:
            self.con.execute("alter table orders add column cancel_at text")

    def close(self):
        self.con.close()

    # kv
    def get(self, key, default=None):
        r = self.con.execute("select value from kv where key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else default

    def put(self, key, value):
        self.con.execute("insert into kv(key,value) values(?,?) on conflict(key) do update set value=excluded.value",
                         (key, json.dumps(value, ensure_ascii=False)))

    # engine
    def load_state(self, code):
        r = self.con.execute("select state from engine_state where code=?", (code,)).fetchone()
        return r[0] if r else None

    def save_state(self, code, text, at):
        self.con.execute("insert into engine_state(code,state,updated_at) values(?,?,?) on conflict(code) do update"
                         " set state=excluded.state, updated_at=excluded.updated_at", (code, text, at))

    # orders
    def new_order(self, code, side, qty, price, state, at, day, m, mode, note=""):
        return self.con.execute(
            "insert into orders(code,side,qty,price,state,created_at,bar_day,bar_m,mode,note) values(?,?,?,?,?,?,?,?,?,?)",
            (code, side, qty, price, state, at, day, m, mode, note)).lastrowid

    def mark_submitting(self, oid, at):
        cursor = self.con.execute(
            "update orders set submitted_at=? where id=? and state='SENDING' and submitted_at is null",
            (at, oid))
        return cursor.rowcount == 1

    def update_order(self, oid, **kw):
        keys = sorted(kw)
        self.con.execute("update orders set %s where id=?" % ",".join("%s=?" % k for k in keys),
                         [kw[k] for k in keys] + [oid])

    def order(self, oid):
        self.con.row_factory = sqlite3.Row
        try:
            r = self.con.execute("select * from orders where id=?", (oid,)).fetchone()
        finally:
            self.con.row_factory = None
        return dict(r) if r else None

    def open_orders(self, code=None):
        q = "select id from orders where state in (%s)" % ",".join("?" * len(OPEN_STATES))
        args = list(OPEN_STATES)
        if code:
            q += " and code=?"
            args.append(code)
        return [self.order(r[0]) for r in self.con.execute(q + " order by id", args).fetchall()]

    def known_ord_nos(self):
        return {str(r[0]).lstrip("0") for r in self.con.execute("select ord_no from orders where ord_no is not null")}

    # events / settings
    def event(self, at, code, kind, msg):
        self.con.execute("insert into events(at,code,kind,msg) values(?,?,?,?)", (at, code, kind, msg))

    def log_setting(self, at, code, field, old, new, source, ref, state):
        return self.con.execute(
            "insert into settings_log(at,code,field,old,new,source,ref,state) values(?,?,?,?,?,?,?,?)",
            (at, code, field, str(old), str(new), source, ref, state)).lastrowid

    def queue_setting(self, code, field, value, at, ref):
        self.con.execute("insert into pending_settings(code,field,value,at,ref) values(?,?,?,?,?) on conflict(code,field)"
                         " do update set value=excluded.value, at=excluded.at, ref=excluded.ref",
                         (code, field, json.dumps(value), at, ref))

    def take_settings(self, code):
        rows = self.con.execute("select field, value, ref from pending_settings where code=?", (code,)).fetchall()
        return {f: (json.loads(v), ref) for f, v, ref in rows}

    def clear_settings(self, code):
        self.con.execute("delete from pending_settings where code=?", (code,))

    def tx(self):
        return _Tx(self.con)


class _Tx:
    def __init__(self, con):
        self.con = con

    def __enter__(self):
        self.con.execute("begin immediate")
        return self.con

    def __exit__(self, et, ev, tb):
        self.con.execute("commit" if et is None else "rollback")
        return False


__all__ = ["Store", "closing", "OPEN_STATES"]
