"""Issue 50 feasibility tests only. No installer, SDK, real targets or credential writes."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from queue import Queue
import secrets
import socket
import ssl
import sys
import tempfile
import time
import unittest

from pyVmomi import vim
from simulator import certificate

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins/vmware-vsphere/server"))
import main

# A fictional two-state installer. The only outbound bytes are public test markers.
STEPS = (b"fixture/create\n", b"fixture/confirm\n")
MARKER = b"OK"
ISO = sha256(b"fictional media").digest()


@dataclass(frozen=True)
class Scope:
    installation: bytes
    endpoint: tuple
    origin: str = "https://fixture.invalid/sdk"
    vc: str = "vc-1"
    vm: str = "vm-1"
    instance: str = "instance-1"
    bios: str = "bios-1"
    host: str = "host-1"
    boot: int = 1
    config: int = 1
    media: bytes = ISO
    receipt: str = "attachment-1"
    profile: str = "fixture-v1"
    account: str = "fixture"
    alias: str = "op:fixture"
    steps: tuple = STEPS


@dataclass(frozen=True)
class Observation:
    scope: Scope
    channel: bytes
    challenge: bytes
    step: int
    trusted: bool = True
    unique: bool = True
    powered: bool = True
    tools_absent: bool = True
    attached: bool = True
    exclusive: bool = True
    focused: bool = True
    empty: bool = True
    echo: bool = False
    concealed_sdk: bool = True


class Trial:
    """One in-memory approval. The queue models an unavailable trusted side channel."""

    def __init__(self, endpoint):
        if endpoint[0] != "127.0.0.1":
            raise ValueError("Loopback only")
        self.scope = Scope(secrets.token_bytes(16), endpoint)
        self.deadline = time.monotonic() + 5
        self.used = False
        self.events = Queue()
        self.probes = Queue()
        self.values = [b"synthetic", b"synthetic"]
        self.writes = 0

    def run(self, context, *, partial=False):
        if self.used or time.monotonic() >= self.deadline:
            return "denied"
        self.used = True
        try:
            with socket.create_connection(self.scope.endpoint, timeout=2) as sock, \
                    context.wrap_socket(sock, server_hostname="127.0.0.1") as stream:
                channel = stream.get_channel_binding()
                if not channel or stream.getpeername() != self.scope.endpoint:
                    return "unsupported"
                for step, prompt in enumerate(STEPS):
                    # This fixture treats a short read as ambiguous. Never accumulate
                    # terminal history or search a transcript for matching substrings.
                    if stream.recv(len(prompt) + 1) != prompt:
                        return "unsupported"
                    value = self.values[step]
                    if not (1 <= len(value) <= 64 and all(33 <= c <= 126 for c in value)
                            and secrets.compare_digest(value, self.values[0])):
                        return "denied"
                    challenge = secrets.token_bytes(16)
                    self.probes.put(challenge)
                    proof = self.events.get(timeout=2)
                    if isinstance(proof, Exception):
                        raise proof
                    if (proof != Observation(self.scope, channel, challenge, step)
                            or time.monotonic() >= self.deadline):
                        return "unsupported"
                    self.writes += 1
                    if stream.send(MARKER[:1] if partial else MARKER) != len(MARKER):
                        return "unknown"
                if stream.recv(6) == b"done\n" and time.monotonic() < self.deadline:
                    return "simulated"
        except Exception:
            pass
        return "unknown" if self.writes else "unsupported"


class SerialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            certificate(root)
            cls.server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            cls.server.load_cert_chain(root / "cert.pem", root / "key.pem")
            cls.client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            cls.client.load_verify_locations(root / "cert.pem")

    def test_current_surface(self):
        tools = asyncio.run(main.mcp.list_tools())
        self.assertFalse(any("serial" in tool.name for tool in tools))
        backing = vim.vm.device.VirtualSerialPort.URIBackingInfo
        fields = {field.name for field in backing._GetPropertyList()}
        self.assertEqual(fields - {"dynamicType", "dynamicProperty"},
                         {"direction", "serviceURI", "proxyURI"})

    def exercise(self, *, client=None, first=STEPS[0], observe=lambda event: event,
                 second=b"synthetic", partial=False, finish=True, expire=False):
        with socket.create_server(("127.0.0.1", 0)) as listener, ThreadPoolExecutor(1) as pool:
            listener.settimeout(3)
            trial = Trial(listener.getsockname())
            trial.values[1] = second
            future = pool.submit(trial.run, client or self.client, partial=partial)
            received = []
            with listener.accept()[0] as peer:
                peer.settimeout(3)
                try:
                    with self.server.wrap_socket(peer, server_side=True) as tls:
                        for index, frame in enumerate((first, STEPS[1])):
                            tls.sendall(frame)
                            if frame == STEPS[index] and trial.values[index] == b"synthetic":
                                challenge = trial.probes.get(timeout=2)
                                if expire:
                                    trial.deadline = time.monotonic()
                                event = Observation(trial.scope, tls.get_channel_binding(), challenge, index)
                                trial.events.put(observe(event))
                            data = tls.recv(3)
                            if not data:
                                break
                            received.append(data)
                            if data != MARKER:
                                break
                        else:
                            if finish:
                                tls.sendall(b"done\n")
                except (ssl.SSLError, ConnectionResetError, ConnectionAbortedError):
                    pass  # Peer may abort on trust failure or a rejected transition.
            result = future.result()
            self.assertEqual(trial.run(self.client), "denied")
            self.assertEqual(trial.writes, len(received))
            return result, received

    def test_progress_and_unknown_outcomes(self):
        self.assertEqual(self.exercise(), ("simulated", [MARKER, MARKER]))
        self.assertEqual(self.exercise(partial=True), ("unknown", [MARKER[:1]]))
        self.assertEqual(self.exercise(finish=False), ("unknown", [MARKER, MARKER]))

    def test_tls_and_prompt_are_insufficient(self):
        self.assertEqual(self.exercise(client=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)),
                         ("unsupported", []))
        self.assertEqual(self.exercise(observe=lambda _: None), ("unsupported", []))
        for frame in (b"fixture/", b"synthetic\n", STEPS[0] + b"?", STEPS[1]):
            self.assertEqual(self.exercise(first=frame), ("unsupported", []))

    def test_drift_and_stale_evidence(self):
        for field in Scope.__dataclass_fields__:
            with self.subTest(field=field):
                def drift(event):
                    return replace(event, scope=replace(event.scope, **{field: None}))
                self.assertEqual(self.exercise(observe=drift), ("unsupported", []))
        for field in Observation.__dataclass_fields__:
            with self.subTest(field=field):
                def invalidate(event):
                    value = getattr(event, field)
                    return replace(event, **{field: not value if isinstance(value, bool) else None})
                self.assertEqual(self.exercise(observe=invalidate), ("unsupported", []))
        history = []
        def replay(event):
            history.append(event)
            return history[0]
        self.assertEqual(self.exercise(observe=replay), ("unsupported", [MARKER]))

    def test_rotation_encoding_and_redaction(self):
        for value in (b"changed", b"", b"\x00", b"\xff", b"x" * 65):
            self.assertEqual(self.exercise(second=value), ("denied", [MARKER]))
        for error in (TimeoutError("synthetic"), ValueError("synthetic")):
            self.assertEqual(self.exercise(observe=lambda _: error), ("unsupported", []))

    def test_expired(self):
        self.assertEqual(self.exercise(expire=True), ("unsupported", []))
        trial = Trial(("127.0.0.1", 0))
        trial.deadline = time.monotonic()
        self.assertEqual(trial.run(self.client), "denied")
        self.assertFalse(trial.writes)


if __name__ == "__main__":
    unittest.main()
