"""Item 73 (2/3단계 시험·측정 워커가 넣은 시험): 실제 SQLite 장애로 재는 실패 폐쇄, WAL 작업 사본·report 의 빈틈.

1단계 시험의 DB 읽기 장애는 Store 메서드를 바꿔 끼운 모의였다. 여기서는 Store·Broker·감시견 코드를 그대로 두고
임시 DB 파일 자체를 망가뜨린다.
- 손상: 매매 프로세스가 연결을 연 채로 orders 표 페이지를 0xff 로 덮고, 다른 연결의 쓰기로 WAL 을 바꿔 페이지 캐시를
  무효화한다 -> Store.order 가 실제 sqlite3.DatabaseError("database disk image is malformed") 를 낸다. kv 표는
  멀쩡하므로 HALT 기록(kv) 은 되고 주문 행 기록만 실패한다. 원래 페이지를 되돌리면 실제로 복구된다.
- 권한: 열린 연결에는 영향이 없다(파일 설명자). 재시작 때 Store 를 열지 못하면 매매 프로세스가 시작하지 않는다.
- 배타 잠금: WAL 에서 다른 연결이 열려 있으면 locking_mode=EXCLUSIVE 를 잡을 수 없다(실측). 매매 프로세스가 멈춘
  사이에 다른 프로세스가 배타 잠금을 잡으면 재시작이 busy timeout 뒤 실패한다(주문 0건). 잠금이 풀린 뒤 재시작은 중복
  취소 없이 대조한다.
가짜 키움·임시 SQLite 만 쓴다. 실제/모의 키움·텔레그램·외부 네트워크 0건, 실전 DB·설정 접근 0건.
"""
import json
import os
import sqlite3
import subprocess
import sys
import time
import unittest
from datetime import timedelta
from unittest.mock import patch

from v29live import legacy_check as LC
from v29live.store import Store
from v29live.watchdog import UNVERIFIED_KEY

from . import helpers as H
from .test_cancel_watcher import no_fill
from .test_item71_cancel_record import RISK
from .test_item73 import WAL_WRITER, _Item73, _sha
from .test_round2 import CODE

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
POSIX_NON_ROOT = os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() != 0

EXCLUSIVE_LOCKER = r"""
import sqlite3, sys, time
con = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=1)
try:
    con.execute("pragma locking_mode=EXCLUSIVE")
    con.execute("begin exclusive")
    con.execute("insert or replace into kv(key,value) values('item73_ops_lock','1')")
except sqlite3.Error as e:
    open(sys.argv[2], "w").write("FAIL %s" % e)
    sys.exit(3)
open(sys.argv[2], "w").write("LOCKED")
deadline = time.monotonic() + float(sys.argv[3])
while time.monotonic() < deadline and not __import__("os").path.exists(sys.argv[2] + ".release"):
    time.sleep(0.02)
con.execute("rollback")
con.close()
"""


def _wait_flag(path, proc, timeout=15):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                text = f.read()
            if text:
                return text
        if proc.poll() is not None and not os.path.exists(path):
            return "EXIT %s" % proc.returncode
        time.sleep(0.02)
    return "TIMEOUT"


def orders_root_page(con):
    root = con.execute("select rootpage from sqlite_master where type='table' and name='orders'").fetchone()[0]
    size = con.execute("pragma page_size").fetchone()[0]
    return root, size


def touch_wal(db_path):
    """다른 연결의 쓰기 한 번 (kv 한 행). WAL 이 바뀌면 열린 연결은 다음 읽기에서 페이지 캐시를 버리고 파일을 다시 읽는다."""
    con = sqlite3.connect(db_path, isolation_level=None, timeout=5)
    try:
        con.execute("insert or replace into kv(key,value) values('item73_ops_touch', ?)", (json.dumps(time.time()),))
    finally:
        con.close()


class CorruptOrdersPage:
    """orders 표 루트(잎) 페이지를 0xff 로 덮는다. 나가면 원래 바이트로 되돌린다 (실제 장애·실제 복구)."""

    def __init__(self, store, db_path):
        self.db_path = db_path
        store.con.execute("pragma wal_checkpoint(TRUNCATE)")     # 주문 행을 본 파일로
        self.root, self.size = orders_root_page(store.con)
        with open(db_path, "rb") as f:
            f.seek((self.root - 1) * self.size)
            self.saved = f.read(self.size)

    def corrupt(self):
        with open(self.db_path, "r+b") as f:
            f.seek((self.root - 1) * self.size)
            f.write(b"\xff" * self.size)
            f.flush()
            os.fsync(f.fileno())
        touch_wal(self.db_path)

    def restore(self):
        with open(self.db_path, "r+b") as f:
            f.seek((self.root - 1) * self.size)
            f.write(self.saved)
            f.flush()
            os.fsync(f.fileno())
        touch_wal(self.db_path)


class TestRealDbFailureTrader(_Item73):
    def _accepted(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        fake.fill_policy = no_fill
        runner.tick()
        oid = runner.link(CODE)
        self.assertEqual(runner.store.order(oid)["state"], "ACCEPTED")
        runner.watch_orders()
        return runner, fake, clock, directory, oid

    def test_real_page_corruption_fails_closed_alerts_then_recovers_without_duplicate_cancel(self):
        runner, fake, clock, directory, oid = self._accepted()
        db_path = runner.cfg["db_path"]
        sink = []
        wd = self.make_watchdog(directory, clock, running=True, sink=sink)
        hb = self.hb_writer(runner, clock)
        hb()
        self.assertEqual(self.kinds(wd.check_once(now=clock(), ping=False)), [])
        orders_before = len(fake.sent_orders())

        bad = CorruptOrdersPage(runner.store, db_path)
        bad.corrupt()
        with self.assertRaises(sqlite3.DatabaseError) as cm:       # 모의가 아닌 실제 오류
            runner.store.order(oid)
        self.assertIn("malformed", str(cm.exception))
        self.assertIsNone(runner.store.get("halts"), "kv must stay readable in this scenario")

        clock.set(clock() + timedelta(seconds=3600))                # 취소·총 기한 지남
        runner.watch_orders(force=True)
        self.assertIn(CODE, runner.halts(), "past deadline with unreadable order row must HALT, not WAIT")
        self.assertIn("경과 시간 초과", runner.halts()[CODE])
        self.assertIn(oid, runner.broker.db_unverified())
        self.assertIn("상태 확인 불가", runner.block_reason(CODE, True))
        for _ in range(3):
            clock.set(clock() + timedelta(seconds=60))
            runner.tick()
            runner.watch_orders(force=True)
        self.assertEqual(len(fake.sent_orders()), orders_before, "new order sent while orders table unreadable")
        self.assertEqual(self.cancel_count(fake), 0, "cancel sent without a readable cancel intent")

        payload = runner.heartbeat_payload()
        self.assertEqual([u["id"] for u in payload["db"]["order_unverified"]], [oid])
        hb(payload)
        rep = wd.check_once(now=clock(), ping=False)
        self.assertIn("DB_UNAVAILABLE", self.kinds(rep), "watchdog's own read hits the same corruption")
        self.assertIn("malformed", rep["db"]["db_error"])
        clock.set(clock() + timedelta(seconds=31))
        hb(runner.heartbeat_payload())
        rep = wd.check_once(now=clock(), ping=False)
        self.assertIn(UNVERIFIED_KEY, self.kinds(rep))
        self.assertTrue(self.sent(sink, UNVERIFIED_KEY))
        self.assertTrue(self.sent(sink, "DB_UNAVAILABLE"))

        # 실제 복구: 원래 페이지로 되돌림 -> 대조(취소 1건 -> 키움에서 취소 확인 -> DONE 0주). 재취소 없음.
        bad.restore()
        self.assertEqual(runner.store.order(oid)["state"], "ACCEPTED")
        runner.watch_orders(force=True)
        runner.watch_orders(force=True)
        self.assertEqual(runner.store.order(oid)["state"], "DONE")
        self.assertEqual(self.cancel_count(fake), 1)
        self.assertEqual(runner.broker.db_unverified(), {})
        self.assertIn(CODE, runner.halts(), "HALT stays until a person clears it")
        for _ in range(2):
            clock.set(clock() + timedelta(seconds=10))
            hb(runner.heartbeat_payload())
            wd.check_once(now=clock(), ping=False)
        rec = self.sent(sink, "RECOVERED:" + UNVERIFIED_KEY)
        self.assertTrue(rec, [p.get("kind") for p in sink])
        self.assertIn("계좌 대조는 이 알림으로 확정되지 않음", rec[0]["msg"])
        self.assertTrue(self.sent(sink, "RECOVERED:DB_UNAVAILABLE"))
        self.assert_clean_invariants(runner, fake)

    def test_real_corruption_before_deadline_waits_and_blocks_new_orders(self):
        runner, fake, clock, directory, oid = self._accepted()
        bad = CorruptOrdersPage(runner.store, runner.cfg["db_path"])
        bad.corrupt()
        clock.set(clock() + timedelta(seconds=20))
        runner.watch_orders(force=True)
        self.assertNotIn(CODE, runner.halts())
        self.assertIn(oid, runner.broker.db_unverified())
        sent = len(fake.sent_orders())
        for _ in range(2):
            clock.set(clock() + timedelta(seconds=5))
            runner.tick()
        self.assertEqual(len(fake.sent_orders()), sent)
        bad.restore()
        runner.watch_orders(force=True)
        self.assertEqual(runner.broker.db_unverified(), {}, "gate must clear after a DB-error-free reconciliation")
        self.assertEqual(self.cancel_count(fake), 0)

    @unittest.skipUnless(POSIX_NON_ROOT, "POSIX non-root only")
    def test_permission_loss_running_is_harmless_restart_refuses_to_start(self):
        runner, fake, clock, directory, oid = self._accepted()
        db_path = runner.cfg["db_path"]
        modes = {}
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(db_path + suffix):
                modes[suffix] = os.stat(db_path + suffix).st_mode & 0o777
                os.chmod(db_path + suffix, 0)
        self.addCleanup(lambda: [os.chmod(db_path + s, m) for s, m in modes.items() if os.path.exists(db_path + s)])
        # 열린 연결(파일 설명자)은 권한 변경에 영향받지 않는다: 오탐 HALT·차단 없음.
        runner.store.order(oid)
        runner.watch_orders(force=True)
        self.assertEqual(runner.broker.db_unverified(), {})
        self.assertNotIn(CODE, runner.halts())
        snap = runner.store.health.snapshot()
        self.assertIsNone(snap["read_fail_since"])
        self.assertIsNone(snap["write_fail_since"])
        calls_before = len(fake.calls)
        runner.store.close()
        with self.assertRaises(sqlite3.OperationalError):
            H.make(directory, {CODE: []}, start=clock() + timedelta(seconds=30), fake=fake, risk=RISK)
        self.assertEqual(len(fake.calls), calls_before, "a process that cannot open its DB must not call Kiwoom")
        for s, m in modes.items():
            if os.path.exists(db_path + s):
                os.chmod(db_path + s, m)
        recovered, clock, _ = self.restart(runner, fake, clock, directory, seconds=60, risk=RISK)
        recovered.watch_orders(force=True)
        recovered.watch_orders(force=True)
        self.assertEqual(recovered.store.order(oid)["state"], "DONE")
        self.assertEqual(self.cancel_count(fake), 1)
        self.assert_clean_invariants(recovered, fake)

    def test_exclusive_lock_cannot_be_taken_while_running_and_blocks_restart(self):
        runner, fake, clock, directory, oid = self._accepted()
        db_path = runner.cfg["db_path"]
        flag = os.path.join(directory, "excl.flag")
        # 1) 매매 프로세스 연결이 열려 있으면 WAL 에서 배타 잠금을 잡지 못한다 (실측).
        p = subprocess.Popen([sys.executable, "-c", EXCLUSIVE_LOCKER, db_path, flag, "5"])
        self.addCleanup(lambda: p.poll() is None and p.kill())
        got = _wait_flag(flag, p)
        p.wait(timeout=20)
        self.assertTrue(got.startswith("FAIL") and "locked" in got, got)
        runner.store.order(oid)
        os.remove(flag)

        # 2) 매매 프로세스가 멈춘 사이 다른 프로세스가 배타 잠금 -> 재시작은 busy timeout 뒤 실패, 키움 호출 0건.
        runner.store.close()
        p = subprocess.Popen([sys.executable, "-c", EXCLUSIVE_LOCKER, db_path, flag, "60"])
        self.addCleanup(lambda: p.poll() is None and p.kill())
        self.assertEqual(_wait_flag(flag, p), "LOCKED")
        calls_before = len(fake.calls)
        t0 = time.monotonic()
        with patch.object(Store, "BUSY_TIMEOUT_MS", 300):
            with self.assertRaises(sqlite3.OperationalError) as cm:
                H.make(directory, {CODE: []}, start=clock() + timedelta(seconds=30), fake=fake, risk=RISK)
        took = time.monotonic() - t0
        self.assertIn("locked", str(cm.exception))
        self.assertLess(took, 5.0)
        self.assertEqual(len(fake.calls), calls_before)
        with open(flag + ".release", "w") as f:
            f.write("1")
        p.wait(timeout=20)
        self.assertEqual(p.returncode, 0)

        # 3) 잠금이 풀린 뒤 재시작: 중복 취소 없이 대조.
        recovered, clock, _ = self.restart(runner, fake, clock, directory, seconds=3600, risk=RISK)
        recovered.watch_orders(force=True)
        recovered.watch_orders(force=True)
        self.assertEqual(recovered.store.order(oid)["state"], "DONE")
        self.assertEqual(self.cancel_count(fake), 1)
        self.assert_clean_invariants(recovered, fake)


class TestWalCopyGaps(unittest.TestCase):
    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        self.orig_dir = os.path.join(tmp.name, "service")
        self.work_dir = os.path.join(tmp.name, "work")
        os.mkdir(self.orig_dir)
        os.mkdir(self.work_dir)
        self.src = os.path.join(self.orig_dir, "v29.db")
        self.dst = os.path.join(self.work_dir, "v29-work.db")

    def listing(self):
        return {n: _sha(os.path.join(self.orig_dir, n)) for n in sorted(os.listdir(self.orig_dir))}

    def assert_no_output(self):
        self.assertEqual(os.listdir(self.work_dir), [], "copy or staging files left behind")

    def test_corrupted_source_is_refused_without_leftovers(self):
        s = Store(self.src)
        for i in range(5):
            s.new_order(CODE, "B", 1, 100, "ACCEPTED", "2026-12-13T09:00:00+09:00", "2026-12-13", 540, "mock")
        s.con.execute("pragma wal_checkpoint(TRUNCATE)")
        root, size = orders_root_page(s.con)
        s.close()
        with open(self.src, "r+b") as f:
            f.seek((root - 1) * size)
            f.write(b"\xff" * size)
        before = self.listing()
        # quick_check 가 결과 행 대신 DatabaseError 를 내는 손상도 있다 (이 경우): 어느 쪽이든 거부·정리.
        with self.assertRaises((LC.RefuseError, sqlite3.DatabaseError)):
            LC.make_copy(self.src, self.dst)
        self.assert_no_output()
        self.assertEqual(self.listing(), before)
        self.assertEqual(LC.main(["copy", "--src", self.src, "--dst", self.dst, "--no-lock"]), LC.EXIT_REFUSE)
        self.assert_no_output()

    def test_torn_wal_tail_keeps_last_committed_state_and_original_unchanged(self):
        subprocess.run([sys.executable, "-c", WAL_WRITER, self.src, REPO], check=True, timeout=60)
        full = os.path.getsize(self.src + "-wal")
        # WAL_WRITER 의 마지막 커밋(kv item73_latest) 프레임 중간을 자른다: 비정상 종료 중 쓰다 만 꼬리.
        torn_dir = os.path.join(self.orig_dir, "torn")
        os.mkdir(torn_dir)
        torn = os.path.join(torn_dir, "v29.db")
        with open(self.src, "rb") as a, open(torn, "wb") as b:
            b.write(a.read())
        with open(self.src + "-wal", "rb") as a, open(torn + "-wal", "wb") as b:
            b.write(a.read()[:full - 100])
        before = {n: _sha(os.path.join(torn_dir, n)) for n in sorted(os.listdir(torn_dir))}
        LC.make_copy(torn, self.dst)
        self.assertEqual({n: _sha(os.path.join(torn_dir, n)) for n in sorted(os.listdir(torn_dir))}, before)
        con = sqlite3.connect(LC._uri(self.dst, immutable=True), uri=True)
        try:
            self.assertEqual(con.execute("pragma quick_check").fetchone()[0], "ok")
            latest = con.execute("select value from kv where key='item73_latest'").fetchone()
            orders = con.execute("select count(*) from orders").fetchone()[0]
        finally:
            con.close()
        self.assertIsNone(latest, "torn last commit must not appear")
        self.assertEqual(orders, 1, "earlier commits in the WAL must survive")

    def test_hot_journal_and_bad_destinations_refused_without_touching_source(self):
        subprocess.run([sys.executable, "-c", WAL_WRITER, self.src, REPO], check=True, timeout=60)
        before = self.listing()
        for bad in (self.src, self.src + "-wal", self.src + "-shm", os.path.join(self.work_dir, "missing", "x.db")):
            with self.assertRaises(LC.RefuseError):
                LC.make_copy(self.src, bad)
        with open(self.dst + "-wal", "wb") as f:
            f.write(b"")
        with self.assertRaises(LC.RefuseError):
            LC.make_copy(self.src, self.dst)
        os.remove(self.dst + "-wal")
        with open(self.src + "-journal", "wb") as f:
            f.write(b"x" * 512)
        with self.assertRaises(LC.RefuseError) as cm:
            LC.make_copy(self.src, self.dst)
        self.assertIn("-journal", str(cm.exception))
        os.remove(self.src + "-journal")
        self.assertEqual(self.listing(), before)
        self.assert_no_output()

    def test_running_service_with_lock_refused_and_open_store_unchanged(self):
        """서비스가 실제로 연결을 연 채(쓰기 없음) --lock 으로 거부. 원본 세 파일 해시 불변."""
        s = Store(self.src)
        self.addCleanup(s.close)
        s.new_order(CODE, "B", 1, 100, "ACCEPTED", "2026-12-13T09:00:00+09:00", "2026-12-13", 540, "mock")
        from v29live.lock import SingleInstance
        lock_path = os.path.join(self.orig_dir, "v29.lock")
        with SingleInstance(lock_path):
            before = self.listing()
            self.assertEqual(LC.main(["copy", "--src", self.src, "--dst", self.dst, "--lock", lock_path]),
                             LC.EXIT_REFUSE)
            self.assertEqual(self.listing(), before)
        self.assert_no_output()


class TestReportEdgeValues(unittest.TestCase):
    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def make(self, name, sql=(), state="CANCELING"):
        p = os.path.join(self.dir, name)
        s = Store(p)
        oid = s.new_order(CODE, "B", 1, 100, state, "2026-12-13T09:00:00+09:00", "2026-12-13", 540, "mock")
        s.put("link:%s" % CODE, oid)
        for q in sql:
            s.con.execute(q, (oid,))
        s.con.execute("pragma wal_checkpoint(TRUNCATE)")
        s.close()
        for suffix in ("-wal", "-shm"):
            if os.path.exists(p + suffix):
                os.remove(p + suffix)
        return p

    def cli(self, p):
        r = subprocess.run([sys.executable, "-X", "utf8", "-m", "v29live.legacy_check", "report", "--db", p],
                           cwd=REPO, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr

    def test_odd_cancel_pending_values_never_exit_zero(self):
        for val in ("2", "-1", "null", "'1'", "'abc'"):
            p = self.make("cp%s.db" % abs(hash(val)),
                          ["update orders set cancel_pending=%s where id=?" % val])
            code, out = self.cli(p)
            self.assertNotEqual(code, 0, (val, out))

    def test_state_spelling_variants_are_undecidable(self):
        for i, st in enumerate(("done", "DONE ", " ACCEPTED", "Halt", "")):
            p = self.make("st%d.db" % i, ["update orders set state='%s' where id=?" % st], state="DONE")
            rep = LC.report(p)
            self.assertEqual(rep["exit_code"], LC.EXIT_UNDECIDABLE, (st, rep["unknown_states"]))
            code, out = self.cli(p)
            self.assertEqual(code, LC.EXIT_UNDECIDABLE, out)

    def test_done_without_apply_is_not_zero(self):
        p = self.make("unapplied.db", ["update orders set settled_at='2026-12-13T09:01:00+09:00', filled_qty=1 "
                                       "where id=?"], state="DONE")
        rep = LC.report(p)
        self.assertEqual(rep["exit_code"], LC.EXIT_RECONCILE)
        self.assertEqual(len(rep["unapplied_done"]), 1)



class TestMeasureSystemdGuards(unittest.TestCase):
    """systemd 측정 모드의 안전 장치만 본다 (이 시험은 systemd 를 부르지 않는다)."""

    def test_refuses_non_synthetic_db_and_non_test_units_before_touching_systemd(self):
        from v29live import measure_db_lock as MD
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        db = os.path.join(tmp.name, "v29.db")
        Store(db).close()
        before = _sha(db)
        with patch.object(MD.subprocess, "run", side_effect=AssertionError("systemd called")):
            with self.assertRaises(MD.Refuse):
                MD.measure_systemd(db, hold_s=1)
            for unit in ("kiwoom-v29-live.service", "v29-item71-test-trader.service", "claude-rc.service"):
                with self.assertRaises(MD.Refuse):
                    MD._sctl("stop", unit)
                with self.assertRaises(MD.Refuse):
                    MD._sd_start_locker(unit, db, db + ".flag", 1)
        self.assertEqual(_sha(db), before)
        self.assertFalse(os.path.exists(db + ".flag"))


if __name__ == "__main__":
    unittest.main()
