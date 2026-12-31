"""Process-local vCenter sessions. All blocking entry points run on workers."""
import asyncio
import base64
import json
import os
import ssl
import time
from contextlib import closing, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache, wraps
from http.client import HTTPSConnection
from threading import Condition, Event
from urllib.parse import SplitResult, urlsplit

from pyVim.connect import Disconnect, SmartConnect
from pyVmomi import vim, vmodl

from local_profile import local_credentials, profile_path
from trust import pin_file, trust_material


class SessionError(ValueError):
    pass


class UnknownWrite(SessionError):
    def __init__(self):
        super().__init__(UNKNOWN)


class TaskUncertain(ConnectionError):
    pass


class VerificationError(SessionError):
    def __init__(self, operation, vm_id, cause):
        super().__init__(f"{operation} completed for {vm_id}, but verification failed. "
                         "Check the VM state before retrying.")
        self.invalidate = isinstance(cause, vim.fault.NotAuthenticated) or not isinstance(
            cause, (vmodl.MethodFault, SessionError, AttributeError))


@contextmanager
def verify_write(operation, vm_id):
    """Enter only after the mutation task has reported success."""
    try:
        yield
    except Exception as exc:
        raise VerificationError(operation, vm_id, exc) from None


class Expired(SessionError):
    def __init__(self):
        super().__init__("vCenter session expired.")
        self.config = _current.get()


UNKNOWN = "Write outcome unknown. Check the task or target state before retrying."
_retry_config = ContextVar("retry_config", default=None)
_stopping = ContextVar("stopping", default=None)
_operation = ContextVar("operation_config", default=None)
_current = ContextVar("vcenter_config", default=None)


@lru_cache(maxsize=1)
def _profile_credentials(path, revision):
    # local_profile.configure atomically replaces the profile after updating the keyring.
    return local_credentials()


def credentials():
    values = {key: os.getenv(key, os.getenv(alias)) for key, alias in (
        ("GOVC_URL", "VCENTER_URL"), ("GOVC_USERNAME", "VCENTER_USER"), ("GOVC_PASSWORD", "VCENTER_PASSWORD"))}
    if any(values.values()):
        return {key: value for key, value in values.items() if value is not None}
    try:
        path = profile_path()
        if not path.exists():
            return {}
        stat = path.stat()
        return _profile_credentials(path, (stat.st_ino, stat.st_mtime_ns)).copy()
    except Exception:
        raise SessionError("Could not read the local vCenter profile or credential store.") from None


def datacenter():
    if config := _current.get():
        return config.datacenter
    return os.getenv("GOVC_DATACENTER", "")


def transfer_tls():
    """Use only the trust material captured by this SOAP lease."""
    config = _current.get()
    if not config:
        raise SessionError("An active vCenter lease is required.")
    pin = ssl.PEM_cert_to_DER_cert(config.pem) if config.ca == str(pin_file(config.url)) else None
    return config.context(), pin


def verified_scope():
    """Identify the current verified SOAP lease without retaining login secrets."""
    config = _current.get()
    if not config or config.url.scheme != "https":
        raise SessionError("Verified vCenter lease required.")
    context = config.context()
    if not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED:
        raise SessionError("Verified vCenter lease required.")
    return config.url, config.username, config.datacenter, config.ca, config.pem


def endpoint():
    if config := _current.get():
        return config.url
    return configured_endpoint(credentials())


def configured_endpoint(values):
    url = urlsplit(values.get("GOVC_URL", ""))
    if url.scheme != "https" or not url.hostname or url.username is not None or url.query or url.fragment:
        raise SessionError("Set GOVC_URL to an HTTPS vCenter URL without credentials.")
    return url


@dataclass(frozen=True, repr=False)
class Config:
    url: SplitResult
    username: str
    password: str
    datacenter: str
    ca: str | None
    pem: str | None

    @classmethod
    def load(cls):
        values = credentials()
        url = configured_endpoint(values)
        ca, pem = trust_material(url)
        return cls(url, values["GOVC_USERNAME"], values["GOVC_PASSWORD"],
                   os.getenv("GOVC_DATACENTER", ""), ca, pem)

    def context(self):
        context = ssl.create_default_context(cadata=self.pem)
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        return context


class RestNotFound(SessionError):
    pass


class RestClient:
    """One Automation API session. Use independent connections for concurrent requests."""
    def __init__(self, config, context):
        self.url = config.url
        self.context = context
        auth = base64.b64encode(f"{config.username}:{config.password}".encode()).decode()
        headers = {"Authorization": "Basic " + auth}
        self.legacy = False
        try:
            self.token = self._send("POST", "/api/session", headers)
        except RestNotFound:
            # Older vCenter endpoints and vcsim expose only the /rest binding.
            self.legacy = True
            self.token = self._send("POST", "/rest/com/vmware/cis/session", headers)["value"]
        if not isinstance(self.token, str) or not self.token:
            raise SessionError("Invalid REST login response.")

    def _send(self, method, path, headers, body=None):
        with closing(HTTPSConnection(self.url.hostname, self.url.port or 443,
                                     context=self.context, timeout=60)) as conn:
            conn.request(method, path, body, headers)
            with conn.getresponse() as response:
                if response.status == 404:
                    raise RestNotFound("vCenter REST returned HTTP 404.")
                if response.status == 401:
                    raise Expired()
                if not 200 <= response.status < 300:
                    if response.status >= 500:
                        raise ConnectionError()
                    raise SessionError(f"vCenter REST returned HTTP {response.status}.")
                data = response.read()
                return json.loads(data) if data else None

    def request(self, method, path, body=None, *, token=None):
        if not path.startswith("/api/") and not (self.legacy and path.startswith("/rest/com/vmware/")):
            raise SessionError("Expected a vCenter API path.")
        headers = {"vmware-api-session-id": self.token, "Content-Type": "application/json"}
        if token:
            headers["Client-Token"] = token
        data = self._send(method, path, headers, json.dumps(body) if body is not None else None)
        return data.get("value") if path.startswith("/rest/") and data else data

    def upload(self, uri, chunks, size):
        target = urlsplit(uri)
        if (target.scheme != "https" or target.username is not None or target.fragment
                or target.hostname != self.url.hostname or (target.port or 443) != (self.url.port or 443)
                or not target.path.startswith("/") or target.path.startswith("//")):
            raise SessionError("Unexpected Content Library upload endpoint.")
        path = target.path + ("?" + target.query if target.query else "")
        self._send("PUT", path, {"vmware-api-session-id": self.token,
                                 "Content-Type": "application/octet-stream",
                                 "Content-Length": str(size)}, chunks)

    def close(self):
        self.request("DELETE", "/rest/com/vmware/cis/session" if self.legacy else "/api/session")


@dataclass(eq=False)
class Client:
    value: object
    users: int = 0
    last_used: float = 0


class Sessions:
    def __init__(self, idle=900):
        self.idle = idle
        self.condition = Condition()
        self.clients = {}
        self.failed_until = {}
        self.config = self.context = None
        self.stopping = Event()
        self.active = 0

    @property
    def closed(self):
        return self.stopping.is_set()

    def _retire(self, kind, client):
        # A late expiry from an old borrower must never evict its replacement.
        if self.clients.get(kind) is client:
            del self.clients[kind]
        if not client.users:
            with suppress(Exception):
                if kind == "soap":
                    Disconnect(client.value)
                else:
                    client.value.close()

    def _reset(self):
        for kind, client in list(self.clients.items()):
            self._retire(kind, client)
        self.config = self.context = None
        self.failed_until.clear()

    @contextmanager
    def transfer(self):
        """Pin a multi-request transfer and let it reconcile during shutdown."""
        with self.lease("rest"):
            token = _operation.set(_current.get())
            try:
                yield
            finally:
                _operation.reset(token)

    def _acquire(self, kind):
        if self.closed and _operation.get() is None:
            raise SessionError("vCenter sessions are shutting down.")
        try:
            config = Config.load()
            if config != self.config:
                self._reset()
                self.context = config.context()
                self.config = config
        except Exception:
            self._reset()
            raise SessionError("Check vCenter credentials and TLS trust. Use certificate_review for certificate changes.") from None

        if _operation.get() not in (None, config):
            raise SessionError("vCenter configuration changed during the operation.")
        if _retry_config.get() not in (None, config):
            raise SessionError("vCenter configuration changed during refresh. Repeat the read.")
        now = time.monotonic()
        client = self.clients.get(kind)
        if client and not client.users and now - client.last_used >= self.idle:
            self._retire(kind, client)
            client = None
        if not client:
            if now < self.failed_until.get(kind, 0):
                raise SessionError("vCenter login failed. Check credentials and TLS trust.")
            try:
                if kind == "soap":
                    value = SmartConnect(host=config.url.hostname, port=config.url.port or 443,
                                         user=config.username, pwd=config.password,
                                         sslContext=self.context, httpConnectionTimeout=60)
                else:
                    value = RestClient(config, self.context)
            except Exception:
                self.failed_until[kind] = time.monotonic() + 2
                raise SessionError("vCenter login failed. Check credentials and TLS trust.") from None
            client = self.clients[kind] = Client(value)
        client.users += 1
        self.active += 1
        return client

    @contextmanager
    def lease(self, kind="soap"):
        with self.condition:
            client = self._acquire(kind)
            token = _current.set(self.config)
            shutdown = _stopping.set(self.stopping)
        invalid = False
        try:
            yield client.value
        except (vim.fault.NotAuthenticated, Expired):
            invalid = True
            raise Expired() from None
        except VerificationError as exc:
            invalid = exc.invalidate
            raise
        except (vmodl.MethodFault, SessionError, AttributeError):
            raise
        except Exception:
            invalid = True
            raise
        finally:
            _stopping.reset(shutdown)
            _current.reset(token)
            with self.condition:
                client.users -= 1
                client.last_used = time.monotonic()
                if invalid or self.clients.get(kind) is not client:
                    self._retire(kind, client)
                self.active -= 1
                self.condition.notify_all()

    async def rest(self, method, path, body=None):
        def call():
            with self.lease("rest") as client:
                return client.request(method, path, body)
        return await asyncio.to_thread(execute, call, method in ("GET", "HEAD"))

    def close(self):
        with self.condition:
            self.stopping.set()
            self.condition.notify_all()
            self.condition.wait_for(lambda: not self.active)
            self._reset()
            _profile_credentials.cache_clear()


def execute(operation, read):
    retry = None
    for attempt in range(2):
        token = _retry_config.set(retry)
        try:
            return operation()
        except TaskUncertain as exc:
            raise SessionError(f"Task {exc}. {UNKNOWN}") from None
        except Expired as exc:
            retry = exc.config
            if not read:
                raise UnknownWrite() from None
            if attempt:
                raise SessionError("vCenter session expired again after refresh.") from None
        except vmodl.MethodFault as exc:
            raise SessionError(f"vCenter rejected the operation ({type(exc).__name__}).") from None
        except SessionError:
            raise
        except Exception:
            if read:
                raise SessionError("vCenter communication failed.") from None
            raise UnknownWrite() from None
        finally:
            _retry_config.reset(token)


def sdk(*, read=False):
    def decorate(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            return execute(lambda: fn(*args, **kwargs), read)
        return wrapped
    return decorate


def wait_task(task):
    """Poll this task alone, without a shared PropertyCollector update stream."""
    while True:
        try:
            info = task.info
        except vim.fault.NotAuthenticated:
            raise
        except vmodl.MethodFault:
            raise ConnectionError("Task state unavailable.") from None
        if info.state == vim.TaskInfo.State.success:
            return info.result
        if info.state == vim.TaskInfo.State.error:
            raise info.error
        stopping = _stopping.get()
        if stopping is None:
            time.sleep(0.5)
        elif stopping.wait(0.5):
            raise ConnectionError("Shutdown during task wait.")
