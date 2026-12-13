"""이전 버전 DB 의 미정리 주문 확인 (item 72, 읽기 전용).

item 71 이전 버전에서 이미 CANCELING 이던 행은 새 코드가 처음 열 때 `cancel_pending` 열이 기본값 0 으로 붙는다.
0 은 "취소 결과(정상·거부)가 기록됨"과 구별되지 않으므로, 새 코드는 이런 행을 '취소 상태 불명'으로 보지 않고
보통의 취소 확인 대기로 다룬다(기한에 HALT). 그래서 즉시 경보를 전제하면 안 되고, 배포 전에 사람이 대조한다.

이 도구는 DB 를 고치지 않는다.
- copy:   서비스 정지 상태의 원본에서 작업 사본을 만든다 (sqlite 백업 API, 원본은 immutable 읽기 전용으로 열어
          원본 옆에 -wal/-shm 도 만들지 않는다. 원본 옆에 -wal/-shm 이 있으면 거부).
- report: 작업 사본을 immutable 읽기 전용으로 열어 미정리 주문·HALT·미반영 체결을 보여 준다.
          `-wal`/`-shm` 이 옆에 있으면(=실행 중이거나 깨끗이 닫히지 않은 원본일 수 있음) 거부한다.

    python3 -X utf8 -m v29live.legacy_check copy --src <원본.db> --dst <작업사본.db>
    python3 -X utf8 -m v29live.legacy_check report --db <작업사본.db> [--json]

종료 코드(report): 0 = 미정리 주문 없음, 1 = 사람이 계좌와 대조할 행 있음, 2 = 열 수 없음/거부.
"""
import argparse
import json
import os
import sqlite3
import sys

OPEN_STATES = ("SENDING", "ACCEPTED", "UNKNOWN", "CANCELING", "HALT")

CLASS_LEGACY = "LEGACY_NO_COLUMN"          # cancel_pending 열이 없는 이전 버전 DB 의 CANCELING
CLASS_ZERO = "CANCELING_PENDING_0"          # 열은 있고 0: 취소 결과 기록됨 또는 이전 버전에서 넘어온 행 (구분 불가)
CLASS_UNCONFIRMED = "CANCEL_UNCONFIRMED"    # 1: 취소 의도 뒤 결과 미기록 (전송 전 종료·응답 불명·기록 실패)
CLASS_OPEN = "OPEN"                         # CANCELING 이 아닌 미정리 주문


class RefuseError(Exception):
    pass


def _uri(path, immutable):
    p = os.path.abspath(path).replace("?", "%3F").replace("#", "%23")
    return "file:%s?mode=ro%s" % (p, "&immutable=1" if immutable else "")


def make_copy(src, dst):
    """원본을 읽기 전용으로 열어 sqlite 백업 API 로 작업 사본을 만든다. dst 가 이미 있으면 거부."""
    if not os.path.isfile(src):
        raise RefuseError("원본 없음: %s" % src)
    if os.path.exists(dst):
        raise RefuseError("작업 사본 경로가 이미 있음 (덮어쓰지 않음): %s" % dst)
    if os.path.abspath(src) == os.path.abspath(dst):
        raise RefuseError("원본과 사본 경로가 같음")
    for suffix in ("-wal", "-shm"):
        if os.path.exists(src + suffix):
            # 실행 중이거나 깨끗이 닫히지 않은 원본. 이때 원본을 열면 sqlite 가 원본 옆에 파일을 만들거나 고칠 수 있다.
            raise RefuseError(
                "%s%s 가 있음: 서비스를 멈춘 뒤 다시 하세요. 멈춘 뒤에도 남아 있으면 원본 .db 와 -wal 을 함께 "
                "다른 폴더로 복사(cp)하고, 그 복사본을 --src 로 쓰세요 (원본은 열지 않음)" % (os.path.basename(src), suffix))
    # immutable: 원본에 잠금·-shm·-wal 을 만들지 않고 읽기만 한다 (서비스 정지·-wal 없음을 위에서 확인).
    s = sqlite3.connect(_uri(src, immutable=True), uri=True, timeout=5)
    try:
        d = sqlite3.connect(dst)
        try:
            s.backup(d)
            d.execute("pragma journal_mode=delete")   # 사본에는 -wal 을 남기지 않는다
        finally:
            d.close()
    finally:
        s.close()
    return dst


def _open_copy(db):
    if not os.path.isfile(db):
        raise RefuseError("DB 없음: %s" % db)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(db + suffix):
            raise RefuseError("%s%s 가 있음: 실행 중이거나 깨끗이 닫히지 않은 원본일 수 있다. "
                              "서비스를 멈추고 copy 로 만든 사본에 쓰세요" % (os.path.basename(db), suffix))
    return sqlite3.connect(_uri(db, immutable=True), uri=True)


def report(db):
    con = _open_copy(db)
    con.row_factory = sqlite3.Row
    try:
        cols = {r[1] for r in con.execute("pragma table_info(orders)")}
        if not cols:
            raise RefuseError("orders 테이블 없음")
        has_pending = "cancel_pending" in cols
        want = ["id", "code", "side", "qty", "price", "state", "ord_no", "created_at", "submitted_at",
                "cancel_at", "cancel_pending", "filled_qty", "applied_at", "note"]
        sel = ", ".join(c if c in cols else "null as %s" % c for c in want)
        rows = []
        for r in con.execute("select %s from orders where state in (%s) order by id" % (
                sel, ",".join("?" * len(OPEN_STATES))), OPEN_STATES):
            d = dict(r)
            if d["state"] == "CANCELING":
                if not has_pending:
                    d["class"] = CLASS_LEGACY
                elif int(d["cancel_pending"] or 0) == 1:
                    d["class"] = CLASS_UNCONFIRMED
                else:
                    d["class"] = CLASS_ZERO
            else:
                d["class"] = CLASS_OPEN
            rows.append(d)
        unapplied = []
        if "applied_at" in cols and "settled_at" in cols:
            unapplied = [dict(r) for r in con.execute(
                "select id, code, side, qty, filled_qty, settled_at from orders "
                "where state='DONE' and settled_at is not null and applied_at is null order by id")]
        halts, links = {}, {}
        has_kv = con.execute("select 1 from sqlite_master where type='table' and name='kv'").fetchone()
        if has_kv:
            for k, v in con.execute("select key, value from kv where key='halts' or key like 'link:%'"):
                try:
                    val = json.loads(v)
                except ValueError:
                    val = v
                if k == "halts":
                    halts = val if isinstance(val, dict) else {"?": val}
                else:
                    links[k[len("link:"):]] = val
    finally:
        con.close()
    return {
        "db": os.path.basename(db),
        "has_cancel_pending_column": has_pending,
        "open_orders": rows,
        "unapplied_done": unapplied,
        "halts": halts,
        "engine_links": links,
        "needs_reconcile": bool(rows or unapplied),
    }


GUIDE = {
    CLASS_LEGACY: "이전 버전 CANCELING: 취소 결과 기록 없음. 새 코드는 '취소 상태 불명'으로 보지 않는다 -> 계좌 대조 필수",
    CLASS_ZERO: "취소 결과 기록됨 또는 이전 버전에서 넘어온 행 (DB 만으로 구분 불가) -> 계좌 대조",
    CLASS_UNCONFIRMED: "취소 의도 뒤 결과 미기록 -> 새 코드는 미체결이면 첫 감시에서 HALT. 계좌 대조",
    CLASS_OPEN: "미정리 주문 -> 계좌 대조",
}


def format_text(rep):
    out = ["DB 사본: %s  (cancel_pending 열: %s)" % (rep["db"], "있음" if rep["has_cancel_pending_column"] else "없음=이전 버전")]
    if not rep["open_orders"]:
        out.append("미정리 주문 없음")
    for r in rep["open_orders"]:
        out.append("#%s %s %s %s주 @%s state=%s 주문번호=%s 제출=%s 취소의도=%s cancel_pending=%s" % (
            r["id"], r["code"], r["side"], r["qty"], r["price"], r["state"], r["ord_no"] or "-",
            r["submitted_at"] or "-", r["cancel_at"] or "-",
            "-" if r["cancel_pending"] is None else r["cancel_pending"]))
        out.append("    [%s] %s" % (r["class"], GUIDE[r["class"]]))
    for r in rep["unapplied_done"]:
        out.append("미반영 체결 #%s %s %s %s/%s주 정리=%s -> 엔진 원장 반영 전. 계좌 잔고 대조" % (
            r["id"], r["code"], r["side"], r["filled_qty"], r["qty"], r["settled_at"]))
    out.append("HALT: %s" % (", ".join("%s(%s)" % kv for kv in sorted(rep["halts"].items())) or "없음"))
    out.append("엔진 연결: %s" % (", ".join("%s->#%s" % kv for kv in sorted(rep["engine_links"].items())) or "없음"))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="v29live.legacy_check")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("copy")
    c.add_argument("--src", required=True)
    c.add_argument("--dst", required=True)
    r = sub.add_parser("report")
    r.add_argument("--db", required=True)
    r.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "copy":
            make_copy(a.src, a.dst)
            print("작업 사본을 만들었습니다: %s (원본은 바꾸지 않음)" % a.dst)
            return 0
        rep = report(a.db)
    except (RefuseError, sqlite3.Error) as e:
        print("거부/오류: %s" % e, file=sys.stderr)
        return 2
    print(json.dumps(rep, ensure_ascii=False, indent=2) if a.json else format_text(rep))
    return 1 if rep["needs_reconcile"] else 0


if __name__ == "__main__":
    sys.exit(main())
