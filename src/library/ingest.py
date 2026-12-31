"""Conservative admission checks. Only the private CWA instance runs Calibre."""

import hashlib
import io
import os
import posixpath
import re
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit
from xml.etree.ElementTree import TreeBuilder

from defusedxml.ElementTree import DefusedXMLParser


class InvalidBook(Exception):
    code = "invalid_document"


def check(ok):
    if not ok:
        raise InvalidBook()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def store(root: Path, group: str, data: bytes, suffix: str) -> Path:
    folder = root / group
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / (digest(data) + "." + suffix)
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
        f.write(data)
        f.flush()
        os.fchmod(f.fileno(), 0o400)
        os.fsync(f.fileno())
    try:
        try:
            os.link(f.name, target)
        except FileExistsError:
            check(not target.is_symlink() and target.read_bytes() == data)
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        Path(f.name).unlink(missing_ok=True)
    return target


def safe_name(name):
    name = unquote(name)
    check(name and not name.startswith("/") and "\\" not in name and ":" not in name)
    check(".." not in PurePosixPath(name).parts and name.isprintable())


class _BookParser(DefusedXMLParser):
    """Allow only the subset-free HTML5 marker on HTML content documents."""

    def defused_start_doctype_decl(self, name, sysid, pubid, has_internal_subset):
        if (
            self.target.html
            and name.casefold() == "html"
            and sysid is None
            and pubid is None
            and not has_internal_subset
        ):
            return
        super().defused_start_doctype_decl(name, sysid, pubid, has_internal_subset)


def _local_resource(value):
    # Relative paths between package parts are legal. Never resolve a URI here.
    path = unquote(value).strip()
    parsed = urlsplit(path)
    check(
        not parsed.scheme and not parsed.netloc and not path.startswith("//") and "\\" not in path
    )


class _BookXML:
    """Inspect XML events without retaining chapter text, images or whole documents."""

    def __init__(self, html, tree):
        self.html = html
        self.root = None
        self.tree = TreeBuilder() if tree else None

    def pi(self, target, text):
        check(target.casefold() != "xml-stylesheet")

    def start(self, tag, attributes):
        if self.root is None:
            self.root = tag
        check(tag != "{http://www.w3.org/2001/XInclude}include")
        kind = tag.rsplit("}", 1)[-1].casefold()
        if kind == "relationship":
            check(attributes.get("TargetMode", "").strip().casefold() != "external")
            _local_resource(attributes.get("Target", ""))
        for key, value in attributes.items():
            attr = key.rsplit("}", 1)[-1].casefold()
            if attr in ("src", "base") or (attr == "href" and kind != "a"):
                _local_resource(value)
        if self.tree is not None:
            self.tree.start(tag, attributes)

    def end(self, tag):
        if self.tree is not None:
            self.tree.end(tag)

    def close(self):
        return self.tree.close() if self.tree is not None else self.root


def _parse_xml(data, *, html=False, tree=False):
    parser = _BookParser(
        target=_BookXML(html, tree), forbid_dtd=True, forbid_entities=True, forbid_external=True
    )
    parser.feed(data)
    return parser.close()


def _docx_media(z):
    types = _parse_xml(z.read("[Content_Types].xml"), tree=True)
    defaults = {
        part.attrib["Extension"].casefold(): part.attrib["ContentType"]
        for part in types.findall("{*}Default")
    }
    overrides = {
        unquote(part.attrib["PartName"]).lstrip("/"): part.attrib["ContentType"]
        for part in types.findall("{*}Override")
    }
    return {
        path: overrides.get(path, defaults.get(path.rpartition(".")[-1].casefold(), ""))
        for path in z.namelist()
    }


def _inspect_parts(z, parsed, media):
    for path in z.namelist():
        if path in parsed or path.endswith("/"):
            continue
        name = path.casefold()
        mime = media.get(path, "").split(";", 1)[0].strip().casefold()
        html = name.endswith((".html", ".xhtml", ".htm")) or mime == "application/xhtml+xml"
        svg = name.endswith(".svg") or mime == "image/svg+xml"
        rels = name.endswith(".rels")
        if (
            html
            or svg
            or rels
            or name.endswith((".xml", ".opf", ".ncx", ".smil"))
            or mime.endswith(("+xml", "/xml"))
        ):
            body = z.read(path)
            _parse_xml(body, html=html)
            if html or svg or rels:
                check(
                    not re.search(
                        rb"<\s*(script|iframe|object|embed)\b|javascript:|\bon\w+\s*=|targetmode\s*=\s*['\"]external",
                        body.lower(),
                    )
                )


def inspect_archive(data, fmt):
    check(data.startswith(b"PK\x03\x04"))
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        entries = z.infolist()
        check(0 < len(entries) <= 3000)
        check(sum(m.file_size for m in entries) <= 120_000_000)
        names = set()
        for m in entries:
            safe_name(m.orig_filename)
            check(not stat.S_ISLNK(m.external_attr >> 16) and not m.flag_bits & 1)
            check(m.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED))
            check(m.file_size <= min(32_000_000, max(m.compress_size, 4096) * 250))
            name = m.filename.casefold()
            check(
                name not in names
                and not name.endswith((".exe", ".js", ".zip", ".bin", ".sh", ".dll"))
            )
            names.add(name)
            if fmt == "cbz" and not m.is_dir():
                check(name.endswith((".jpg", ".jpeg", ".png", ".webp")))
                with z.open(m) as f:
                    check(f.read(12).startswith((b"\xff\xd8\xff", b"\x89PNG", b"RIFF")))
        check(z.testzip() is None)
        if fmt == "docx":
            check("[content_types].xml" in names)
            check(_parse_xml(z.read("word/document.xml")).endswith("}document"))
            _inspect_parts(z, {"word/document.xml", "[Content_Types].xml"}, _docx_media(z))
        if fmt != "epub":
            return data
        root = _parse_xml(z.read("META-INF/container.xml"), tree=True).find(".//{*}rootfile")
        check(root is not None and "meta-inf/encryption.xml" not in names)
        opf = root.attrib["full-path"]
        safe_name(opf)
        package = _parse_xml(z.read(opf), tree=True)
        check(package.find(".//{*}title") is not None and package.find(".//{*}itemref") is not None)
        items = {}
        media = {}
        for item in package.findall(".//{*}manifest/{*}item"):
            href = item.attrib["href"]
            items[item.attrib["id"]] = href
            part = PurePosixPath(opf).parent / unquote(urlsplit(href).path)
            media[posixpath.normpath(part)] = item.get("media-type", "")
        _inspect_parts(z, {"META-INF/container.xml", opf}, media)
        for section in package.findall(".//{*}spine/{*}itemref"):
            ref = unquote(items[section.attrib["idref"]].split("#")[0])
            safe_name(ref)
            check(str(PurePosixPath(opf).parent / ref) in z.namelist())
        mime = b"application/epub+zip"
        if "mimetype" in names:
            check(z.read("mimetype").strip() == mime)
            if (
                entries[0].filename == "mimetype"
                and not entries[0].compress_type
                and z.read("mimetype") == mime
            ):
                return data
        # The original stays untouched. Repackage only this well-defined defect.
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as new:
            new.writestr(zipfile.ZipInfo("mimetype"), mime)
            for m in entries:
                if m.filename != "mimetype":
                    new.writestr(
                        zipfile.ZipInfo(m.filename, m.date_time),
                        z.read(m),
                        compress_type=m.compress_type,
                    )
        return out.getvalue()


def validate(data: bytes, fmt: str, limit: int) -> bytes:
    check(0 < len(data) <= limit)
    try:
        if fmt in ("epub", "cbz", "docx"):
            data = inspect_archive(data, fmt)
        elif fmt == "pdf":
            check(data.startswith(b"%PDF-") and b"%%EOF" in data[-2048:])
            check(
                not re.search(rb"/(JavaScript|JS|Launch|EmbeddedFile|OpenAction|Encrypt)\b", data)
            )
        elif fmt == "mobi":
            check(data[60:68] == b"BOOKMOBI" and len(data) > 100)
            offset = int.from_bytes(data[78:82])
            check(78 <= offset < len(data) - 20 and data[offset + 16 : offset + 20] == b"MOBI")
            check(data[offset + 12 : offset + 14] == b"\0\0")
        elif fmt == "fb2":
            check(_parse_xml(data).split("}")[-1] == "FictionBook")
        else:
            raise InvalidBook()
        check(len(data) <= limit)
        return data
    except Exception as exc:
        raise InvalidBook() from exc
