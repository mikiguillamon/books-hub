"""Conservative admission checks. Only the private CWA instance runs Calibre."""

import hashlib
import io
import os
import posixpath
import re
import stat
import struct
import tempfile
import zipfile
from html import escape
from html.entities import name2codepoint
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit
from xml.etree.ElementTree import ParseError, TreeBuilder
from xml.parsers.expat import XML_PARAM_ENTITY_PARSING_ALWAYS, errors

from defusedxml.ElementTree import DefusedXMLParser
from defusedxml.minidom import parseString

from .ledger import Problem, require

EPUB_REPAIR_REVISION = 1


class InvalidBook(Exception):
    code = "invalid_document"


class ArchiveLimitExceeded(InvalidBook):
    pass


class ActiveBookContent(InvalidBook):
    pass


def check(ok):
    if not ok:
        raise InvalidBook()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def zip_stream(data):
    return io.BytesIO(data) if isinstance(data, (bytes, bytearray)) else data


def store(root: Path, group: str, data: bytes, suffix: str) -> Path:
    folder = root / group
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / (digest(data) + "." + suffix)
    f = tempfile.NamedTemporaryFile(dir=folder, prefix=".receiving-", delete=False)
    try:
        with f:
            f.write(data)
            f.flush()
            os.fchmod(f.fileno(), 0o400)
            os.fsync(f.fileno())
        try:
            os.link(f.name, target)
        except FileExistsError:
            fd = os.open(target, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as previous:
                info = os.fstat(previous.fileno())
                check(stat.S_ISREG(info.st_mode) and info.st_size == len(data))
                check(hashlib.file_digest(previous, "sha256").hexdigest() == target.stem)
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        Path(f.name).unlink(missing_ok=True)
    return target


def read_quarantined(root, checksum, limit):
    require(re.fullmatch(r"[a-f0-9]{64}", checksum), "storage_integrity")
    path = root / "quarantine" / (checksum + ".blocked")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise Problem("quarantine_unavailable") from None
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode), "quarantine_unavailable")
        require(0 < info.st_size <= limit, "file_too_large")
        data = source.read(limit + 1)
    require(len(data) == info.st_size and digest(data) == checksum, "storage_integrity")
    return data


def safe_name(name):
    name = unquote(name)
    check(name and not name.startswith("/") and "\\" not in name and ":" not in name)
    check(not re.search(r"%[0-9a-fA-F]{2}", name))
    check(len(name) <= 1024 and name.isprintable())
    check(all(part not in ("", ".", "..") for part in name.removesuffix("/").split("/")))


XHTML11 = ("http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd", "-//W3C//DTD XHTML 1.1//EN")
NCX2005 = ("http://www.daisy.org/z3986/2005/ncx-2005-1.dtd", "-//NISO//DTD ncx 2005-1//EN")
XHTML_ENTITIES = "\n".join(
    f'<!ENTITY {name} "&#{value};">'
    for name, value in name2codepoint.items()
    if name not in {"amp", "lt", "gt", "quot", "apos"}
).encode("ascii")
XHTML_NAMES = {name.encode("ascii") for name in name2codepoint} | {b"apos"}


class _BookParser(DefusedXMLParser):
    """Interpret known EPUB 2 declarations without fetching any resources."""

    def __init__(self, **options):
        super().__init__(**options)
        self.trusted_subset = None
        self.parser.SetParamEntityParsing(XML_PARAM_ENTITY_PARSING_ALWAYS)

    def defused_start_doctype_decl(self, name, sysid, pubid, has_internal_subset):
        if not has_internal_subset:
            if self.target.html and name.casefold() == "html":
                if sysid is None and pubid is None:
                    return
                if (sysid, pubid) == XHTML11:
                    self.trusted_subset = XHTML11
                    return
            if (
                name == "ncx"
                and (self.target.base or "").casefold().endswith(".ncx")
                and (sysid, pubid) == NCX2005
            ):
                self.trusted_subset = NCX2005
                return
        super().defused_start_doctype_decl(name, sysid, pubid, has_internal_subset)

    def defused_external_entity_ref_handler(self, context, base, sysid, pubid):
        if context is not None or (sysid, pubid) != self.trusted_subset:
            return super().defused_external_entity_ref_handler(context, base, sysid, pubid)
        # Expat applies this static catalog to text and attributes. Document-supplied
        # declarations still fail in the parent parser before this callback can run.
        parser = self.parser.ExternalEntityParserCreate(context)
        parser.EntityDeclHandler = None
        parser.Parse(XHTML_ENTITIES if self.trusted_subset == XHTML11 else b"", True)
        return 1


def _local_resource(value, base):
    # Relative paths between package parts are legal. Never resolve a URI here.
    path = unquote(value).strip()
    parsed = urlsplit(path)
    check(not parsed.scheme and not parsed.netloc and not path.startswith("/") and "\\" not in path)
    if base and parsed.path:
        target = posixpath.normpath(posixpath.join(posixpath.dirname(base), parsed.path))
        safe_name(target)


def _style(text, base):
    # Inspect resource-bearing CSS without interpreting or requesting any URL.
    # Reject imports, legacy executable properties and obfuscated resource paths.
    check(len(text) <= 2_000_000)
    text = re.sub(r"\\([0-9a-fA-F]{1,6})\s?", lambda m: chr(int(m[1], 16)), text)
    text = text.replace("\\\n", "").replace("\\", "").casefold()
    check(not re.search(r"@import\b|expression\s*\(|-moz-binding\s*:|javascript\s*:", text))
    for match in re.finditer(r"url\s*\(", text):
        end = text.find(")", match.end(), match.end() + 1024)
        check(end != -1)
        _local_resource(text[match.end() : end].strip().strip("'\""), base)


class _BookXML:
    """Inspect XML events without retaining chapter text, images or whole documents."""

    def __init__(self, html, tree, base, *, repair_manifest=False):
        self.html = html
        self.base = base
        self.repair_manifest = repair_manifest
        self.root = None
        self.tree = TreeBuilder() if tree else None
        self.depth = self.nodes = 0
        self.style = None

    def start_ns(self, prefix, uri):
        check(len(uri) <= 256 and len(prefix) <= 128)

    def data(self, value):
        if self.style is not None:
            self.style.write(value)
            check(self.style.tell() <= 2_000_000)
        if self.tree is not None:
            self.tree.data(value)

    def pi(self, target, text):
        check(target.casefold() != "xml-stylesheet")

    def start(self, tag, attributes):
        self.depth += 1
        self.nodes += 1
        check(self.depth <= 128 and len(attributes) <= 128)
        check(self.nodes <= (25000 if self.tree is not None else 500000))
        if self.root is None:
            self.root = tag
        check(tag != "{http://www.w3.org/2001/XInclude}include")
        kind = tag.rsplit("}", 1)[-1].casefold()
        if kind == "script" or any(
            k.rsplit("}", 1)[-1].casefold().startswith("on") for k in attributes
        ):
            raise ActiveBookContent()
        # Inspect decoded, namespace-independent XML events even for UTF-16.
        check(kind not in {"script", "iframe", "frame", "object", "embed", "form", "base"})
        svg = tag.startswith("{http://www.w3.org/2000/svg}")
        if svg:
            check(kind not in ("foreignobject", "set") and not kind.startswith("animate"))
        if kind == "style" and (self.html or svg):
            check(self.style is None)
            self.style = io.StringIO()
        if kind == "item":
            properties = set(attributes.get("properties", "").split())
            check("remote-resources" not in properties)
            if "scripted" in properties and not self.repair_manifest:
                raise ActiveBookContent()
        if kind == "meta":
            check(attributes.get("http-equiv", "").strip().casefold() != "refresh")
        if kind == "relationship":
            check(attributes.get("TargetMode", "").strip().casefold() != "external")
            _local_resource(attributes.get("Target", ""), self.base)
        for key, value in attributes.items():
            attr = key.rsplit("}", 1)[-1].casefold()
            check(not attr.startswith("on") and attr not in ("srcdoc", "srcset", "ping"))
            if attr == "style":
                _style(value, self.base)
            elif attr == "href" and kind == "a":
                scheme = urlsplit(unquote(value).strip()).scheme
                if scheme:
                    check(scheme in ("http", "https", "mailto"))
                else:
                    _local_resource(value, self.base)
            elif attr in ("src", "base", "href", "poster", "background"):
                _local_resource(value, self.base)
        if self.tree is not None:
            self.tree.start(tag, attributes)

    def end(self, tag):
        if self.style is not None and tag.rsplit("}", 1)[-1].casefold() == "style":
            _style(self.style.getvalue(), self.base)
            self.style = None
        self.depth -= 1
        if self.tree is not None:
            self.tree.end(tag)

    def close(self):
        return self.tree.close() if self.tree is not None else self.root


def _parse_xml(data, *, html=False, tree=False, base=None, repair_manifest=False):
    if tree:
        check(len(data) <= 2_000_000)
    parser = _BookParser(
        target=_BookXML(html, tree, base, repair_manifest=repair_manifest),
        forbid_dtd=True,
        forbid_entities=True,
        forbid_external=True,
    )
    parser.feed(data)
    if parser.trusted_subset == XHTML11:
        # Expat can omit unknown entities inside attributes of non-standalone XML.
        # Reject them before a reader with HTML entity support can interpret them.
        raw = data.replace(b"\0", b"") if b"\0" in data else data
        check(all(ref[1] in XHTML_NAMES for ref in re.finditer(rb"&([A-Za-z][A-Za-z0-9]*);", raw)))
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


_XHTML_REF = re.compile(rb"(<!--|<!\[CDATA\[|<\?)|&([A-Za-z][A-Za-z0-9]{0,40});")
_XML_END = {b"<!--": b"-->", b"<![CDATA[": b"]]>", b"<?": b"?>"}


def _normalize_xhtml_entities(data):
    out = bytearray()
    at = 0
    while match := _XHTML_REF.search(data, at):
        out.extend(data[at : match.start()])
        at = match.end()
        if marker := match[1]:
            end_marker = _XML_END[marker]
            end = data.find(end_marker, at)
            if end < 0:
                return data
            at = end + len(end_marker)
            out.extend(data[match.start() : at])
            continue
        entity = match[2].decode("ascii")
        code = (
            name2codepoint.get(entity)
            if entity not in {"amp", "lt", "gt", "quot", "apos"}
            else None
        )
        out.extend(f"&#{code};".encode("ascii") if code is not None else match[0])
    out.extend(data[at:])
    return bytes(out)


def _inspect_parts(z, parsed, media, *, repair_entities=False):
    changes = {}
    for path in z.namelist():
        if path in parsed or path.endswith("/"):
            continue
        name = path.casefold()
        mime = media.get(path, "").split(";", 1)[0].strip().casefold()
        html = name.endswith((".html", ".xhtml", ".htm")) or mime in (
            "application/xhtml+xml",
            "text/html",
        )
        svg = name.endswith(".svg") or mime == "image/svg+xml"
        rels = name.endswith(".rels")
        if name.endswith(".css") or mime == "text/css":
            check(z.getinfo(path).file_size <= 2_000_000)
            _style(z.read(path).decode("utf-8-sig"), path)
        check(mime not in ("application/javascript", "text/javascript", "application/ecmascript"))
        if (
            html
            or svg
            or rels
            or name.endswith((".xml", ".opf", ".ncx", ".smil"))
            or mime.endswith(("+xml", "/xml"))
        ):
            body = z.read(path)
            try:
                _parse_xml(body, html=html, base=path)
            except ParseError as exc:
                if (
                    not repair_entities
                    or mime != "application/xhtml+xml"
                    or exc.code != errors.codes[errors.XML_ERROR_UNDEFINED_ENTITY]
                    or len(body) > 2_000_000
                ):
                    raise
                repaired = _normalize_xhtml_entities(body)
                if repaired == body:
                    raise
                _parse_xml(repaired, html=True, base=path)
                changes[path] = repaired
    return changes


def _archive_repack(archive, changes, omitted=()):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as new:
        new.writestr(zipfile.ZipInfo("mimetype"), b"application/epub+zip")
        for member in archive.infolist():
            if member.filename != "mimetype" and member.filename not in omitted:
                data = changes.get(member.filename)
                new.writestr(
                    zipfile.ZipInfo(member.filename, member.date_time),
                    archive.read(member) if data is None else data,
                    compress_type=member.compress_type,
                )
        for path in changes.keys() - set(archive.namelist()):
            new.writestr(zipfile.ZipInfo(path), changes[path])
    return out.getvalue()


def _local_part(value, base):
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        return None
    return posixpath.normpath(posixpath.join(posixpath.dirname(base), unquote(parsed.path)))


def _validate_font_obfuscation(archive, media):
    descriptor = _parse_xml(archive.read("META-INF/encryption.xml"), tree=True)
    xmlenc = "{http://www.w3.org/2001/04/xmlenc#}"
    check(descriptor.tag == "{urn:oasis:names:tc:opendocument:xmlns:container}encryption")
    paths = set(archive.namelist())
    seen = set()
    for data in descriptor:
        check(data.tag == xmlenc + "EncryptedData" and not data.attrib and len(data) == 2)
        method, cipher = data
        check(method.tag == xmlenc + "EncryptionMethod" and not len(method))
        check(method.attrib == {"Algorithm": "http://www.idpf.org/2008/embedding"})
        check(cipher.tag == xmlenc + "CipherData" and not cipher.attrib and len(cipher) == 1)
        reference = cipher[0]
        check(reference.tag == xmlenc + "CipherReference" and not len(reference))
        check(set(reference.attrib) == {"URI"})
        uri = reference.attrib["URI"]
        safe_name(uri)
        path = _local_part(uri, "")
        check(path and path not in seen and path in paths)
        check(Path(path).suffix.casefold() in {".ttf", ".otf", ".woff", ".woff2"})
        check(
            media.get(path)
            in {
                "application/vnd.ms-opentype",
                "application/font-sfnt",
                "application/font-woff",
                "font/ttf",
                "font/otf",
                "font/woff",
                "font/woff2",
                "font/sfnt",
            }
        )
        seen.add(path)
    check(seen)


def _remove_empty_script(archive, script, opf, media):
    """Repair one empty local callback. The result still goes through full admission."""
    source = archive.read(script)
    empty = re.fullmatch(
        rb"\s*function\s+([A-Za-z_$][A-Za-z0-9_$]{0,63})\s*\(\s*\)\s*\{\s*\}\s*", source
    )
    if not empty or "meta-inf/signatures.xml" in {n.casefold() for n in archive.namelist()}:
        raise ActiveBookContent()
    call = re.compile(r"\s*" + re.escape(empty[1].decode("ascii")) + r"\s*\(\s*\)\s*;?\s*")
    changes = {}
    paths = set(archive.namelist())
    for path, mime in media.items():
        if mime != "application/xhtml+xml" or path not in paths:
            continue
        data = archive.read(path)
        if b"<script" not in data.lower() and b"onload" not in data.lower():
            continue
        if len(data) > 2_000_000:
            raise ActiveBookContent()
        dom = parseString(data, forbid_dtd=True)
        scripts = dom.getElementsByTagNameNS("http://www.w3.org/1999/xhtml", "script")
        if len(scripts) != 1:
            raise ActiveBookContent()
        node = scripts[0]
        if (
            _local_part(node.getAttribute("src"), path) != script
            or list(node.attributes.keys()) != ["src"]
            or any(
                (child.nodeValue or "").strip() or child.nodeType != child.TEXT_NODE
                for child in node.childNodes
            )
        ):
            raise ActiveBookContent()
        node.parentNode.removeChild(node)
        bodies = dom.getElementsByTagNameNS("http://www.w3.org/1999/xhtml", "body")
        if len(bodies) != 1 or not call.fullmatch(bodies[0].getAttribute("onload")):
            raise ActiveBookContent()
        bodies[0].removeAttribute("onload")
        changes[path] = dom.toxml(encoding="utf-8")
    if not changes:
        raise ActiveBookContent()
    package = parseString(archive.read(opf), forbid_dtd=True)
    scripts = []
    for item in package.getElementsByTagNameNS("http://www.idpf.org/2007/opf", "item"):
        path = _local_part(item.getAttribute("href"), opf)
        if path == script and item.getAttribute("media-type") in (
            "application/javascript",
            "text/javascript",
        ):
            scripts.append(item)
        elif path in changes:
            properties = item.getAttribute("properties").split()
            if "scripted" in properties:
                properties.remove("scripted")
                if properties:
                    item.setAttribute("properties", " ".join(properties))
                else:
                    item.removeAttribute("properties")
    if len(scripts) != 1:
        raise ActiveBookContent()
    scripts[0].parentNode.removeChild(scripts[0])
    changes[opf] = package.toxml(encoding="utf-8")
    return _archive_repack(archive, changes, (script,))


def archive_directory(data):
    check(data[:4] == b"PK\x03\x04")
    # Bound central directory allocation before ZipFile builds its entry list.
    # Split and ZIP64 archives are outside our small document budgets.
    end = data.rfind(b"PK\x05\x06", -65557)
    check(0 <= end <= len(data) - 22)
    disk, start, count, total, size, offset, comment = struct.unpack_from("<4H2IH", data, end + 4)
    check(disk == start == 0 and count == total and 0 < total <= 3000)
    check(size <= 4_000_000 and offset + size == end and end + 22 + comment == len(data))
    return total


def inspect_archive(data, fmt, *, repairs=None, allow_repair=True):
    total = archive_directory(data)
    with zipfile.ZipFile(zip_stream(data)) as z:
        entries = z.infolist()
        check(len(entries) == total)
        if sum(m.file_size for m in entries) > 120_000_000:
            raise ArchiveLimitExceeded()
        names = set()
        scripts = []
        for m in entries:
            safe_name(m.orig_filename)
            mode = stat.S_IFMT(m.external_attr >> 16)
            check(mode in (0, stat.S_IFREG, stat.S_IFDIR) and not m.flag_bits & 1)
            check(m.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED))
            if m.file_size > min(32_000_000, max(m.compress_size, 4096) * 250):
                raise ArchiveLimitExceeded()
            name = unquote(m.filename).casefold().removesuffix("/")
            if name.endswith((".js", ".mjs")):
                if fmt != "epub" or not name.endswith(".js") or m.file_size > 4096 or scripts:
                    raise ActiveBookContent()
                scripts.append(m.filename)
            check(name not in names and not name.endswith((".exe", ".zip", ".bin", ".sh", ".dll")))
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
        container = "META-INF/container.xml"
        can_repair = allow_repair and "meta-inf/signatures.xml" not in names
        has_container = container.casefold() in names
        if has_container:
            root = _parse_xml(z.read(container), tree=True).find(".//{*}rootfile")
            check(root is not None)
            opf = root.attrib["full-path"]
        else:
            packages = [
                entry.filename for entry in entries if entry.filename.lower().endswith(".opf")
            ]
            check(can_repair and len(packages) == 1)
            opf = packages[0]
        safe_name(opf)
        package = _parse_xml(z.read(opf), tree=True, repair_manifest=bool(scripts))
        check(package.find(".//{*}title") is not None and package.find(".//{*}itemref") is not None)
        items = {}
        media = {}
        for item in package.findall(".//{*}manifest/{*}item"):
            href = item.attrib["href"]
            ident = item.attrib["id"]
            check(ident and ident not in items)
            part = PurePosixPath(opf).parent / unquote(urlsplit(href).path)
            path = posixpath.normpath(part)
            safe_name(path)
            check(path not in media)
            items[ident] = path
            media[path] = item.get("media-type", "")
        if "meta-inf/encryption.xml" in names:
            _validate_font_obfuscation(z, media)
        mime = b"application/epub+zip"
        if "mimetype" in names:
            check(z.getinfo("mimetype").file_size <= 64)
            check(z.read("mimetype").strip() == mime)
        fix_mime = not (
            entries[0].filename == "mimetype"
            and not entries[0].compress_type
            and z.read("mimetype") == mime
        )
        if scripts:
            if not can_repair:
                raise ActiveBookContent()
            repaired = _remove_empty_script(z, scripts[0], opf, media)
            if repairs is not None:
                repairs.extend(["empty_script"] + (["mimetype"] if fix_mime else []))
            return inspect_archive(repaired, fmt, repairs=repairs)
        changes = _inspect_parts(z, {container, opf}, media, repair_entities=can_repair)
        paths = set(z.namelist())
        for section in package.findall(".//{*}spine/{*}itemref"):
            check(items[section.attrib["idref"]] in paths)
        if changes and repairs is not None:
            repairs.append("xhtml_entities")
        if not has_container:
            changes[container] = (
                '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
                f'<rootfiles><rootfile full-path="{escape(opf)}" media-type="application/oebps-package+xml"/>'
                "</rootfiles></container>"
            ).encode("utf-8")
            if repairs is not None:
                repairs.append("container_descriptor")
        if not (changes or fix_mime):
            return data
        check(can_repair)
        if fix_mime and repairs is not None:
            repairs.append("mimetype")
        return inspect_archive(_archive_repack(z, changes), fmt, allow_repair=False)


def validate(data: bytes, fmt: str, limit: int, *, repairs=None) -> bytes:
    check(0 < len(data) <= limit)
    try:
        if fmt in ("epub", "cbz", "docx"):
            data = inspect_archive(data, fmt, repairs=repairs)
        elif fmt == "pdf":
            check(data[:5] == b"%PDF-" and b"%%EOF" in data[-2048:])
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
    except InvalidBook:
        raise
    except Exception as exc:
        raise InvalidBook() from exc
