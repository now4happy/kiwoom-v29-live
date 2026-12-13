"""이전 버전 DB 의 미정리 주문 확인 (item 72, item 73 에서 WAL 작업 사본·엄격한 판정으로 고침. 읽기 전용).

item 71 이전 버전에서 이미 CANCELING 이던 행은 새 코드가 처음 열 때 `cancel_pending` 열이 기본값 0 으로 붙는다.
0 은 "취소 결과(정상·거부)가 기록됨"과 구별되지 않으므로, 새 코드는 이런 행을 '취소 상태 불명'으로 보지 않고
보통의 취소 확인 대기로 다룬다(기한에 HALT). 그래서 즉시 경보를 전제하면 안 되고, 배포 전에 사람이 대조한다.

이 도구는 원본 DB 를 고치지 않는다.
- copy:   서비스 정지 상태의 원본에서 작업 사본을 만든다 (item 73).
          원본 `.db` 와 (있으면) `-wal` 을 sqlite 로 열지 않고 바이트 그대로 임시 폴더에 복사한 뒤, 그 복사본을 sqlite 로
          열어 WAL 을 반영(체크포인트되지 않은 최신 행 포함)하고 백업 API 로 사본을 만든다. 원본 옆의 `-wal`/`-shm` 은
          지우거나 고치지 않는다 (`-shm` 은 복사하지 않음: sqlite 가 WAL 에서 다시 만든다). 복사 전후 원본·WAL 해시가
          다르면(누가 쓰는 중) 거부한다. --lock 을 주면 매매 프로세스 락이 잡혀 있을 때 거부하고, 그 락 파일이
          없거나(경로 오타)·열 수 없어도 거부한다.
          item 74: 락이 비어 있으면 이 도구가 그 락을 **잡고 복사가 끝날 때까지(사본 마무리·전후 해시 검사 포함) 쥔다**.
          그동안 매매 프로세스를 시작하면 SingleInstance 가 '이미 실행 중'으로 거부된다. 락 파일은 새로 만들지도,
          내용(pid)을 고치지도 않는다. CLI 는 --lock 또는 --no-lock 중 하나를 반드시 받는다: 둘 다 없으면 거부(종료 코드 2).
          --no-lock 은 락 없이 전후 해시만 보며(서비스 정지를 보장하지 않음) 경고를 낸다.
          사본은 임시 폴더에서 만들고 마지막 검사 뒤에만 dst 로 내보낸다(덮어쓰지 않음): 도중에 죽으면 dst 가 생기지 않는다.
          WAL 을 떼고 원본을 immutable 로 열면 체크포인트되지 않은 변경을 놓치므로 그렇게 하지 않는다.
- report: 작업 사본을 immutable 읽기 전용으로 열어 미정리 주문·HALT·미반영 체결·엔진 연결 불일치·스키마 누락·
          알 수 없는 주문 상태를 보여 준다. `-wal`/`-shm` 이 옆에 있으면(=원본이거나 copy 로 만들지 않은 사본) 거부한다.

    python3 -X utf8 -m v29live.legacy_check copy --src <원본.db> --dst <작업사본.db> (--lock <매매 락 파일> | --no-lock)
    python3 -X utf8 -m v29live.legacy_check report --db <작업사본.db> [--json]

종료 코드(report):
  0 = 이 사본에 미정리 주문·미반영 체결·HALT·엔진 연결 불일치가 없고, 필수 스키마가 다 있고, 알 수 없는 주문 상태가 없다.
      **안전 점검 완료가 아니다**: 계좌(미체결·체결·잔고) 대조, 매매·감시견 프로세스 상태, 설정은 보지 않는다.
  1 = 사람이 계좌와 대조할 것이 있음 (미정리 주문·미반영 체결·HALT·엔진 연결 불일치).
  2 = 열 수 없음/거부.
  3 = 판단 불가: 필수 스키마(표·열) 누락, 알 수 없는 주문 상태, 0·1 이 아닌 cancel_pending, kv 손상, 예상 못 한 오류,
      (item 74) DONE 인데 settled_at 이 없음(applied_at 유무는 따로 표시), filled_qty 가 없음·정수 아님·음수·qty 초과.
      0 으로 통과시키지 않는다. 계좌 대조 필수.
"""
import argparse
import contextlib
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile

OPEN_STATES = ("SENDING", "ACCEPTED", "UNKNOWN", "CANCELING", "HALT")
CLOSED_STATES = ("DONE", "BLOCKED", "REJECTED")
KNOWN_STATES = OPEN_STATES + CLOSED_STATES

# item 73: 판정에 필요한 열. 없으면 그 판정을 건너뛰지 않고 '판단 불가'(종료 코드 3)로 돌려준다.
# cancel_pending·cancel_at 은 이전 버전에 없을 수 있다: 그때 CANCELING 은 LEGACY_NO_COLUMN 으로 분류한다(누락 아님).
REQUIRED_ORDER_COLUMNS = ("id", "code", "side", "qty", "price", "state", "ord_no", "created_at", "filled_qty",
                          "settled_at", "applied_at")
REQUIRED_TABLES = ("orders", "kv")

CLASS_LEGACY = "LEGACY_NO_COLUMN"          # cancel_pending 열이 없는 이전 버전 DB 의 CANCELING
CLASS_ZERO = "CANCELING_PENDING_0"          # 열은 있고 0: 취소 결과 기록됨 또는 이전 버전에서 넘어온 행 (구분 불가)
CLASS_UNCONFIRMED = "CANCEL_UNCONFIRMED"    # 1: 취소 의도 뒤 결과 미기록 (전송 전 종료·응답 불명·기록 실패)
CLASS_OPEN = "OPEN"                         # CANCELING 이 아닌 미정리 주문
CLASS_PENDING_UNKNOWN = "CANCEL_PENDING_UNKNOWN"  # 열은 있는데 값이 0·1 이 아님 (판단 불가, 종료 코드 3)

# 엔진 연결·HALT 불일치 종류 (종료 코드 1)
LINK_MISSING_ORDER = "LINK_MISSING_ORDER"      # link:<종목> 이 없는 주문을 가리킴
LINK_CODE_MISMATCH = "LINK_CODE_MISMATCH"      # link:<종목> 이 다른 종목 주문을 가리킴
LINK_BAD_VALUE = "LINK_BAD_VALUE"              # link 값이 주문 id(정수)·null 이 아님
UNLINKED_OPEN = "UNLINKED_OPEN"                # 미정리 주문인데 그 종목 link 가 이 주문이 아님 (새 코드 시작 대조가 HALT)
HALT_ORDER_NO_KV = "HALT_ORDER_WITHOUT_KV_HALT"  # 주문 상태 HALT 인데 kv halts 에 그 종목이 없음

EXIT_OK, EXIT_RECONCILE, EXIT_REFUSE, EXIT_UNDECIDABLE = 0, 1, 2, 3


class RefuseError(Exception):
    pass


def _uri(path, immutable):
    p = os.path.abspath(path).replace("?", "%3F").replace("#", "%23")
    return "file:%s?mode=ro%s" % (p, "&immutable=1" if immutable else "")


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _fingerprint(path):
    if not os.path.exists(path):
        return None
    st = os.stat(path)
    return {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": _sha256(path)}


def _check_lock_path(lock_path):
    """item 73 교차 검증: --lock 경로가 실제 락 파일인지 확인한다. 없는 경로(오타)·폴더·열 수 없는 파일이면 '락 없음'(=정지)으로
    보지 않고 거부한다. 매매 프로세스는 시작 때 락 파일을 만들고 종료 뒤에도 지우지 않으므로(lock.py), 한 번이라도 실행된
    서비스의 락 경로라면 파일이 있다."""
    p = os.path.abspath(lock_path)
    if not os.path.exists(p):
        raise RefuseError("--lock 락 파일이 없음 (경로 오타일 수 있음, 실행 중 여부를 확인할 수 없어 거부): %s" % p)
    if not os.path.isfile(p):
        raise RefuseError("--lock 경로가 보통 파일이 아님: %s" % p)
    try:
        fd = os.open(p, os.O_RDWR)
    except OSError as e:
        raise RefuseError("--lock 락 파일을 열 수 없음 (실행 중 여부를 확인할 수 없어 거부): %s: %s" % (p, e))
    os.close(fd)


@contextlib.contextmanager
def _hold_lock(lock_path):
    """item 74: 매매 락을 잡아 with 블록이 끝날 때까지 쥔다. 이미 잡혀 있으면(실행 중) 거부.

    한 번 확인하고 놓으면 확인과 복사 사이·복사 중에 서비스가 다시 시작될 수 있다. 쥐고 있는 동안에는 매매 프로세스의
    SingleInstance.acquire 가 AlreadyRunning 으로 실패한다. 파일은 만들지 않고(O_CREAT 없음) 내용(pid)도 고치지 않는다."""
    p = os.path.abspath(lock_path)
    _check_lock_path(p)
    try:
        fd = os.open(p, os.O_RDWR)
    except OSError as e:
        raise RefuseError("--lock 락 파일을 열 수 없음: %s: %s" % (p, e))
    locked = False
    try:
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, 0)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError:
            raise RefuseError("매매 프로세스 락이 잡혀 있음 (실행 중): 서비스를 멈춘 뒤 다시 하세요: %s" % p) from None
        yield p
    finally:
        try:
            if locked and os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, 0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)     # flock 은 fd 를 닫으면 풀린다


def make_copy(src, dst, lock_path=None):
    """서비스 정지 상태의 원본(.db + 있으면 -wal)에서 WAL 을 반영한 일관된 작업 사본을 만든다. -> 결과 dict.

    원본은 sqlite 로 열지 않는다 (바이트 복사만). 원본 옆의 -wal/-shm 을 지우거나 만들지 않는다. dst 가 있으면 거부.
    lock_path 가 있으면 그 락을 복사 전체 동안 쥔다 (item 74). 없으면 락 확인 없이 전후 해시만 본다(CLI 는 --no-lock 필요)."""
    src = os.path.abspath(src)
    dst = os.path.abspath(dst)
    if not os.path.isfile(src):
        raise RefuseError("원본 없음: %s" % src)
    if os.path.exists(dst):
        raise RefuseError("작업 사본 경로가 이미 있음 (덮어쓰지 않음): %s" % dst)
    if src == dst:
        raise RefuseError("원본과 사본 경로가 같음")
    for suffix in ("-wal", "-shm", "-journal"):
        if dst == src + suffix or os.path.exists(dst + suffix):
            raise RefuseError("사본 경로 옆에 %s 가 있거나 원본 부속 파일 경로임: %s" % (suffix, dst))
    dst_dir = os.path.dirname(dst) or "."
    if not os.path.isdir(dst_dir):
        raise RefuseError("사본 폴더 없음: %s" % dst_dir)
    with (_hold_lock(lock_path) if lock_path else contextlib.nullcontext()):
        return _make_copy_locked(src, dst, dst_dir)


def _make_copy_locked(src, dst, dst_dir):
    if os.path.exists(src + "-journal"):
        raise RefuseError("%s-journal 이 있음: 롤백 저널 모드의 미완료 트랜잭션. 사람이 확인하세요" % os.path.basename(src))

    wal = src + "-wal"
    before = {"db": _fingerprint(src), "wal": _fingerprint(wal), "shm_present": os.path.exists(src + "-shm")}
    stage = tempfile.mkdtemp(prefix=".v29-legacy-stage-", dir=dst_dir)
    published = False
    try:
        os.chmod(stage, 0o700)
        s_db = os.path.join(stage, "stage.db")
        shutil.copyfile(src, s_db)
        if before["wal"] is not None:
            shutil.copyfile(wal, s_db + "-wal")
        after = {"db": _fingerprint(src), "wal": _fingerprint(wal)}
        staged = {"db": _sha256(s_db), "wal": _sha256(s_db + "-wal") if before["wal"] else None}
        changed = [k for k in ("db", "wal") if before[k] != after[k]]
        if changed or staged["db"] != before["db"]["sha256"] or (
                before["wal"] is not None and staged["wal"] != before["wal"]["sha256"]):
            raise RefuseError("복사 중 원본이 바뀜 (%s): 서비스가 아직 쓰고 있다. 정지를 확인한 뒤 다시 하세요"
                              % (",".join(changed) or "복사본 해시 불일치"))
        # 임시 복사본을 보통 연결로 연다: sqlite 가 -wal 을 읽어 체크포인트되지 않은 최신 행까지 보인다(복구).
        sc = sqlite3.connect(s_db, timeout=5)
        try:
            ok = sc.execute("pragma quick_check").fetchone()[0]
            if ok != "ok":
                raise RefuseError("작업 사본 점검 실패 (quick_check=%s): 원본은 그대로 두고 사람이 확인하세요" % ok)
            # item 74 (2/3단계): 사본은 임시 폴더 안에 만들고 마지막 검사를 통과한 뒤에만 dst 로 내보낸다.
            # dst 에 직접 쓰면 백업 도중·최종 해시 검사 전에 프로세스가 죽을 때(SIGKILL·전원) 끝나지 않았거나 검사받지
            # 않은 파일이 성공한 사본과 같은 이름으로 남는다.
            out = os.path.join(stage, "out.db")
            d = sqlite3.connect(out)
            try:
                sc.backup(d)
                d.execute("pragma journal_mode=delete")   # 사본에는 -wal 을 남기지 않는다
            finally:
                d.close()
        finally:
            sc.close()
        final = {"db": _fingerprint(src), "wal": _fingerprint(wal)}
        if final["db"] != before["db"] or final["wal"] != before["wal"]:
            raise RefuseError("사본을 만드는 동안 원본이 바뀜: 서비스가 실행 중일 수 있다 (사본은 지움)")
        for suffix in ("-wal", "-journal"):
            if os.path.exists(out + suffix):
                raise RefuseError("작업 사본 옆에 %s 가 남음: 사람이 확인하세요" % suffix)
        dst_sha = _sha256(out)
        _publish(out, dst)
        published = True
    except BaseException:
        # 이 호출이 내보낸 사본만 지운다. 남이 만든 dst·원본·WAL 은 건드리지 않는다.
        if published and os.path.exists(dst):
            try:
                os.remove(dst)
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return {
        "src": os.path.basename(src),
        "dst": dst,
        "src_sha256": before["db"]["sha256"],
        "wal_present": before["wal"] is not None,
        "wal_bytes": before["wal"]["size"] if before["wal"] else 0,
        "wal_sha256": before["wal"]["sha256"] if before["wal"] else None,
        "shm_present": before["shm_present"],
        "dst_sha256": dst_sha,
    }


def _publish(out, dst):
    """검사를 마친 임시 사본을 dst 로 내보낸다. 이미 있으면 덮어쓰지 않고 거부한다 (같은 파일 시스템: 임시 폴더는 dst 옆)."""
    try:
        os.link(out, dst)          # 원자적, dst 가 있으면 FileExistsError
        return
    except FileExistsError:
        raise RefuseError("작업 사본 경로가 이미 있음 (덮어쓰지 않음): %s" % dst) from None
    except OSError:
        pass                       # 하드 링크를 못 쓰는 파일 시스템
    if os.path.exists(dst):
        raise RefuseError("작업 사본 경로가 이미 있음 (덮어쓰지 않음): %s" % dst)
    os.rename(out, dst)


def _open_copy(db):
    if not os.path.isfile(db):
        raise RefuseError("DB 없음: %s" % db)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(db + suffix):
            raise RefuseError("%s%s 가 있음: 원본이거나 copy 로 만들지 않은 사본이다. immutable 로 열면 WAL 의 최신 변경을 "
                              "놓칠 수 있다. 서비스를 멈추고 copy 로 만든 사본에 쓰세요" % (os.path.basename(db), suffix))
    return sqlite3.connect(_uri(db, immutable=True), uri=True)


def _as_oid(v):
    if v is None:
        return None, True
    if isinstance(v, bool):
        return None, False
    if isinstance(v, int):
        return v, True
    if isinstance(v, str) and v.strip().isdigit():
        return int(v), True
    return None, False


def _pending_known(v):
    return isinstance(v, int) and not isinstance(v, bool) and v in (0, 1)


def _blank(v):
    """시각 열이 비었는지: NULL 또는 공백 문자열."""
    return v is None or (isinstance(v, str) and not v.strip())


def _int_value(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _filled_problem(r):
    """item 74: filled_qty 가 판정에 쓸 수 없는 값이면 이유 문자열, 괜찮으면 None."""
    f, q = r.get("filled_qty"), r.get("qty")
    if f is None:
        return "filled_qty 없음(NULL)"
    if not _int_value(f):
        return "filled_qty 가 정수가 아님 (%r)" % (f,)
    if f < 0:
        return "filled_qty 음수 (%d)" % f
    if not _int_value(q) or q <= 0:
        return "qty 가 양의 정수가 아님 (%r)" % (q,)
    if f > q:
        return "filled_qty(%d) 가 qty(%d) 보다 큼" % (f, q)
    return None


def report(db):
    con = _open_copy(db)
    con.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
        if "orders" not in tables:
            raise RefuseError("orders 테이블 없음")
        schema_missing = ["표 %s" % t for t in REQUIRED_TABLES if t not in tables]
        cols = {r[1] for r in con.execute("pragma table_info(orders)")}
        schema_missing += ["orders.%s" % c for c in REQUIRED_ORDER_COLUMNS if c not in cols]
        has_pending = "cancel_pending" in cols
        want = ["id", "code", "side", "qty", "price", "state", "ord_no", "created_at", "submitted_at",
                "cancel_at", "cancel_pending", "filled_qty", "settled_at", "applied_at", "note"]
        sel = ", ".join(c if c in cols else "null as %s" % c for c in want)
        all_rows = [dict(r) for r in con.execute("select %s from orders order by id" % sel)] if "state" in cols else []
        by_id = {r["id"]: r for r in all_rows if r.get("id") is not None}
        unknown_states = [{"id": r["id"], "code": r["code"], "state": r["state"]}
                          for r in all_rows if r["state"] not in KNOWN_STATES]
        # item 73 교차 검증: cancel_pending 은 0·1 만 안다. 그 밖(NULL·2·-1·문자열)은 분류하지 않고 판단 불가로 둔다.
        unknown_pending = ([{"id": r["id"], "code": r["code"], "state": r["state"],
                             "cancel_pending": r["cancel_pending"]}
                            for r in all_rows if not _pending_known(r["cancel_pending"])] if has_pending else [])
        rows = []
        for d in all_rows:
            if d["state"] not in OPEN_STATES:
                continue
            d = dict(d)
            if d["state"] == "CANCELING":
                if not has_pending:
                    d["class"] = CLASS_LEGACY
                elif not _pending_known(d["cancel_pending"]):
                    d["class"] = CLASS_PENDING_UNKNOWN
                elif d["cancel_pending"] == 1:
                    d["class"] = CLASS_UNCONFIRMED
                else:
                    d["class"] = CLASS_ZERO
            else:
                d["class"] = CLASS_OPEN
            rows.append(d)
        unapplied, done_unsettled, bad_filled = [], [], []
        if "applied_at" in cols and "settled_at" in cols:
            for r in all_rows:
                if r["state"] != "DONE":
                    continue
                if _blank(r["settled_at"]):
                    # item 74: 정리 시각 없는 DONE 은 새 코드가 원장 반영 대상으로 보지 않는다(unapplied_orders 조건).
                    # 반영됐는지 DB 만으로 알 수 없으므로 0·1 이 아니라 판단 불가. applied_at 유무는 따로 표시한다.
                    done_unsettled.append({"id": r["id"], "code": r["code"], "side": r["side"], "qty": r["qty"],
                                           "filled_qty": r["filled_qty"], "applied_at": r["applied_at"],
                                           "applied_missing": _blank(r["applied_at"])})
                elif _blank(r["applied_at"]):
                    unapplied.append({"id": r["id"], "code": r["code"], "side": r["side"], "qty": r["qty"],
                                      "filled_qty": r["filled_qty"], "settled_at": r["settled_at"]})
        if "filled_qty" in cols and "qty" in cols:
            for r in all_rows:
                why = _filled_problem(r)
                if why:
                    bad_filled.append({"id": r["id"], "code": r["code"], "state": r["state"], "qty": r["qty"],
                                       "filled_qty": r["filled_qty"], "reason": why})
        halts, links, malformed = {}, {}, []
        if "kv" in tables:
            for k, v in con.execute("select key, value from kv where key='halts' or key like 'link:%'"):
                try:
                    val = json.loads(v)
                except (TypeError, ValueError):
                    malformed.append("kv %s 값이 JSON 이 아님" % k)
                    continue
                if k == "halts":
                    if isinstance(val, dict):
                        halts = val
                    else:
                        malformed.append("kv halts 가 객체가 아님")
                else:
                    links[k[len("link:"):]] = val
    finally:
        con.close()

    mismatches = []
    for code, val in sorted(links.items()):
        oid, ok = _as_oid(val)
        if not ok:
            mismatches.append({"kind": LINK_BAD_VALUE, "code": code, "detail": "link 값 %r" % (val,)})
        elif oid is not None and oid not in by_id:
            mismatches.append({"kind": LINK_MISSING_ORDER, "code": code, "detail": "link -> #%s (주문 없음)" % oid})
        elif oid is not None and by_id[oid]["code"] != code:
            mismatches.append({"kind": LINK_CODE_MISMATCH, "code": code,
                               "detail": "link -> #%s (주문 종목 %s)" % (oid, by_id[oid]["code"])})
    for r in rows:
        oid, ok = _as_oid(links.get(r["code"]))
        if not ok or oid != r["id"]:
            mismatches.append({"kind": UNLINKED_OPEN, "code": r["code"],
                               "detail": "미정리 주문 #%s 이 엔진 연결(link=%r)과 다름: 새 코드 시작 대조가 그 종목을 HALT"
                                         % (r["id"], links.get(r["code"]))})
        if r["state"] == "HALT" and r["code"] not in halts:
            mismatches.append({"kind": HALT_ORDER_NO_KV, "code": r["code"],
                               "detail": "주문 #%s 상태 HALT 인데 kv halts 에 종목 없음" % r["id"]})
    undecidable = bool(schema_missing or unknown_states or malformed or unknown_pending or done_unsettled
                       or bad_filled)
    needs_reconcile = bool(rows or unapplied or halts or mismatches)
    if undecidable:
        exit_code = EXIT_UNDECIDABLE
    elif needs_reconcile:
        exit_code = EXIT_RECONCILE
    else:
        exit_code = EXIT_OK
    return {
        "db": os.path.basename(db),
        "has_cancel_pending_column": has_pending,
        "schema_missing": schema_missing,
        "malformed": malformed,
        "unknown_states": unknown_states,
        "unknown_cancel_pending": unknown_pending,
        "open_orders": rows,
        "unapplied_done": unapplied,
        "done_without_settled": done_unsettled,
        "bad_filled_qty": bad_filled,
        "halts": halts,
        "engine_links": links,
        "link_halt_mismatches": mismatches,
        "needs_reconcile": needs_reconcile,
        "undecidable": undecidable,
        "exit_code": exit_code,
        "exit_code_meaning": EXIT_MEANING[exit_code],
    }


EXIT_MEANING = {
    EXIT_OK: "이 DB 사본에 미정리 주문·미반영 체결·HALT·엔진 연결 불일치·스키마 누락·알 수 없는 상태가 없음. "
             "안전 점검 완료 아님 (계좌 대조·프로세스·감시견·설정은 보지 않음)",
    EXIT_RECONCILE: "사람이 계좌와 대조할 것이 있음",
    EXIT_REFUSE: "열 수 없음/거부",
    EXIT_UNDECIDABLE: "판단 불가 (필수 스키마 누락·알 수 없는 주문 상태·알 수 없는 cancel_pending 값·kv 손상·"
                      "정리 시각 없는 DONE·비정상 filled_qty·예상 못 한 오류): 계좌 대조 필수, 0 으로 보지 않음",
}

GUIDE = {
    CLASS_LEGACY: "이전 버전 CANCELING: 취소 결과 기록 없음. 새 코드는 '취소 상태 불명'으로 보지 않는다 -> 계좌 대조 필수",
    CLASS_ZERO: "취소 결과 기록됨 또는 이전 버전에서 넘어온 행 (DB 만으로 구분 불가) -> 계좌 대조",
    CLASS_UNCONFIRMED: "취소 의도 뒤 결과 미기록 -> 새 코드는 미체결이면 첫 감시에서 HALT. 계좌 대조",
    CLASS_OPEN: "미정리 주문 -> 계좌 대조",
    CLASS_PENDING_UNKNOWN: "cancel_pending 값이 0·1 이 아님 (판단 불가) -> 계좌 대조 필수",
}


def format_text(rep):
    out = ["DB 사본: %s  (cancel_pending 열: %s)" % (rep["db"], "있음" if rep["has_cancel_pending_column"] else "없음=이전 버전")]
    if rep["schema_missing"]:
        out.append("필수 스키마 누락 (판단 불가): %s" % ", ".join(rep["schema_missing"]))
    for m in rep["malformed"]:
        out.append("kv 손상 (판단 불가): %s" % m)
    for u in rep["unknown_states"]:
        out.append("알 수 없는 주문 상태 (판단 불가): #%s %s state=%r" % (u["id"], u["code"], u["state"]))
    for u in rep.get("unknown_cancel_pending") or []:
        out.append("알 수 없는 cancel_pending 값 (판단 불가): #%s %s state=%s cancel_pending=%r" % (
            u["id"], u["code"], u["state"], u["cancel_pending"]))
    for r in rep.get("done_without_settled") or []:
        out.append("정리 시각 없는 DONE (판단 불가): #%s %s %s %s/%s주 settled_at 없음, %s" % (
            r["id"], r["code"], r["side"], r["filled_qty"], r["qty"],
            "applied_at 도 없음 (원장 반영 기록 없음)" if r["applied_missing"] else "applied_at=%s" % r["applied_at"]))
    for r in rep.get("bad_filled_qty") or []:
        out.append("비정상 filled_qty (판단 불가): #%s %s state=%s %s" % (r["id"], r["code"], r["state"], r["reason"]))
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
    for m in rep["link_halt_mismatches"]:
        out.append("연결·HALT 불일치 [%s] %s: %s" % (m["kind"], m["code"], m["detail"]))
    out.append("종료 코드 %d: %s" % (rep["exit_code"], rep["exit_code_meaning"]))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="v29live.legacy_check")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("copy")
    c.add_argument("--src", required=True)
    c.add_argument("--dst", required=True)
    g = c.add_mutually_exclusive_group()
    g.add_argument("--lock", default=None,
                   help="매매 프로세스 락 파일 (잡혀 있으면 거부, 비어 있으면 복사가 끝날 때까지 이 도구가 쥔다)")
    g.add_argument("--no-lock", action="store_true",
                   help="락 없이 복사 (서비스 정지를 보장하지 않음: 경고). 절차에서는 쓰지 않는다")
    r = sub.add_parser("report")
    r.add_argument("--db", required=True)
    r.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "copy":
            if not a.lock and not a.no_lock:
                raise RefuseError("--lock <매매 락 파일> 이 필요함 (복사 중 서비스 재시작을 막기 위해 락을 쥔다). "
                                  "락 없이 하려면 --no-lock 을 명시")
            if a.no_lock:
                print("경고: --no-lock: 락을 쥐지 않으므로 복사 중 서비스 시작을 막지 못한다. 전후 해시 검사는 변경 "
                      "발견 보조일 뿐 서비스 정지를 보장하지 않는다", file=sys.stderr)
            info = make_copy(a.src, a.dst, lock_path=a.lock)
            print("작업 사본을 만들었습니다: %s (원본·WAL 은 열지도 바꾸지도 않음)" % a.dst)
            print("원본 sha256=%s  WAL=%s  사본 sha256=%s" % (
                info["src_sha256"], ("%d바이트 sha256=%s" % (info["wal_bytes"], info["wal_sha256"]))
                if info["wal_present"] else "없음", info["dst_sha256"]))
            return EXIT_OK
        rep = report(a.db)
    except (RefuseError, sqlite3.Error, OSError) as e:
        print("거부/오류: %s" % e, file=sys.stderr)
        return EXIT_REFUSE
    except Exception as e:      # item 73 교차 검증: 예상 못 한 값으로 판정이 끝나지 못하면 0·1 이 아니라 판단 불가
        print("판단 불가 (예상 못 한 오류 %s: %s): 계좌 대조 필수" % (type(e).__name__, e), file=sys.stderr)
        return EXIT_UNDECIDABLE
    try:
        text = json.dumps(rep, ensure_ascii=False, indent=2, default=repr) if a.json else format_text(rep)
    except Exception as e:
        print("판단 불가 (출력 중 오류 %s: %s): 계좌 대조 필수" % (type(e).__name__, e), file=sys.stderr)
        return EXIT_UNDECIDABLE
    print(text)
    return rep["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
