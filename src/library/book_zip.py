"""Admit one EPUB or PDF from a ZIP of books, without filesystem extraction."""

import stat
import unicodedata
from contextlib import contextmanager
from pathlib import PurePosixPath
from tempfile import TemporaryFile
from urllib.parse import unquote
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile
from zlib import error as ZlibError

from .ingest import InvalidBook, archive_directory, check, safe_name, zip_stream
from .intake import IntakeProblem, mapped

BOOKS = {".epub", ".pdf"}
AUXILIARY = {".jpg", ".jpeg", ".png", ".webp", ".txt", ".nfo", ".opf", ".xml", ".json"}
MAX_ENTRIES = 64
MAX_DEPTH = 4
MAX_RATIO = 100


def _member(archive, limit, details):
    seen = set()
    books = []
    volume = 0
    for entry in archive.infolist():
        safe_name(entry.orig_filename)
        name = unicodedata.normalize("NFC", unquote(entry.filename)).casefold().removesuffix("/")
        path = PurePosixPath(name)
        mode = stat.S_IFMT(entry.external_attr >> 16)
        check(name not in seen and mode in (0, stat.S_IFDIR if entry.is_dir() else stat.S_IFREG))
        check(not entry.flag_bits & 1 and entry.compress_type in {ZIP_DEFLATED, ZIP_STORED})
        seen.add(name)
        volume += entry.file_size
        if (
            volume > limit
            or len(path.parts) > MAX_DEPTH
            or entry.file_size > max(4096, entry.compress_size) * MAX_RATIO
        ):
            raise IntakeProblem("decompression_limit_exceeded", **details)
        if entry.is_dir():
            check(entry.file_size == 0)
        elif path.suffix in BOOKS:
            check(entry.file_size > 0)
            books.append((entry, path.suffix[1:]))
        else:
            check(path.suffix in AUXILIARY)
    if len(books) != 1:
        code = "zip_multiple_books" if books else "zip_no_supported_book"
        raise IntakeProblem(code, **details)
    return books[0]


@contextmanager
def unpack_book(data, limit, root):
    details = dict(component="books_hub_admission", received_bytes=len(data), limit_bytes=limit)
    with TemporaryFile(dir=root) as book:
        try:
            total = archive_directory(data)
            if total > MAX_ENTRIES:
                raise IntakeProblem("decompression_limit_exceeded", **details)
            with ZipFile(zip_stream(data)) as archive:
                check(len(archive.infolist()) == total)
                entry, fmt = _member(archive, limit, details)
                received = 0
                with archive.open(entry) as body:
                    while block := body.read(65536):
                        received += len(block)
                        if received > limit:
                            raise IntakeProblem("decompression_limit_exceeded", **details)
                        check(received <= entry.file_size)
                        book.write(block)
                check(received == entry.file_size)
        except BadZipFile, InvalidBook, EOFError, ValueError, RuntimeError, ZlibError:
            raise IntakeProblem("invalid_zip", **details) from None
        book.flush()
        with mapped(book) as contents:
            yield fmt, contents
