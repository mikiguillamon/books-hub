"""Private intake for MCP attachments and authenticated binary clients."""

import asyncio
import errno
import hashlib
import json
import os
import re
import ssl
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import httpx

from src.providers.base import FORMATS

from .attachment_http import OriginPolicy, pin
from .ingest import digest
from .intake import COVER_LIMIT, MAX_IMPORT_BYTES, IntakeProblem, mapped
from .ledger import Problem, job, now, require, reserve, transition

TTL = 900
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
        require(suffix in FORMATS or suffix == "zip", "unsupported_format")
        require(mime in GENERIC or MIME[mime] == suffix, "mime_mismatch")
        return "attachment." + suffix
    return "attachment." + MIME[mime] if mime in MIME else ""


def bound_size(size, limit):
    if size is not None and size > limit:
        raise IntakeProblem("file_too_large", declared_bytes=size, limit_bytes=limit)


def content_length(headers, details):
    raw = headers.get("content-length")
    if raw is None:
        return None
    if "transfer-encoding" in headers or not raw.isascii() or not raw.isdecimal() or len(raw) > 18:
        raise IntakeProblem(
            "download_failed", retryable=True, reason="invalid_content_length", **details
        )
    length = details["http_content_length_bytes"] = int(raw)
    if not length:
        raise IntakeProblem("download_failed", retryable=True, reason="empty_body", **details)
    if length > details["limit_bytes"]:
        raise IntakeProblem("file_too_large", **details)
    if details["declared_bytes"] not in (None, length):
        raise IntakeProblem("file_size_mismatch", **details)
    return length


class Transfers:
    def __init__(self, library, hosts, policy, transport):
        self.lib, self.transport = library, transport
        self.policy = OriginPolicy(policy, hosts)
        self.pending = {}
        self.binary_lock = threading.Lock()

    @property
    def ledger(self):
        return self.lib.ledger

    @property
    def folder(self):
        return self.ledger.root / "transfers"

    def begin(
        self,
        grant,
        key,
        library_id,
        transfer,
        *,
        url="",
        trace=None,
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
        if trace:
            trace.phase = "file"
        size = transfer.get("size")
        bound_size(size, self.lib.limit)
        if url:
            self.policy.check(url, trace)
        data = {"library_id": library_id, "transfer": transfer, "review_requested": review}
        if delivery == "none" or "kindle:send" not in grant.permissions:
            data["destinations"] = []
        elif device_id:
            data["destinations"] = [device_id]
        return self.reserve(grant, key, "import", data, url, trace, device_id=device_id)

    def cover(self, grant, key, book, file, trace):
        trace.phase = "file"
        url = file["download_url"]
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
        trace.phase = "authorization"
        self.lib.require_private_book(grant.owner, book)
        trace.phase = "file"
        bound_size(file.get("size"), min(COVER_LIMIT, self.lib.limit))
        self.policy.check(url, trace)
        data = dict(
            book_id=book["id"],
            title=book["title"],
            version=book["last_modified"],
            transfer=dict(
                mode="reference", purpose="cover", reference=digest(file["file_id"].encode())
            ),
        )
        data["transfer"].update(
            {field: file[field] for field in ("size", "sha256") if field in file}
        )
        return self.reserve(grant, key, "cover", data, url, trace)

    def reserve(self, grant, key, kind, data, url, trace, *, device_id=None):
        if trace:
            trace.phase = "reservation"
        with self.ledger.tx() as db:
            from .service import device, public

            if device_id:
                device(db, grant.owner, device_id)
            params = {
                name: value for name, value in data.items() if name not in ("title", "version")
            }
            transfer = data["transfer"]
            if url and transfer.get("size") and transfer.get("sha256"):
                old = db.execute(
                    "SELECT data FROM jobs WHERE owner=? AND kind=? AND idem=?",
                    (grant.owner, kind, key),
                ).fetchone()
                previous = json.loads(old[0]).get("transfer", {}) if old else {}
                if (
                    previous.get("mode") == "reference"
                    and transfer["size"] == previous.get("size")
                    and transfer["sha256"] == previous.get("sha256")
                ):
                    params["transfer"] = dict(transfer, reference=previous["reference"])
            j, fresh = reserve(db, grant.owner, kind, key, params, "awaiting_file", data)
            if fresh:
                count, volume, active = db.execute(
                    """SELECT count(*),coalesce(sum(coalesce(json_extract(data,'$.transfer.size'),?)),0),
                    coalesce(sum(state IN ('awaiting_file','queued','downloading','receiving')
                        AND json_extract(data,'$.staged') IS NULL),0)
                    FROM jobs WHERE owner=? AND created>?
                    AND json_extract(data,'$.transfer.mode') IN ('reference','binary')""",
                    (self.lib.limit, grant.owner, now() - 86400),
                ).fetchone()
                require(
                    count <= 80 and volume <= 20 * self.lib.limit and active <= 4, "transfer_quota"
                )
            if j["state"] == "awaiting_file" and now() - j["created"] >= TTL:
                transition(db, j, "cancelled", "expired")
            if url and j["state"] == "awaiting_file":
                require(len(self.pending) < 16, "transfer_busy")
                j["data"]["correlation_id"] = trace.correlation_id
                j["data"].pop("error_phase", None)
                j["data"].pop("diagnostic", None)
                self.pending[j["id"]] = (url, replace(trace))
                transition(db, j, "queued")
        return public(j)

    @contextmanager
    def fetch(self, url, transfer, trace):
        require(url, "attachment_refresh_required")
        try:
            body = tempfile.TemporaryFile(dir=self.ledger.root)
        except OSError as exc:
            if exc.errno not in (errno.ENOSPC, errno.EDQUOT):
                raise
            raise IntakeProblem(
                "storage_quota_exceeded", retryable=True, component="books_hub_storage"
            ) from None
        with body:
            name = asyncio.run(self.download(url, transfer, trace, body))
            with mapped(body) as data:
                if not name:
                    if data[:5] == b"%PDF-":
                        name = "attachment.pdf"
                    elif data[:4] == b"PK\x03\x04":
                        name = "attachment.epub"
                require(name, "unsupported_format")
                yield name, data

    async def download(self, value, transfer, trace, body):
        url, host, authority, literal = self.policy.check(value, trace)
        cover = transfer.get("purpose") == "cover"
        limit = min(COVER_LIMIT, self.lib.limit) if cover else self.lib.limit
        size = transfer.get("size")
        details = dict(limit_bytes=limit, declared_bytes=size, received_bytes=0)
        try:
            # Scale the total budget for large books. A stalled stream still times out in 10 s.
            async with asyncio.timeout(55 if limit <= MAX_IMPORT_BYTES // 2 else 110):
                if self.transport is None:
                    url = url.copy_with(host=await pin(host, literal, trace))
                trace.phase = "connection"
                async with (
                    httpx.AsyncClient(
                        timeout=httpx.Timeout(10, connect=5),
                        trust_env=False,
                        follow_redirects=False,
                        transport=self.transport,
                    ) as client,
                    client.stream(
                        "GET",
                        url,
                        headers={"Accept-Encoding": "identity", "Host": authority},
                        extensions={"sni_hostname": host},
                    ) as response,
                ):
                    trace.phase = "response"
                    details["http_status"] = response.status_code
                    trace.redirected = 300 <= response.status_code < 400
                    require(not trace.redirected, "attachment_redirect_denied")
                    if response.status_code in (401, 403, 404, 410):
                        code = (
                            "attachment_expired"
                            if response.status_code == 410
                            else "attachment_refresh_required"
                        )
                        raise IntakeProblem(code, retryable=True, **details)
                    if response.status_code != 200 or "content-range" in response.headers:
                        raise IntakeProblem(
                            "download_failed",
                            retryable=True,
                            reason="unexpected_response",
                            **details,
                        )
                    require(
                        response.headers.get("content-encoding", "identity").lower() == "identity",
                        "attachment_encoding",
                    )
                    trace.phase = "file"
                    length = content_length(response.headers, details)
                    mime = response.headers.get("content-type", "")
                    if cover:
                        require(
                            mime.partition(";")[0].strip().lower()
                            in ("", "image/png", "application/octet-stream"),
                            "mime_mismatch",
                        )
                        name = "cover.png"
                    else:
                        name = filename(transfer["name"], mime)
                    trace.phase = "download"
                    await self.read_body(response, trace, details, length, transfer, body)
                    return name
        except IntakeProblem as exc:
            trace.diagnostic = exc.diagnostic
            raise
        except TimeoutError, httpx.TimeoutException:
            raise Problem("attachment_timeout") from None
        except httpx.ConnectError as exc:
            cause = exc
            while cause:
                if isinstance(cause, ssl.SSLError):
                    trace.phase = "tls"
                    raise Problem("attachment_tls_failed") from None
                cause = cause.__cause__ or cause.__context__
            raise Problem("attachment_connection_failed") from None
        except httpx.HTTPError, OSError:
            incomplete = (
                trace.phase == "download"
                and details.get("http_content_length_bytes", 0) > details["received_bytes"]
            )
            code = (
                "download_truncated"
                if incomplete or details["received_bytes"]
                else "download_failed"
            )
            exc = IntakeProblem(code, retryable=True, **details)
            trace.diagnostic = exc.diagnostic
            raise exc from None

    async def read_body(self, response, trace, details, length, transfer, body):
        checksum = hashlib.sha256()
        limit, size = details["limit_bytes"], details["declared_bytes"]
        try:
            async for block in response.aiter_raw():
                details["received_bytes"] += len(block)
                received = details["received_bytes"]
                if received > limit:
                    raise IntakeProblem("file_too_large", **details)
                if size is not None and received > size:
                    raise IntakeProblem("file_size_mismatch", **details)
                if length is not None and received > length:
                    raise IntakeProblem(
                        "download_failed", retryable=True, reason="invalid_response_size", **details
                    )
                checksum.update(block)
                body.write(block)
            trace.phase = "file"
            received = details["received_bytes"]
            if length is not None and received < length:
                raise IntakeProblem("download_truncated", retryable=True, **details)
            if size is not None and received != size:
                raise IntakeProblem("file_size_mismatch", **details)
            if not received:
                raise IntakeProblem(
                    "download_failed", retryable=True, reason="empty_body", **details
                )
            if transfer.get("sha256") not in (None, checksum.hexdigest()):
                raise IntakeProblem("checksum_mismatch", **details)
            body.flush()
        except OSError as exc:
            if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                raise IntakeProblem(
                    "storage_quota_exceeded",
                    retryable=True,
                    component="books_hub_storage",
                    **details,
                ) from None
            raise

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
            bound_size(size, self.lib.limit)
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
                require(os.fstat(output.fileno()).st_size == size, "storage_integrity")
                with mapped(output) as contents:
                    if digest(contents) != transfer["sha256"]:
                        path.unlink()
                        raise Problem("checksum_mismatch")
                    self.lib.require_upload(grant.owner, j["data"]["library_id"])
                    result = self.lib.receive(
                        grant.owner, ident, transfer["name"], contents, agent=True
                    )
            if result["state"] != "awaiting_file":
                path.unlink(missing_ok=True)
            return dict(result, offset=current, size=size)

    def expire(self):
        with self.binary_lock, self.ledger.tx() as db:
            rows = db.execute(
                """SELECT owner,id,state FROM jobs WHERE kind IN ('import','cover')
                AND state IN ('awaiting_file','queued') AND created<=?
                AND json_extract(data,'$.transfer.mode') IN ('reference','binary')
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
