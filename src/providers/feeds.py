"""Decode untrusted publication pages. No network, discovery or URL resolution here."""

import json
import re
from xml.etree.ElementTree import ParseError, TreeBuilder

from defusedxml.ElementTree import DefusedXMLParser

from .base import ProviderError
from .normalize import isbn13

ATOM = "{http://www.w3.org/2005/Atom}"
DC = ("{http://purl.org/dc/terms/}", "{http://purl.org/dc/elements/1.1/}")
XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"
OPEN = "http://opds-spec.org/acquisition/open-access"
EPUB = "application/epub+zip"
CONVERTIBLE = {
    "application/x-fictionbook+xml": "fb2",
    "application/fb2+xml": "fb2",
    "application/x-mobipocket-ebook": "mobi",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
}
WEB_FORMATS = frozenset({"epub", *CONVERTIBLE.values()})
MAX_ROWS = 100
FIELDS = (
    "title",
    "author",
    "language",
    "translator",
    "edition",
    "publisher",
    "year",
    "isbn",
    "external_id",
    "work_id",
    "license",
)


def _text(value):
    if type(value) is int:
        value = str(value)
    if not isinstance(value, str):
        return ""
    value = " ".join(value.split())
    return value if len(value) <= 512 and value.isprintable() else ""


def _names(value):
    names = value[:8] if isinstance(value, list) else [value]
    return ", ".join(
        filter(None, (_text(n.get("name") if isinstance(n, dict) else n) for n in names))
    )[:512]


def _first(value):
    if isinstance(value, list):
        return _text(value[0]) if value else ""
    if isinstance(value, dict):
        return _text(next(iter(value.values()), ""))
    return _text(value)


def _row(fields, href=None, fmt="epub"):
    item = {key: _text(fields.get(key)) for key in FIELDS}
    if not item["title"]:
        return None
    item["isbn"] = isbn13(item["isbn"] or item["external_id"])
    item["year"] = item["year"][:4] if re.match(r"[0-9]{4}\b", item["year"]) else ""
    if (
        isinstance(href, str)
        and 0 < len(href) <= 2048
        and href.isprintable()
        and not re.search(r"[\s{}]", href)
    ):
        item["href"] = href
        if fmt != "epub":
            item["format"] = fmt
    return item


class _BoundedTree(TreeBuilder):
    depth = count = 0

    def start_ns(self, prefix, uri):
        # Expat expands the namespace into every qualified tag and attribute.
        if len(uri) > 256 or len(prefix) > 128:
            raise ProviderError("provider_limit")

    def start(self, tag, attrs):
        self.depth += 1
        self.count += 1
        if self.depth > 32 or self.count > 12000 or len(attrs) > 40:
            raise ProviderError("provider_limit")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)


def _atom_entry(entry, base):
    def dc(name):
        return next(
            (
                entry.findtext(prefix + name)
                for prefix in DC
                if entry.find(prefix + name) is not None
            ),
            "",
        )

    def authors(tag):
        return [a.findtext(ATOM + "name") for a in entry.findall(ATOM + tag)]

    # No inherited base URI, acquisition steps, price, protection or template.
    href, fmt = None, "epub"
    if not base and XML_BASE not in entry.attrib:
        for link in entry.findall(ATOM + "link"):
            if (
                link.get("rel") == OPEN
                and isinstance(link.get("type"), str)
                and (link.get("type") == EPUB or link.get("type") in CONVERTIBLE)
                and len(link) == 0
                and link.attrib.keys() <= {"rel", "type", "href", "title", "length", "hreflang"}
            ):
                href = link.get("href")
                fmt = CONVERTIBLE.get(link.get("type"), "epub")
                if fmt == "epub":
                    break
    translations = [
        a.findtext(ATOM + "name")
        for a in entry.findall(ATOM + "contributor")
        if a.get("role") in ("trl", "translator")
    ]
    return _row(
        dict(
            title=entry.findtext(ATOM + "title"),
            author=_names(authors("author")) or dc("creator"),
            translator=_names(translations) or dc("translator"),
            language=dc("language"),
            edition=dc("edition"),
            publisher=dc("publisher"),
            year=dc("issued") or dc("date") or entry.findtext(ATOM + "published"),
            external_id=entry.findtext(ATOM + "id") or dc("identifier"),
            isbn=dc("identifier"),
            work_id=dc("isVersionOf"),
            license=dc("license") or dc("rights") or entry.findtext(ATOM + "rights"),
        ),
        href,
        fmt,
    )


def parse_xml(body: bytes):
    """Bounded XML for OPDS, OAI-PMH, WebDAV and S3. Never include remote text in errors."""
    if len(body) > 1_000_000:
        raise ProviderError("provider_limit")
    try:
        parser = DefusedXMLParser(target=_BoundedTree(), forbid_dtd=True)
        parser.feed(body)
        return parser.close()
    except ValueError, LookupError, ParseError, RecursionError:
        raise ProviderError("provider_unavailable") from None


def _atom(body):
    feed = parse_xml(body)
    if feed.tag != ATOM + "feed":
        raise ValueError
    rows = [
        _atom_entry(entry, XML_BASE in feed.attrib)
        for entry in feed.findall(ATOM + "entry")[:MAX_ROWS]
    ]
    return rows, any(link.get("rel") == "next" for link in feed.findall(ATOM + "link"))


def _links(record):
    links = record.get("links")
    if isinstance(links, list):
        yield from (link for link in links if isinstance(link, dict))


def _opds2(pub):
    m = pub.get("metadata")
    if not isinstance(m, dict):
        return None
    href, fmt = None, "epub"
    for link in _links(pub):
        if (
            link.get("rel") in (OPEN, [OPEN])
            and isinstance(link.get("type"), str)
            and (link.get("type") == EPUB or link.get("type") in CONVERTIBLE)
            and link.keys()
            <= {"rel", "type", "href", "title", "length", "hreflang", "properties", "templated"}
            and link.get("templated", False) is False
            and link.get("properties", {}) == {}
        ):
            href = link.get("href")
            fmt = CONVERTIBLE.get(link.get("type"), "epub")
            if fmt == "epub":
                break
    return _row(
        dict(
            title=_first(m.get("title")),
            author=_names(m.get("author")),
            translator=_names(m.get("translator")),
            language=_first(m.get("language")),
            edition=m.get("edition"),
            publisher=_names(m.get("publisher")),
            year=m.get("published"),
            external_id=m.get("identifier"),
            isbn=m.get("isbn"),
            work_id=m.get("isVersionOf"),
            license=m.get("license") or m.get("rights"),
        ),
        href,
        fmt,
    )


def _gutendex(book):
    # The formats map does not grant automation rights on the upstream site.
    return _row(
        dict(
            title=book.get("title"),
            author=_names(book.get("authors")),
            translator=_names(book.get("translators")),
            language=_first(book.get("languages")),
            external_id=book.get("id"),
        )
    )


def _custom(record):
    allowed = (
        record.get("authorized") is True
        and isinstance(record.get("format"), str)
        and record.get("format") in WEB_FORMATS
        and record.keys() <= {*FIELDS, "authorized", "format", "href"}
    )
    return _row(record, record.get("href") if allowed else None, record.get("format"))


def _unique(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError
    return out


def _json(kind, body):
    data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(data, dict):
        raise ValueError
    if kind == "opds2":
        groups = data.get("groups", [])
        if not isinstance(groups, list) or ("publications" not in data and not groups):
            raise ValueError
        records = []
        for group in [data, *groups[:MAX_ROWS]]:
            if not isinstance(group, dict) or not isinstance(group.get("publications", []), list):
                raise ValueError
            records.extend(group.get("publications", [])[: MAX_ROWS - len(records)])
        more = any(link.get("rel") in ("next", ["next"]) for link in _links(data))
        decode = _opds2
    else:
        records = data.get("results")
        if not isinstance(records, list):
            raise ValueError
        marker = data.get("next")
        more = marker is True or (isinstance(marker, str) and bool(marker))
        decode = _gutendex if kind == "gutendex" else _custom
    return [decode(r) for r in records[:MAX_ROWS] if isinstance(r, dict)], more


def parse_feed(kind: str, body: bytes) -> tuple[list[dict], bool]:
    """Return sanitized metadata and a next-page flag. Treat any href as untrusted."""
    if len(body) > 1_000_000:
        raise ProviderError("provider_limit")
    if kind not in ("opds1", "opds2", "json", "gutendex"):
        raise ProviderError("invalid_provider_config")
    try:
        rows, more = _atom(body) if kind == "opds1" else _json(kind, body)
        return [row for row in rows if row], more
    except ValueError, LookupError, ParseError, RecursionError:
        raise ProviderError("provider_unavailable") from None
