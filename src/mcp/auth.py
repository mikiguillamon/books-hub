"""MCP grants narrow the permissions of a configured CWA profile."""

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from src.library.ledger import require

Permission = Literal[
    "library:read",
    "library:import",
    "library:edit",
    "library:convert",
    "library:download",
    "library:delete",
    "library:organize",
    "kindle:read",
    "kindle:send",
    "kindle:manage",
    "providers:read",
    "providers:manage",
    "admin:manage",
]
READ = frozenset({"library:read", "kindle:read", "providers:read"})
LEGACY_WRITE = READ | {
    "library:import",
    "library:edit",
    "library:delete",
    "library:organize",
    "kindle:send",
}


class Credential(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,48}$")
    token: str = Field(pattern=r"^[a-zA-Z0-9_-]{32,128}$", repr=False)
    kind: Literal["individual", "shared", "service"]
    permissions: list[Permission] = Field(min_length=1, max_length=13)
    libraries: list[int] | None = Field(default=None, max_length=100)
    devices: list[str] | None = Field(default=None, max_length=100)
    public_https: bool = False

    def grant(self, owner):
        require(
            self.libraries is None or all(0 < i < 2**31 for i in self.libraries),
            "invalid_credential_libraries",
        )
        require(
            self.devices is None or all(re.fullmatch(r"[a-f0-9]{32}", i) for i in self.devices),
            "invalid_credential_devices",
        )
        return Grant(
            owner,
            self.id,
            self.kind,
            frozenset(self.permissions),
            None if self.libraries is None else frozenset(self.libraries),
            None if self.devices is None else frozenset(self.devices),
            public_https=self.public_https,
        )


@dataclass(frozen=True)
class Grant:
    owner: int
    id: str
    kind: str
    permissions: frozenset[str]
    libraries: frozenset[int] | None = None
    devices: frozenset[str] | None = None
    legacy: str = ""
    public_https: bool = False

    def library(self, ident):
        require(self.libraries is None or ident in self.libraries)

    def device(self, ident):
        require(self.devices is None or ident in self.devices)

    def book(self, book, *, edit=False):
        if self.libraries is not None:
            ids = set(book["library_ids"])
            require(bool(ids) and (ids <= self.libraries if edit else bool(ids & self.libraries)))

    def key(self, key):
        return key if self.legacy else f"mcp/{self.id}/{key}"

    @property
    def actor(self):
        return {"id": self.id, "kind": self.kind}


def legacy_grant(owner, scope):
    return Grant(
        owner,
        f"legacy:{owner}:{scope}",
        "individual",
        READ if scope == "read" else LEGACY_WRITE,
        legacy=scope,
    )


JOB_PERMISSION = {
    "import": "library:import",
    "request": "library:import",
    "send": "kindle:send",
    "delete": "library:delete",
    "metadata": "library:edit",
    "shelf": "library:organize",
    "convert": "library:convert",
    "remove_format": "library:delete",
    "rule": "kindle:manage",
    "cover": "library:edit",
    "provider_change": "providers:manage",
    "kindle_observation": "kindle:manage",
}


def check_job(lib, grant, j, *, effect=False):
    data = j["data"]
    if j["kind"] == "kindle_observation":
        require(grant.libraries is None and grant.devices is None, "not_found")
    if data.get("delivery_method") == "direct":
        require(not grant.legacy and grant.devices is None, "not_found")
    if effect:
        require(JOB_PERMISSION.get(j["kind"]) in grant.permissions)
        if j["kind"] == "request" or "result_id" in data:
            require("providers:read" in grant.permissions)
        for ident in data.get("destinations", ()):
            require("kindle:send" in grant.permissions)
            grant.device(ident)
    if "library_id" in data:
        grant.library(data["library_id"])
    if data.get("device_id"):
        grant.device(data["device_id"])
    if data.get("book_id") and grant.libraries is not None:
        if j["kind"] == "delete" and j["state"] == "ready" and data.get("library_ids"):
            grant.book({"library_ids": data["library_ids"]}, edit=True)
            return
        grant.book(
            lib.clients[grant.owner].get_book(data["book_id"]),
            edit=j["kind"] in ("delete", "metadata", "convert", "remove_format", "cover")
            and effect,
        )
