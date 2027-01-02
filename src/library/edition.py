"""Read a validated EPUB edition and fill gaps only in a local staging copy."""

import hashlib
import io
import posixpath
import re
import unicodedata
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile, ZipInfo

from defusedxml.minidom import parseString

from src.providers.normalize import isbn13, normalize_language

from .ingest import (
    InvalidBook,
    _BookParser,
    _BookXML,
    _parse_xml,
    check,
    digest,
    validate,
    zip_stream,
)
from .kindle import package

DC = "http://purl.org/dc/elements/1.1/"
OPS = "http://www.idpf.org/2007/ops"
OPF = "http://www.idpf.org/2007/opf"
XML = "http://www.w3.org/XML/1998/namespace"


def _text(value):
    if not isinstance(value, str):
        return ""
    text = " ".join(unicodedata.normalize("NFC", value).split())
    return text[:256] if text.isprintable() else ""


def _part(base, href):
    url = urlsplit(href)
    check(not url.scheme and not url.netloc and not url.query)
    path = unquote(url.path)
    return posixpath.normpath(posixpath.join(posixpath.dirname(base), path)) if path else base


class _Chapter(_BookXML):
    """Stream validated chapter text without retaining the document tree."""

    def __init__(self, path):
        super().__init__(True, False, path)
        self.body = False
        self.space = False
        self.has_text = False
        self.hash = hashlib.sha256()

    def start(self, tag, attributes):
        super().start(tag, attributes)
        kind = tag.rsplit("}", 1)[-1]
        if kind == "body":
            self.body = True
        if kind in {"p", "div", "br", "li", "section", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self.space = True

    def end(self, tag):
        super().end(tag)
        if tag.rsplit("}", 1)[-1] == "body":
            self.body = False

    def data(self, value):
        super().data(value)
        if not self.body or self.style is not None or not value:
            return
        text = re.sub(r"\s+", " ", value)
        if text.strip():
            if self.has_text and (self.space or text.startswith(" ")):
                self.hash.update(b" ")
            self.hash.update(text.strip().encode())
            self.has_text = True
        self.space = text.endswith(" ")


def reading_fingerprint(data: bytes):
    """Compare ordered body text across Calibre repackaging, after admission."""
    result = hashlib.sha256()
    has_text = False
    try:
        with ZipFile(zip_stream(data)) as archive:
            opf, root = package(archive)
            paths = {
                i.attrib["id"]: _part(opf, i.attrib["href"])
                for i in root.findall(f"{{{OPF}}}manifest/{{{OPF}}}item")
            }
            for ref in root.findall(f"{{{OPF}}}spine/{{{OPF}}}itemref"):
                path = paths[ref.attrib["idref"]]
                chapter = _Chapter(path)
                parser = _BookParser(
                    target=chapter, forbid_dtd=True, forbid_entities=True, forbid_external=True
                )
                with archive.open(path) as stream:
                    while chunk := stream.read(65536):
                        parser.feed(chunk)
                parser.close()
                result.update(chapter.hash.digest())
                has_text |= chapter.has_text
        check(has_text)
        return result.hexdigest()
    except Exception as exc:
        raise InvalidBook() from exc


def _ordered(archive, path, refs, chapters):
    """Resolve local chapters and check each indexed fragment in document order."""
    order = {chapter: i for i, chapter in enumerate(chapters)}
    previous, position = -1, 0
    anchors = None
    for ref in refs:
        if not ref:
            return False
        chapter = _part(path, ref)
        current = order[chapter]
        if current < previous:
            return False
        if current != previous:
            anchors, previous, position = None, current, 0
        fragment = unquote(urlsplit(ref).fragment)
        if fragment:
            if anchors is None:
                root = _parse_xml(archive.read(chapter), html=True, tree=True)
                anchors = {
                    anchor: i
                    for i, n in enumerate(root.iter(), 1)
                    if (anchor := n.get("id") or n.get(f"{{{XML}}}id"))
                }
            if anchors[fragment] < position:
                return False
            position = anchors[fragment]
        elif position:
            return False
    return bool(refs)


def _toc(archive, paths, items, spine, chapters):
    """Check that the EPUB 3 navigation list or EPUB 2 NCX follows spine order."""
    nav = [key for key, node in items.items() if "nav" in node.get("properties", "").split()]
    ident = nav[0] if len(nav) == 1 else spine.get("toc")
    path = paths.get(ident)
    if not path or path not in archive.namelist():
        return False
    try:
        index = _parse_xml(archive.read(path), html=bool(nav), tree=True, base=path)
        if nav:
            toc = next(
                (
                    n
                    for n in index.findall(".//{*}nav")
                    if "toc" in n.get(f"{{{OPS}}}type", "").split()
                ),
                None,
            )
            if toc is None:
                return False
            refs = [node.get("href") for node in toc.findall(".//{*}a")]
        else:
            refs = [node.get("src") for node in index.findall(".//{*}navMap//{*}content")]
        return _ordered(archive, path, refs, chapters)
    except InvalidBook, KeyError, ValueError:
        return False


def _cover(archive, metadata, items, paths):
    """Never infer a cover from an arbitrary illustration or a remote URL."""
    # A legacy EPUB 2 cover hint may survive repackaging into EPUB 3 even
    # after its manifest item was removed. Count only resolvable references.
    declared = {
        m.get("content")
        for m in metadata.findall("{*}meta")
        if m.get("name") == "cover" and m.get("content") in items
    }
    declared.update(k for k, v in items.items() if "cover-image" in v.get("properties", "").split())
    candidates = declared or {
        k
        for k, path in paths.items()
        if items[k].get("media-type", "").startswith("image/")
        and posixpath.splitext(posixpath.basename(path))[0].casefold() in ("cover", "portada")
    }
    if len(candidates) != 1:
        return False, None
    key = next(iter(candidates))
    if key not in paths or paths[key] not in archive.namelist():
        return False, None
    image = archive.read(paths[key])
    kind = items[key].get("media-type")
    present = (
        kind == "image/jpeg"
        and image.startswith(b"\xff\xd8\xff")
        and b"\xff\xda" in image
        and b"\xff\xd9" in image
        or kind == "image/png"
        and image.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
        and b"IDAT" in image
        and image.endswith(b"IEND\xaeB\x60\x82")
        or kind == "image/gif"
        and image.startswith((b"GIF87a", b"GIF89a"))
        and len(image) > 20
        and image.endswith(b";")
    )
    return present, key if present and not declared else None


def _stage(archive, opf, fields, cover_id, limit):
    # A namespace-aware DOM keeps the original OPF prefixes and refinements.
    # This package has already passed the XML tree and archive budgets.
    with parseString(archive.read(opf), forbid_dtd=True) as doc:
        package_node = doc.documentElement
        metadata = package_node.getElementsByTagNameNS("*", "metadata")[0]
        for field, value in fields.items():
            existing = metadata.getElementsByTagNameNS(DC, field)
            if field != "identifier" and existing:
                node = existing[0]
                check(not _text(node.firstChild and node.firstChild.nodeValue))
            else:
                node = doc.createElementNS(DC, "dc:" + field)
                node.setAttribute("xmlns:dc", DC)
                metadata.appendChild(node)
            node.appendChild(doc.createTextNode(value))
        if cover_id:
            if package_node.getAttribute("version").startswith("3"):
                for node in package_node.getElementsByTagNameNS("*", "item"):
                    if node.getAttribute("id") == cover_id:
                        props = node.getAttribute("properties")
                        node.setAttribute("properties", (props + " cover-image").strip())
            else:
                prefix = metadata.prefix + ":" if metadata.prefix else ""
                node = doc.createElementNS(metadata.namespaceURI, prefix + "meta")
                node.setAttribute("name", "cover")
                node.setAttribute("content", cover_id)
                metadata.appendChild(node)
        changed = doc.toxml(encoding="utf-8")
    out = io.BytesIO()
    with ZipFile(out, "w") as staged:
        for entry in archive.infolist():
            staged.writestr(
                ZipInfo(entry.filename, entry.date_time),
                changed if entry.filename == opf else archive.read(entry),
                compress_type=entry.compress_type,
            )
            check(out.tell() <= limit)
    return validate(out.getvalue(), "epub", limit)


def prepare_edition(data: bytes, item: dict, limit: int) -> tuple[bytes, dict]:
    """Admit a web EPUB. Report conflicts instead of replacing existing metadata."""
    repairs = []
    cleaned = validate(data, "epub", limit, repairs=repairs)
    try:
        with ZipFile(zip_stream(cleaned)) as archive:
            opf, root = package(archive)
            check(
                root.tag == f"{{{OPF}}}package" and root.get("version", "").startswith(("2.", "3."))
            )
            metadata = root.find(f"{{{OPF}}}metadata")
            spine = root.find(f"{{{OPF}}}spine")
            check(metadata is not None and spine is not None)
            check(metadata.find(f"{{{DC}}}title") is not None)
            items = {n.attrib["id"]: n for n in root.findall(f"{{{OPF}}}manifest/{{{OPF}}}item")}
            paths = {k: _part(opf, v.attrib["href"]) for k, v in items.items()}
            ids = [n.attrib["idref"] for n in spine.findall(f"{{{OPF}}}itemref")]
            check(
                all(
                    items[k].get("media-type") in ("application/xhtml+xml", "image/svg+xml")
                    for k in ids
                )
            )
            chapters = [paths[k] for k in ids]
            check(chapters and len(chapters) == len(set(chapters)))
            toc = _toc(archive, paths, items, spine, chapters)
            cover, cover_id = _cover(archive, metadata, items, paths)
            warnings = []
            fields = {}

            def values(name):
                return [v for n in metadata.findall(f"{{{DC}}}{name}") if (v := _text(n.text))]

            if item.get("result_id", "").startswith("gutenberg:"):
                number = item["external_id"]
                check(re.fullmatch(r"[1-9][0-9]{0,8}", number))
                check(
                    any(
                        re.fullmatch(rf"https?://www[.]gutenberg[.]org/(?:ebooks/)?{number}", value)
                        for value in values("identifier")
                    )
                )
                check(values("rights") == ["Public domain in the USA."])
            titles, authors = values("title"), values("creator")
            codes = list(filter(None, map(normalize_language, values("language"))))
            isbns = list(filter(None, map(isbn13, values("identifier"))))
            language = normalize_language(item.get("language"))
            isbn = isbn13(item.get("isbn"))
            if not codes and archive.getinfo(chapters[0]).file_size <= 2_000_000:
                page = _parse_xml(archive.read(chapters[0]), html=True, tree=True)
                detected = normalize_language(page.get(f"{{{XML}}}lang") or page.get("lang"))
                if detected:
                    codes.append(detected)
            if codes and language and language not in codes:
                warnings.append("language_mismatch")
            if isbns and isbn and isbn not in isbns:
                warnings.append("isbn_mismatch")
            # With conflicting or signed metadata, preserve the entire package.
            if not warnings and "META-INF/signatures.xml" not in archive.namelist():
                if not titles and _text(item.get("title")):
                    fields["title"] = _text(item["title"])
                if not authors and _text(item.get("author")):
                    fields["creator"] = _text(item["author"])
                if not values("language") and (codes or language):
                    fields["language"] = codes[0] if codes else language
                if not isbns and isbn:
                    fields["identifier"] = "urn:isbn:" + isbn
            else:
                if cover_id:
                    cover = False
                cover_id = None
            title = titles[0] if titles else fields.get("title", "")
            check(title)
            author = ", ".join(authors[:5])[:256] or fields.get("creator", "")
            language = codes[0] if codes else fields.get("language", "")
            if not author:
                warnings.append("missing_author")
            if not language:
                warnings.append("missing_language")
            if not cover:
                warnings.append("check_cover")
            if not toc:
                warnings.append("check_toc")
            info = dict(
                title=title,
                author=author,
                language=language,
                isbn=isbns[0] if isbns else isbn13(fields.get("identifier")),
                chapters=len(chapters),
                toc=toc,
                cover=cover,
                enriched=list(fields) + (["cover"] if cover_id else []),
                warnings=warnings,
                repaired=cleaned is not data and digest(cleaned) != digest(data),
            )
            if fields or cover_id:
                cleaned = _stage(archive, opf, fields, cover_id, limit)
            if repairs:
                info["repairs"] = repairs
            return cleaned, info
    except Exception as exc:
        raise InvalidBook() from exc
