"""Opt-in public catalog lookups. A result opens a book page, never a remote upload."""

import ipaddress
import json
import re
import socket
import threading
import time
from xml.etree.ElementTree import ParseError

import httpx
from defusedxml.ElementTree import fromstring

from .base import PAGE_SIZE, Item, Provider, ProviderError

ENDPOINTS = {
    "openlibrary": "https://openlibrary.org/search.json",
    "gutenberg": "https://www.gutenberg.org/ebooks/search.opds/",
}
_LOCK = threading.Lock()
_LAST = {}


def _pin(request):
    host = request.url.host
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    ips = [ipaddress.ip_address(record[4][0]) for record in addresses]
    if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
        raise ProviderError("provider_unavailable")
    # Resolve once, prefer IPv4 on Docker, preserve the original TLS name and Host.
    request.url = request.url.copy_with(host=str(min(ips, key=lambda ip: ip.version)))
    request.extensions["sni_hostname"] = host
    request.headers["Host"] = host


def _text(value):
    return " ".join(value.split())[:256] if isinstance(value, str) else ""


def _entry(source, identifier, title, author, url):
    return Item(
        result_id=f"{source}:{identifier}",
        title=_text(title),
        author=_text(author),
        language=None,
        format=None,
        action="visit",
        url=url,
    )


def _openlibrary(data, cursor):
    payload = json.loads(data)
    if not isinstance(payload, dict) or not isinstance(payload.get("docs"), list):
        raise ProviderError("provider_unavailable")
    results = []
    for row in payload["docs"][:PAGE_SIZE]:
        if not isinstance(row, dict):
            continue
        key = _text(row.get("key"))
        if not re.fullmatch(r"/works/OL[0-9]{1,14}W", key) or not _text(row.get("title")):
            continue
        authors = row.get("author_name")
        author = ", ".join(_text(x) for x in authors[:5]) if isinstance(authors, list) else ""
        results.append(
            _entry("openlibrary", key[7:], row["title"], author, "https://openlibrary.org" + key)
        )
    total = payload.get("numFound", 0)
    return results, type(total) is int and total > (cursor + 1) * PAGE_SIZE


def _gutenberg(data):
    feed = fromstring(data, forbid_dtd=True)
    if feed.tag != "{http://www.w3.org/2005/Atom}feed":
        raise ProviderError("provider_unavailable")
    results = []
    for entry in feed.findall("{*}entry"):
        match = re.fullmatch(
            r"https?://www\.gutenberg\.org/ebooks/([1-9][0-9]{0,8})\.opds",
            entry.findtext("{*}id") or "",
        )
        title = _text(entry.findtext("{*}title"))
        if not match or not title:
            continue
        number = match[1]
        results.append(
            _entry(
                "gutenberg",
                number,
                title,
                entry.findtext("{*}content"),
                "https://www.gutenberg.org/ebooks/" + number,
            )
        )
    more = len(results) > PAGE_SIZE or any(
        link.get("rel") == "next" for link in feed.findall("{*}link")
    )
    return results[:PAGE_SIZE], more


class PublicCatalog(Provider):
    capabilities = ("search",)

    def __init__(self, name, timeout, transport=None):
        if name not in ENDPOINTS:
            raise ProviderError("invalid_provider_config")
        self.name, self.timeout, self.transport = name, timeout, transport
        self.last_success = 0.0

    def health(self):
        # Do not send a probe or a query when the user simply opens the panel.
        return bool(self.last_success and time.monotonic() - self.last_success < 900)

    def resolve(self, result_id):
        raise ProviderError("unsupported_operation")

    def search(self, query, language, formats, cursor):
        if formats or language:
            return [], False
        if self.transport is None:
            with _LOCK:
                now = time.monotonic()
                if now - _LAST.get(self.name, -10) < 1:
                    raise ProviderError("provider_limit")
                _LAST[self.name] = now
        params = (
            {"q": query, "fields": "key,title,author_name", "limit": PAGE_SIZE, "page": cursor + 1}
            if self.name == "openlibrary"
            else {"query": query, "start_index": cursor * PAGE_SIZE + 1}
        )
        try:
            deadline = time.monotonic() + self.timeout
            with httpx.Client(
                timeout=self.timeout,
                trust_env=False,
                follow_redirects=False,
                transport=self.transport,
                event_hooks={"request": [_pin]} if self.transport is None else {},
                headers={
                    "Accept-Encoding": "identity",
                    "User-Agent": "PersonalLibrary/1.0 (interactive book search)",
                },
            ) as c:
                with c.stream("GET", ENDPOINTS[self.name], params=params) as response:
                    if (
                        response.status_code != 200
                        or response.headers.get("content-encoding", "identity") != "identity"
                    ):
                        raise ProviderError("provider_unavailable")
                    body = bytearray()
                    for block in response.iter_bytes():
                        if time.monotonic() > deadline or len(body) + len(block) > 1_000_000:
                            raise ProviderError("provider_limit")
                        body.extend(block)
            result = (
                _openlibrary(body, cursor)
                if self.name == "openlibrary"
                else _gutenberg(bytes(body))
            )
            self.last_success = time.monotonic()
            return result
        except httpx.HTTPError, OSError, ParseError, ValueError, RecursionError, LookupError:
            raise ProviderError("provider_unavailable") from None
