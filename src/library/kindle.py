"""Last checks on an already validated attachment, before reserving delivery."""

import hashlib
import posixpath
import re
import unicodedata
import zipfile
from urllib.parse import unquote, urlsplit

from defusedxml.ElementTree import fromstring

from .ingest import zip_stream
from .ledger import require

SEND_TO_KINDLE_WEB = "https://www.amazon.es/sendtokindle"
SEND_TO_KINDLE_WEB_BYTES = 200_000_000


def web_delivery():
    return {
        "state": "manual_action",
        "upload_url": SEND_TO_KINDLE_WEB,
        "max_file_bytes": SEND_TO_KINDLE_WEB_BYTES,
        "add_to_library": True,
    }


def normalized(value):
    text = unicodedata.normalize("NFKC", value or "").casefold()
    return "".join(c for c in text if c.isalnum())


def useful_title(title):
    value = normalized(re.sub(r"(?i)\.(?:pdf|epub|mobi|docx|cbz|fb2)$", "", (title or "").strip()))
    return (
        bool(value)
        and value
        not in {
            "document",
            "documento",
            "untitled",
            "sintítulo",
            "sintitulo",
            "unknown",
            "desconocido",
        }
        and not re.fullmatch(
            r"(?:documento?|untitled|unknown|sint[ií]tulo)\d*|[a-f0-9]{32,64}", value
        )
    )


def package(archive):
    root = fromstring(archive.read("META-INF/container.xml"))
    path = root.find(".//{*}rootfile").attrib["full-path"]
    return path, fromstring(archive.read(path))


def payload_id(content):
    """Ignore ZIP order, timestamps and OPF changes. Include text and illustrations."""
    with zipfile.ZipFile(zip_stream(content)) as archive:
        path, _ = package(archive)
        payload = hashlib.sha256()
        for name in sorted(archive.namelist()):
            if name in (path, "mimetype") or name.startswith("META-INF/") or name.endswith("/"):
                continue
            with archive.open(name) as part:
                payload.update(hashlib.file_digest(part, "sha256").digest())
        return payload.hexdigest()


def check_attachment(content, book):
    """Both EPUB 2 and EPUB 3 need a declared, locally embedded cover."""
    with zipfile.ZipFile(zip_stream(content)) as archive:
        opf, root = package(archive)
        metadata = root.find("{*}metadata")
        require(metadata is not None, "check_metadata")
        title = metadata.findtext("{http://purl.org/dc/elements/1.1/}title")
        require(
            useful_title(title) and normalized(title) == normalized(book["title"]), "check_title"
        )
        authors = metadata.findall("{http://purl.org/dc/elements/1.1/}creator")
        require(any(useful_title(a.text) for a in authors), "check_author")
        ids = {x.get("content") for x in metadata.findall("{*}meta") if x.get("name") == "cover"}
        covers = [
            x
            for x in root.findall("{*}manifest/{*}item")
            if x.get("id") in ids or "cover-image" in x.get("properties", "").split()
        ]
        require(len(covers) == 1, "check_cover")
        url = urlsplit(covers[0].get("href", ""))
        require(not url.scheme and not url.netloc and bool(url.path), "check_cover")
        href = unquote(url.path)
        name = posixpath.normpath(posixpath.join(posixpath.dirname(opf), href))
        require(name in archive.namelist(), "check_cover")
        image = archive.read(name)
        kind = covers[0].get("media-type")
        require(
            (
                kind == "image/jpeg"
                and image.startswith(b"\xff\xd8\xff")
                and b"\xff\xda" in image
                and b"\xff\xd9" in image
            )
            or (
                kind == "image/png"
                and image.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
                and b"IDAT" in image
                and image.endswith(b"IEND\xaeB`\x82")
            )
            or (
                kind == "image/gif"
                and image.startswith((b"GIF87a", b"GIF89a"))
                and len(image) > 20
                and image.endswith(b";")
            ),
            "check_cover",
        )
