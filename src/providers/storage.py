"""Read a single bounded page. The caller owns TLS, DNS pinning and credentials."""

import hashlib
import hmac
import json
import re
from datetime import UTC, datetime
from urllib.parse import quote, unquote, urlsplit

from .base import ProviderError
from .feeds import parse_xml
from .normalize import fold, isbn13, normalize_language

DAV = "{DAV:}"
S3 = "{http://s3.amazonaws.com/doc/2006-03-01/}"
OAI = "{http://www.openarchives.org/OAI/2.0/}"
OAI_DC = "{http://www.openarchives.org/OAI/2.0/oai_dc/}"
DC = "{http://purl.org/dc/elements/1.1/}"
PROPFIND = b'<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/><d:getetag/></d:prop></d:propfind>'


def _file(endpoint, name, etag):
    # Never resolve an arbitrary link. Rebuild exactly one quoted child of the configured root.
    if (
        not name.lower().endswith(".epub")
        or name.startswith(".")
        or len(name.encode()) > 255
        or not name.isprintable()
        or any(c in name for c in "/\\%?#:;")
    ):
        return None
    stem, language = name[:-5], ""
    if match := re.fullmatch(r"(.+)\.([a-zA-Z]{2,3})", stem):
        stem, language = match.groups()
    author, _, title = stem.rpartition(" - ")
    if not title.strip():
        return None
    href = endpoint + quote(name, safe="")
    item = {
        "title": title.strip(),
        "author": author.strip(),
        "language": normalize_language(language),
        "external_id": hashlib.sha256(f"{href}\n{etag}".encode()).hexdigest(),
        "href": href,
    }
    if re.fullmatch(r'"[a-zA-Z0-9._:+/=-]{1,256}"', etag):
        item["etag"] = etag
    return item


def _dav(root, endpoint):
    if root.tag != DAV + "multistatus":
        raise ProviderError("provider_unavailable")
    base = urlsplit(endpoint)
    for response in root.iterfind(DAV + "response"):
        href = response.findtext(DAV + "href") or ""
        if not href.isprintable() or len(href) > 2048 or href.startswith("//"):
            continue
        try:
            link = urlsplit(href)
            if (
                link.query
                or link.fragment
                or (link.scheme, link.netloc) not in (("", ""), ("https", base.netloc))
                or not link.path.startswith(base.path)
            ):
                continue
            name = unquote(link.path[len(base.path) :], errors="strict")
        except ValueError:
            continue
        for stat in response.iterfind(DAV + "propstat"):
            status = (stat.findtext(DAV + "status") or "").split()
            prop = stat.find(DAV + "prop")
            if len(status) < 2 or status[1] != "200" or prop is None:
                continue
            resource = prop.find(DAV + "resourcetype")
            if resource is not None and not len(resource):
                yield _file(endpoint, name, prop.findtext(DAV + "getetag") or "")
                break


def _objects(root, endpoint):
    # Some S3-compatible servers omit the default namespace.
    ns = S3 if root.tag == S3 + "ListBucketResult" else ""
    if root.tag != ns + "ListBucketResult" or root.findtext(ns + "EncodingType"):
        raise ProviderError("provider_unavailable")
    for obj in root.iterfind(ns + "Contents"):
        name = obj.findtext(ns + "Key") or ""
        yield _file(endpoint, name, obj.findtext(ns + "ETag") or "")


def _text(element, tag):
    return " ".join((element.findtext(tag) or "").split())[:256]


def _records(root):
    listing = root.find(OAI + "ListRecords")
    error = root.find(OAI + "error")
    if root.tag != OAI + "OAI-PMH":
        raise ProviderError("provider_unavailable")
    if error is not None and error.get("code") == "noRecordsMatch":
        return
    if listing is None or error is not None:
        raise ProviderError("provider_unavailable")
    for record in listing.iterfind(OAI + "record"):
        header = record.find(OAI + "header")
        data = record.find(f"{OAI}metadata/{OAI_DC}dc")
        if header is None or header.get("status") == "deleted" or data is None:
            continue
        identifier = _text(header, OAI + "identifier")
        title = _text(data, DC + "title")
        if not identifier or not title:
            continue
        numbers = (isbn13(e.text) for e in data.iterfind(DC + "identifier"))
        date = _text(data, DC + "date")
        yield {
            "title": title,
            "author": _text(data, DC + "creator"),
            "language": normalize_language(_text(data, DC + "language")),
            "external_id": identifier,
            "isbn": next(filter(None, numbers), ""),
            "year": date[:4] if re.match(r"[0-9]{4}\b", date) else "",
            "publisher": _text(data, DC + "publisher"),
        }


def _page(kind, endpoint, fetch):
    if kind == "webdav":
        root = parse_xml(
            fetch(
                endpoint,
                method="PROPFIND",
                headers={"Depth": "1", "Content-Type": "application/xml"},
                content=PROPFIND,
            )
        )
        return _dav(root, endpoint), False
    if kind == "s3":
        root = parse_xml(fetch(endpoint + "?delimiter=%2F&list-type=2&max-keys=1000"))
        return _objects(root, endpoint), root.findtext("{*}IsTruncated") == "true"
    if kind == "oai":
        root = parse_xml(fetch(endpoint + "?verb=ListRecords&metadataPrefix=oai_dc"))
        token = root.findtext(f"{OAI}ListRecords/{OAI}resumptionToken")
        return _records(root), bool(token and token.strip())
    raise ProviderError("invalid_provider_config")


def list_books(kind, endpoint, query, fetch) -> tuple[list[dict], bool]:
    """Return up to 100 matches and a truncation flag. Never follow remote cursors."""
    try:
        base = urlsplit(endpoint)
        if (
            base.scheme != "https"
            or not base.hostname
            or base.netloc != base.hostname
            or base.query
            or base.fragment
            or (kind in ("webdav", "s3") and not endpoint.endswith("/"))
        ):
            raise ProviderError("invalid_provider_config")
        rows, more = _page(kind, endpoint, fetch)
        terms, number = fold(query).split(), isbn13(query)
        matches = {}
        for row in rows:
            if not row:
                continue
            metadata = fold(
                " ".join(row.get(k, "") for k in ("title", "author", "publisher", "year"))
            )
            exact = query == row["external_id"] or (number and row.get("isbn") == number)
            if not exact and not all(t in metadata for t in terms):
                continue
            key = row.get("href") or row["external_id"]
            matches.setdefault(key, row)
            if len(matches) > 100:
                return list(matches.values())[:100], True
        return list(matches.values()), more
    except ValueError, LookupError, RecursionError:
        raise ProviderError("provider_unavailable") from None


def sign_s3(url: str, credential: str) -> dict[str, str]:
    """SigV4 for GET with an empty body on the original HTTPS host, before DNS pinning."""
    try:
        config = json.loads(credential)
        key, secret, region = (config[k] for k in ("access_key", "secret_key", "region"))
        token = config.get("session_token")
        target = urlsplit(url)
        if (
            target.scheme != "https"
            or not target.hostname
            or target.netloc != target.hostname
            or target.fragment
            or not re.fullmatch("[a-z0-9-]{1,63}", region)
            or not re.fullmatch("[a-zA-Z0-9_-]{1,128}", key)
            or not re.fullmatch("[!-~]{1,512}", secret)
            or (token is not None and not re.fullmatch("[!-~]{1,4096}", token))
        ):
            raise ValueError
        path = quote(unquote(target.path or "/", errors="strict"), safe="/")
        params = []
        for pair in target.query.split("&") if target.query else ():
            name, _, value = pair.partition("=")
            params.append(
                "=".join(quote(unquote(p, errors="strict"), safe="") for p in (name, value))
            )
    except ValueError, KeyError, TypeError, RecursionError:
        raise ProviderError("invalid_provider_config") from None
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    empty = hashlib.sha256(b"").hexdigest()
    headers = {"host": target.hostname, "x-amz-content-sha256": empty, "x-amz-date": stamp}
    if token:
        headers["x-amz-security-token"] = token
    names = ";".join(sorted(headers))
    lines = "".join(f"{h}:{headers[h]}\n" for h in sorted(headers))
    canonical = "\n".join(("GET", path, "&".join(sorted(params)), lines, names, empty))
    scope = (stamp[:8], region, "s3", "aws4_request")
    signing_key = ("AWS4" + secret).encode()
    for part in scope:
        signing_key = hmac.digest(signing_key, part.encode(), "sha256")
    to_sign = "\n".join(
        ("AWS4-HMAC-SHA256", stamp, "/".join(scope), hashlib.sha256(canonical.encode()).hexdigest())
    )
    signature = hmac.digest(signing_key, to_sign.encode(), "sha256").hex()
    headers["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={key}/{'/'.join(scope)},"
        f"SignedHeaders={names},Signature={signature}"
    )
    return headers
