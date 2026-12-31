"""Synthetic protocol oracle. No sockets, secrets, provider or installer integration."""
from copy import deepcopy
from dataclasses import dataclass
import json
from pathlib import Path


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


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def load(name):
    return json.loads(Path(__file__).with_name(name).read_text(encoding="utf-8"), object_pairs_hook=unique)


# The contract must survive edits to either fixture, including field deletions.
SCOPE = dict(installation="trial-A", expires=60, origin="https://vc.invalid/sdk",
             vcenter="vc-A", build="fixture", vm="vm-1", instance="instance-A", bios="bios-A",
             host="host-1", configuration="rev-1", power="poweredOn", power_epoch="power-1",
             guest_boot="boot-1", tools="absent", iso_sha256="a" * 64, receipt="receipt-A",
             drive="cd-1", backing="datastore-1/fixture.iso", measurement="image-A",
             profile="fictional-v1", endpoint="serial.invalid", peer="peer-A", port="uart-1",
             route_epoch="lease-A", controller="controller-A", installer="agent-A",
             account="fixture", reference="op:fixture", revision="revision-A", steps=["create", "confirm"])
GATES = dict.fromkeys("""
    authorized trusted_vcenter unique media_verified owned_attachment exclusive tls_verified
    attested profile_reviewed sdk_opt_in vm_bound concealed binding_current encoding_valid
    value_continuous authority_online verifier_online epoch_current
""".split(), True)
GATES["revoked"] = False
SLOT = dict(owner="agent-A", account="fixture", focused=True, empty=True,
            echo=False, logging=False, locked=True)
FAULTS = {
    "before_send": "guest_reboot rotation revocation expiry reroute reconnect authority_loss",
    "at_consume": "focus_restored echo other_writer revocation expiry partial verifier_loss authority_loss rollback restart",
    "after_consume": "revocation authority_loss restart rollback verifier_loss lost_ack wrong_ack",
}


def public_sequence():
    """Independent allowlist. Only the constant PUBLIC marker can enter a COMMIT."""
    opening = dict(version=1, grant=SCOPE["installation"], channel="channel-A", nonce="n0")
    yield dict(type="OPEN", **opening)
    yield dict(type="BOUND", **opening, session="s1", proof="boot-proof")
    for i, operation in enumerate(SCOPE["steps"]):
        step = dict(session="s1", index=i)
        ticket, nonce = f"t{i + 1}", f"n{i + 1}"
        yield dict(type="PREPARE", **step, operation=operation, account=SCOPE["account"], nonce=nonce)
        yield dict(type="READY", **step, nonce=nonce, ticket=ticket, generation=i + 1,
                   until=5 * (i + 1), proof=f"slot-proof-{i + 1}")
        yield dict(type="COMMIT", **step, ticket=ticket, generation=i + 1, marker="PUBLIC")
        yield dict(type="ACK", **step, ticket=ticket, status="consumed")


def validate(data):
    require(data.keys() == {"scope", "gates", "slot", "exchange", "faults"})
    require(exact(data["scope"], SCOPE) and exact(data["gates"], GATES) and exact(data["slot"], SLOT))
    expected = [[phase, name, "stopped" if phase == "before_send" else "unknown",
                 int(phase == "after_consume")] for phase, names in FAULTS.items() for name in names.split()]
    require(exact(data["faults"], expected))
    require(exact(data["exchange"], list(public_sequence())))


FIXTURE = load("serial_protocol.json")
VERIFIER = load("serial_verifier.json")


def pack(record):
    body = json.dumps(record, separators=(",", ":")).encode()
    return len(body).to_bytes(4, "big") + body


class FrameReader:
    """Bounded offline byte decoder shared by both directions of one exchange."""

    def __init__(self, chunks, budget=41000):
        require(0 < budget <= 41000)
        self.remaining = budget
        self.count = 0
        self.chunks = iter(chunks)
        self.tail = b""

    def take(self, size, check):
        require(size <= self.remaining)
        result = bytearray()
        while len(result) < size:
            check()
            if not self.tail:
                self.tail = next(self.chunks)
                check()
                require(type(self.tail) is bytes and 0 < len(self.tail) <= self.remaining)
            n = min(len(self.tail), size - len(result))
            result.extend(self.tail[:n])
            self.tail = self.tail[n:]
            self.remaining -= n
        return bytes(result)

    def read(self, check):
        require(self.count < 10)
        self.count += 1
        size = int.from_bytes(self.take(4, check), "big")
        require(1 <= size <= 4096)
        body = self.take(size, check).decode("utf-8")
        # Only flat records are legal. Reject nesting before recursive JSON decoding.
        quoted = escaped = False
        for i, char in enumerate(body):
            if escaped:
                escaped = False
            elif quoted and char == "\\":
                escaped = True
            elif char == '"':
                quoted = not quoted
            elif not quoted and char in "[{":
                require(i == 0 and char == "{")
        record = json.loads(body, object_pairs_hook=unique)
        require(type(record) is dict and all(type(x) in (str, int) for x in record.values()))
        check()
        return record

    def finish(self):
        end = object()
        require(not self.tail and next(self.chunks, end) is end)


@dataclass(frozen=True)
class Result:
    outcome: str
    acknowledged: int | None
    pending: int | None


class Simulation:
    def __init__(self, spent):
        self.spent = spent
        self.approved = deepcopy(FIXTURE["scope"])
        self.scope = deepcopy(SCOPE)
        self.gates = FIXTURE["gates"].copy()
        self.slot = FIXTURE["slot"].copy()
        self.claims = deepcopy(VERIFIER)
        self.history = []
        self.channel = "channel-A"
        self.generation = 1
        self._now = 0
        self.consumed = self.attempts = 0
        self.acknowledged = self.pending = self.ticket = None
        self.closed = False

    @property
    def now(self):
        return self._now

    def advance(self, seconds):
        require(type(seconds) is int and seconds >= 0)
        self._now += seconds

    def check(self):
        require(not self.closed and exact(self.approved, SCOPE) and exact(self.scope, self.approved))
        require(exact(self.gates, GATES) and self.channel == "channel-A")
        require(self.now < min(60, self.approved["expires"]))

    def verify(self, name, through, expiry):
        evidence = self.claims
        require(exact(evidence["scope"], self.approved))
        require(exact(evidence["proofs"][name], dict(through=through, expires=expiry)))
        require(self.now < expiry and exact(evidence["transcript"][:through], self.history[:through]))
        if through > 2:
            require(exact(evidence["slot"], self.slot))

    def interlock(self, generation, until):
        self.check()
        self.verify("boot-proof", 2, 60)
        self.verify(f"slot-proof-{generation}", 4 * generation, until)
        require(exact(self.generation, generation) and exact(self.slot, SLOT))
        require(self.ticket == f"t{generation}")

    def run(self, records, inject=lambda phase, state: None):
        return self.run_frames(map(pack, records), inject)

    def run_frames(self, chunks, inject=lambda phase, state: None):
        try:
            validate(FIXTURE)
            grant = self.approved["installation"]
            require(grant == SCOPE["installation"] and grant not in self.spent)
            self.spent.add(grant)
            self.check()
            reader = FrameReader(chunks)
            until = 60

            def receive(kind, **fields):
                deadline = min(until, self.now + 5)

                def current():
                    self.check()
                    require(self.now < deadline)

                frame = reader.read(current)
                require(exact(frame, dict(type=kind, **fields)))
                self.history.append(frame)

            opening = dict(version=1, grant=grant, channel=self.channel, nonce="n0")
            receive("OPEN", **opening)
            receive("BOUND", **opening, session="s1", proof="boot-proof")
            self.verify("boot-proof", 2, 60)
            for index, operation in enumerate(self.approved["steps"]):
                generation = index + 1
                step = dict(session="s1", index=index)
                nonce = f"n{generation}"
                ticket = f"t{generation}"
                until = 5 * generation
                receive("PREPARE", **step, operation=operation, account=self.scope["account"], nonce=nonce)
                self.ticket = ticket
                receive("READY", **step, nonce=nonce, ticket=ticket, generation=generation,
                        until=until, proof=f"slot-proof-{generation}")
                self.interlock(generation, until)
                inject("before_send", self)
                self.interlock(generation, until)
                self.pending = index
                self.attempts += 1
                receive("COMMIT", **step, ticket=ticket, generation=generation, marker="PUBLIC")
                inject("at_consume", self)
                # One simulated authority decision. No callback inside this transition.
                self.interlock(generation, until)
                self.ticket = None
                self.generation += 1
                self.consumed += 1
                inject("after_consume", self)
                receive("ACK", **step, ticket=ticket, status="consumed")
                self.verify("boot-proof", 2, 60)
                self.verify(f"slot-proof-{generation}", 4 * generation, until)
                self.acknowledged = index
                self.pending = None
                if index == 0:
                    self.advance(until - self.now)  # Schedule the next synthetic step.
            reader.finish()
            self.check()
            return Result("simulated", self.acknowledged, None)
        except (ValueError, KeyError, TypeError, StopIteration, OSError, EOFError):
            return Result("unknown" if self.pending is not None else "stopped",
                          self.acknowledged, self.pending)
        finally:
            self.ticket = None
            self.closed = True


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
