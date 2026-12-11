"""Order response classification and restart fault injection via FakeKiwoom."""
import io
import json
import unittest
from datetime import timedelta
from unittest.mock import patch
from urllib.error import HTTPError

from v29live.kiwoom_client import Client, OrderRejected, OrderUnknown

from . import helpers as H
from .fake_kiwoom import FakeKiwoom
from .test_round2 import BARS, CODE, START


class HardStop(BaseException):
    pass


class RestartRecovery(unittest.TestCase):
    def open_runner(self, directory, fake=None, at=START, **over):
        runner, fake, clock = H.make(directory, {CODE: BARS}, start=at, fake=fake, **over)
        self.addCleanup(runner.store.close)
        runner.start()
        return runner, fake, clock

    def test_restart_faults(self):
        for scenario, before, sent in (
            ("before_send", "SENDING", 0),
            ("after_send", "SENDING", 1),
            ("order_response_lost", "UNKNOWN", 1),
            ("partial_fill", "ACCEPTED", 1),
            ("cancel_response_lost", "CANCELING", 1),
            ("manual_only_after_lost_request", "UNKNOWN", 1),
            ("manual_overlap", "UNKNOWN", 1),
            ("external_rest_overlap", "UNKNOWN", 1),
        ):
            with self.subTest(scenario=scenario):
                tmp = H.tmpdir()
                self.addCleanup(tmp.cleanup)
                directory = tmp.name
                # Opt-in regression for the non-default auto-link policy; default "halt" is in DefaultHaltPolicy.
                runner, fake, clock = self.open_runner(directory, risk=dict(H.SOLE_CANDIDATE))
                if scenario == "before_send":
                    with patch.object(runner.broker, "send", side_effect=HardStop), self.assertRaises(HardStop):
                        runner.tick()
                elif scenario == "after_send":
                    accept = fake._accept

                    def accept_and_stop(side, body):
                        accept(side, body)
                        raise HardStop

                    with patch.object(fake, "_accept", side_effect=accept_and_stop), self.assertRaises(HardStop):
                        runner.tick()
                else:
                    if scenario in {"order_response_lost", "manual_overlap", "external_rest_overlap"}:
                        fake.timeout_after_accept = 1
                    if scenario == "manual_only_after_lost_request":
                        fake.timeout_before_accept = 1
                    runner.tick()

                oid = runner.link(CODE)
                if scenario in {"partial_fill", "cancel_response_lost"}:
                    fake.partial = 2
                    clock.set(clock() + timedelta(minutes=1))
                    fake.match(next(iter(fake.orders.values())))
                    self.assertEqual(fake.hold[CODE], 2)
                    self.assertEqual(runner.traders[CODE].e.shares, 0)
                if scenario == "cancel_response_lost":
                    fake.timeout_after_cancel = True
                    with patch.object(runner.client, "fills", side_effect=HardStop), self.assertRaises(HardStop):
                        runner.tick()
                    self.assertEqual(sum(o["kind"] == "cancel" for o in fake.orders.values()), 1)
                elif scenario in {"manual_only_after_lost_request", "manual_overlap", "external_rest_overlap"}:
                    api, body = fake.sent_orders()[0]
                    self.assertEqual(api, "kt10000")
                    external = fake._accept("B", body)
                    fake.orders[external]["channel"] = "REST API" if scenario == "external_rest_overlap" else "영웅문4"
                    if scenario == "external_rest_overlap":
                        # History-only evidence must also block recovery.
                        fake.orders[external]["remain"] = 0

                self.assertEqual(runner.store.order(oid)["state"], before)
                self.assertEqual(len(fake.sent_orders()), sent)
                runner.store.close()
                recovered, _, clock = self.open_runner(directory, fake, clock() + timedelta(minutes=1),
                                                       risk=dict(H.SOLE_CANDIDATE))
                recovered.tick()
                halted = scenario in {"before_send", "manual_only_after_lost_request",
                                      "manual_overlap", "external_rest_overlap"}
                if halted:
                    for _ in range(4):
                        clock.set(clock() + timedelta(minutes=1))
                        recovered.tick()
                    self.assertIn(CODE, recovered.halts())
                    self.assertIsNone(recovered.store.order(oid)["ord_no"])
                    self.assertEqual(recovered.link(CODE), oid)
                    self.assertFalse(any(api == "kt10003" for api, _ in fake.calls))
                    if scenario == "external_rest_overlap":
                        # Even if the conflicting row subsequently disappears, do not relink.
                        del fake.orders[external]
                        clock.set(clock() + timedelta(minutes=1))
                        recovered.tick()
                        self.assertIsNone(recovered.store.order(oid)["ord_no"])
                else:
                    self.assertNotIn(CODE, recovered.halts())
                    self.assertIsNone(recovered.link(CODE))
                    self.assertEqual(sum(api == "kt10003" for api, _ in fake.calls), 1)
                self.assertEqual(recovered.store.order(oid)["state"], "HALT" if halted else "DONE")
                self.assertEqual(recovered.traders[CODE].e.shares, fake.hold.get(CODE, 0))
                self.assertEqual(len(fake.sent_orders()), sent)

    def test_mismatched_candidate_never_links(self):
        for mismatch in ("timestamp", "account", "exchange"):
            with self.subTest(mismatch=mismatch):
                tmp = H.tmpdir()
                self.addCleanup(tmp.cleanup)
                directory = tmp.name
                runner, fake, clock = self.open_runner(directory)
                runner.broker.account_no = "0000000001"
                fake.timeout_after_accept = 1
                runner.tick()
                oid = runner.link(CODE)
                order = next(iter(fake.orders.values()))
                if mismatch == "timestamp":
                    order["at"] -= timedelta(seconds=30)
                elif mismatch == "account":
                    order["account"] = "0000000002"
                else:
                    order["exchange"] = "NXT"
                runner.store.close()
                recovered, _, clock = self.open_runner(directory, fake, clock() + timedelta(minutes=1))
                recovered.broker.account_no = "0000000001"
                for _ in range(5):
                    recovered.tick()
                    clock.set(clock() + timedelta(minutes=1))
                self.assertIn(CODE, recovered.halts())
                self.assertEqual(recovered.store.order(oid)["state"], "HALT")
                self.assertIsNone(recovered.store.order(oid)["ord_no"])
                self.assertEqual(recovered.traders[CODE].e.shares, fake.hold.get(CODE, 0))
                self.assertEqual(len(fake.sent_orders()), 1)
                self.assertFalse(any(api == "kt10003" for api, _ in fake.calls))


class OrderHTTPStatus(unittest.TestCase):
    def test_order_http_errors(self):
        definite = {400: 1511, 401: 8005, 403: 8040, 404: 1505, 422: 1517}
        pre_submit = {"return_code": 1511, "return_msg": "Missing required parameter"}
        cases = [(status, {"return_code": code}, OrderRejected) for status, code in definite.items()]
        cases.append((401, {"return_code": 3, "return_msg": "[8005:invalid token]"}, OrderRejected))
        for status in (*definite, 408, 409, 429, 500):
            cases.extend((status, body, OrderUnknown) for body in (
                b"", b"<html>Gateway</html>", [], {"error": "gateway"}, {"return_code": 1999},
                {"return_code": 1, "return_msg": "generic error"},
                {"return_code": 1511, "ord_no": "0000001"},
            ))
        cases.extend((status, pre_submit, OrderUnknown) for status in (407, 408, 409, 429, 500))
        for status, payload, expected in cases:
            with self.subTest(status=status, payload=payload):
                now = H.Clock(START)
                client, fake = self.make_client(now)
                responses = []

                def fail(body):
                    wire = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
                    response = io.BytesIO(wire)
                    responses.append(response)
                    raise HTTPError("https://mockapi.kiwoom.com/api/dostk/ordr", status, "error", {}, response)

                with patch.object(fake, "api_kt10000", side_effect=fail):
                    with self.assertRaises(expected):
                        client.limit_order("B", CODE, 2, 10000)
                self.assertEqual(len(fake.sent_orders()), 1)
                self.assertEqual(fake.tokens, 1)
                self.assertTrue(responses[0].closed)

    def test_generic_success_http_envelope_does_not_prove_rejection(self):
        for payload in (None, {"return_code": 1}, {"return_code": 1999}, {"return_code": 0, "ord_no": "0000000"}):
            with self.subTest(payload=payload):
                client, fake = self.make_client(H.Clock(START))
                with patch.object(fake, "api_kt10000", return_value=(payload, {})):
                    with self.assertRaises(OrderUnknown):
                        client.limit_order("B", CODE, 2, 10000)
                self.assertEqual(len(fake.sent_orders()), 1)

    def make_client(self, clock):
        fake = FakeKiwoom({}, clock)
        client = Client("mock", lambda: ("test", "test"), transport=fake, call_gap=0,
                        clock=lambda: clock().timestamp())
        return client, fake
