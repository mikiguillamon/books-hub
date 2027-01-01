"""Private intake for MCP attachments and authenticated binary clients."""

import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from src.providers.base import FORMATS, ProviderError
from src.providers.public import _pin

from .ingest import digest
from .ledger import Problem, job, now, require, reserve, transition

TTL = 900
CHUNK_LIMIT = 4 * 1024 * 1024
COVER_LIMIT = 5 * 1024 * 1024
MIME = {
    "application/epub+zip": "epub",
    "application/pdf": "pdf",
    "application/x-mobipocket-ebook": "mobi",
    "application/x-fictionbook+xml": "fb2",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.comicbook+zip": "cbz",
}
GENERIC = {"", "application/octet-stream", "application/zip"}


def filename(name, mime):
    mime = mime.partition(";")[0].strip().lower()
    require(mime in GENERIC or mime in MIME, "unsupported_mime")
    if name:
        require(
            name.isprintable() and len(name) <= 255 and not any(c in name for c in "/\\:"),
            "invalid_filename",
        )
        suffix = Path(name).suffix.lower()[1:]
        require(suffix in FORMATS, "unsupported_format")
        require(mime in GENERIC or MIME[mime] == suffix, "mime_mismatch")
        return "attachment." + suffix
    return "attachment." + MIME[mime] if mime in MIME else ""


class Transfers:
    def __init__(self, library, hosts=(), transport=None):
        require(
            all(re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", h) for h in hosts),
            "invalid_attachment_hosts",
        )
        self.lib, self.hosts, self.transport = library, frozenset(hosts), transport
        self.pending = {}
        self.binary_lock = threading.Lock()

    @property
    def ledger(self):
        return self.lib.ledger

    @property
    def folder(self):
        return self.ledger.root / "transfers"

    def check_url(self, url):
        require(self.hosts, "attachment_source_disabled")
        try:
            parts = urlsplit(url)
            host = parts.hostname
            require(
                url.isascii()
                and all(32 < ord(c) < 127 for c in url)
                and "\\" not in url
                and "#" not in url
                and parts.scheme == "https"
                and host in self.hosts
                and parts.netloc == host
                and parts.path.startswith("/")
                and httpx.URL(url).host == host,
                "attachment_source_denied",
            )
        except ValueError, httpx.InvalidURL:
            raise Problem("attachment_source_denied") from None

    def begin(
        self,
        grant,
        key,
        library_id,
        transfer,
        *,
        url="",
        review=False,
        delivery="rules",
        device_id=None,
    ):
        grant.library(library_id)
        require((delivery == "device") == bool(device_id), "device_required")
        if device_id:
            require("kindle:send" in grant.permissions and self.lib.mailer.enabled)
            grant.device(device_id)
        self.lib.require_upload(grant.owner, library_id)
        size = transfer.get("size")
        require(size is None or 0 < size <= self.lib.limit, "file_size")
        if url:
            self.check_url(url)
        data = {"library_id": library_id, "transfer": transfer, "review_requested": review}
        if delivery == "none" or "kindle:send" not in grant.permissions:
            data["destinations"] = []
        elif device_id:
            data["destinations"] = [device_id]
        return self.reserve(grant, key, "import", data, url, device_id=device_id)

    def cover(self, grant, key, book, file, url):
        require(
            file["mime_type"] in ("", "image/png", "application/octet-stream"), "unsupported_mime"
        )
        filename = file["file_name"]
        require(
            not filename
            or (
                filename.isprintable()
                and filename.lower().endswith(".png")
                and not any(c in filename for c in "/\\:")
            ),
            "invalid_filename",
        )
        self.check_url(url)
        self.lib.require_private_book(grant.owner, book)
        data = dict(
            book_id=book["id"],
            title=book["title"],
            version=book["last_modified"],
            transfer=dict(
                mode="reference", purpose="cover", reference=digest(file["file_id"].encode())
            ),
        )
        return self.reserve(grant, key, "cover", data, url)

    def reserve(self, grant, key, kind, data, url, *, device_id=None):
        with self.ledger.tx() as db:
            from .service import device, public

            if device_id:
                device(db, grant.owner, device_id)
            params = {
                name: value for name, value in data.items() if name not in ("title", "version")
            }
            j, fresh = reserve(db, grant.owner, kind, key, params, "awaiting_file", data)
            if fresh:
                count, volume, active = db.execute(
                    """SELECT count(*),coalesce(sum(coalesce(json_extract(data,'$.transfer.size'),?)),0),
                    coalesce(sum(state IN ('awaiting_file','downloading','receiving')),0)
                    FROM jobs WHERE owner=? AND created>?
                    AND json_type(data,'$.transfer') IS NOT NULL""",
                    (self.lib.limit, grant.owner, now() - 86400),
                ).fetchone()
                require(
                    count <= 80 and volume <= 20 * self.lib.limit and active <= 4, "transfer_quota"
                )
            if j["state"] == "awaiting_file" and now() - j["created"] >= TTL:
                transition(db, j, "cancelled", "expired")
            if url and j["state"] == "awaiting_file":
                require(len(self.pending) < 16, "transfer_busy")
                self.pending[j["id"]] = url
                transition(db, j, "queued")
        return public(j)

    def fetch(self, url, transfer):
        require(url, "attachment_refresh_required")
        self.check_url(url)
        end = time.monotonic() + 55
        is_cover = transfer.get("purpose") == "cover"
        limit = min(COVER_LIMIT, self.lib.limit) if is_cover else self.lib.limit
        try:
            with (
                httpx.Client(
                    timeout=httpx.Timeout(10, connect=5),
                    trust_env=False,
                    follow_redirects=False,
                    event_hooks={"request": [_pin]} if self.transport is None else {},
                    transport=self.transport,
                ) as client,
                client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response,
            ):
                if response.status_code in (401, 403, 404, 410):
                    raise Problem("attachment_refresh_required")
                require(response.status_code == 200, "attachment_unavailable")
                require(
                    response.headers.get("content-encoding", "identity") == "identity",
                    "attachment_encoding",
                )
                length = response.headers.get("content-length")
                size = transfer.get("size")
                if length is not None:
                    require(
                        length.isascii() and length.isdecimal() and len(length) <= 8, "file_size"
                    )
                    length = int(length)
                    require(
                        0 < length <= limit and (size is None or size == length),
                        "file_size",
                    )
                mime = response.headers.get("content-type", "")
                if is_cover:
                    require(
                        mime.partition(";")[0].strip().lower()
                        in ("", "image/png", "application/octet-stream"),
                        "mime_mismatch",
                    )
                    name = "cover.png"
                else:
                    name = filename(transfer["name"], mime)
                body = bytearray()
                for block in response.iter_raw(chunk_size=65536):
                    require(time.monotonic() < end, "attachment_unavailable")
                    require(len(body) + len(block) <= limit, "file_size")
                    body.extend(block)
                require(
                    body
                    and (length is None or len(body) == length)
                    and (size is None or len(body) == size),
                    "file_size",
                )
                if not name:
                    # The client may omit name and MIME. These two signatures still
                    # go through the full format validator before admission.
                    if body.startswith(b"%PDF-"):
                        name = "attachment.pdf"
                    elif body.startswith(b"PK\x03\x04"):
                        name = "attachment.epub"
                require(name, "unsupported_format")
                return name, bytes(body)
        except httpx.HTTPError, OSError, ProviderError:
            raise Problem("attachment_unavailable") from None

    def binary_job(self, grant, ident):
        require("library:import" in grant.permissions)
        with self.ledger.tx() as db:
            j = job(db, grant.owner, ident)
            data = j["data"]
            require(
                data.get("mcp_credential") == grant.actor
                and data.get("transfer", {}).get("mode") == "binary",
                "not_found",
            )
            grant.library(data["library_id"])
            if j["state"] == "awaiting_file" and now() - j["created"] >= TTL:
                transition(db, j, "cancelled", "expired")
            return j

    def binary(self, grant, ident, offset=None, payload=b""):
        from .service import public

        with self.binary_lock:
            j = self.binary_job(grant, ident)
            transfer = j["data"]["transfer"]
            size = transfer["size"]
            path = self.folder / ident
            if j["state"] != "awaiting_file":
                return dict(public(j), offset=size if "staged" in j["data"] else None)
            current = path.stat().st_size if path.exists() else 0
            if offset is None:
                return dict(public(j), offset=current, size=size)
            require(offset <= current and offset + len(payload) <= size, "upload_offset")
            require(payload or current == size, "file_size")
            self.folder.mkdir(mode=0o700, exist_ok=True)
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "r+b") as output:
                if offset < current:
                    require(
                        offset + len(payload) <= current
                        and os.pread(output.fileno(), len(payload), offset) == payload,
                        "upload_offset",
                    )
                elif payload:
                    output.seek(current)
                    output.write(payload)
                    output.flush()
                    os.fsync(output.fileno())
                    current += len(payload)
                if current < size:
                    return dict(public(j), offset=current, size=size)
                output.seek(0)
                contents = output.read(size + 1)
            if len(contents) != size or digest(contents) != transfer["sha256"]:
                path.unlink()
                raise Problem("checksum_mismatch")
            self.lib.require_upload(grant.owner, j["data"]["library_id"])
            result = self.lib.receive(grant.owner, ident, transfer["name"], contents, agent=True)
            path.unlink(missing_ok=True)
            return dict(result, offset=current, size=size)

    def expire(self):
        with self.binary_lock, self.ledger.tx() as db:
            rows = db.execute(
                """SELECT owner,id,state FROM jobs WHERE kind IN ('import','cover')
                AND state IN ('awaiting_file','queued') AND created<=?
                AND json_type(data,'$.transfer') IS NOT NULL
                AND json_extract(data,'$.staged') IS NULL""",
                (now() - TTL,),
            ).fetchall()
            for row in rows:
                j = job(db, row["owner"], row["id"])
                self.pending.pop(j["id"], None)
                transition(db, j, "cancelled", "expired")
            for ident in tuple(self.pending):
                row = db.execute("SELECT state FROM jobs WHERE id=?", (ident,)).fetchone()
                if not row or row["state"] != "queued":
                    self.pending.pop(ident, None)
            for path in self.folder.iterdir() if self.folder.is_dir() else ():
                if not re.fullmatch(r"[a-f0-9]{32}", path.name):
                    continue
                row = db.execute("SELECT state FROM jobs WHERE id=?", (path.name,)).fetchone()
                if not row or row["state"] not in ("receiving", "awaiting_file"):
                    path.unlink(missing_ok=True)
