"""Item 74 (2/3단계 시험 보강): legacy_check DONE 경계 사례와 copy --lock 의 락 유지를 더 넓게 본다.

(1) DONE 경계: settled_at/applied_at 의 NULL·빈 문자열·공백 조합, filled_qty·qty 이상값(정수 모양 실수·문자열 포함,
    형 친화성이 없는 구버전 열), 필수 열이 없는 구버전 스키마, 정상 DONE(전부·부분 체결, Store 의 실제 경로)이 0 인지.
(2) 복사 락: copy 를 **별도 프로세스(CLI)** 로 돌리고 복사·사본 해시·백업·최종 해시 검사 각 단계에서 멈춘 채 다른
    프로세스의 SingleInstance 시작이 막히는지, 예외·거부·SIGKILL 뒤 풀리는지, 없는 lock 경로·심볼릭 링크, 락 파일을
    만들거나 바꾸지 않는지(내용·inode·mtime).
가짜 객체·임시 SQLite·임시 락 파일만 쓴다. 실전 DB·설정·계좌·외부 네트워크 0건.
"""
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from v29live import legacy_check as LC
from v29live.lock import AlreadyRunning, SingleInstance
from v29live.store import Store

from . import helpers as H
from .test_item73_ops import REPO
from .test_item74 import TRY_START, _cli
from .test_round2 import CODE

# 별도 프로세스에서 copy CLI 를 돌리고, 지정한 단계에 들어가면 표시 파일을 만든 뒤 go 파일이 생길 때까지 멈춘다.
# 단계: copy = 원본 바이트 복사, stagehash = 복사본 sha256, backup = sqlite backup 사본 연결, final = 마지막 원본 지문.
COPIER = r"""
import os, sys, time
sys.path.insert(0, sys.argv[1])
from v29live import legacy_check as LC
phase, mark, go = sys.argv[2], sys.argv[3], sys.argv[4]

def pause():
    open(mark, "w").close()
    t = time.time() + 60
    while not os.path.exists(go) and time.time() < t:
        time.sleep(0.02)

real_copy, real_sha, real_fp, real_connect = LC.shutil.copyfile, LC._sha256, LC._fingerprint, LC.sqlite3.connect
n = {"fp": 0, "connect": 0}

def copy(a, b, *k, **kw):
    if phase == "copy":
        pause()
    return real_copy(a, b, *k, **kw)

def sha(p):
    if phase == "stagehash" and "stage" in os.path.basename(p):
        pause()
    return real_sha(p)

def fp(p):
    n["fp"] += 1
    if phase == "final" and n["fp"] == 5:      # before(db, wal), after(db, wal), final(db) 순서
        pause()
    return real_fp(p)

def connect(*a, **kw):
    n["connect"] += 1
    if phase == "backup" and n["connect"] == 2:  # 첫째 = 임시 복사본, 둘째 = 사본(백업 대상)
        pause()
    return real_connect(*a, **kw)

LC.shutil.copyfile, LC._sha256, LC._fingerprint, LC.sqlite3.connect = copy, sha, fp, connect
sys.exit(LC.main(sys.argv[5:]))
"""


def _stat_key(p):
    st = os.stat(p)
    return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_mode)


class TestDoneEdges(unittest.TestCase):
    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.n = 0

    def path(self):
        self.n += 1
        return os.path.join(self.dir, "e%d.db" % self.n)

    def finish(self, p):
        for suffix in ("-wal", "-shm"):
            if os.path.exists(p + suffix):
                os.remove(p + suffix)
        return p

    def make(self, sql, qty=2, state="DONE"):
        p = self.path()
        s = Store(p)
        oid = s.new_order(CODE, "B", qty, 100, state, "2026-12-13T09:00:00+09:00", "2026-12-13", 540, "mock")
        for q in sql:
            s.con.execute(q, (oid,))
        s.con.execute("pragma wal_checkpoint(TRUNCATE)")
        s.close()
        return self.finish(p)

    def legacy(self, create, rows, kv=True):
        """구버전 스키마를 손으로 만든다 (Store 로 열지 않음: Store 는 열을 보충한다)."""
        p = self.path()
        con = sqlite3.connect(p)
        con.execute(create)
        if kv:
            con.execute("create table kv (key text primary key, value text)")
        for r in rows:
            con.execute("insert into orders (%s) values (%s)" % (", ".join(r), ", ".join(r.values())))
        con.commit()
        con.close()
        return self.finish(p)

    def both(self, p, want):
        rep = LC.report(p)
        self.assertEqual(rep["exit_code"], want, rep)
        code, out, err = _cli("report", "--db", p)
        self.assertEqual(code, want, (out, err))
        return rep, out

    # --- settled_at / applied_at 조합 ---
    def test_settled_applied_matrix(self):
        """settled_at·applied_at 각각 NULL / '' / 공백 / 탭·줄바꿈 / 값 의 모든 조합."""
        blanks = ("null", "''", "'   '", "char(9, 10)")
        val = "'2026-12-13T09:01:00+09:00'"
        for s in blanks + (val,):
            for a in blanks + (val,):
                p = self.make(["update orders set filled_qty=2, settled_at=%s, applied_at=%s where id=?" % (s, a)])
                rep = LC.report(p)
                if s in blanks:
                    want = LC.EXIT_UNDECIDABLE
                    self.assertEqual(len(rep["done_without_settled"]), 1, (s, a))
                    self.assertEqual(rep["done_without_settled"][0]["applied_missing"], a in blanks, (s, a))
                    self.assertEqual(rep["unapplied_done"], [], (s, a))
                elif a in blanks:
                    want = LC.EXIT_RECONCILE
                    self.assertEqual(len(rep["unapplied_done"]), 1, (s, a))
                    self.assertEqual(rep["done_without_settled"], [], (s, a))
                else:
                    want = LC.EXIT_OK
                    self.assertEqual(rep["unapplied_done"] + rep["done_without_settled"], [], (s, a))
                self.assertEqual(rep["exit_code"], want, (s, a, rep))
        # CLI 종료 코드는 대표 조합만 (프로세스 수를 줄임)
        for s, a, want in (("null", "null", 3), ("'  '", val, 3), (val, "''", 1), (val, val, 0)):
            p = self.make(["update orders set filled_qty=2, settled_at=%s, applied_at=%s where id=?" % (s, a)])
            self.both(p, want)

    def test_undecidable_wins_over_reconcile_and_lists_every_row(self):
        """미반영(1)과 판단 불가(3)가 섞이면 3. 두 목록 모두 채운다."""
        p = self.path()
        s = Store(p)
        ids = [s.new_order(CODE, "B", 2, 100, "DONE", "t", "2026-12-13", 540, "mock") for _ in range(3)]
        s.con.execute("update orders set filled_qty=2, settled_at='t1' where id=?", (ids[0],))   # 미반영
        s.con.execute("update orders set filled_qty=2 where id=?", (ids[1],))                    # settled 없음
        s.con.execute("update orders set filled_qty=2, settled_at='t1', applied_at='t2' where id=?", (ids[2],))
        s.close()
        rep, out = self.both(self.finish(p), LC.EXIT_UNDECIDABLE)
        self.assertEqual([r["id"] for r in rep["unapplied_done"]], [ids[0]])
        self.assertEqual([r["id"] for r in rep["done_without_settled"]], [ids[1]])
        self.assertIn("미반영 체결", out)
        self.assertIn("정리 시각 없는 DONE", out)

    def test_non_done_rows_without_settled_are_not_flagged(self):
        """정리 시각은 DONE 에만 요구한다: 진행 중·취소·거부 행은 done_without_settled 에 들어가지 않는다."""
        for st in ("ACCEPTED", "CANCELED", "REJECTED", "SENDING"):
            p = self.make(["update orders set filled_qty=0 where id=?"], state=st)
            rep = LC.report(p)
            self.assertEqual(rep["done_without_settled"], [], st)
            self.assertEqual(rep["bad_filled_qty"], [], st)

    # --- 정상 DONE ---
    def test_real_store_lifecycle_done_is_ok(self):
        """Store 의 실제 경로(mark_done -> mark_applied)로 끝난 DONE(전부·부분·0 체결)은 0."""
        for filled in (2, 1, 0):
            p = self.path()
            s = Store(p)
            oid = s.new_order(CODE, "B", 2, 100, "ACCEPTED", "2026-12-13T09:00:00+09:00", "2026-12-13", 540, "mock")
            s.mark_done(oid, filled, 100.0 if filled else None, "2026-12-13T09:01:00+09:00")
            self.assertTrue(s.mark_applied(oid, "2026-12-13T09:01:01+09:00"))
            s.close()
            rep, out = self.both(self.finish(p), LC.EXIT_OK)
            self.assertEqual(rep["done_without_settled"] + rep["bad_filled_qty"] + rep["unapplied_done"], [])
            self.assertIn("미정리 주문 없음", out)

    def test_store_mark_done_without_apply_is_reconcile(self):
        p = self.path()
        s = Store(p)
        oid = s.new_order(CODE, "S", 2, 100, "ACCEPTED", "t", "2026-12-13", 540, "mock")
        s.mark_done(oid, 2, 100.0, "2026-12-13T09:01:00+09:00")
        s.close()
        self.both(self.finish(p), LC.EXIT_RECONCILE)

    # --- filled_qty / qty 이상값 ---
    def test_integer_affinity_coerces_integer_shaped_values(self):
        """orders.filled_qty 는 integer 친화성: 1.0 · '1.0' · ' 1' · '1e0' 은 저장 때 정수 1 이 되므로 정상(0)."""
        for v in ("1.0", "'1.0'", "' 1'", "'1e0'", "'1'"):
            p = self.make(["update orders set filled_qty=%s, settled_at='t1', applied_at='t2' where id=?" % v])
            rep = LC.report(p)
            self.assertEqual(rep["exit_code"], LC.EXIT_OK, (v, rep))

    def test_non_integer_filled_in_integer_column_is_undecidable(self):
        for v in ("1.5", "'1.5'", "'one'", "''", "' '", "x'31'", "1e300", "-0.5", "9223372036854775807"):
            p = self.make(["update orders set filled_qty=%s, settled_at='t1', applied_at='t2' where id=?" % v])
            rep = LC.report(p)
            self.assertEqual(rep["exit_code"], LC.EXIT_UNDECIDABLE, (v, rep))
            self.assertEqual(len(rep["bad_filled_qty"]), 1, v)

    def test_filled_equal_to_qty_and_zero_are_ok(self):
        for f in (0, 1, 2):
            p = self.make(["update orders set filled_qty=%d, settled_at='t1', applied_at='t2' where id=?" % f])
            self.assertEqual(LC.report(p)["exit_code"], LC.EXIT_OK, f)

    def test_bad_filled_on_open_order_is_undecidable(self):
        """filled_qty 검사는 DONE 만이 아니다: 미정리 주문(1)이어도 filled_qty 가 비정상이면 3."""
        for v in ("-1", "3", "null", "'x'"):
            p = self.make(["update orders set filled_qty=%s where id=?" % v], state="ACCEPTED")
            rep, _ = self.both(p, LC.EXIT_UNDECIDABLE) if v == "-1" else (LC.report(p), None)
            self.assertEqual(rep["exit_code"], LC.EXIT_UNDECIDABLE, v)
            self.assertEqual(rep["bad_filled_qty"][0]["state"], "ACCEPTED")

    def test_no_affinity_legacy_columns_keep_float_and_text(self):
        """형 친화성 없는 구버전 열: 1.0(REAL)·'1'(TEXT) 은 정수가 아니므로 판단 불가(3). qty 도 같다."""
        create = ("create table orders (id integer primary key, code, side, qty, price, state, ord_no, created_at, "
                  "filled_qty, settled_at, applied_at)")
        base = {"code": "'%s'" % CODE, "side": "'B'", "price": "100", "state": "'DONE'", "ord_no": "'1'",
                "created_at": "'t'", "settled_at": "'t1'", "applied_at": "'t2'"}
        for qty, filled in (("2", "1.0"), ("2", "'1'"), ("2.0", "1"), ("'2'", "1"), ("2", "2.5")):
            p = self.legacy(create, [dict(base, qty=qty, filled_qty=filled)])
            rep = LC.report(p)
            self.assertEqual(rep["exit_code"], LC.EXIT_UNDECIDABLE, (qty, filled, rep))
            self.assertEqual(len(rep["bad_filled_qty"]), 1, (qty, filled))
        p = self.legacy(create, [dict(base, qty="2", filled_qty="2")])
        self.both(p, LC.EXIT_OK)

    # --- 구버전 스키마 (열 자체가 없음) ---
    def test_missing_columns_are_undecidable_without_crash(self):
        full = ["id integer primary key", "code text", "side text", "qty integer", "price integer", "state text",
                "ord_no text", "created_at text", "filled_qty integer", "settled_at text", "applied_at text"]
        vals = {"code": "'%s'" % CODE, "side": "'B'", "qty": "2", "price": "100", "state": "'DONE'",
                "ord_no": "'1'", "created_at": "'t'", "filled_qty": "2", "settled_at": "null", "applied_at": "null"}
        for drop in ("settled_at", "applied_at", "filled_qty", "qty", "state"):
            cols = [c for c in full if not c.startswith(drop + " ")]
            p = self.legacy("create table orders (%s)" % ", ".join(cols),
                            [{k: v for k, v in vals.items() if k != drop}])
            rep, out = self.both(p, LC.EXIT_UNDECIDABLE)
            self.assertIn("orders.%s" % drop, rep["schema_missing"], drop)
            self.assertIn(drop, out)
        # 모든 열이 있으면 같은 행은 '정리 시각 없는 DONE' 으로 3 (열 누락 때문이 아님)
        p = self.legacy("create table orders (%s)" % ", ".join(full), [vals])
        rep = LC.report(p)
        self.assertEqual(rep["schema_missing"], [])
        self.assertEqual(len(rep["done_without_settled"]), 1)

    def test_missing_kv_table_is_undecidable(self):
        create = ("create table orders (id integer primary key, code text, side text, qty integer, price integer, "
                  "state text, ord_no text, created_at text, filled_qty integer, settled_at text, applied_at text)")
        p = self.legacy(create, [], kv=False)
        rep = LC.report(p)
        self.assertEqual(rep["exit_code"], LC.EXIT_UNDECIDABLE)
        self.assertIn("표 kv", rep["schema_missing"])


class TestCopyLockProcesses(unittest.TestCase):
    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.orig_dir = os.path.join(tmp.name, "service")
        self.work_dir = os.path.join(tmp.name, "work")
        os.mkdir(self.orig_dir)
        os.mkdir(self.work_dir)
        self.src = os.path.join(self.orig_dir, "v29.db")
        self.dst = os.path.join(self.work_dir, "v29-work.db")
        self.lock = os.path.join(self.orig_dir, "v29.lock")
        s = Store(self.src)
        s.new_order(CODE, "B", 1, 100, "ACCEPTED", "2026-12-13T09:00:00+09:00", "2026-12-13", 540, "mock")
        s.close()
        SingleInstance(self.lock).acquire().release()
        self.baseline()
        self.procs = []
        self.addCleanup(self._reap)

    def _reap(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait()

    def assert_lock_untouched(self):
        with open(self.lock, "rb") as f:
            self.assertEqual(f.read(), self.lock_bytes)
        self.assertEqual(_stat_key(self.lock), self.lock_key)

    def baseline(self):
        os.utime(self.lock, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
        self.lock_key = _stat_key(self.lock)
        with open(self.lock, "rb") as f:
            self.lock_bytes = f.read()

    def try_start(self, lock=None):
        """별도 프로세스의 SingleInstance 시작 시도. 0 이면 실제로 시작해 pid 를 썼으므로 기준을 다시 잡는다."""
        rc = subprocess.run([sys.executable, "-c", TRY_START, lock or self.lock, REPO], timeout=60).returncode
        if rc == 0:
            self.baseline()
        return rc

    def start_copier(self, phase, *args):
        mark = os.path.join(self.root, "mark-" + phase)
        go = os.path.join(self.root, "go-" + phase)
        argv = list(args) or ["copy", "--src", self.src, "--dst", self.dst, "--lock", self.lock]
        p = subprocess.Popen([sys.executable, "-X", "utf8", "-c", COPIER, REPO, phase, mark, go] + argv,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.procs.append(p)
        t = time.time() + 60
        while not os.path.exists(mark):
            if p.poll() is not None:
                self.fail("copier exited before %s: %r" % (phase, p.communicate()))
            if time.time() > t:
                self.fail("copier did not reach %s" % phase)
            time.sleep(0.02)
        return p, go

    def test_separate_process_copy_blocks_start_at_every_phase(self):
        """copy 를 별도 프로세스로 돌리고 단계마다 멈춘 채 또 다른 프로세스에서 시작 시도 -> 모두 7(막힘)."""
        for phase in ("copy", "stagehash", "backup", "final"):
            with self.subTest(phase=phase):
                if os.path.exists(self.dst):
                    os.remove(self.dst)
                p, go = self.start_copier(phase)
                self.assertEqual(self.try_start(), 7, phase)
                with self.assertRaises(AlreadyRunning):       # 이 시험 프로세스에서도 막힘
                    SingleInstance(self.lock).acquire()
                open(go, "w").close()
                out, err = p.communicate(timeout=60)
                self.assertEqual(p.returncode, LC.EXIT_OK, (phase, out, err))
                self.assert_lock_untouched()
                self.assertEqual(self.try_start(), 0, phase)  # 끝나면 풀림
                os.remove(go)

    def test_sigkill_during_copy_releases_lock(self):
        for phase in ("copy", "backup", "final"):
            with self.subTest(phase=phase):
                for name in os.listdir(self.work_dir):
                    p_ = os.path.join(self.work_dir, name)
                    if os.path.isdir(p_):
                        shutil.rmtree(p_)
                    else:
                        os.remove(p_)
                p, _ = self.start_copier(phase)
                self.assertEqual(self.try_start(), 7)
                p.send_signal(signal.SIGKILL)
                p.communicate(timeout=30)
                self.assertEqual(p.returncode, -signal.SIGKILL)
                self.assert_lock_untouched()
                self.assertEqual(self.try_start(), 0, "lock must be released by the OS after SIGKILL (%s)" % phase)

    def test_sigkill_leaves_no_unverified_copy(self):
        """결함 수정(2/3단계): 백업 도중·최종 해시 검사 전에 죽으면 dst 가 남지 않는다 (임시 폴더만 남을 수 있음).
        수정 전에는 검사받지 않은 사본이 성공한 사본과 같은 이름으로 남았다."""
        for phase in ("backup", "final"):
            with self.subTest(phase=phase):
                p, _ = self.start_copier(phase)
                p.send_signal(signal.SIGKILL)
                p.communicate(timeout=30)
                self.assertFalse(os.path.exists(self.dst), phase)
                left = os.listdir(self.work_dir)
                self.assertTrue(all(n.startswith(".v29-legacy-stage-") for n in left), left)
                for n in left:
                    shutil.rmtree(os.path.join(self.work_dir, n))
                self.assertEqual(self.try_start(), 0)

    def test_dst_appearing_during_copy_is_not_overwritten_or_removed(self):
        """복사 도중 남이 dst 를 만들면 덮어쓰지도 지우지도 않고 거부한다. 락도 풀린다."""
        real = LC.shutil.copyfile

        def copy_and_race(a, b, *k, **kw):
            out = real(a, b, *k, **kw)
            if not os.path.exists(self.dst):
                with open(self.dst, "wb") as f:
                    f.write(b"someone else")
            return out

        with patch.object(LC.shutil, "copyfile", side_effect=copy_and_race):
            with self.assertRaises(LC.RefuseError):
                LC.make_copy(self.src, self.dst, lock_path=self.lock)
        with open(self.dst, "rb") as f:
            self.assertEqual(f.read(), b"someone else")
        self.assertEqual(os.listdir(self.work_dir), ["v29-work.db"])
        self.assert_lock_untouched()
        self.assertEqual(self.try_start(), 0)

    def test_published_copy_matches_reported_hash_and_has_no_sidecars(self):
        info = LC.make_copy(self.src, self.dst, lock_path=self.lock)
        self.assertEqual(LC._sha256(self.dst), info["dst_sha256"])
        self.assertEqual(os.listdir(self.work_dir), ["v29-work.db"])
        self.assertEqual(LC.report(self.dst)["exit_code"], LC.EXIT_RECONCILE)   # ACCEPTED 1건

    def test_exceptions_release_lock(self):
        """예외 종류별(OSError·KeyboardInterrupt·예상 못 한 오류·CLI 거부) 뒤 락이 풀리고 사본이 남지 않는다."""
        cases = {
            "oserror": (LC.shutil, "copyfile", OSError(28, "No space left on device")),
            "interrupt": (LC.shutil, "copyfile", KeyboardInterrupt()),
            "sha": (LC, "_sha256", RuntimeError("boom")),
        }
        for name, (obj, attr, exc) in cases.items():
            with self.subTest(name=name):
                with patch.object(obj, attr, side_effect=exc):
                    with self.assertRaises(type(exc)):
                        LC.make_copy(self.src, self.dst, lock_path=self.lock)
                self.assertEqual(os.listdir(self.work_dir), [], name)
                self.assert_lock_untouched()
                self.assertEqual(self.try_start(), 0, name)
        # CLI 경로: 예상 못 한 예외는 종료 코드 3, 그 뒤에도 락은 풀림
        with patch.object(LC.shutil, "copyfile", side_effect=RuntimeError("boom")):
            self.assertEqual(LC.main(["copy", "--src", self.src, "--dst", self.dst, "--lock", self.lock]),
                             LC.EXIT_UNDECIDABLE)
        self.assertEqual(self.try_start(), 0)
        # 앞 단계 거부(사본 경로가 이미 있음 등)는 락을 잡기 전에 끝난다
        open(self.dst, "w").close()
        self.assertEqual(LC.main(["copy", "--src", self.src, "--dst", self.dst, "--lock", self.lock]), LC.EXIT_REFUSE)
        self.assert_lock_untouched()
        self.assertEqual(self.try_start(), 0)

    def test_missing_dir_and_unreadable_lock_paths_refused_without_creating(self):
        missing = os.path.join(self.orig_dir, "nope", "v29.lock")
        self.assertEqual(LC.main(["copy", "--src", self.src, "--dst", self.dst, "--lock", missing]), LC.EXIT_REFUSE)
        self.assertFalse(os.path.exists(os.path.dirname(missing)))
        self.assertEqual(LC.main(["copy", "--src", self.src, "--dst", self.dst, "--lock", self.orig_dir]),
                         LC.EXIT_REFUSE)
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            os.chmod(self.lock, 0o000)
            try:
                self.assertEqual(LC.main(["copy", "--src", self.src, "--dst", self.dst, "--lock", self.lock]),
                                 LC.EXIT_REFUSE)
            finally:
                os.chmod(self.lock, 0o600)
        self.assertEqual(os.listdir(self.work_dir), [])
        self.assertEqual(sorted(os.listdir(self.orig_dir)), ["v29.db", "v29.lock"])

    def test_symlinks(self):
        """심볼릭 링크: 실제 락 파일을 가리키면 같은 락(inode)을 잡아 원래 경로의 시작을 막는다.
        끊긴 링크는 거부하고 대상 파일을 만들지 않는다. 폴더를 가리키는 링크도 거부."""
        link = os.path.join(self.root, "lock-link")
        os.symlink(self.lock, link)
        p, go = self.start_copier("copy", "copy", "--src", self.src, "--dst", self.dst, "--lock", link)
        self.assertEqual(self.try_start(self.lock), 7)
        self.assertEqual(self.try_start(link), 7)
        open(go, "w").close()
        out, err = p.communicate(timeout=60)
        self.assertEqual(p.returncode, LC.EXIT_OK, (out, err))
        self.assertTrue(os.path.islink(link))
        self.assert_lock_untouched()
        # 실행 중인 서비스가 원래 경로로 락을 쥐면 링크 경로로도 거부
        os.remove(self.dst)
        with SingleInstance(self.lock):
            self.assertEqual(LC.main(["copy", "--src", self.src, "--dst", self.dst, "--lock", link]), LC.EXIT_REFUSE)
        dangling = os.path.join(self.root, "dangling")
        target = os.path.join(self.orig_dir, "typo.lock")
        os.symlink(target, dangling)
        self.assertEqual(LC.main(["copy", "--src", self.src, "--dst", self.dst, "--lock", dangling]), LC.EXIT_REFUSE)
        self.assertFalse(os.path.exists(target))
        dirlink = os.path.join(self.root, "dirlink")
        os.symlink(self.orig_dir, dirlink)
        self.assertEqual(LC.main(["copy", "--src", self.src, "--dst", self.dst, "--lock", dirlink]), LC.EXIT_REFUSE)
        self.assertEqual(os.listdir(self.work_dir), [])
        self.assertEqual(self.try_start(), 0)


if __name__ == "__main__":
    unittest.main()
