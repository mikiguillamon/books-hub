"""Federated discovery over operator-enabled sources for one authenticated scope."""

import re
from pathlib import Path

import httpx

from .base import FORMATS, Item, Provider, ProviderError
from .folder import Folder
from .public import PublicCatalog
from .shelfmark import Shelfmark

__all__ = ["Catalog", "ProviderError"]


class Catalog:
    def __init__(
        self,
        folder: Path | None,
        shelfmark_key: str | None,
        max_bytes: int,
        *,
        metadata_provider: str | None = None,
        public_catalogs: tuple[str, ...] = (),
        scope: str = "shared",
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ):
        if not scope or not 0 < timeout <= 60 or max_bytes <= 0:
            raise ProviderError("invalid_provider_config")
        self.manager = None
        self.transport = transport
        self._sources: dict[str, Provider] = {}
        for name in public_catalogs:
            self._sources[name] = PublicCatalog(name, timeout, transport)
        if folder:
            self._sources["folder"] = Folder(folder, scope, max_bytes, timeout)
        if metadata_provider and shelfmark_key:
            self._sources["shelfmark"] = Shelfmark(
                shelfmark_key, metadata_provider, scope, timeout, transport
            )

    def active(self):
        if self.manager:
            return {n: v[0] for n, v in self.manager.sources(self).items()}
        return self._sources

    def _source(self, ticket: str) -> Provider:
        source = self.active().get(ticket.partition(":")[0])
        if not source:
            raise ProviderError("provider_disabled")
        return source

    def capabilities(self) -> dict[str, tuple[str, ...]]:
        return {name: provider.capabilities for name, provider in self.active().items()}

    def health(self) -> dict[str, bool]:
        results = {}
        for name, provider in self.active().items():
            try:
                results[name] = self.manager.healthy(name) if self.manager else provider.health()
            except ProviderError:
                results[name] = False
        return results

    def search(self, query: str, language: str | None = None, formats=(), cursor: int = 0) -> dict:
        if self.manager:
            return self.manager.start(self, query, language, formats, cursor).result(block=True)
        if not self._sources:
            raise ProviderError("provider_disabled")
        if (
            not query.strip()
            or len(query) > 160
            or not query.isprintable()
            or re.search(r"[/\\]|\b(?:file|https?|ftp|data):", query, re.IGNORECASE)
            or not 0 <= cursor < 500
            or (language and not re.fullmatch(r"[a-z]{2,3}", language))
        ):
            raise ProviderError("invalid_query")
        wanted = {ext.lower() for ext in (formats or ())}
        if wanted - FORMATS:
            raise ProviderError("invalid_query")
        items, unavailable, more = [], [], False
        for name, provider in self.active().items():
            try:
                results, has_more = provider.search(query.strip(), language, wanted, cursor)
                items.extend(results)
                more |= has_more
            except ProviderError:
                unavailable.append(name)
        return {
            "items": items,
            "next_cursor": cursor + 1 if more and cursor < 499 else None,
            "unavailable": unavailable,
        }

    def resolve(self, result_id: str) -> Item:
        item = self._source(result_id).resolve(result_id)
        if self.manager:
            cfg = self.manager.registry.settings(self._sources)[result_id.partition(":")[0]][0]
            if (
                not cfg.enabled
                or not cfg.allows(item)
                or (item["action"] == "acquire" and not cfg.acquire)
            ):
                raise ProviderError("provider_disabled")
        return item

    def acquire(self, result_id: str) -> tuple[str, bytes]:
        source = self._source(result_id)
        if self.manager:
            self.resolve(result_id)
            return self.manager.call(result_id.partition(":")[0], lambda: source.acquire(result_id))
        return source.acquire(result_id)

    def request(self, result_id: str) -> dict[str, str]:
        source = self._source(result_id)
        if self.manager and isinstance(source, Shelfmark):
            cfg, revision, _ = self.manager.registry.settings(self._sources)["shelfmark"]

            def authorize(item):
                self.manager.registry.check_revision(cfg, revision)
                if not cfg.allows(item):
                    raise ProviderError("provider_disabled")

            return source.request(result_id, authorize=authorize)
        return source.request(result_id)

    def status(self, job_id: str) -> dict[str, str]:
        return self._source(job_id).status(job_id)

    def cancel(self, job_id: str) -> dict[str, str]:
        return self._source(job_id).cancel(job_id)
