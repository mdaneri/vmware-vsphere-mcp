"""Read local OVA packages without extracting archive-controlled paths."""
import hashlib
import json
import os
import re
import tarfile
from contextlib import contextmanager
from pathlib import PurePosixPath
from urllib.parse import unquote
from xml.etree.ElementTree import ParseError

from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException

from sessions import SessionError

OVF = "{http://schemas.dmtf.org/ovf/envelope/1}"
LIMIT = 8 * 1024 * 1024


def member_name(path):
    if (not path or any(c in path for c in "\\:\x00\r\n?#")
            or any(part in ("", ".", "..") for part in path.split("/"))):
        raise SessionError("Unsafe OVA member path.")
    return path


def specification(root):
    if root.tag != OVF + "Envelope":
        raise SessionError("Expected an OVF envelope.")
    spec = dict(DiskProvisioning="flat", IPAllocationPolicy="dhcpPolicy", IPProtocol="IPv4",
                MarkAsTemplate=False, PowerOn=False, InjectOvfEnv=False, WaitForIP=False, Name=None)
    networks = [node.get(OVF + "name") for node in root.findall(f".//{OVF}NetworkSection/{OVF}Network")]
    properties = {}
    for section in root.iter(OVF + "ProductSection"):
        for prop in section.findall(OVF + "Property"):
            if prop.get(OVF + "userConfigurable") not in ("true", "1"):
                continue
            key = prop.get(OVF + "key")
            if not key:
                raise SessionError("Missing OVF property key.")
            key = ".".join(filter(None, [section.get(OVF + "class"), key, section.get(OVF + "instance")]))
            if key in properties:
                raise SessionError("Duplicate OVF property key.")
            properties[key] = prop.get(OVF + "value", "")
    if len(set(networks)) != len(networks) or not all(networks):
        raise SessionError("Missing or duplicate OVF network name.")
    if networks:
        spec["NetworkMapping"] = [dict(Name=n, Network="") for n in networks]
    if properties:
        spec["PropertyMapping"] = [dict(Key=k, Value=v) for k, v in properties.items()]
    for option in root.iter(OVF + "Configuration"):
        if option.get(OVF + "default") in ("true", "1"):
            spec["Deployment"] = option.get(OVF + "id")
    return spec


class BoundedMember(tarfile.TarInfo):
    @classmethod
    def frombuf(cls, buf, encoding, errors):
        # tarfile reads extended headers into memory before yielding the member.
        item = super().frombuf(buf, encoding, errors)
        if item.type == tarfile.GNUTYPE_SPARSE or (not item.isfile() and item.size > LIMIT):
            raise SessionError("Unsupported or oversized OVA header.")
        return item


class Package:
    def __init__(self, archive):
        self.archive = archive
        self.members = {}
        length = os.fstat(archive.fileobj.fileno()).st_size
        for i, item in enumerate(archive):
            if i >= 10000 or item.size < 0 or item.issparse() or item.offset_data + item.size > length:
                raise SessionError("Invalid OVA member or too many entries.")
            key = member_name(item.name)
            if item.isdir():
                continue
            if not item.isfile() or key in self.members:
                raise SessionError("Expected unique regular OVA files.")
            self.members[key] = item
        descriptors = [k for k in self.members if k.lower().endswith(".ovf")]
        manifests = [k for k in self.members if k.lower().endswith(".mf")]
        if len(descriptors) != 1 or len(manifests) > 1:
            raise SessionError("Expected one OVF descriptor and at most one manifest.")
        descriptor = descriptors[0]
        self.base = PurePosixPath(descriptor).parent
        data = self.metadata(descriptor)
        self.xml = data.decode("utf-8-sig")
        root = fromstring(self.xml, forbid_dtd=True)
        self.spec = specification(root)
        self.files = set()
        for node in root.findall(f"{OVF}References/{OVF}File"):
            key = self.resolve(node.get(OVF + "href", ""))
            if key in self.files or key == descriptor:
                raise SessionError("Invalid OVF file reference.")
            size = node.get(OVF + "size")
            if size and (not size.isdecimal() or len(size) > 20 or int(size) != self.members[key].size):
                raise SessionError("OVF payload size mismatch.")
            self.files.add(key)
        self.checksums = {}
        if manifests:
            for line in self.metadata(manifests[0]).decode("utf-8-sig").splitlines():
                if not line.strip():
                    continue
                match = re.fullmatch(r"(SHA1|SHA256|SHA512)\s*\((.+)\)\s*=\s*([a-fA-F0-9]+)", line, re.I)
                if not match:
                    raise SessionError("Invalid OVA checksum manifest.")
                algorithm, path, digest = match.groups()
                key = self.resolve(path)
                if key in self.checksums or len(digest) != hashlib.new(algorithm).digest_size * 2:
                    raise SessionError("Invalid OVA checksum entry.")
                self.checksums[key] = (algorithm, digest.lower())
            if not (self.files | {descriptor}) <= self.checksums.keys():
                raise SessionError("Incomplete OVA checksum manifest.")
            self.verify(descriptor, self.hasher(descriptor, data))

    def metadata(self, key):
        if self.members[key].size > LIMIT:
            raise SessionError("OVA metadata exceeds 8 MiB.")
        with self.archive.extractfile(self.members[key]) as stream:
            return stream.read()

    def resolve(self, path):
        key = str(self.base / member_name(unquote(path)))
        if key not in self.members:
            raise SessionError("Missing referenced OVA file.")
        return key

    def hasher(self, key, data=b""):
        return hashlib.new(self.checksums.get(key, ("sha256", None))[0], data)

    def verify(self, key, digest):
        if key in self.checksums and digest.hexdigest() != self.checksums[key][1]:
            raise SessionError("OVA checksum mismatch.")


@contextmanager
def package(path):
    try:
        archive = tarfile.open(path, "r:", tarinfo=BoundedMember)
        with archive:
            parsed = Package(archive)
            yield parsed
    except (tarfile.TarError, ParseError, DefusedXmlException, UnicodeError, EOFError, RecursionError):
        raise SessionError("Invalid OVA archive or unsafe OVF descriptor.") from None


def inspect(path):
    with package(path) as parsed:
        return json.dumps(parsed.spec)
