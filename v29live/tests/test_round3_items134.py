"""Round 3 verification items 1, 3 and 4 (FakeKiwoom + SQLite only, no network, no real orders).

1. Sole same-condition REST candidate, missing identity fields, shared-symbol rule violation.
3. Delay and cancel clock: >= 63 s delays and poll failures with and without a new bar, stale quote during
   pre-order broker reads. Set V29_TIMELINE=1 to print the recorded bar/decision/submit/cancel timestamps.
4. Process interruption at every order lifecycle stage followed by a SQLite restart.
"""
import json
import os
import unittest
from datetime import timedelta
from unittest.mock import patch
from urllib.error import URLError

from v29live.kiwoom_client import KiwoomError

from . import helpers as H
from .fake_kiwoom import FAKE_ACCOUNT
from .test_round2 import BARS, CODE, START

TIMELINE = bool(os.environ.get("V29_TIMELINE"))


class HardStop(BaseException):
    """Simulated process kill: not caught by the runner's Exception handlers."""


def no_fill(order):
    return 0, 0


class Base(unittest.TestCase):
    def open_runner(self, directory=None, fake=None, at=START, **over):
        if directory is None:
            tmp = H.tmpdir()
            self.addCleanup(tmp.cleanup)
            directory = tmp.name
        runner, fake, clock = H.make(directory, {CODE: list(BARS)}, start=at, fake=fake, **over)
        self.addCleanup(runner.store.close)
        runner.start()
        return runner, fake, clock, directory

    def restart(self, runner, fake, clock, directory, seconds=60, **over):
        runner.store.close()
        recovered, fake, clock, _ = self.open_runner(directory, fake, clock() + timedelta(seconds=seconds), **over)
        return recovered, clock

    @staticmethod
    def advance(runner, clock, seconds=60):
        clock.set(clock() + timedelta(seconds=seconds))
        return runner.tick()

    @staticmethod
    def count(fake, api):
        return sum(a == api for a, _ in fake.calls)

    @staticmethod
    def strip_fields(fake, api, list_key, *fields):
        original = getattr(fake, "api_" + api)

        def stripped(body):
            data, headers = original(body)
            for row in data[list_key]:
                for field in fields:
                    row.pop(field, None)
            return data, headers

        setattr(fake, "api_" + api, stripped)

    def assert_ledger_invariants(self, runner, fake):
        """Every POST has a ledger row marked before it (submitted_at; a crash may leave a mark without a POST);
        every cancel POST has a recorded cancel intent and no order is cancelled twice."""
        rows = runner.store.con.execute("select id, submitted_at, cancel_at, ord_no from orders").fetchall()
        self.assertLessEqual(len(fake.sent_orders()), sum(r[1] is not None for r in rows))
        cancels = [body["orig_ord_no"].lstrip("0") for api, body in fake.calls if api == "kt10003"]
        self.assertEqual(len(cancels), len(set(cancels)), "duplicate cancel")
        intents = {str(r[3]).lstrip("0") for r in rows if r[2] is not None}
        self.assertTrue(set(cancels) <= intents, "cancel sent without recorded intent")


def timeline(runner, fake, label):
    rows = runner.store.con.execute(
        "select id, bar_day, bar_m, state, created_at, submitted_at, cancel_at, ord_no, note from orders order by id"
    ).fetchall()
    out = []
    for oid, day, m, state, created, submitted, cancel_at, ord_no, note in rows:
        bar_end = "%s %02d:%02d:00" % (day, m // 60, m % 60) if m is not None else "-"
        cancel_fake = [o["at"].strftime("%H:%M:%S") for o in fake.orders.values()
                       if o.get("kind") == "cancel" and ord_no and o["orig"].lstrip("0") == str(ord_no).lstrip("0")]
        out.append(dict(id=oid, bar_end=bar_end, decided=created, submitted=submitted, cancel_intent=cancel_at,
                        cancel_at_fake=cancel_fake[0] if cancel_fake else None, state=state, note=(note or "")[:60]))
    if TIMELINE:
        print("\n[timeline] " + label)
        for row in out:
            print("  " + " | ".join("%s=%s" % kv for kv in row.items()))
    return out


# ---------------------------------------------------------------- item 1
class SoleRestCandidate(Base):
    def test_known_unsent_request_with_sole_external_rest_order_halts(self):
        """Connection refused (provably not sent) + same account/conditions external REST order -> no link, HALT."""
        runner, fake, clock, _ = self.open_runner()
        fake.fill_policy = no_fill
        external = []

        def refused(body):
            external.append(fake._accept("B", body))          # another REST client, same account/conditions
            raise URLError(ConnectionRefusedError(10061, "refused"))

        with patch.object(fake, "api_kt10000", side_effect=refused):
            runner.tick()
        oid = runner.link(CODE)
        self.assertEqual(runner.store.order(oid)["state"], "REJECTED")
        self.assertIn("접수 안 됨", runner.store.order(oid)["note"])
        for _ in range(4):
            self.advance(runner, clock)
        self.assertIsNone(runner.store.order(oid)["ord_no"])
        self.assertIn("이 프로그램 것이 아닌 미체결", runner.halts()[CODE])
        self.assertEqual(len(fake.sent_orders()), 1)          # only the refused attempt, never re-sent
        self.assertEqual(self.count(fake, "kt10003"), 0)      # the external order is never cancelled
        self.assertEqual(fake.orders[external[0]]["remain"], fake.orders[external[0]]["qty"])
        self.assertEqual(runner.traders[CODE].e.shares, 0)
        self.assert_ledger_invariants(runner, fake)
        timeline(runner, fake, "item1 refused + external REST")

    def observe(self, scenario, **over):
        """Run one response-lost order and return (runner, fake, clock, oid, broker view without ord_no)."""
        runner, fake, clock, _ = self.open_runner(**over)
        fake.fill_policy = no_fill
        if scenario == "accepted_response_lost":
            fake.timeout_after_accept = 1
            runner.tick()
        else:                                                   # not accepted + external REST with same body
            fake.timeout_before_accept = 1
            runner.tick()
            api, body = fake.sent_orders()[0]
            fake._accept("B", body)
        view = []
        for api, key in (("ka10075", "oso"), ("kt00007", "acnt_ord_cntr_prps_dtl")):
            data, _ = getattr(fake, "api_" + api)({})
            view.append([{k: v for k, v in row.items() if k not in ("ord_no", "ori_ord")} for row in data[key]])
        return runner, fake, clock, runner.link(CODE), view

    def test_unaccepted_request_and_sole_external_rest_is_wire_identical(self):
        """Ambiguous timeout: Kiwoom returns the same rows whether the order is ours or an external REST order."""
        sole = dict(H.SOLE_CANDIDATE)
        legit = self.observe("accepted_response_lost", risk=sole)
        foreign = self.observe("unaccepted_plus_external_rest", risk=sole)
        self.assertEqual(legit[4], foreign[4])
        # Opt-in sole_candidate mode: the order number is linked in BOTH cases (operating rule assumption),
        # i.e. the external REST order is mis-linked. This is why the default is "halt".
        for runner, fake, clock, oid, _ in (legit, foreign):
            self.advance(runner, clock)
            self.assertEqual(runner.store.order(oid)["ord_no"], "0001001")
            self.assertEqual(self.count(fake, "kt10003"), 1)
            self.assert_ledger_invariants(runner, fake)

    def test_unknown_order_link_halt_mode_never_links(self):
        for scenario in ("accepted_response_lost", "unaccepted_plus_external_rest"):
            with self.subTest(scenario=scenario):
                runner, fake, clock, oid, _ = self.observe(scenario, risk={"unknown_order_link": "halt"})
                for _ in range(3):
                    self.advance(runner, clock)
                order = runner.store.order(oid)
                self.assertEqual(order["state"], "HALT")
                self.assertIsNone(order["ord_no"])
                self.assertIn("unknown_order_link=halt", runner.halts()[CODE])
                self.assertEqual(self.count(fake, "kt10003"), 0)
                self.assertEqual(len(fake.sent_orders()), 1)
                self.assertEqual(runner.traders[CODE].e.shares, fake.hold.get(CODE, 0))

    def test_missing_identity_fields(self):
        cases = {
            # field removed: (api, list key, fields), expected outcome
            "account_absent": ([("ka10075", "oso", ("acnt_no",))], "linked"),
            "exchange_absent_everywhere": ([("ka10075", "oso", ("stex_tp", "stex_tp_txt")),
                                            ("kt00007", "acnt_ord_cntr_prps_dtl", ("dmst_stex_tp",))], "halt"),
            "exchange_absent_in_history_only": ([("kt00007", "acnt_ord_cntr_prps_dtl", ("dmst_stex_tp",))],
                                                "linked"),
            "channel_absent": ([("kt00007", "acnt_ord_cntr_prps_dtl", ("comm_ord_tp",))], "halt"),
            "account_present_but_not_configured": ([], "halt"),
        }
        for name, (strips, expected) in cases.items():
            with self.subTest(case=name):
                over = {"risk": dict(H.SOLE_CANDIDATE)}               # opt-in: exercises the link checks
                if name == "account_present_but_not_configured":
                    over["account_no"] = ""
                runner, fake, clock, _ = self.open_runner(**over)
                fake.timeout_after_accept = 1
                runner.tick()
                oid = runner.link(CODE)
                self.assertEqual(runner.store.order(oid)["state"], "UNKNOWN")
                for api, key, fields in strips:
                    self.strip_fields(fake, api, key, *fields)
                self.advance(runner, clock)
                order = runner.store.order(oid)
                if expected == "linked":
                    self.assertEqual(order["ord_no"], "0001001")
                    self.assertEqual(order["state"], "DONE")
                    self.assertEqual(self.count(fake, "kt10003"), 1)
                    self.assertNotIn(CODE, runner.halts())
                else:
                    self.assertEqual(order["state"], "HALT")
                    self.assertIsNone(order["ord_no"])
                    self.assertIn("누락", runner.halts()[CODE])
                    self.assertEqual(self.count(fake, "kt10003"), 0)
                    self.advance(runner, clock)
                if expected == "halt":
                    self.assertEqual(len(fake.sent_orders()), 1)
                self.assertEqual(runner.traders[CODE].e.shares, fake.hold.get(CODE, 0))
                self.assert_ledger_invariants(runner, fake)

    def test_shared_symbol_rule_violation(self):
        for case in ("external_open_before_decision", "external_fill_before_decision",
                     "external_cancelled_earlier_then_unknown", "external_fill_while_own_order_open"):
            with self.subTest(case=case):
                runner, fake, clock, _ = self.open_runner()
                fake.fill_policy = no_fill
                manual = dict(stk_cd=CODE, ord_qty="3", ord_uv="9990", trde_tp="0", dmst_stex_tp="KRX")
                if case == "external_open_before_decision":
                    no = fake._accept("B", manual)
                    fake.orders[no]["channel"] = "영웅문4"
                elif case == "external_fill_before_decision":
                    fake.hold[CODE] = 3
                elif case == "external_cancelled_earlier_then_unknown":
                    no = fake._accept("B", manual)
                    fake.orders[no].update(remain=0, channel="REST API")   # other bot, no position change
                    fake.timeout_after_accept = 1
                runner.tick()
                if case == "external_fill_while_own_order_open":
                    self.assertEqual(runner.store.order(runner.link(CODE))["state"], "ACCEPTED")
                    no = fake._accept("B", manual)
                    fake.orders[no].update(remain=0, channel="REST API")
                    fake.fill_rows.append((no, CODE, 3, 9990))
                    fake.hold[CODE] = 3
                sent = len(fake.sent_orders())
                for _ in range(8):
                    self.advance(runner, clock)
                self.assertIn(CODE, runner.halts())
                self.assertEqual(len(fake.sent_orders()), sent)          # 0 new orders after the violation
                self.assertEqual(runner.traders[CODE].e.shares, 0)       # external shares never enter the ledger
                self.assertTrue(all(body["orig_ord_no"] != no for api, body in fake.calls if api == "kt10003"),
                                "external order cancelled")
                self.assert_ledger_invariants(runner, fake)
                if case in ("external_open_before_decision", "external_fill_before_decision"):
                    self.assertEqual(sent, 0)
                if case == "external_cancelled_earlier_then_unknown":
                    self.assertIsNone(runner.store.order(runner.link(CODE))["ord_no"])
                    self.assertEqual(self.count(fake, "kt10003"), 0)


# ---------------------------------------------------------------- item 3
class DelayCancelClock(Base):
    def setUp(self):
        self.runner, self.fake, self.clock, _ = self.open_runner()
        self.fake.fill_policy = no_fill
        self.feed_until = None                                    # last engine minute the feed publishes
        visible = self.fake.visible
        self.fake.visible = lambda code: [b for b in visible(code)
                                          if self.feed_until is None or b[1] <= self.feed_until]
        self.runner.tick()                                        # 09:07:03 order for bar 547
        self.first = self.runner.link(CODE)
        self.assertEqual(self.runner.store.order(self.first)["submitted_at"], "2025-06-02T09:07:03+09:00")

    def at(self, hhmmss):
        h, m, s = map(int, hhmmss.split(":"))
        self.clock.set(START.replace(hour=h, minute=m, second=s))
        return self.runner.tick()

    def test_a_delay_and_poll_failures_without_new_bar(self):
        self.feed_until = 547                                     # feed stalls: no bar after 09:07
        self.assertEqual(self.at("09:08:06"), 0)                  # first poll 63 s after submission
        self.assertEqual(self.at("09:09:06"), 0)
        with patch.object(self.runner.client, "minute_bars", side_effect=KiwoomError("RemoteDisconnected")):
            for t in ("09:10:06", "09:11:06", "09:12:06"):
                self.assertEqual(self.at(t), 0)
        self.assertEqual(self.runner.errors, 3)
        self.assertIsNone(self.runner.store.get("paused"))       # below max_consecutive_errors=5
        # Item 68: independent CancelWatcher cancels and settles despite minute_bars outage/stall.
        self.assertEqual(self.count(self.fake, "kt10003"), 1)
        self.assertEqual(len(self.fake.sent_orders()), 1)
        order = self.runner.store.order(self.first)
        self.assertEqual(order["state"], "DONE")
        self.assertEqual(order["cancel_at"], "2025-06-02T09:10:06+09:00")
        self.assertEqual(self.fake.orders["0001001"]["remain"], 0)
        self.assertIsNone(self.runner.link(CODE))
        with patch.object(self.runner.client, "minute_bars", side_effect=KiwoomError("RemoteDisconnected")):
            for t in ("09:13:06", "09:14:06"):
                self.at(t)
        self.assertEqual(self.runner.store.get("paused"), "API 오류 5회 연속")
        self.assertEqual(self.count(self.fake, "kt10003"), 1)
        timeline(self.runner, self.fake, "item3 A: 63s+ delay and 5 poll failures, independent cancel")

    def test_b1_delay_63s_then_new_bar(self):
        self.at("09:08:06")                                       # bar 548 (end 09:08:00) now complete
        order = self.runner.store.order(self.first)
        self.assertEqual(order["cancel_at"], "2025-06-02T09:08:06+09:00")
        self.assertEqual(order["state"], "DONE")
        second = self.runner.store.order(self.runner.link(CODE))
        self.assertEqual((second["bar_m"], second["submitted_at"]), (548, "2025-06-02T09:08:06+09:00"))
        apis = [a for a, _ in self.fake.calls if a in ("kt10000", "kt10003")]
        self.assertEqual(apis, ["kt10000", "kt10003", "kt10000"])      # cancel strictly before the new order
        self.assert_ledger_invariants(self.runner, self.fake)
        timeline(self.runner, self.fake, "item3 B1: first poll 63 s after submit, new bar present")

    def test_b2_poll_failures_then_catch_up_bars(self):
        with patch.object(self.runner.client, "minute_bars", side_effect=KiwoomError("timeout")):
            self.at("09:08:03")
            self.at("09:09:03")
        # Item 68: independent CancelWatcher cancels at 09:08:03 (60 s quote-error window) without waiting for bars.
        self.assertEqual(self.count(self.fake, "kt10003"), 1)
        self.assertEqual(self.at("09:10:03"), 3)                  # bars 548, 549, 550 arrive together
        order = self.runner.store.order(self.first)
        self.assertEqual(order["state"], "DONE")
        self.assertEqual(order["cancel_at"], "2025-06-02T09:08:03+09:00")
        rows = timeline(self.runner, self.fake, "item3 B2: 2 poll failures then 3 catch-up bars")
        blocked = [r for r in rows if r["state"] == "BLOCKED"]
        self.assertEqual([r["bar_end"][-8:] for r in blocked], ["09:08:00", "09:09:00"])
        self.assertTrue(all("따라잡기" in r["note"] for r in blocked))
        sent = [r for r in rows if r["submitted"]]
        self.assertEqual([r["bar_end"][-8:] for r in sent], ["09:07:00", "09:10:00"])
        self.assertEqual(self.count(self.fake, "kt10003"), 1)
        self.assert_ledger_invariants(self.runner, self.fake)

    def test_b3_delayed_bar_is_too_old_to_trade(self):
        self.feed_until = 549                                     # feed lags: newest bar ends 09:09:00
        self.at("09:10:20")
        order = self.runner.store.order(self.first)
        self.assertEqual(order["cancel_at"], "2025-06-02T09:10:20+09:00")      # cancel still runs (settle)
        last = self.runner.store.order(self.runner.store.con.execute("select max(id) from orders").fetchone()[0])
        self.assertEqual(last["state"], "BLOCKED")
        self.assertIn("오래된 시세 (80초)", last["note"])
        self.assertEqual(len(self.fake.sent_orders()), 1)
        timeline(self.runner, self.fake, "item3 B3: delayed bar older than max_quote_age_s")

    def test_c_quote_goes_stale_during_pre_order_checks(self):
        for lag, expect_sent in ((40, False), (15, True)):
            with self.subTest(lag_per_failure=lag):
                runner, fake, clock, _ = self.open_runner()
                original = fake.api_kt00018
                failures = [2]

                def slow_holdings(body):
                    if failures[0]:
                        failures[0] -= 1
                        clock.set(clock() + timedelta(seconds=lag))
                        raise TimeoutError("kt00018 read timed out")
                    return original(body)

                fake.api_kt00018 = slow_holdings
                runner.tick()                                     # bar 547 ends 09:07:00, polled 09:07:03
                order = runner.store.order(runner.link(CODE))
                if expect_sent:
                    self.assertEqual(order["state"], "ACCEPTED")
                    self.assertEqual(len(fake.sent_orders()), 1)
                else:
                    self.assertEqual(order["state"], "BLOCKED")
                    self.assertIn("주문 전 조회 중 시세가 오래됨 (83초)", order["note"])
                    self.assertEqual(fake.sent_orders(), [])
                timeline(runner, fake, "item3 C: quote age after kt00018 retries, %ds per failure" % lag)


# ---------------------------------------------------------------- item 4
class RestartEveryStage(Base):
    """Crash (BaseException) at each lifecycle stage, reopen SQLite with a new Runner, verify recovery."""

    def run_stage(self, stage, **over):
        runner, fake, clock, directory = self.open_runner(**over)
        expect = "recovered"
        if stage == "pre_sending_in_broker_reads":
            with patch.object(runner.client, "holdings", side_effect=HardStop), self.assertRaises(HardStop):
                runner.tick()
            self.assertEqual(runner.store.con.execute("select count(*) from orders").fetchone()[0], 0)
        elif stage == "sending_before_submit_mark":
            with patch.object(runner.broker, "send", side_effect=HardStop), self.assertRaises(HardStop):
                runner.tick()
            expect = "halt"
        elif stage == "sending_marked_before_post":
            with patch.object(runner.client, "limit_order", side_effect=HardStop), self.assertRaises(HardStop):
                runner.tick()
            self.assertIsNotNone(runner.store.order(runner.link(CODE))["submitted_at"])
            expect = "halt"
        elif stage == "post_accepted_before_ledger":
            accept = fake._accept

            def accept_and_stop(side, body):
                accept(side, body)
                raise HardStop

            with patch.object(fake, "_accept", side_effect=accept_and_stop), self.assertRaises(HardStop):
                runner.tick()
        elif stage == "post_response_lost":
            fake.timeout_after_accept = 1
            runner.tick()
            self.assertEqual(runner.store.order(runner.link(CODE))["state"], "UNKNOWN")
        else:
            runner.tick()
            oid = runner.link(CODE)
            clock.set(clock() + timedelta(minutes=1))
            if stage.startswith("partial"):
                fake.partial = 2
                fake.match(fake.orders["0001001"])               # partial fill observed at Kiwoom
            if stage in ("partial_fill_before_engine_apply", "fill_done_before_engine_apply"):
                with patch.object(runner, "_apply", side_effect=HardStop), self.assertRaises(HardStop):
                    runner.tick()
                self.assertEqual(runner.store.order(oid)["state"], "DONE")
            elif stage == "partial_fill_cancel_intent_before_post":
                with patch.object(runner.client, "cancel", side_effect=HardStop), self.assertRaises(HardStop):
                    runner.tick()
                self.assertEqual(runner.store.order(oid)["state"], "CANCELING")
                self.assertIsNotNone(runner.store.order(oid)["cancel_at"])
                expect = "halt"
            elif stage == "cancel_response_lost":
                fake.timeout_after_cancel = True
                with patch.object(runner.client, "fills", side_effect=HardStop), self.assertRaises(HardStop):
                    runner.tick()
                fake.timeout_after_cancel = False
            elif stage == "fill_confirmed_before_done":
                with patch.object(runner.client, "holdings", side_effect=HardStop), self.assertRaises(HardStop):
                    runner.tick()
                self.assertEqual(runner.store.order(oid)["state"], "CANCELING")
            self.assertEqual(runner.traders[CODE].e.shares, 0)
        before = dict(sent=len(fake.sent_orders()), cancels=self.count(fake, "kt10003"))
        recovered, clock = self.restart(runner, fake, clock, directory, **over)
        recovered.tick()
        for _ in range(4 if expect == "halt" else 0):
            self.advance(recovered, clock)
        return recovered, fake, before, expect

    def test_every_stage(self):
        stages = ("pre_sending_in_broker_reads", "sending_before_submit_mark", "sending_marked_before_post",
                  "post_accepted_before_ledger", "post_response_lost", "partial_fill_before_engine_apply",
                  "partial_fill_cancel_intent_before_post", "cancel_response_lost", "fill_confirmed_before_done",
                  "fill_done_before_engine_apply")
        for stage in stages:
            with self.subTest(stage=stage):
                # Opt-in regression for sole_candidate; the default-"halt" path is in DefaultHaltPolicy.
                runner, fake, before, expect = self.run_stage(stage, risk=dict(H.SOLE_CANDIDATE))
                self.assert_ledger_invariants(runner, fake)
                first = runner.store.order(1)
                if expect == "halt":
                    self.assertIn(CODE, runner.halts())
                    self.assertEqual(len(fake.sent_orders()), before["sent"])        # 0 new orders while halted
                    self.assertEqual(self.count(fake, "kt10003"), before["cancels"])  # 0 cancels re-sent
                    self.assertEqual(runner.link(CODE), 1)
                    if stage == "partial_fill_cancel_intent_before_post":
                        # Cancel intent was recorded before the POST; the POST may or may not have left.
                        # The order stays live at Kiwoom; the ledger keeps 0 shares and HALT asks for review.
                        self.assertEqual((fake.hold[CODE], runner.traders[CODE].e.shares), (2, 0))
                    else:
                        self.assertEqual(runner.traders[CODE].e.shares, fake.hold.get(CODE, 0))
                else:
                    self.assertNotIn(CODE, runner.halts())
                    # A decision lost before SENDING is re-made after restart as a catch-up bar and not sent.
                    self.assertEqual(first["state"], "BLOCKED" if stage == "pre_sending_in_broker_reads" else "DONE")
                    if stage != "pre_sending_in_broker_reads":
                        self.assertEqual(self.count(fake, "kt10003") - before["cancels"],
                                         0 if before["cancels"] else 1)
                    self.assertEqual(runner.traders[CODE].e.shares, fake.hold.get(CODE, 0))
                    bars = runner.store.con.execute(
                        "select bar_m, count(*) from orders where submitted_at is not null group by bar_m"
                    ).fetchall()
                    self.assertTrue(all(n == 1 for _, n in bars), bars)          # one POST per bar at most
                timeline(runner, fake, "item4 " + stage)


# ---------------------------------------------------------------- policy 2026-12-11
class DefaultHaltPolicy(RestartEveryStage):
    """Owner decision 2026-12-11: risk.unknown_order_link defaults to "halt". With no risk override, a
    response-lost order HALTs for manual review even with exactly one matching candidate: no link, no cancel."""

    def test_default_value_is_halt(self):
        from v29live import config as C
        self.assertEqual(C.DEFAULTS["risk"]["unknown_order_link"], "halt")
        runner, fake, clock, _ = self.open_runner()                 # helpers config sets no unknown_order_link
        self.assertEqual(runner.cfg["risk"]["unknown_order_link"], "halt")
        with self.assertRaises(C.ConfigError):
            C.validate(C._merge(C.DEFAULTS, {"risk": {"unknown_order_link": "link"}, "symbols": [
                {"code": CODE, "seed": 1_000_000, "etf": True}]}))

    def test_default_sole_candidate_halts_without_link_or_cancel(self):
        for scenario in ("accepted_response_lost", "unaccepted_plus_external_rest"):
            with self.subTest(scenario=scenario):
                runner, fake, clock, oid, _ = SoleRestCandidate.observe(self, scenario)
                self.assertEqual(runner.store.order(oid)["state"], "UNKNOWN")
                self.assertEqual(sum(o.get("kind") != "cancel" for o in fake.orders.values()), 1)  # 1 candidate
                for _ in range(3):
                    self.advance(runner, clock)
                order = runner.store.order(oid)
                self.assertEqual(order["state"], "HALT")
                self.assertIsNone(order["ord_no"])
                self.assertIn("unknown_order_link=halt", runner.halts()[CODE])
                self.assertEqual(self.count(fake, "kt10003"), 0)          # the candidate is never cancelled
                self.assertEqual(len(fake.sent_orders()), 1)              # never re-sent
                self.assertEqual(runner.link(CODE), oid)
                self.assertEqual(runner.traders[CODE].e.shares, fake.hold.get(CODE, 0))
                self.assert_ledger_invariants(runner, fake)

    def test_default_restart_after_unknown_send_halts(self):
        for stage in ("post_accepted_before_ledger", "post_response_lost"):
            with self.subTest(stage=stage):
                runner, fake, before, _ = self.run_stage(stage)
                for _ in range(4):
                    self.advance(runner, runner.now)
                order = runner.store.order(1)
                self.assertEqual(order["state"], "HALT")
                self.assertIsNone(order["ord_no"])
                self.assertIn(CODE, runner.halts())
                self.assertEqual(len(fake.sent_orders()), before["sent"])
                self.assertEqual(self.count(fake, "kt10003"), 0)
                self.assert_ledger_invariants(runner, fake)

    def test_default_cancel_intent_before_post_halts_without_recancel(self):
        """Policy 2 (no code change): cancel intent recorded, process stops before kt10003 -> HALT, no re-cancel."""
        runner, fake, before, expect = self.run_stage("partial_fill_cancel_intent_before_post")
        self.assertEqual(expect, "halt")
        self.assertIn(CODE, runner.halts())
        self.assertEqual(self.count(fake, "kt10003"), before["cancels"])
        self.assertEqual(len(fake.sent_orders()), before["sent"])
        self.assert_ledger_invariants(runner, fake)

    test_every_stage = None


class DeployReadiness(unittest.TestCase):
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def read(self, *parts):
        with open(os.path.join(self.ROOT, *parts), encoding="utf-8") as f:
            return f.read()

    def test_example_config_service_and_gitignore_agree(self):
        from v29live import config as C
        cfg = C.load(os.path.join(self.ROOT, "config.example.json"))
        self.assertEqual(cfg["mode"], "dryrun")
        self.assertEqual(cfg["risk"]["unknown_order_link"], "halt")
        self.assertEqual(cfg["account_no"], "")                       # dryrun example starts without an account
        state_dir = "/var/lib/kiwoom-v29-live/"
        for key in ("db_path", "lock_path", "log_path"):
            self.assertTrue(str(json.loads(self.read("config.example.json"))[key]).startswith(state_dir), key)
        unit = self.read("systemd", "kiwoom-v29-live.service")
        self.assertIn("StateDirectory=kiwoom-v29-live", unit)
        self.assertIn("-m v29live --config /etc/kiwoom-v29-live/config.json", unit)
        self.assertIn("RestartPreventExitStatus=2 3", unit)
        ignore = self.read("..", ".gitignore").split()
        for pattern in ("config.json", "*.db", "*.db-wal", "*.db-shm", "*.db*", "*.lock", "*.log"):
            self.assertIn(pattern, ignore)

    def test_db_path_must_not_be_a_magicsplit_database(self):
        from v29live import config as C
        with H.tmpdir() as d:
            for name in ("orders.db", "R1234567890.db", "r0000000000.work.db", "v29.sqlite", "v29"):
                with self.subTest(db=name):
                    path = H.write_cfg(d, db_path=os.path.join(d, name))
                    with self.assertRaises(C.ConfigError):
                        C.load(path)
            path = H.write_cfg(d, lock_path=os.path.join(d, "v29.db"))
            with self.assertRaises(C.ConfigError):
                C.load(path)
            self.assertEqual(C.load(H.write_cfg(d))["db_path"], os.path.join(d, "v29.db"))

    def test_check_mode_reads_config_without_network(self):
        import contextlib
        import io

        from v29live.__main__ import main
        with H.tmpdir() as d:
            out = io.StringIO()
            with contextlib.redirect_stdout(out), patch("urllib.request.urlopen", side_effect=AssertionError):
                self.assertEqual(main(["--config", H.write_cfg(d), "--check"]), 0)
            self.assertIn("db=" + os.path.join(d, "v29.db"), out.getvalue())
            self.assertFalse(os.path.exists(os.path.join(d, "v29.db")))       # --check opens no database

    def test_existing_round2_database_is_migrated_in_place(self):
        import sqlite3

        from v29live.store import Store
        with H.tmpdir() as d:
            path = os.path.join(d, "v29.db")
            con = sqlite3.connect(path)
            con.execute("create table orders (id integer primary key, code text, side text, qty integer, price real,"
                        " state text, ord_no text, created_at text, bar_day text, bar_m integer,"
                        " filled_qty integer default 0, avg_px real, note text, checks integer default 0, mode text)")
            con.execute("insert into orders(code, state, ord_no) values ('475050', 'DONE', '0001001')")
            con.commit()
            con.close()
            store = Store(path)
            try:
                columns = {row[1] for row in store.con.execute("pragma table_info(orders)")}
                self.assertTrue({"submitted_at", "cancel_at"} <= columns)
                self.assertEqual(store.order(1)["ord_no"], "0001001")
                self.assertEqual(store.known_ord_nos(), {"1001"})
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
