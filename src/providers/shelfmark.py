"""Shelfmark 1.9.1: discovery and book-level requests, never release downloads."""

import hashlib
import hmac
import json
import re
from time import monotonic

import httpx

from .base import PAGE_SIZE, Item, Provider, ProviderError
from .normalize import normalize_language

ORIGIN = "http://shelfmark:8084/api/"
MAX_JSON = 2 * 1024 * 1024
BOOK_ID = re.compile(r"[A-Za-z0-9_-]{1,96}")
STATUSES = ("pending", "fulfilled", "rejected", "cancelled")


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.isprintable():
        return ""
    return value.strip()[:256]


class Shelfmark(Provider):
    capabilities = (*Provider.capabilities, "request", "status", "cancel")

    def __init__(
        self,
        key: str,
        provider: str,
        scope: str,
        timeout: float,
        transport: httpx.BaseTransport | None = None,
    ):
        if (
            len(key) < 32
            or not key.isascii()
            or not key.isprintable()
            or not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", provider)
        ):
            raise ProviderError("invalid_provider_config")
        self._key = key
        self.provider, self.timeout, self._transport = provider, timeout, transport
        self._signing_key = hmac.digest(
            key.encode(), f"library/v1/{provider}/{scope}".encode(), hashlib.sha256
        )

    def _api(self, path: str, method="GET", **kwargs):
        # Restrict the administrator key to a single internal origin and a closed route set.
        failure = "provider_unavailable" if method == "GET" else "provider_uncertain"
        deadline = monotonic() + self.timeout
        try:
            with (
                httpx.Client(
                    base_url=ORIGIN,
                    headers={"X-Api-Key": self._key, "Accept-Encoding": "identity"},
                    timeout=self.timeout,
                    trust_env=False,
                    follow_redirects=False,
                    transport=self._transport,
                ) as client,
                client.stream(method, path, **kwargs) as response,
            ):
                if 400 <= response.status_code < 500:
                    raise ProviderError("provider_refused")
                if response.status_code != (201 if method == "POST" else 200):
                    raise ProviderError(failure)
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise ProviderError(failure)
                body = bytearray()
                for chunk in response.iter_bytes():
                    if len(body) + len(chunk) > MAX_JSON or monotonic() > deadline:
                        raise ProviderError(failure)
                    body.extend(chunk)
                return json.loads(body)
        except httpx.HTTPError, ValueError, RecursionError:
            raise ProviderError(failure) from None

    def _sign(self, kind: str, identifier: str) -> str:
        value = f"{kind}:{identifier}".encode()
        return hmac.digest(self._signing_key, value, "sha256").hex()[:32]

    def _ticket(self, kind: str, identifier: str) -> str:
        return f"shelfmark:{identifier}:{self._sign(kind, identifier)}"

    def _verify(self, kind: str, ticket: str) -> str:
        parts = ticket.split(":")
        if (
            len(parts) != 3
            or not ticket.isascii()
            or not BOOK_ID.fullmatch(parts[1])
            or not hmac.compare_digest(ticket, self._ticket(kind, parts[1]))
        ):
            raise ProviderError("result_not_found")
        return parts[1]

    def _enabled(self) -> bool:
        # The detail endpoint checks provider availability but not its current enable switch.
        config = self._api("metadata/config", params={"provider": self.provider})
        return (
            isinstance(config, dict)
            and config.get("provider") == self.provider
            and config.get("enabled") is True
            and config.get("available") is True
        )

    def _accepts_requests(self) -> bool:
        policy = self._api("request-policy")
        return (
            isinstance(policy, dict)
            and policy.get("is_admin") is True
            and policy.get("requests_enabled") is True
            and isinstance(policy.get("defaults"), dict)
            and policy["defaults"].get("ebook") == "request_book"
        )

    def health(self) -> bool:
        health = self._api("health")
        return (
            isinstance(health, dict)
            and health.get("status") == "ok"
            and self._enabled()
            and self._accepts_requests()
        )

    def _item(self, book: object) -> Item:
        if not isinstance(book, dict) or book.get("provider") != self.provider:
            raise ProviderError("provider_unavailable")
        identifier = _text(book.get("provider_id"))
        title, authors = _text(book.get("title")), book.get("authors") or []
        if not title or not BOOK_ID.fullmatch(identifier) or not isinstance(authors, list):
            raise ProviderError("provider_unavailable")
        return Item(
            result_id=self._ticket("book", identifier),
            title=title,
            author=", ".join(filter(None, map(_text, authors[:5])))[:256],
            language=_text(book.get("language")).lower() or None,
            format=None,
            action="request",
        )

    def search(self, query, language, formats, cursor):
        if formats:  # Metadata has no release-level format.
            return [], False
        data = self._api(
            "metadata/search",
            params={
                "query": query,
                "provider": self.provider,
                "content_type": "ebook",
                "limit": PAGE_SIZE,
                "page": cursor + 1,
            },
        )
        if not isinstance(data, dict) or not isinstance(data.get("books"), list):
            raise ProviderError("provider_unavailable")
        items = [self._item(book) for book in data["books"][:PAGE_SIZE]]
        return [
            i
            for i in items
            if not language or normalize_language(language) == normalize_language(i["language"])
        ], data.get("has_more") is True

    def resolve(self, result_id: str) -> Item:
        identifier = self._verify("book", result_id)
        if not self._enabled():
            raise ProviderError("provider_disabled")
        item = self._item(self._api(f"metadata/book/{self.provider}/{identifier}"))
        if item["result_id"] != result_id:
            raise ProviderError("result_not_found")
        return item

    def request(self, result_id: str, *, authorize=None) -> dict[str, str]:
        item = self.resolve(result_id)
        if authorize:
            authorize(item)
        if not self._accepts_requests() or not item["author"]:
            raise ProviderError("provider_refused")
        payload = {
            "context": {"source": "*", "content_type": "ebook", "request_level": "book"},
            "book_data": {
                "title": item["title"],
                "author": item["author"],
                "content_type": "ebook",
                "provider": self.provider,
                "provider_id": self._verify("book", result_id),
                "library_request": self._sign("owner", result_id),
            },
        }
        created = self._api("requests", "POST", json=payload)
        if (
            not isinstance(created, dict)
            or type(created.get("id")) is not int
            or created["id"] <= 0
            or created.get("status") != "pending"
        ):
            raise ProviderError("provider_uncertain")
        return {"job_id": self._ticket("job", str(created["id"])), "status": "pending"}

    def status(self, job_id: str) -> dict[str, str]:
        identifier = self._verify("job", job_id)
        # Shelfmark supports listing the credential's own requests, not GET by ID.
        for offset in range(0, 500, 100):
            rows = self._api("requests", params={"limit": 100, "offset": offset})
            if not isinstance(rows, list):
                raise ProviderError("provider_unavailable")
            for row in rows:
                if not isinstance(row, dict) or str(row.get("id")) != identifier:
                    continue
                book = row.get("book_data")
                if not isinstance(book, dict) or book.get("provider") != self.provider:
                    raise ProviderError("result_not_found")
                ticket = self._ticket("book", _text(book.get("provider_id")))
                if (
                    book.get("library_request") != self._sign("owner", ticket)
                    or row.get("status") not in STATUSES
                ):
                    raise ProviderError("result_not_found")
                return {"job_id": job_id, "status": row["status"]}
            if len(rows) < 100:
                break
        raise ProviderError("result_not_found")

    def cancel(self, job_id: str) -> dict[str, str]:
        if self.status(job_id)["status"] != "pending":
            raise ProviderError("provider_refused")
        result = self._api("requests/" + self._verify("job", job_id), "DELETE")
        if not isinstance(result, dict) or result.get("status") != "cancelled":
            raise ProviderError("provider_uncertain")
        return {"job_id": job_id, "status": "cancelled"}
