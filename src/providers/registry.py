"""Reviewed adapter registry. Instance settings are data, never import paths."""

import json
import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken
from pydantic import BaseModel, ConfigDict, Field

from src.library.ledger import event, require, uid

from .base import FORMATS, ProviderError
from .normalize import normalize_language
from .public import ENDPOINTS


@dataclass(frozen=True)
class Manifest:
    label: str
    capabilities: tuple[str, ...]
    version: int = 1


META = ("search", "metadata", "status", "pagination")
FILES = (*META, "availability", "acquire", "resolve", "language", "format", "auth", "browse")
REGISTRY = {
    "openlibrary": Manifest("Open Library", META),
    "gutenberg": Manifest("Project Gutenberg", (*META, "acquire", "resolve", "format")),
    "archive": Manifest("Internet Archive", META),
    "gutendex": Manifest("Gutendex", (*META, "language")),
    "opds1": Manifest("OPDS 1 · Atom", FILES),
    "opds2": Manifest("OPDS 2 · JSON", FILES),
    "json": Manifest("REST · JSON", FILES),
    "direct": Manifest(
        "EPUB autorizado",
        ("search", "metadata", "availability", "acquire", "resolve", "auth", "status"),
    ),
    "webdav": Manifest("WebDAV", tuple(c for c in FILES if c != "pagination")),
    "s3": Manifest("S3", tuple(c for c in FILES if c != "pagination")),
    "oai": Manifest("OAI-PMH · Dublin Core", ("search", "metadata", "status", "auth", "browse")),
    "folder": Manifest("Carpeta autorizada", tuple(c for c in FILES if c != "auth")),
    "shelfmark": Manifest("Shelfmark", (*META, "request", "cancel", "resolve", "language")),
}
BUILTINS = {"openlibrary", "gutenberg", "folder", "shelfmark"}


def safe_url(url, origin=None):
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if (
            parts.scheme != "https"
            or not host
            or parts.netloc != host
            or not url.startswith("https://")
            or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host)
            or parts.fragment
            or parts.query
            or not url.isprintable()
            or httpx.URL(url).host != host
            or (origin and host != urlsplit(origin).hostname)
        ):
            raise ValueError
        path = unquote(parts.path, errors="strict")
        if (
            not path.isprintable()
            and path
            or "%" in path
            or "\\" in path
            or ".." in path.split("/")
            or path.startswith("//")
            or "?" in path
            or "#" in path
        ):
            raise ValueError
    except ValueError, httpx.InvalidURL:
        raise ProviderError("invalid_endpoint") from None
    return url


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,31}$")
    kind: str
    endpoint: str = Field(default="", max_length=1024)
    priority: int = Field(default=100, ge=0, le=999)
    timeout: int = Field(default=10, ge=2, le=30)
    interval: int = Field(default=1, ge=1, le=3600)
    enabled: bool = True
    license: str = Field(default="", max_length=160)
    acquire: bool = False
    scheduled: bool = False
    languages: str = Field(default="", max_length=80)
    formats: str = Field(default="", max_length=60)
    auth: str = "none"
    title: str = Field(default="", max_length=160)
    author: str = Field(default="", max_length=160)
    mode: str = "search"

    def check(self, static):
        require(
            self.kind in REGISTRY and self.name not in {"upload", "catalog", "links"},
            "invalid_provider_config",
        )
        if self.kind in BUILTINS:
            require(
                self.name == self.kind
                and self.endpoint == ""
                and (self.kind in ENDPOINTS or self.kind in static)
            )
        else:
            require(self.name not in BUILTINS)
            safe_url(self.endpoint)
            require(not self.endpoint.endswith("/") or self.kind != "direct")
            if self.kind == "archive":
                require(self.endpoint == "https://archive.org/advancedsearch.php")
            if self.kind == "direct":
                require(self.title and self.endpoint.lower().endswith(".epub"))
            if self.kind in ("s3", "webdav"):
                require(self.endpoint.endswith("/"))
        manifest = REGISTRY[self.kind]
        require(self.mode in ("search", "feed") and self.auth in ("none", "basic", "bearer", "s3"))
        require(self.auth == "none" or "auth" in manifest.capabilities)
        require(self.auth != "s3" or self.kind == "s3")
        require(self.kind != "s3" or self.auth in ("none", "s3"))
        require(
            not self.acquire or ("acquire" in manifest.capabilities and self.license.strip()),
            "rights_required",
        )
        require(
            not self.scheduled or self.kind not in (*ENDPOINTS, "shelfmark", "gutendex", "archive")
        )
        require(
            all(re.fullmatch("[a-z]{2,3}", x) for x in self.languages.split(",") if x),
            "invalid_language",
        )
        require(set(self.formats.split(",")) <= FORMATS | {""}, "invalid_format")
        require(all(not x or x.isprintable() for x in [self.title, self.author, self.license]))

    def allows(self, item):
        langs = [normalize_language(x) for x in self.languages.split(",") if x]
        return (not langs or normalize_language(item.get("language")) in langs) and (
            not self.formats or item.get("format") in self.formats.split(",")
        )


class Registry:
    def __init__(self, ledger, key="", contact=""):
        self.ledger = ledger
        self.cipher = Fernet(key) if key else None
        self.contact = (
            contact
            if re.fullmatch(
                r"(?:[a-zA-Z0-9_.+-]+@[a-zA-Z0-9.-]+|https://github[.]com/[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+)",
                contact,
            )
            else ""
        )
        self.gutenberg_epub = False
        self.only = None

    def settings(self, static):
        configs = {
            name: (
                Config(
                    name=name,
                    kind=name,
                    timeout=max(2, min(30, int(p.timeout))),
                    acquire=name == "folder" or (name == "gutenberg" and self.gutenberg_epub),
                    scheduled=name == "folder",
                    license="Carpeta aprobada"
                    if name == "folder"
                    else "Project Gutenberg · public domain in the USA"
                    if name == "gutenberg" and self.gutenberg_epub
                    else "",
                ),
                "initial",
                False,
            )
            for name, p in static.items()
            if name in BUILTINS
        }
        with self.ledger.tx() as db:
            for r in db.execute(
                "SELECT name,config,revision,secret IS NOT NULL AS auth FROM providers"
            ):
                config = Config.model_validate_json(r["config"])
                if config.kind not in ("folder", "shelfmark") or config.name in static:
                    configs[config.name] = (config, r["revision"], bool(r["auth"]))
        return (
            configs
            if self.only is None
            else {n: row for n, row in configs.items() if n == self.only}
        )

    def save(self, owner, cfg, static, credential="", previous=""):
        require(self.only is None or cfg.name == self.only, "provider_disabled")
        cfg.check(static)
        require(cfg.kind != "gutenberg" or not cfg.enabled or self.contact, "contact_required")
        revision = uid()
        with self.ledger.tx() as db:
            old = db.execute("SELECT * FROM providers WHERE name=?", (cfg.name,)).fetchone()
            require(
                (old and old["revision"] == previous) or (not old and previous in ("", "initial")),
                "config_changed",
            )
            require(
                old or db.execute("SELECT count(*) FROM providers").fetchone()[0] < 16,
                "provider_limit",
            )
            secret = None
            require(not credential or cfg.auth != "none", "invalid_provider_config")
            if cfg.auth != "none":
                require(self.cipher, "provider_key_required")
                if credential:
                    require(
                        credential.isascii()
                        and credential.isprintable()
                        and len(credential) <= 4096
                    )
                    secret = self.cipher.encrypt(
                        json.dumps([cfg.name, cfg.endpoint, cfg.auth, credential]).encode()
                    )
                else:
                    require(old and old["secret"], "credential_required")
                    secret = old["secret"]
                    self.decrypt(cfg, secret)
            db.execute(
                "INSERT OR REPLACE INTO providers VALUES(?,?,?,?)",
                (cfg.name, cfg.model_dump_json(), secret, revision),
            )
            db.execute("DELETE FROM offers WHERE provider=?", (cfg.name,))
            event(db, owner, cfg.name, "provider_updated")
        return revision

    def decrypt(self, cfg, secret):
        try:
            name, url, auth, value = json.loads(self.cipher.decrypt(secret))
            require((name, url, auth) == (cfg.name, cfg.endpoint, cfg.auth), "credential_required")
            return value
        except InvalidToken, ValueError, AttributeError, TypeError:
            raise ProviderError("credential_required") from None

    def check_revision(self, cfg, revision):
        with self.ledger.tx() as db:
            r = db.execute(
                "SELECT revision,secret FROM providers WHERE name=?", (cfg.name,)
            ).fetchone()
            if not cfg.enabled or (r["revision"] if r else "initial") != revision:
                raise ProviderError("provider_disabled")
            return self.decrypt(cfg, r["secret"]) if cfg.auth != "none" else ""
