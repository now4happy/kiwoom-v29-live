"""Round 2 fault injection through the runner and the in-process Kiwoom transport."""
import unittest
from datetime import datetime, timedelta

from v29live import engine_v29 as v29
from v29live.runner import KST

from . import helpers as H

DAY = "2025-06-02"
CODE, OTHER = "475050", "069500"
START = datetime(2025, 6, 2, 9, 7, 3, tzinfo=KST)
BARS = [(DAY, m, 10000, 10010, 9990, 10000, 100) for m in range(541, 570)]


class Round2(unittest.TestCase):
    def setUp(self):
        self.temp = H.tmpdir()
        self.addCleanup(self.temp.cleanup)
        self.bars = {CODE: list(BARS), OTHER: BARS}
        self.runner, self.fake, self.clock = self.start_runner()

    def start_runner(self, fake=None, start=START, multisymbol=False, **options):
        if multisymbol:
            options["symbols"] = [dict(code=c, seed=1_000_000, core_ratio=0.19, etf=True, market="KOSPI")
                                  for c in (CODE, OTHER)]
        runner, fake, clock = H.make(self.temp.name, self.bars, start=start, fake=fake, **options)
        self.addCleanup(runner.store.close)
        runner.start()
        return runner, fake, clock

    def advance(self, cycles):
        for _ in range(cycles):
            self.clock.set(self.clock() + timedelta(minutes=1))
            self.runner.tick()

    def assert_pending(self, oid, state="CANCELING"):
        self.assertEqual(self.runner.link(CODE), oid)
        self.assertEqual(self.runner.store.order(oid)["state"], state)
        self.assertIsNotNone(self.runner.traders[CODE].e.pending)
        self.assertEqual(len(self.fake.sent_orders()), 1)

    def test_empty_history_blocks_new_order_despite_fills(self):
        self.runner.tick()
        oid = self.runner.link(CODE)
        self.fake.hide_order_history = True
        self.advance(2)
        self.assertTrue(self.fake.fill_rows)
        self.assert_pending(oid)
        self.advance(5)
        self.assert_pending(oid)
        self.assertIn(CODE, self.runner.halts())
        self.fake.hide_order_history = False
        self.advance(1)
        self.assertEqual(self.runner.store.order(oid)["state"], "DONE")

    def test_delayed_fill_query_blocks_new_order_until_partial_fill_confirmed(self):
        self.fake.partial = 2
        self.runner.tick()
        oid = self.runner.link(CODE)
        self.fake.delay_fills = True
        self.advance(3)
        self.assertEqual(self.fake.hold[CODE], 2)
        self.assertEqual(self.runner.traders[CODE].e.shares, 0)
        self.assert_pending(oid)
        self.fake.delay_fills = False
        self.advance(1)
        self.assertEqual(self.runner.store.order(oid)["state"], "DONE")
        self.assertEqual(self.runner.traders[CODE].e.shares, 2)
        self.assertEqual([a for a, _ in self.fake.calls].count("kt10003"), 1)

    def test_unknown_cancel_response_blocks_new_order_across_cycles(self):
        self.runner.tick()
        oid = self.runner.link(CODE)
        self.fake.timeout_before_cancel = True
        self.advance(2)
        self.assert_pending(oid)
        self.advance(5)
        self.assert_pending(oid)
        self.assertIn(CODE, self.runner.halts())
        self.assertIn("응답 불명", self.runner.store.order(oid)["note"])
        self.assertEqual([a for a, _ in self.fake.calls].count("kt10003"), 1)

    def test_missing_tradeable_quantity_blocks_sell_at_broker(self):
        t = self.runner.traders[CODE]
        lot = v29.Lot(5, 9000, 1, 0, 0)
        self.fake.hold[CODE] = 5
        self.fake.omit_sellable_quantity = True
        oid, reason = self.runner.broker.prepare(CODE, ("S", 10000, [lot], "RATCHET"), DAY,
                                                 547, self.clock(), lot.q)
        self.assertIn("trde_able_qty", reason)
        self.assertEqual(self.runner.store.order(oid)["state"], "BLOCKED")
        self.assertEqual(self.runner.broker.send(oid), "BLOCKED")
        self.assertEqual(self.fake.sent_orders(), [])

    def test_empty_and_malformed_tradeable_quantities_block_sell(self):
        send_holdings = self.fake.api_kt00018
        self.fake.hold[CODE] = 5
        lot = v29.Lot(5, 9000, 1, 0, 0)
        for value in ("", " ", "invalid", "5.5", "-5", None):
            with self.subTest(value=value):
                def holdings(body):
                    data, headers = send_holdings(body)
                    data["acnt_evlt_remn_indv_tot"][0]["trde_able_qty"] = value
                    return data, headers

                self.fake.api_kt00018 = holdings
                _, reason = self.runner.broker.prepare(CODE, ("S", 10000, [lot], "RATCHET"), DAY,
                                                       547, self.clock(), lot.q)
                self.assertIn("trde_able_qty", reason)
        self.assertEqual(self.fake.sent_orders(), [])

    def test_unresolved_order_remains_linked_on_next_session(self):
        self.fake.timeout_before_accept = 1
        self.runner.tick()
        oid = self.runner.link(CODE)
        tomorrow = "2025-06-03"
        self.bars[CODE].extend((tomorrow, *bar[1:]) for bar in BARS)
        self.fake._idx.clear()
        self.clock.set(START + timedelta(days=1))
        self.runner.tick()
        self.assert_pending(oid, "HALT")
        self.assertIn(CODE, self.runner.halts())
        self.assertEqual(self.runner.traders[CODE].e.day, DAY)

    def test_unknown_order_halt_survives_restart_and_reconciles_late_evidence(self):
        # Opt-in regression: late evidence is linked only with risk.unknown_order_link="sole_candidate".
        self.runner.store.close()
        self.runner, self.fake, self.clock = self.start_runner(risk=dict(H.SOLE_CANDIDATE))
        self.fake.timeout_after_accept = 1
        self.runner.tick()
        oid = self.runner.link(CODE)
        self.fake.hide_open_orders = self.fake.hide_order_history = True
        self.advance(4)
        self.assert_pending(oid, "HALT")
        self.assertIn(CODE, self.runner.halts())
        self.runner.store.close()
        self.runner, _, self.clock = self.start_runner(self.fake, self.clock() + timedelta(minutes=1),
                                                       risk=dict(H.SOLE_CANDIDATE))
        self.runner.tick()
        self.assert_pending(oid, "HALT")
        self.assertIn(CODE, self.runner.halts())
        self.fake.hide_open_orders = self.fake.hide_order_history = False
        self.advance(1)
        self.assertIsNone(self.runner.link(CODE))
        self.assertEqual(self.runner.store.order(oid)["state"], "DONE")
        self.assertEqual(self.runner.traders[CODE].e.shares, self.fake.hold[CODE])
        self.assertEqual(len(self.fake.sent_orders()), 1)

    def test_multisymbol_tick_isolates_pending_order_and_respects_schedule(self):
        self.runner.store.close()
        self.runner, self.fake, self.clock = self.start_runner(multisymbol=True)
        self.fake.timeout_before_accept = 1
        self.assertEqual(self.runner.tick(), 14)
        first = self.runner.link(CODE)
        orders = [body["stk_cd"] for _, body in self.fake.sent_orders()]
        self.assertEqual(orders, [CODE, OTHER])
        quote_calls = sum(a == "ka10080" for a, _ in self.fake.calls)
        self.clock.set(START + timedelta(seconds=59))
        self.assertEqual(self.runner.tick(), 0)
        # Quote polling respects next_poll schedule while independent watcher checks open orders without cancelling.
        self.assertEqual(sum(a == "ka10080" for a, _ in self.fake.calls), quote_calls)
        self.assertEqual(sum(a == "kt10003" for a, _ in self.fake.calls), 0)
        self.clock.set(START + timedelta(minutes=1))
        self.assertEqual(self.runner.tick(), 2)
        self.assertEqual(self.runner.link(CODE), first)
        self.assertEqual(self.runner.store.order(first)["state"], "UNKNOWN")
        self.assertGreater(self.runner.traders[OTHER].e.shares, 0)
        self.assertEqual(sum(b["stk_cd"] == CODE for _, b in self.fake.sent_orders()), 1)
        self.assertEqual(self.runner.halts(), {})
