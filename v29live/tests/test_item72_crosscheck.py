"""Item 72 (3/3단계 교차 검증 워커가 넣은 시험): 감시기(CancelWatcher)의 감시 기한 저장 실패.

교차 검증의 결함 주입에서, CancelWatcher._try_write 가 DB 오류를 다시 던지게 바꿔도(= 3096dc7 의 동작) 기존 시험이
모두 통과했다. 감시 기한(watch_deadline_at)이 비어 있는 주문을 감시 시작 때 DB 가 잠긴 채로 감시하는 경로를
시험하는 것이 없었기 때문이다. 이 시험은 그 경로에서 감시 주기가 예외로 끝나지 않고, 취소 결과가 확정되지 않은
주문을 같은 주기에서 HALT(신규 주문 차단)하며, 취소를 다시 보내지 않는지 본다.

가짜 키움·임시 SQLite 만 쓴다. DB 잠금은 Store.update_order 를 OperationalError 로 바꿔 흉내 낸다(실제 잠금 대기 없음).
"""
import sqlite3
import unittest
from datetime import timedelta
from unittest.mock import patch

from .test_cancel_watcher import no_fill
from .test_item71_cancel_record import RISK
from .test_item72_db_outage import _Item72
from .test_round2 import CODE


class TestWatcherDeadlineWriteFailure(_Item72):
    def test_watch_deadline_write_failure_does_not_end_cycle_and_halts(self):
        runner, fake, clock, directory, _ = self.open_runner(risk=RISK)
        fake.fill_policy = no_fill
        runner.tick()
        oid = runner.link(CODE)
        clock.set(clock() + timedelta(seconds=60))
        # 취소 의도만 기록되고 결과는 없음(전송 전 종료와 같은 디스크 상태). 감시 기한은 아직 저장되지 않음.
        self.assertTrue(runner.store.claim_cancel(oid, clock().isoformat(timespec="seconds")))
        runner.store.update_order(oid, watch_deadline_at=None)
        self.assertIsNone(runner.store.order(oid)["watch_deadline_at"])
        self.assertNotIn(CODE, runner.halts())

        with patch.object(runner.store, "update_order",
                          side_effect=sqlite3.OperationalError("database is locked")) as upd:
            runner.watch_orders(force=True)      # 3096dc7 동작이면 여기서 OperationalError
        self.assertTrue(any("watch_deadline_at" in c.kwargs for c in upd.call_args_list),
                        "watch-deadline write path was not exercised")
        self.assertIn(CODE, runner.halts(), "cancel-unconfirmed order not halted in the same cycle")
        self.assertEqual(self.cancel_count(fake), 0, "re-cancel while cancel state unknown")
        self.assertEqual(len(fake.sent_orders()), 1, "new order sent")   # 처음 주문 1건만


if __name__ == "__main__":
    unittest.main()
