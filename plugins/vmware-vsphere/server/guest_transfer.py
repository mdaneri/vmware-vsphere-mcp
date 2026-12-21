"""Stream a single VMware Guest Operations transfer over authenticated HTTPS."""
import os
import ssl
import stat
import tempfile
from contextlib import closing, contextmanager
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import urlsplit

from sessions import SessionError
from trust import ca_file

CHUNK_SIZE = 1024 * 1024


class GuestError(SessionError):
    """A guest operation error safe to return to an MCP client."""


def local_path(value):
    path = Path(value)
    if not path.is_absolute() or any(char in value for char in "\x00\r\n"):
        raise GuestError("Supply an absolute file path on the MCP host.")
    return path


@contextmanager
def upload_source(path):
    try:
        if not path.is_file():
            raise GuestError("The upload source must be a readable regular file on the MCP host.")
        with path.open("rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise GuestError("The upload source must be a readable regular file on the MCP host.")
            yield source, info.st_size
    except OSError:
        raise GuestError("Could not open or read the upload source on the MCP host.") from None


def chunks(source, size):
    remaining = size
    while remaining:
        data = source.read(min(remaining, CHUNK_SIZE))
        if not data:
            raise GuestError("The upload source shrank during transfer. Check the guest destination before retrying.")
        remaining -= len(data)
        yield data


@contextmanager
def transfer(ticket, server, host_certificate, method, body=None, size=None):
    # A ticket is a short-lived bearer URL. Send it only after authenticating
    # the endpoint and handle HTTP status codes without including the URL.
    try:
        url = urlsplit(ticket)
        host, port = url.hostname, url.port or 443
    except ValueError:
        raise GuestError("vSphere returned an invalid HTTPS guest transfer address.") from None
    if (url.scheme != "https" or not host or url.username is not None
            or url.password is not None or url.fragment or not url.path.startswith("/")):
        raise GuestError("vSphere returned an invalid HTTPS guest transfer address.")
    try:
        pin = None
        if host == "*" or (host, port) == (server.hostname, server.port or 443):
            host, port = server.hostname, server.port or 443
            context = ssl.create_default_context(cafile=ca_file(server))
        else:
            cert = host_certificate()
            if not cert:
                raise GuestError("vCenter did not provide the current ESXi host certificate for the guest transfer.")
            pem = bytes(cert).decode("ascii")
            pin = ssl.PEM_cert_to_DER_cert(pem)
            context = ssl.create_default_context(cadata=pem)
            # vCenter can return an inventory address absent from the certificate.
            # Authenticate the exact leaf supplied by the VM's trusted runtime host.
            context.check_hostname = False
        context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        target = url.path + ("?" + url.query if url.query else "")
        headers = {"Content-Length": str(size)} if method == "PUT" else {}
        with closing(HTTPSConnection(host, port, context=context, timeout=60)) as connection:
            connection.connect()
            if pin is not None and connection.sock.getpeercert(binary_form=True) != pin:
                raise GuestError("The guest transfer server certificate differs from the ESXi certificate supplied by vCenter.")
            connection.request(method, target, body=body, headers=headers)
            with connection.getresponse() as response:
                expected = {200, 201, 204} if method == "PUT" else {200}
                if response.status not in expected:
                    raise GuestError(f"Guest file transfer returned HTTP {response.status}. Check the source and destination before retrying.")
                yield response
    except GuestError:
        raise
    except (ssl.SSLError, ValueError):
        raise GuestError("Could not validate the guest file transfer server certificate or address.") from None
    except (OSError, HTTPException):
        raise GuestError("Guest file transfer was interrupted. A write may have an unknown outcome. Check the source and destination before retrying.") from None


def receive(response, destination, size, overwrite):
    if size < 0:
        raise GuestError("vSphere returned an invalid guest file size.")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".vsphere-guest-", delete=False) as file:
            tmp = Path(file.name)
            remaining = size
            while remaining:
                data = response.read(min(remaining, CHUNK_SIZE))
                if not data:
                    break
                file.write(data)
                remaining -= len(data)
            if remaining or response.read(1):
                raise GuestError("Guest download did not match the size reported by vSphere.")
        if overwrite:
            os.replace(tmp, destination)
        else:
            os.link(tmp, destination)
    except FileExistsError:
        raise GuestError("The download destination already exists. Select a new path or explicitly allow overwrite.") from None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
