"""Offline stage 2.1 regression checks. Only symbolic public records."""
from copy import deepcopy
import unittest

from serial_model import (FIXTURE, GATES, SCOPE, SLOT, FrameReader,
                          Simulation, pack, validate, Result)


def fault(name, state):
    if name == "guest_reboot":
        state.scope["guest_boot"] = "boot-2"  # Same power epoch.
    elif name == "rotation":
        state.gates["value_continuous"] = False
    elif name == "revocation":
        state.gates["revoked"] = True
    elif name == "authority_loss":
        state.gates["authority_online"] = False
    elif name == "verifier_loss":
        state.gates["verifier_online"] = False
    elif name == "rollback":
        state.gates["epoch_current"] = False
    elif name == "restart":
        state.gates["epoch_current"] = False
        state.ticket = None
    elif name == "expiry":
        state.advance(5)
    elif name == "reroute":
        state.scope["route_epoch"] = "lease-B"
    elif name == "reconnect":
        state.channel = "channel-B"
    elif name == "focus_restored":
        state.generation += 1  # Lost and regained focus, same instantaneous flags.
    elif name == "echo":
        state.slot["echo"] = True
    elif name == "other_writer":
        state.slot["locked"] = False
    elif name in ("partial", "lost_ack"):
        raise TimeoutError("private synthetic diagnostic")
    else:
        raise AssertionError("unknown test vector")


class Protocol(unittest.TestCase):
    def test_fixture_safety_assumptions(self):
        validate(FIXTURE)
        for group, contract in (("scope", SCOPE), ("slot", SLOT), ("gates", GATES)):
            for key in contract:
                data = deepcopy(FIXTURE)
                del data[group][key]
                with self.assertRaises(ValueError):
                    validate(data)
        for i in range(len(FIXTURE["faults"])):
            data = deepcopy(FIXTURE)
            del data["faults"][i]
            with self.assertRaises(ValueError):
                validate(data)
        data = deepcopy(FIXTURE)
        data["faults"].clear()
        with self.assertRaises(ValueError):
            validate(data)

    def test_approved_sequence_and_restart(self):
        spent = set()
        state = Simulation(spent)
        self.assertEqual(state.run(FIXTURE["exchange"]), Result("simulated", 1, None))
        self.assertEqual((state.consumed, state.attempts), (2, 2))
        self.assertEqual(Simulation(spent).run(FIXTURE["exchange"]).outcome, "stopped")

    def test_each_pin_and_gate_is_required(self):
        for group in ("scope", "gates", "slot"):
            for key, value in FIXTURE[group].items():
                with self.subTest(group=group, key=key):
                    state = Simulation(set())
                    getattr(state, group)[key] = not value if type(value) is bool else None
                    self.assertEqual(state.run(FIXTURE["exchange"]).outcome, "stopped")
                    self.assertEqual(state.attempts, 0)

    def test_initial_denial_is_terminal_across_restart(self):
        for event in ("revocation", "authority_loss", "rollback", "reconnect", "restart"):
            spent = set()
            state = Simulation(spent)
            fault(event, state)
            for attempt in (state, Simulation(spent)):
                self.assertEqual(attempt.run(FIXTURE["exchange"]), Result("stopped", None, None))
                self.assertEqual(attempt.attempts, 0)

    def test_transition_faults_at_both_steps(self):
        for phase, name, outcome, count in FIXTURE["faults"]:
            for step in range(2):
                with self.subTest(name=name, phase=phase, step=step):
                    records = deepcopy(FIXTURE["exchange"])
                    if name == "wrong_ack":
                        records[5 + 4 * step]["ticket"] = "wrong"

                    def inject(point, state):
                        if point == phase and state.now == 5 * step and name != "wrong_ack":
                            fault(name, state)

                    spent = set()
                    state = Simulation(spent)
                    result = state.run(records, inject)
                    self.assertEqual(result, Result(outcome, 0 if step else None,
                                                    None if phase == "before_send" else step))
                    self.assertIsNone(state.ticket)
                    self.assertTrue(state.closed)
                    self.assertEqual(state.consumed, step + count)
                    self.assertEqual(state.attempts, step + int(phase != "before_send"))
                    self.assertEqual(Simulation(spent).run(records).outcome, "stopped")

    def test_expired_grant_and_late_ack(self):
        state = Simulation(set())
        state.advance(state.scope["expires"])
        self.assertEqual(state.run(FIXTURE["exchange"]).outcome, "stopped")
        self.assertEqual(state.attempts, 0)

        def delay(point, current):
            if point == "after_consume":
                current.advance(5)

        state = Simulation(set())
        self.assertEqual(state.run(FIXTURE["exchange"], delay).outcome, "unknown")
        self.assertEqual((state.consumed, state.attempts), (1, 1))

    def test_strict_shapes_order_and_truncation(self):
        records = FIXTURE["exchange"]
        for i, record in enumerate(records):
            for bad in (record | {"extra": "private"}, {}, None, records[i - 1],
                        *({**record, key: None} for key in record)):
                with self.subTest(index=i):
                    state = Simulation(set())
                    result = state.run(records[:i] + [bad] + records[i + 1:])
                    self.assertIn(result.outcome, ("stopped", "unknown"))
                    self.assertEqual(state.consumed, sum(r["type"] == "COMMIT" for r in records[:i]))
            self.assertNotEqual(Simulation(set()).run(records[:i]).outcome, "simulated")
        self.assertEqual(Simulation(set()).run(records + records).outcome, "stopped")

    def test_replay_and_type_confusion(self):
        for index, updates in [(2, {"index": False}), (3, {"until": 5.0}),
                               (7, {"nonce": "n1"}), (8, {"ticket": "t1"}),
                               (9, {"session": "s0"})]:
            records = deepcopy(FIXTURE["exchange"])
            records[index].update(updates)
            self.assertNotEqual(Simulation(set()).run(records).outcome, "simulated")

    def test_drift_during_ack_read(self):
        for step in range(2):
            for event in (5, 61, "revocation", "authority_loss", "verifier_loss", "rollback",
                          "restart", "proof_expiry"):
                with self.subTest(step=step, event=event):
                    state = Simulation(set())

                    def chunks():
                        for i, record in enumerate(FIXTURE["exchange"]):
                            frame = pack(record)
                            yield frame[:-1]
                            if i == 5 + step * 4:
                                if isinstance(event, int):
                                    state.advance(event)
                                elif event == "proof_expiry":
                                    state.claims["proofs"][f"slot-proof-{step + 1}"]["expires"] = 0
                                else:
                                    fault(event, state)
                            yield frame[-1:]

                    self.assertEqual(state.run_frames(chunks()), Result("unknown", 0 if step else None, step))
                    self.assertEqual((state.attempts, state.consumed), (step + 1, step + 1))
                    if isinstance(event, int):
                        self.assertEqual(state.now, 5 * step + event)
        with self.assertRaises(ValueError):
            Simulation(set()).advance(-1)

    def test_independent_verifier(self):
        for key in SCOPE:
            state = Simulation(set())
            state.claims["scope"][key] = "other"
            self.assertEqual(state.run(FIXTURE["exchange"]), Result("stopped", None, None))
            self.assertEqual(state.attempts, 0)
            state = Simulation(set())
            state.approved[key] = state.scope[key] = "other"
            self.assertEqual(state.run(FIXTURE["exchange"]).outcome, "stopped")
        for i, key in [(0, "channel"), (1, "session"), (2, "operation"), (3, "nonce"),
                       (3, "generation"), (4, "ticket"), (5, "status"), (6, "account"), (7, "ticket")]:
            state = Simulation(set())
            state.claims["transcript"][i][key] = "stale"
            self.assertEqual(state.run(FIXTURE["exchange"]).outcome, "stopped")
            self.assertEqual(state.attempts, int(i >= 4))
        for name in ("boot-proof", "slot-proof-1", "slot-proof-2"):
            state = Simulation(set())
            state.claims["proofs"][name]["expires"] = 0
            self.assertEqual(state.run(FIXTURE["exchange"]).outcome, "stopped")
            self.assertEqual(state.attempts, int(name == "slot-proof-2"))
        for key in SLOT:
            state = Simulation(set())
            del state.claims["slot"][key]
            self.assertEqual(state.run(FIXTURE["exchange"]).outcome, "stopped")
            self.assertEqual(state.attempts, 0)

    def test_recovery_only_tracks_matching_ack(self):
        records = FIXTURE["exchange"]
        for index, expected in [(4, Result("unknown", None, 0)), (5, Result("unknown", None, 0)),
                                (6, Result("stopped", 0, None)), (8, Result("unknown", 0, 1)),
                                (9, Result("unknown", 0, 1))]:
            self.assertEqual(Simulation(set()).run(records[:index]), expected)

    def test_interrupted_reads_return_only_recovery_state(self):
        for error in (ConnectionResetError, EOFError, TimeoutError):
            for index, expected in [(0, Result("stopped", None, None)),
                                    (5, Result("unknown", None, 0)),
                                    (6, Result("stopped", 0, None)),
                                    (9, Result("unknown", 0, 1))]:
                def interrupted():
                    yield from FIXTURE["exchange"][:index]
                    raise error("private synthetic diagnostic")

                self.assertEqual(Simulation(set()).run(interrupted()), expected)


class Framing(unittest.TestCase):
    def test_invalid_frames(self):
        for body in (b"", b" " * 4097, b"\xff", b"\xef\xbb\xbf{}", b'{"x":1,"x":2}',
                     b'{"x":0.5}', b'{"x":null}', b'{"x":NaN}', b'{}{}', b'{"x":{}}',
                     b"[" * 1500 + b"]" * 1500):
            with self.assertRaises(ValueError):
                FrameReader([len(body).to_bytes(4, "big") + body]).read(lambda: None)
        for raw in (b"\x00\x01", b"\x00\x00\x00\x03{}", b"\xff" * 4):
            with self.assertRaises((StopIteration, ValueError)):
                FrameReader([raw]).read(lambda: None)

    def test_fragmentation_and_absolute_deadline(self):
        raw = b"".join(map(pack, FIXTURE["exchange"]))
        self.assertEqual(Simulation(set()).run_frames([raw]), Result("simulated", 1, None))
        state = Simulation(set())

        def slow():
            for byte in raw:
                state.advance(1)
                yield bytes([byte])

        self.assertEqual(state.run_frames(slow()), Result("stopped", None, None))
        self.assertEqual(state.now, 5)

    def test_cumulative_limits(self):
        frame = pack({"x": "a" * 4088})
        self.assertEqual(len(frame), 4100)
        for budget, count in [(41000, 10), (40999, 9)]:
            reader = FrameReader([frame] * 11, budget)
            for _ in range(count):
                reader.read(lambda: None)
            with self.assertRaises(ValueError):
                reader.read(lambda: None)
        reader = FrameReader([pack({})] * 11)
        for _ in range(10):
            reader.read(lambda: None)
        with self.assertRaises(ValueError):
            reader.read(lambda: None)


if __name__ == "__main__":
    unittest.main()
