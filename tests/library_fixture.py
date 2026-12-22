"""Temporary local Content Library for integration tests."""
from pyVmomi import vim

import backend
from inventory import resolve


def create_library(name, datastore):
    with backend.session() as si:
        store = resolve(si.content, datastore, vim.Datastore)
        spec = dict(name=name, type="LOCAL", storage_backings=[dict(type="DATASTORE", datastore_id=store._moId)])
    with backend.sessions.lease("rest") as client:
        if client.legacy:
            key = client.request("POST", "/rest/com/vmware/content/local-library", {"create_spec": spec})
        else:
            key = client.request("POST", "/api/content/local-library", spec)
        if not isinstance(key, str) or not key:
            raise RuntimeError("Missing library ID")
        return key


def remove_library(key):
    from urllib.parse import quote

    with backend.sessions.lease("rest") as client:
        prefix = "/rest/com/vmware/content/local-library/id:" if client.legacy else "/api/content/local-library/"
        client.request("DELETE", prefix + quote(key, safe=""))
