"""Stage 3. Two mutually authenticated loopback peers, fixed public markers only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from secrets import token_hex
import socket
import ssl
import tempfile
from threading import Event, Lock
from time import monotonic
from types import MappingProxyType
import unittest

from serial_model import (FIXTURE, SCOPE, SLOT, FrameReader, Result,
                          Simulation, exact, fault, pack, public_sequence, require, validate)
from simulator import certificate


LOCAL = "127.0.0.1"
STOP = (OSError, EOFError, ValueError, KeyError, TypeError, StopIteration)
SYMBOLS = ("channel-A", "s1", "n0", "n1", "n2", "t1", "t2",
           "boot-proof", "slot-proof-1", "slot-proof-2")


def contexts(root, *, trust_server=True, present_client=True):
    """Separate ephemeral test keys, no ambient roots, profiles or key logging."""
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    server.verify_mode = ssl.CERT_REQUIRED
    server.num_tickets = 0
    for role, local, remote in (("installer", server, client), ("controller", client, server)):
        local.minimum_version = ssl.TLSVersion.TLSv1_3
        directory = root / role
        directory.mkdir()
        certificate(directory)
        if local is server or present_client:
            local.load_cert_chain(directory / "cert.pem", directory / "key.pem")
        if remote is server or trust_server:
            remote.load_verify_locations(directory / "cert.pem")
    return server, client


class Ledger:
    """One synthetic route. Grant spending and exclusive ownership share a lock."""

    def __init__(self):
        self.lock = Lock()
        self.spent = set()
        self.owner = None

    def revoke(self):
        with self.lock:
            require(self.owner is not None)
            self.owner.state.gates["revoked"] = True
            self.owner.state.ticket = None

    @contextmanager
    def reserve(self, trial):
        with self.lock:
            grant = trial.state.approved["installation"]
            require(grant == SCOPE["installation"] and grant not in self.spent)
            self.spent.add(grant)
            require(self.owner is None)
            self.owner = trial
        try:
            yield
        finally:
            with self.lock:
                trial.state.ticket = None
                trial.proofs.clear()
                trial.observer = None
                trial.binding = None
                trial.state.closed = True
                self.owner = None


@dataclass(frozen=True)
class Attestation:
    """Private observer result indexed by a per-session opaque proof handle."""
    binding: bytes
    channel: str
    session: str
    challenge: str
    through: int
    deadline: float


class Peer:
    """One direction of the scripted dialogue. No caller-supplied payloads."""

    def __init__(self, trial, stream, controller):
        self.trial = trial
        self.stream = stream
        self.controller = controller
        self.reader = FrameReader(self.chunks())
        self.history = []
        self.remaining = 41000
        self.deadline = trial.end
        require(not stream.session_reused and stream.getpeercert(binary_form=True))
        require(stream.getpeername()[0] == LOCAL and stream.getsockname()[0] == LOCAL)
        with trial.ledger.lock:
            binding = stream.get_channel_binding()
            require(binding)
            if trial.binding is None:
                trial.binding = binding
            require(trial.binding == binding)
            self.binding = binding
            require(controller not in trial.registered)
            trial.registered.add(controller)
            if len(trial.registered) == 2:
                # Mint the independent observer's snapshot only for this live pair.
                identifiers = {symbol: token_hex(16) for symbol in SYMBOLS}
                require(len(set(identifiers.values())) == len(SYMBOLS))
                trial.observer = MappingProxyType(identifiers)
                if trial.symbols is None:
                    trial.symbols = identifiers.copy()
                trial.ready.set()
        require(trial.ready.wait(3))

    def check(self):
        self.trial.check()
        require(self.trial.symbols == self.trial.observer)
        require(self.binding == self.trial.binding and self.stream.get_channel_binding() == self.binding)
        require(monotonic() < self.deadline)

    def timeout(self):
        with self.trial.ledger.lock:
            self.check()
            left = min(self.deadline, self.trial.end, self.trial.lease) - monotonic()
            require(left > 0)
            self.stream.settimeout(left)

    def chunks(self):
        while True:
            self.timeout()
            yield self.stream.recv(4100)

    def finish(self):
        # Both roles must see close_notify. pending() alone misses buffered TLS records.
        require(len(self.history) == 10 and not self.stream.pending())
        self.timeout()
        with self.stream.unwrap():
            with self.trial.ledger.lock:
                self.trial.check()
                require(monotonic() < self.deadline)

    def exchange(self, position):
        trial = self.trial
        require(position == len(self.history) and position < 10)
        self.deadline = monotonic() + 5
        expected = trial.expand(public_sequence())[position]
        sending = self.controller == (position % 2 == 0)
        with trial.ledger.lock:
            self.check()
        if sending:
            frame = pack(expected)
            if trial.target(position):
                if trial.event == "wrong_ack":
                    frame = pack(dict(expected, ticket="wrong"))
                elif trial.event == "stale_proof":
                    frame = pack(dict(expected, proof="previous-session"))
                elif trial.event == "replayed_ticket":
                    frame = pack(dict(expected, ticket="spent-ticket"))
                elif trial.event == "partial":
                    frame = frame[:-1]
            require(4 < len(frame) <= 4100 and len(frame) <= self.remaining)
            self.timeout()
            if position in (4, 8):
                with trial.ledger.lock:
                    trial.inject("before_send")
                    trial.interlock(self)
                    trial.pending = trial.index
                    trial.state.attempts += 1
                    require(self.stream.send(frame) == len(frame))
            else:
                require(self.stream.send(frame) == len(frame))
            if (position, trial.event) in ((8, "extra_commit"), (9, "extra_ack")):
                require(self.stream.send(frame) == len(frame))
            if trial.target(position) and trial.event == "partial":
                raise EOFError
            record = expected
        else:
            def current():
                with trial.ledger.lock:
                    self.check()

            before = self.reader.remaining
            record = self.reader.read(current)
            require(not self.reader.tail and not self.stream.pending())
            require(exact(record, expected))
            require(before - self.reader.remaining == len(pack(expected)))
            frame = pack(record)
        self.remaining -= len(frame)
        with trial.ledger.lock:
            self.check()
            require(self.remaining >= 0)
            self.history.append(record)


class Trial:
    """The shared authority models assumptions that cannot be inferred from TLS."""

    def __init__(self, ledger, phase=None, event=None, step=0):
        self.ledger = ledger
        self.state = Simulation(ledger.spent)
        self.phase, self.event, self.step = phase, event, step
        self.index = 0
        self.pending = self.acknowledged = self.binding = None
        self.end = self.lease = 0
        self.handshakes = 0
        self.proofs = {}
        self.symbols = self.observer = None
        self.registered = set()
        self.ready = Event()
        self.pause = Event()
        self.resume = Event()

    def expand(self, records, *, observed=False):
        ids = self.observer if observed else self.symbols
        return [{k: ids.get(v, v) for k, v in record.items()} for record in records]

    def check(self):
        require(self.ledger.owner is self and monotonic() < min(self.end, self.lease))
        self.state.check()

    def attest(self, peer, through):
        """Issue only on the installer side, after receiving the fresh challenge."""
        peer.check()
        require(not peer.controller and len(peer.history) == through - 1)
        prefix = self.expand(self.state.claims["transcript"][:through], observed=True)
        require(exact(peer.history, prefix[:-1]))
        require(exact(self.state.claims["scope"], self.state.scope))
        handle = prefix[-1]["proof"]
        require(handle not in self.proofs)
        binding = peer.binding
        if self.event == "wrong_channel" and through == 4 * (self.step + 1):
            binding = b"unrelated"
        self.proofs[handle] = Attestation(binding, peer.history[0]["channel"],
                                          prefix[1]["session"], peer.history[-1]["nonce"],
                                          through, self.lease)

    def verify(self, peer, through):
        peer.check()
        claims = self.state.claims
        require(exact(claims["scope"], self.state.approved))
        require(exact(peer.history[:through], self.expand(claims["transcript"][:through], observed=True)))
        proof = self.proofs[peer.history[through - 1]["proof"]]
        require(proof.binding == peer.binding and proof.channel == peer.history[0]["channel"])
        require(proof.session == peer.history[1]["session"] and proof.through == through)
        require(proof.challenge == peer.history[through - 2]["nonce"] and monotonic() < proof.deadline)
        if through == 2:
            name, expiry = "boot-proof", 60
        else:
            name, expiry = f"slot-proof-{self.index + 1}", (self.index + 1) * 5
            require(exact(claims["slot"], self.state.slot) and exact(self.state.slot, SLOT))
        require(exact(claims["proofs"][name], dict(through=through, expires=expiry)))
        require(self.state.now < expiry)

    def interlock(self, peer):
        self.verify(peer, 2)
        self.verify(peer, 4 * (self.index + 1))
        require(self.state.ticket == self.symbols[f"t{self.index + 1}"])
        require(exact(self.state.generation, self.index + 1))

    def inject(self, phase):
        if self.phase == phase and self.index == self.step and self.event not in (
                "wrong_ack", "partial", "stale_proof", "replayed_ticket"):
            fault(self.event, self.state)

    def target(self, position):
        offset = {"stale_proof": 3, "replayed_ticket": 4, "partial": 4, "wrong_ack": 5}
        return position == offset.get(self.event, -20) + 4 * self.step

    def checkpoint(self, name):
        if self.event == name and self.index == self.step:
            self.pause.set()
            require(self.resume.wait(3))

    def installer(self, peer):
        peer.exchange(0)
        with self.ledger.lock:
            self.attest(peer, 2)
        peer.exchange(1)
        for index in range(2):
            base = 2 + 4 * index
            peer.exchange(base)
            with self.ledger.lock:
                self.verify(peer, 2)
                require(self.index == index and self.state.ticket is None)
                require(exact(self.state.slot, SLOT) and self.state.consumed == index)
                self.lease = monotonic() + 5
                self.state.ticket = self.symbols[f"t{index + 1}"]
                self.attest(peer, base + 2)
            peer.exchange(base + 1)
            peer.exchange(base + 2)
            self.checkpoint("before_decision")
            with self.ledger.lock:
                self.inject("at_consume")
                self.interlock(peer)
                # No I/O or callbacks between authorization, ticket burn and use.
                self.state.ticket = None
                self.state.generation += 1
                self.state.consumed += 1
                self.inject("after_consume")
            self.checkpoint("after_decision")
            peer.exchange(base + 3)
        if self.event != "truncated_close":
            peer.finish()

    def controller(self, peer):
        peer.exchange(0)
        peer.exchange(1)
        with self.ledger.lock:
            self.verify(peer, 2)
        for index in range(2):
            base = 2 + 4 * index
            peer.exchange(base)
            peer.exchange(base + 1)
            peer.exchange(base + 2)
            peer.exchange(base + 3)
            with self.ledger.lock:
                self.verify(peer, 2)
                self.verify(peer, base + 2)
                require(exact(self.state.generation, index + 2) and self.state.ticket is None)
                self.acknowledged = index
                self.pending = None
                self.index += 1
                if index == 0:
                    self.state.advance(5)
                    self.lease = self.end
        peer.finish()

    def serve(self, listener, context):
        with listener.accept()[0] as conn:
            conn.settimeout(5)
            with context.wrap_socket(conn, server_side=True) as stream:
                self.installer(Peer(self, stream, False))

    def run(self, pair):
        server, client = pair
        try:
            with self.ledger.reserve(self):
                self.end = self.lease = monotonic() + 60
                validate(FIXTURE)
                self.check()
                require(exact(self.state.claims["transcript"], FIXTURE["exchange"]))
                with socket.create_server((LOCAL, 0)) as listener, ThreadPoolExecutor(1) as pool:
                    listener.settimeout(5)
                    job = pool.submit(self.serve, listener, server)
                    with socket.create_connection(listener.getsockname(), timeout=5) as conn:
                        with client.wrap_socket(conn, server_hostname=LOCAL) as stream:
                            self.handshakes += 1
                            self.controller(Peer(self, stream, True))
                    job.result(timeout=5)
                self.check()
                return Result("simulated", self.acknowledged, None)
        except STOP:
            return Result("unknown" if self.pending is not None else "stopped",
                          self.acknowledged, self.pending)


class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as temp:
            cls.pair = contexts(Path(temp))

    def test_two_steps_and_no_reconnect(self):
        ledger = Ledger()
        trial = Trial(ledger)
        self.assertEqual(trial.run(self.pair), Result("simulated", 1, None))
        self.assertEqual((trial.state.consumed, trial.state.attempts), (2, 2))
        self.assertEqual(trial.handshakes, 1)
        retry = Trial(ledger)
        self.assertEqual(retry.run(self.pair), Result("stopped", None, None))
        self.assertEqual(retry.handshakes, 0)

    def test_trust_both_directions(self):
        for option in ("trust_server", "present_client"):
            with tempfile.TemporaryDirectory() as temp:
                pair = contexts(Path(temp), **{option: False})
                trial = Trial(Ledger())
                self.assertEqual(trial.run(pair), Result("stopped", None, None))
                self.assertEqual(trial.state.attempts, 0)

    def test_previous_channel_and_duplicate_identifiers(self):
        prior = Trial(Ledger())
        self.assertEqual(prior.run(self.pair).outcome, "simulated")
        for identifiers in (prior.symbols, dict.fromkeys(SYMBOLS, "duplicate")):
            trial = Trial(Ledger())
            trial.symbols = identifiers.copy()
            self.assertEqual(trial.run(self.pair), Result("stopped", None, None))
            self.assertEqual(trial.state.attempts, 0)

    def test_trailing_records_and_truncated_shutdown(self):
        for event in ("extra_commit", "extra_ack", "truncated_close"):
            trial = Trial(Ledger(), event=event)
            result = trial.run(self.pair)
            self.assertNotEqual(result.outcome, "simulated")
            self.assertLessEqual(trial.state.consumed, 2)
            self.assertIsNone(trial.ledger.owner)

    def test_post_consumption_drift_preserves_uncertainty(self):
        for step in range(2):
            for event in ("focus_restored", "expiry", "echo", "other_writer", "rotation"):
                trial = Trial(Ledger(), "after_consume", event, step)
                self.assertEqual(trial.run(self.pair), Result("unknown", 0 if step else None, step))
                self.assertEqual(trial.state.consumed, step + 1)
                self.assertEqual(trial.state.attempts, step + 1)

    def test_competing_owner_and_revocation_order(self):
        for event in ("before_decision", "after_decision"):
            for step in range(2):
                ledger = Ledger()
                trial = Trial(ledger, event=event, step=step)
                with ThreadPoolExecutor(1) as pool:
                    future = pool.submit(trial.run, self.pair)
                    try:
                        self.assertTrue(trial.pause.wait(4))
                        contender = Trial(ledger)
                        self.assertEqual(contender.run(self.pair), Result("stopped", None, None))
                        self.assertEqual(contender.handshakes, 0)
                        self.assertIs(ledger.owner, trial)
                        ledger.revoke()
                    finally:
                        trial.resume.set()
                    self.assertEqual(future.result(), Result("unknown", 0 if step else None, step))
                    self.assertEqual(trial.state.consumed, step + int(event == "after_decision"))
                    self.assertEqual(trial.state.attempts, step + 1)
                    self.assertIsNone(ledger.owner)

    def test_busy_route_spends_grant_without_opening_socket(self):
        ledger = Ledger()
        incumbent = object()
        ledger.owner = incumbent
        trial = Trial(ledger)
        self.assertEqual(trial.run(self.pair), Result("stopped", None, None))
        self.assertEqual(trial.handshakes, 0)
        self.assertIs(ledger.owner, incumbent)
        ledger.owner = None
        self.assertEqual(Trial(ledger).run(self.pair).outcome, "stopped")

    def test_all_faults_at_each_step(self):
        for phase, event, outcome, count in FIXTURE["faults"]:
            for step in range(2):
                with self.subTest(phase=phase, event=event, step=step):
                    ledger = Ledger()
                    trial = Trial(ledger, phase, event, step)
                    result = trial.run(self.pair)
                    self.assertEqual(result, Result(outcome, 0 if step else None,
                                                    step if outcome == "unknown" else None))
                    self.assertEqual(trial.state.consumed, step + count)
                    self.assertEqual(trial.state.attempts, step + int(phase != "before_send"))
                    self.assertIsNone(trial.state.ticket)
                    self.assertFalse(trial.proofs)
                    self.assertIsNone(ledger.owner)
                    self.assertEqual(trial.handshakes, 1)
                    self.assertEqual(Trial(ledger).run(self.pair).outcome, "stopped")

    def test_mismatched_attestation(self):
        for key in ("guest_boot", "instance", "measurement", "route_epoch", "peer"):
            trial = Trial(Ledger())
            trial.state.claims["scope"][key] = "other"
            self.assertEqual(trial.run(self.pair), Result("stopped", None, None))
            self.assertEqual(trial.state.attempts, 0)
        for step in range(2):
            for event in ("stale_proof", "wrong_channel", "replayed_ticket"):
                trial = Trial(Ledger(), event=event, step=step)
                self.assertEqual(trial.run(self.pair), Result(
                    "unknown" if event == "replayed_ticket" else "stopped",
                    0 if step else None, step if event == "replayed_ticket" else None))
                self.assertEqual(trial.state.consumed, step)


if __name__ == "__main__":
    unittest.main()
