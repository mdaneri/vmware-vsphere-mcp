"""Per-endpoint certificate approval. Inspection performs only a TLS handshake."""
import hashlib
import os
import socket
import ssl
import tempfile
from pathlib import Path

from cryptography import x509


def directory():
    return Path(os.environ.get("VSPHERE_CONFIG_DIR", Path.home() / ".config/vmware-vsphere")) / "certificates"


def pin_file(url):
    identity = f"{url.hostname}:{url.port or 443}"
    return directory() / (hashlib.sha256(identity.encode()).hexdigest() + ".pem")


def inspect(url):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with socket.create_connection((url.hostname, url.port or 443), timeout=8) as tcp:
        with context.wrap_socket(tcp, server_hostname=url.hostname) as tls:
            der = tls.getpeercert(binary_form=True)
    cert = x509.load_der_x509_certificate(der)
    details = {"host": url.hostname, "port": url.port or 443,
               "sha256": hashlib.sha256(der).digest().hex(":").upper(),
               "subject": cert.subject.rfc4514_string(), "issuer": cert.issuer.rfc4514_string(),
               "expires": cert.not_valid_after_utc.isoformat()}
    return details, ssl.DER_cert_to_PEM_cert(der)


def trust_material(url):
    pin = pin_file(url)
    if pin.is_file():
        details, pem = inspect(url)
        if pem != pin.read_text(encoding="ascii"):
            raise ValueError(f"Certificate changed for {url.hostname}. Review {details['sha256']} with certificate_review.")
        return str(pin), pem
    ca = os.getenv("GOVC_TLS_CA_CERTS") or None
    return ca, Path(ca).read_text("ascii") if ca else None


def ca_file(url):
    return trust_material(url)[0]


def save_approved(url, fingerprint):
    details, pem = inspect(url)
    if details["sha256"] != fingerprint:
        raise ValueError("The certificate changed during review. Start certificate_review again.")
    target = pin_file(url)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Both backends continue to enforce hostname and certificate validity.
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        tmp.write(pem.encode("ascii"))
    os.replace(tmp.name, target)
    return details
