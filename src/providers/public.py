"""Opt-in public catalog lookups. A result opens a book page, never a remote upload."""

import ipaddress
import json
import re
import socket
import threading
import time
from xml.etree.ElementTree import ParseError

import httpx

from .base import PAGE_SIZE, Item, Provider, ProviderError
from .feeds import parse_xml

ENDPOINTS = {
    "openlibrary": "https://openlibrary.org/search.json",
    "gutenberg": "https://www.gutenberg.org/ebooks/search.opds/",
}
_LOCK = threading.Lock()
_LAST = {}


def _pin(request):
    host = request.url.host
    if request.url.scheme != "https" or request.url.port not in (443, None) or request.url.userinfo:
        raise ProviderError("invalid_endpoint")
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    ips = [ipaddress.ip_address(record[4][0]) for record in addresses]
    if not ips or any(
        not ip.is_global
        or ip.is_multicast
        or ip.is_reserved
        or str(ip) == "168.63.129.16"
        or (
            ip.version == 6
            and (
                ip.is_site_local
                or ip.ipv4_mapped
                or ip.sixtofour
                or ip.teredo
                or ip in ipaddress.ip_network("64:ff9b::/96")
            )
        )
        for ip in ips
    ):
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
        base = _entry("openlibrary", key[7:], row["title"], author, "https://openlibrary.org" + key)
        base["work_id"] = key
        editions = row.get("editions")
        rows = editions.get("docs") if isinstance(editions, dict) else None
        if not isinstance(rows, list) or not rows:
            results.append(base)
            continue
        for ed in rows[:8]:
            if not isinstance(ed, dict):
                continue

            def first(field):
                vals = ed.get(field)
                return _text(vals[0] if isinstance(vals, list) and vals else vals)

            identifier = first("key")
            if not re.fullmatch(r"/books/OL[0-9]{1,14}M", identifier):
                results.append(base)
                break
            results.append(
                dict(
                    base,
                    title=first("title") or base["title"],
                    language=first("language") or None,
                    isbn=first("isbn"),
                    publisher=first("publisher"),
                    year=first("publish_date"),
                    external_id=identifier,
                    result_id="openlibrary:" + identifier[7:],
                    url="https://openlibrary.org" + identifier,
                )
            )
    total = payload.get("numFound", 0)
    return results, type(total) is int and total > (cursor + 1) * PAGE_SIZE


_PG_LANGUAGES = {
    "Spanish": "es",
    "Catalan": "ca",
    "English": "en",
    "French": "fr",
    "German": "de",
    "Italian": "it",
    "Portuguese": "pt",
    "Galician": "gl",
    "Basque": "eu",
    "Dutch": "nl",
    "Latin": "la",
}


def _gutenberg(data, language=None):
    feed = parse_xml(data)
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
        label = title.rpartition(" (")[2].removesuffix(")")
        detected = _PG_LANGUAGES.get(label)
        if detected:
            title = title.removesuffix(f" ({label})")
        item = _entry(
            "gutenberg",
            number,
            title,
            entry.findtext("{*}content"),
            "https://www.gutenberg.org/ebooks/" + number,
        )
        item["language"] = detected or language
        results.append(item)
    more = len(results) > PAGE_SIZE or any(
        link.get("rel") == "next" for link in feed.findall("{*}link")
    )
    return results[:PAGE_SIZE], more


class PublicCatalog(Provider):
    capabilities = ("search",)

    def __init__(self, name, timeout, transport=None, contact="", pause=None):
        if name not in ENDPOINTS:
            raise ProviderError("invalid_provider_config")
        self.name, self.timeout, self.transport = name, timeout, transport
        self.last_success = 0.0
        self.contact = contact
        self.pause = pause

    def health(self):
        # Do not send a probe or a query when the user simply opens the panel.
        return bool(self.last_success and time.monotonic() - self.last_success < 900)

    def resolve(self, result_id):
        raise ProviderError("unsupported_operation")

    def search(self, query, language, formats, cursor):
        if formats:
            return [], False
        if self.transport is None and self.name == "gutenberg" and not self.contact:
            raise ProviderError("contact_required")
        if self.transport is None:
            with _LOCK:
                now = time.monotonic()
                if now - _LAST.get(self.name, -10) < 1:
                    raise ProviderError("provider_limit")
                _LAST[self.name] = now
        params = (
            {
                "q": query,
                "fields": "key,title,author_name,editions,editions.key,editions.title,editions.language,editions.isbn,editions.publisher,editions.publish_date",
                "editions.limit": 5,
                "limit": PAGE_SIZE,
                "page": cursor + 1,
            }
            if self.name == "openlibrary"
            else {
                "query": f"{query} l.{language}" if language else query,
                "start_index": cursor * PAGE_SIZE + 1,
            }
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
                    "User-Agent": f"PersonalLibrary/1.0 ({self.contact or 'interactive book search'})",
                },
            ) as c:
                with c.stream("GET", ENDPOINTS[self.name], params=params) as response:
                    if response.status_code == 429:
                        if self.pause:
                            self.pause(response.headers.get("retry-after", ""))
                        raise ProviderError("provider_limit")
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
                else _gutenberg(bytes(body), language)
            )
            if language:
                from .normalize import normalize_language

                result = (
                    [
                        i
                        for i in result[0]
                        if normalize_language(i.get("language")) == normalize_language(language)
                    ],
                    result[1],
                )
            self.last_success = time.monotonic()
            return result
        except (
            httpx.HTTPError,
            OSError,
            ParseError,
            ValueError,
            RecursionError,
            LookupError,
            TypeError,
            AttributeError,
        ):
            raise ProviderError("provider_unavailable") from None
