"""Item 74 (1/3단계 구현 워커가 넣은 시험): legacy_check DONE 경계 사례와 복사 중 락 유지.

(1) DONE 인데 settled_at 이 없으면(applied_at 유무와 관계없이) 판단 불가(3). applied_at 유무는 따로 표시한다.
    filled_qty 누락·음수·정수 아님·qty 초과도 판단 불가(3). 기준 커밋 9a01fc62 에서는 모두 종료 코드 0 이었다.
(2) copy --lock 은 락을 한 번 확인하고 놓지 않고 복사가 끝날 때까지 쥔다: 복사 중 매매 프로세스 시작(SingleInstance)이
    막힌다. CLI 는 --lock 또는 --no-lock 을 반드시 받는다. 기준 커밋에서는 복사 중 시작이 성공했고 --lock 없이도 0 이었다.
가짜 객체·임시 SQLite·임시 락 파일만 쓴다. 실전 DB·설정·계좌·외부 네트워크 0건.
"""
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from v29live import legacy_check as LC
from v29live.lock import AlreadyRunning, SingleInstance
from v29live.store import Store

from . import helpers as H
from .test_item73_ops import REPO
from .test_round2 import CODE

TRY_START = r"""
import sys
sys.path.insert(0, sys.argv[2])
from v29live.lock import AlreadyRunning, SingleInstance
try:
    SingleInstance(sys.argv[1]).acquire().release()
except AlreadyRunning:
    sys.exit(7)
sys.exit(0)
"""


def _cli(*args):
    r = subprocess.run([sys.executable, "-X", "utf8", "-m", "v29live.legacy_check"] + list(args),
                       cwd=REPO, capture_output=True, text=True, timeout=120)
    return r.returncode, r.stdout, r.stderr


class TestDoneBoundary(unittest.TestCase):
    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.n = 0

    def make(self, sql, qty=1, state="DONE"):
        self.n += 1
        p = os.path.join(self.dir, "c%d.db" % self.n)
        s = Store(p)
        oid = s.new_order(CODE, "B", qty, 100, state, "2026-12-13T09:00:00+09:00", "2026-12-13", 540, "mock")
        for q in sql:
            s.con.execute(q, (oid,))
        s.con.execute("pragma wal_checkpoint(TRUNCATE)")
        s.close()
        for suffix in ("-wal", "-shm"):
            if os.path.exists(p + suffix):
                os.remove(p + suffix)
        return p

    def check(self, sql, want, qty=1):
        p = self.make(sql, qty=qty)
        rep = LC.report(p)
        self.assertEqual(rep["exit_code"], want, (sql, rep))
        code, out, err = _cli("report", "--db", p)
        self.assertEqual(code, want, (sql, out, err))
        return rep, out

    def test_done_without_settled_and_applied_is_undecidable(self):
        """기준 커밋 재현: 종료 코드 0 이었다."""
        rep, out = self.check(["update orders set filled_qty=1 where id=?"], LC.EXIT_UNDECIDABLE)
        self.assertEqual(len(rep["done_without_settled"]), 1)
        self.assertTrue(rep["done_without_settled"][0]["applied_missing"])
        self.assertEqual(rep["unapplied_done"], [])
        self.assertIn("정리 시각 없는 DONE", out)
        self.assertIn("applied_at 도 없음", out)

    def test_done_without_settled_but_applied_is_undecidable_and_shown_separately(self):
        rep, out = self.check(["update orders set filled_qty=1, applied_at='2026-12-13T09:02:00+09:00' where id=?"],
                              LC.EXIT_UNDECIDABLE)
        self.assertFalse(rep["done_without_settled"][0]["applied_missing"])
        self.assertIn("applied_at=2026-12-13T09:02:00+09:00", out)
        self.assertNotIn("applied_at 도 없음", out)

    def test_blank_settled_is_treated_as_missing(self):
        for v in ("''", "'  '"):
            rep, _ = self.check(["update orders set filled_qty=1, settled_at=%s where id=?" % v], LC.EXIT_UNDECIDABLE)
            self.assertEqual(len(rep["done_without_settled"]), 1)

    def test_settled_without_applied_is_reconcile(self):
        rep, out = self.check(["update orders set filled_qty=1, settled_at='2026-12-13T09:01:00+09:00' where id=?"],
                              LC.EXIT_RECONCILE)
        self.assertEqual(len(rep["unapplied_done"]), 1)
        self.assertEqual(rep["done_without_settled"], [])
        self.assertIn("미반영 체결", out)

    def test_settled_and_applied_is_clean(self):
        for f in (0, 1):
            self.check(["update orders set filled_qty=%d, settled_at='t1', applied_at='t2' where id=?" % f],
                       LC.EXIT_OK)

    def test_bad_filled_qty_is_undecidable(self):
        """filled_qty 누락·음수·정수 아님·qty 초과: 기준 커밋에서는 모두 0 이었다."""
        for v in ("null", "-1", "'abc'", "'1x'", "1.5", "3", "x'01'"):  # '1' 은 정수 친화성으로 1 이 된다
            rep, out = self.check(["update orders set filled_qty=%s, settled_at='t1', applied_at='t2' where id=?" % v],
                                  LC.EXIT_UNDECIDABLE, qty=2)
            self.assertEqual(len(rep["bad_filled_qty"]), 1, v)
            self.assertIn("비정상 filled_qty", out)

    def test_bad_qty_with_filled_is_undecidable(self):
        for q in ("0", "-2", "null"):
            self.check(["update orders set qty=%s, filled_qty=0, settled_at='t1', applied_at='t2' where id=?" % q],
                       LC.EXIT_UNDECIDABLE)

    def test_json_output_carries_new_lists(self):
        p = self.make(["update orders set filled_qty=-1 where id=?"])
        code, out, _ = _cli("report", "--db", p, "--json")
        self.assertEqual(code, LC.EXIT_UNDECIDABLE)
        self.assertIn('"done_without_settled"', out)
        self.assertIn('"bad_filled_qty"', out)


class TestCopyHoldsLock(unittest.TestCase):
    def setUp(self):
        tmp = H.tmpdir()
        self.addCleanup(tmp.cleanup)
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
        SingleInstance(self.lock).acquire().release()     # 서비스가 한 번 실행되고 멈춘 상태 (락 파일 남음)
        with open(self.lock, "rb") as f:
            self.lock_bytes = f.read()

    def try_start(self):
        """별도 프로세스에서 매매 프로세스와 같은 방식(SingleInstance)으로 시작을 시도. 7 = 이미 실행 중으로 막힘."""
        return subprocess.run([sys.executable, "-c", TRY_START, self.lock, REPO], timeout=60).returncode

    def test_service_start_is_blocked_at_every_step_of_the_copy(self):
        """기준 커밋 재현: 락을 확인만 하고 놓아서 복사 중 시작이 성공했다."""
        seen = []
        real_copy, real_sha = LC.shutil.copyfile, LC._sha256

        def copy_probe(a, b, *k, **kw):
            seen.append(("copyfile", self.try_start()))
            return real_copy(a, b, *k, **kw)

        def sha_probe(p):
            seen.append(("sha256", self.try_start()))
            return real_sha(p)

        with patch.object(LC.shutil, "copyfile", side_effect=copy_probe), \
                patch.object(LC, "_sha256", side_effect=sha_probe):
            self.assertEqual(LC.main(["copy", "--src", self.src, "--dst", self.dst, "--lock", self.lock]), LC.EXIT_OK)
        self.assertTrue(seen)
        self.assertTrue(any(k == "sha256" for k, _ in seen))
        self.assertEqual([c for _, c in seen], [7] * len(seen), seen)
        with open(self.lock, "rb") as f:      # 락 파일 내용(pid)은 고치지 않는다
            self.assertEqual(f.read(), self.lock_bytes)
        # 끝나면 놓는다: 서비스를 다시 시작할 수 있다.
        self.assertEqual(self.try_start(), 0)

    def test_in_process_start_is_blocked_too(self):
        real = LC.shutil.copyfile
        calls = []

        def probe(a, b, *k, **kw):
            try:
                SingleInstance(self.lock).acquire().release()
                calls.append("acquired")
            except AlreadyRunning:
                calls.append("blocked")
            return real(a, b, *k, **kw)

        with patch.object(LC.shutil, "copyfile", side_effect=probe):
            LC.make_copy(self.src, self.dst, lock_path=self.lock)
        self.assertEqual(set(calls), {"blocked"})

    def test_lock_released_after_refusal(self):
        real = LC.shutil.copyfile

        def copy_then_write(a, b, *k, **kw):
            out = real(a, b, *k, **kw)
            with open(a, "ab") as f:     # 복사 중 원본이 바뀜 -> 거부
                f.write(b"\0" * 16)
            return out

        with patch.object(LC.shutil, "copyfile", side_effect=copy_then_write):
            with self.assertRaises(LC.RefuseError):
                LC.make_copy(self.src, self.dst, lock_path=self.lock)
        self.assertEqual(os.listdir(self.work_dir), [])
        self.assertEqual(self.try_start(), 0, "lock must be released after a refused copy")

    def test_running_service_refused_and_lock_not_stolen(self):
        with SingleInstance(self.lock):
            self.assertEqual(LC.main(["copy", "--src", self.src, "--dst", self.dst, "--lock", self.lock]),
                             LC.EXIT_REFUSE)
            self.assertEqual(self.try_start(), 7)
        self.assertEqual(os.listdir(self.work_dir), [])

    def test_cli_requires_lock_or_explicit_no_lock(self):
        code, out, err = _cli("copy", "--src", self.src, "--dst", self.dst)
        self.assertEqual(code, LC.EXIT_REFUSE, err)
        self.assertIn("--lock", err)
        self.assertEqual(os.listdir(self.work_dir), [])
        code, out, err = _cli("copy", "--src", self.src, "--dst", self.dst, "--lock", self.lock, "--no-lock")
        self.assertEqual(code, 2, err)      # argparse: 둘을 함께 줄 수 없음
        self.assertEqual(os.listdir(self.work_dir), [])
        code, out, err = _cli("copy", "--src", self.src, "--dst", self.dst, "--no-lock")
        self.assertEqual(code, LC.EXIT_OK, err)
        self.assertIn("경고: --no-lock", err)
        self.assertTrue(os.path.exists(self.dst))

    def test_cli_with_lock_succeeds_and_does_not_create_lock_file(self):
        missing = os.path.join(self.orig_dir, "other.lock")
        code, _, err = _cli("copy", "--src", self.src, "--dst", self.dst, "--lock", missing)
        self.assertEqual(code, LC.EXIT_REFUSE, err)
        self.assertFalse(os.path.exists(missing))
        code, _, err = _cli("copy", "--src", self.src, "--dst", self.dst, "--lock", self.lock)
        self.assertEqual(code, LC.EXIT_OK, err)


if __name__ == "__main__":
    unittest.main()
