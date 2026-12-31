"""Offline stage 2 contract. Only symbolic public records, no transport or providers."""
from copy import deepcopy
import json
from pathlib import Path
import unittest


FIXTURE = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))


def require(condition):
    if not condition:
        raise ValueError("invalid transition")


def exact(actual, expected):
    # Ordinary Python equality accepts 1 as True and 0.0 as an integer index.
    if type(actual) is not type(expected):
        return False
    if type(expected) is dict:
        return actual.keys() == expected.keys() and all(exact(actual[k], v) for k, v in expected.items())
    if type(expected) is list:
        return len(actual) == len(expected) and all(map(exact, actual, expected))
    return actual == expected


class Simulation:
    def __init__(self, spent):
        self.spent = spent  # Shared by simulated processes, never a persistent store.
        self.scope = deepcopy(FIXTURE["scope"])
        self.gates = FIXTURE["gates"].copy()
        self.slot = FIXTURE["slot"].copy()
        self.channel = "channel-A"
        self.generation = 1
        self.now = 0
        self.consumed = 0
        self.attempts = 0
        self.pending = False

    def check(self):
        require(exact(self.scope, FIXTURE["scope"]) and exact(self.gates, FIXTURE["gates"]))
        require(self.channel == "channel-A" and self.now < self.scope["expires"])

    def interlock(self, generation, until):
        self.check()
        require(self.now < until and self.generation == generation)
        require(exact(self.slot, FIXTURE["slot"]))

    def run(self, records, inject=lambda phase, state: None):
        try:
            grant = FIXTURE["scope"]["installation"]
            require(grant not in self.spent)
            self.spent.add(grant)
            self.check()
            frames = iter(records)

            def receive(kind, **fields):
                frame = next(frames)
                require(exact(frame, dict(type=kind, **fields)))
                require(len(json.dumps(frame, separators=(",", ":")).encode()) <= 4096)

            opening = dict(version=1, grant=grant, channel=self.channel, nonce="n0")
            receive("OPEN", **opening)
            receive("BOUND", **opening, session="s1", proof="boot-proof")
            for index, operation in enumerate(self.scope["steps"]):
                step = dict(session="s1", index=index)
                generation = index + 1
                nonce = f"n{generation}"
                ticket = f"t{generation}"
                until = self.now + 5
                self.check()
                receive("PREPARE", **step, operation=operation, account=self.scope["account"], nonce=nonce)
                self.interlock(generation, until)
                receive("READY", **step, nonce=nonce, ticket=ticket, generation=generation,
                        until=until, proof=f"slot-proof-{generation}")
                inject("before_send", self)
                self.interlock(generation, until)
                self.pending = True
                self.attempts += 1
                receive("COMMIT", **step, ticket=ticket, generation=generation, marker="PUBLIC")
                inject("at_consume", self)
                # Model the installer's indivisible check, ticket burn and consumption.
                self.interlock(generation, until)
                self.generation += 1
                self.consumed += 1
                inject("after_consume", self)
                self.check()
                require(self.now < until)
                receive("ACK", **step, ticket=ticket, status="consumed")
                self.pending = False
                self.now = until
            end = object()
            require(next(frames, end) is end)
            return "simulated"
        except (ValueError, StopIteration, TimeoutError):
            return "unknown" if self.pending else "stopped"


def fault(name, state):
    if name == "guest_reboot":
        state.scope["guest_boot"] = "boot-2"  # Same power epoch.
    elif name == "rotation":
        state.gates["value_continuous"] = False
    elif name == "revocation":
        state.gates["revoked"] = True
    elif name == "expiry":
        state.now += 5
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
        self.assertFalse(FIXTURE["gates"]["revoked"])
        for key, value in FIXTURE["gates"].items():
            self.assertIs(value, key != "revoked")
        self.assertEqual(FIXTURE["scope"]["steps"], ["create", "confirm"])
        self.assertEqual(FIXTURE["scope"]["expires"], 60)
        self.assertTrue(exact(FIXTURE["slot"], dict(
            owner=FIXTURE["scope"]["installer"], account=FIXTURE["scope"]["account"],
            focused=True, empty=True, echo=False, logging=False, locked=True)))

    def test_approved_sequence_and_restart(self):
        spent = set()
        state = Simulation(spent)
        self.assertEqual(state.run(FIXTURE["exchange"]), "simulated")
        self.assertEqual((state.consumed, state.attempts), (2, 2))
        self.assertEqual(Simulation(spent).run(FIXTURE["exchange"]), "stopped")

    def test_each_pin_and_gate_is_required(self):
        for group in ("scope", "gates", "slot"):
            for key, value in FIXTURE[group].items():
                with self.subTest(group=group, key=key):
                    state = Simulation(set())
                    getattr(state, group)[key] = not value if type(value) is bool else None
                    self.assertEqual(state.run(FIXTURE["exchange"]), "stopped")
                    self.assertEqual(state.attempts, 0)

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
                    self.assertEqual(state.run(records, inject), outcome)
                    self.assertEqual(state.consumed, step + count)
                    self.assertEqual(state.attempts, step + int(phase != "before_send"))
                    self.assertEqual(Simulation(spent).run(records), "stopped")

    def test_expired_grant_and_late_ack(self):
        state = Simulation(set())
        state.now = state.scope["expires"]
        self.assertEqual(state.run(FIXTURE["exchange"]), "stopped")
        self.assertEqual(state.attempts, 0)

        def delay(point, current):
            if point == "after_consume":
                current.now += 5

        state = Simulation(set())
        self.assertEqual(state.run(FIXTURE["exchange"], delay), "unknown")
        self.assertEqual((state.consumed, state.attempts), (1, 1))

    def test_strict_shapes_order_and_truncation(self):
        records = FIXTURE["exchange"]
        for i, record in enumerate(records):
            for bad in (record | {"extra": "private"}, {}, None, records[i - 1],
                        *({**record, key: None} for key in record)):
                with self.subTest(index=i):
                    state = Simulation(set())
                    result = state.run(records[:i] + [bad] + records[i + 1:])
                    self.assertIn(result, ("stopped", "unknown"))
                    self.assertEqual(state.consumed, sum(r["type"] == "COMMIT" for r in records[:i]))
            self.assertNotEqual(Simulation(set()).run(records[:i]), "simulated")
        self.assertEqual(Simulation(set()).run(records + records), "stopped")

    def test_replay_and_type_confusion(self):
        for index, updates in [(2, {"index": False}), (3, {"until": 5.0}),
                               (7, {"nonce": "n1"}), (8, {"ticket": "t1"}),
                               (9, {"session": "s0"})]:
            records = deepcopy(FIXTURE["exchange"])
            records[index].update(updates)
            self.assertNotEqual(Simulation(set()).run(records), "simulated")


if __name__ == "__main__":
    unittest.main()
