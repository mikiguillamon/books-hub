import json
import logging
import random
import threading
import time

from src.mcp.auth import check_job
from src.providers import ProviderError

from .cwa import CWAError
from .edition import prepare_edition, reading_fingerprint
from .ingest import InvalidBook, digest, read_quarantined, store, validate
from .intake import IntakeProblem, mapped
from .kindle import check_attachment, normalized, payload_id, useful_title
from .kindle_direct import SEND_LIMIT
from .kindle_inventory import deletion_preview
from .ledger import Problem, job, mcp_actor, now, require, transition
from .mail import attachment_title
from .metadata import suggest_metadata
from .service import claim, device, matches
from .verification import challenge


class Worker:
    def __init__(self, library):
        self.lib = library
        self.ledger = library.ledger
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, name="library-queue", daemon=True)
        self.heartbeat = time.monotonic()
        self.ready = lambda: True

    def background(self, fn, interval):
        while not self.stop.is_set():
            try:
                if not fn():
                    self.stop.wait(interval)
            except Exception:
                logging.error("background_tick_failed")
                self.stop.wait(interval)

    def run(self):
        from .wishes import Wishlist

        # These two lanes may only perform replayable reads, admission and queue writes.
        readers = [
            threading.Thread(
                target=self.background, args=(lambda: self.tick("download"), 1), daemon=True
            ),
            threading.Thread(
                target=self.background, args=(Wishlist(self.lib).tick, 15), daemon=True
            ),
        ]
        for thread in readers:
            thread.start()
        while not self.stop.is_set():
            try:
                self.heartbeat = time.monotonic()
                if not self.ready() or not self.tick("effects"):
                    self.stop.wait(1)
            except Exception:
                logging.error("worker_tick_failed")
                self.stop.wait(5)

        for thread in readers:
            thread.join()

    def finish(self, j, state, error=None, delay=0):
        with self.ledger.tx() as db:
            transition(db, j, state, error, delay)

    def tick(self, lane="all"):
        if lane != "effects":
            self.lib.transfers.expire()
        with self.ledger.tx() as db:
            db.execute(
                "UPDATE jobs SET state='cancelled',error='expired' WHERE state IN ('approval','awaiting_upload') AND created<=?",
                (now() - 900,),
            )
            row = db.execute(
                """SELECT owner,id FROM jobs WHERE state IN ('queued','processing')
               AND due<=? AND (?='all' OR ?=CASE WHEN
                (kind='import' AND json_extract(data,'$.result_id') IS NOT NULL
                 OR kind IN ('import','cover') AND json_extract(data,'$.transfer.mode') IN ('reference','quarantine'))
                AND json_extract(data,'$.staged') IS NULL
                THEN 'download' ELSE 'effects' END) ORDER BY due,created,rowid LIMIT 1""",
                (now(), lane, lane),
            ).fetchone()
            if not row:
                return False
            j = job(db, *row)
            # Processing is replayable only until a durable remote side-effect boundary.
            folder = (
                j["kind"] == "import" and "result_id" in j["data"] and "staged" not in j["data"]
            )
            reference = (
                j["kind"] in ("import", "cover")
                and j["data"].get("transfer", {}).get("mode") == "reference"
                and "staged" not in j["data"]
            )
            recovery = (
                j["kind"] == "import"
                and j["data"].get("transfer", {}).get("mode") == "quarantine"
                and "staged" not in j["data"]
            )
            pending = self.lib.transfers.pending.pop(j["id"], None) if reference else None
            url, trace = pending or (None, None)
            transition(db, j, "downloading" if folder or reference or recovery else "processing")
        owner = j["owner"]
        actor = j["data"].get("mcp_credential")
        context = mcp_actor.set(actor)
        try:
            if trace:
                trace.phase = "authorization"
            require(owner in self.lib.clients, "identity_disabled")
            if actor:
                grant = self.lib.grants.get(actor["id"])
                require(
                    grant and grant.actor == actor and grant.owner == owner, "credential_revoked"
                )
                check_job(self.lib, grant, j, effect=True)
            if reference:
                if j["kind"] == "import":
                    self.lib.require_upload(owner, j["data"]["library_id"])
                else:
                    book = self.lib.clients[owner].get_book(j["data"]["book_id"])
                    self.lib.require_private_book(owner, book)
                with self.lib.transfers.fetch(url, j["data"]["transfer"], trace) as (
                    filename,
                    data,
                ):
                    trace.phase = "admission"
                    error = None
                    if j["kind"] == "cover":
                        self.stage_cover(j, data[:])
                    else:
                        result = self.lib.receive(owner, j["id"], filename, data, agent=True)
                        error = result["error"]
                        trace.diagnostic = result.get("diagnostic")
                trace.record(error, j["id"])
            elif recovery:
                self.lib.require_upload(owner, j["data"]["library_id"])
                data = read_quarantined(
                    self.ledger.root, j["data"]["transfer"]["sha256"], self.lib.limit
                )
                self.lib.receive(owner, j["id"], "attachment.epub", data, agent=True)
            elif folder:
                self.check_provider(j)
                filename, data = self.lib.catalog(owner).acquire(j["data"]["result_id"])
                self.check_provider(j)
                self.lib.receive(owner, j["id"], filename, data, folder=True)
            elif j["kind"] == "import":
                self.ingest(j)
            elif j["kind"] == "send":
                self.deliver(j)
            elif j["kind"] == "convert":
                self.convert(j)
            else:
                self.mutate(j)
        except Exception as exc:
            with self.ledger.tx() as db:
                current = job(db, owner, j["id"])
                if current["state"] in (
                    "queued",
                    "downloading",
                    "receiving",
                    "processing",
                    "submitting",
                    "mutating",
                    "sending",
                ):
                    expected = isinstance(exc, (CWAError, ProviderError, Problem, InvalidBook))
                    error = exc.code if expected else "internal_error"
                    if isinstance(exc, IntakeProblem):
                        current["data"]["diagnostic"] = exc.diagnostic
                    if trace:
                        if isinstance(exc, IntakeProblem):
                            trace.diagnostic = exc.diagnostic
                        trace.record(error, j["id"])
                        current["data"]["error_phase"] = trace.phase
                    ambiguous = current["state"] in ("sending", "submitting", "mutating")
                    if isinstance(exc, CWAError) and exc.status in (400, 401, 403, 404, 413, 429):
                        ambiguous = False
                    if isinstance(exc, ProviderError) and exc.code != "provider_uncertain":
                        ambiguous = False
                    if not expected:
                        logging.error("job_failure id=%s type=%s", j["id"], type(exc).__name__)
                    if reference and error in {
                        "attachment_refresh_required",
                        "attachment_unavailable",
                        "attachment_expired",
                        "attachment_dns_failed",
                        "attachment_redirect_denied",
                        "attachment_connection_failed",
                        "attachment_tls_failed",
                        "attachment_download_failed",
                        "download_failed",
                        "download_truncated",
                        "storage_quota_exceeded",
                        "attachment_address_denied",
                        "attachment_timeout",
                    }:
                        transition(db, current, "awaiting_file", error)
                    elif (
                        current["state"] == "processing"
                        and "remote" in current["data"]
                        and now() - current["created"] < 86400
                        and isinstance(exc, CWAError)
                        and exc.status >= 500
                    ):
                        transition(db, current, "processing", error, delay=30)
                    else:
                        transition(db, current, "uncertain" if ambiguous else "failed", error)
        finally:
            mcp_actor.reset(context)
        return True

    def check_provider(self, j):
        d = j["data"]
        if "result_id" in d:
            cat = self.lib.catalog(j["owner"])
            name = d["result_id"].partition(":")[0]
            cfg = self.lib.manager.registry.settings(cat._sources).get(name)
            require(
                cfg
                and cfg[0].enabled
                and cfg[0].acquire
                and cfg[1] == d.get("revision", "initial"),
                "provider_disabled",
            )

    def ingest(self, j):
        owner, d = j["owner"], j["data"]
        client = self.lib.clients[owner]
        if "remote" not in d:
            path = self.ledger.root / "staging" / (d["staged"] + "." + d["format"])
            with path.open("rb") as stream, mapped(stream) as raw:
                require(digest(raw) == d["staged"], "storage_integrity")
                if d["format"] == "epub":
                    if "edition" in d:
                        d["reading_hash"] = reading_fingerprint(raw)
                    d["payload"] = payload_id(raw)
            if d["format"] == "epub":
                token = f"{d['library_id']}/{d['payload']}"
                with self.ledger.tx() as db:
                    if not claim(db, j, "epub_payload", token):
                        return
            with self.ledger.tx() as db:
                self.check_provider(j)
                d["submitted_at"] = now()
                transition(db, j, "submitting")
            d["remote"] = client.upload(path, d["library_id"])
            return self.finish(j, "processing", delay=3)
        result = client.upload_status(d["remote"])
        state = result["state"]
        if state in ("queued", "importing", "held", "asked"):
            if now() - j["created"] >= 23 * 3600:
                return self.finish(j, "review", "ingest_timeout")
            return self.finish(j, "processing", delay=10 if state in ("held", "asked") else 3)
        if state != "done" or not result["book_id"]:
            return self.finish(
                j,
                "review" if state in ("duplicate", "unknown", "done") else "failed",
                "cwa_" + state,
            )
        book = client.get_book(result["book_id"])
        d["book_id"] = book["id"]
        if "browser_name" in d:
            d["browser_title"] = book["title"]
        if d["library_id"] not in book["library_ids"] or not book["title"] or not book["authors"]:
            return self.finish(j, "review", "check_metadata")
        catalogue_only = d.get("destinations") == []
        keep_pdf = catalogue_only and d["format"] == "pdf" and "transfer" in d
        if keep_pdf and "PDF" not in book["formats"]:
            return self.finish(j, "review", "check_original_format")
        if not keep_pdf and "EPUB" not in book["formats"]:
            return self.finish(j, "review", "conversion_required")
        if self.lib.owner_library_id is not None:
            suggestion = suggest_metadata(book, d.get("embedded_series"))
            if suggestion["changes"]:
                d["normalization"] = suggestion
        d["conversion_seconds"] = max(0, now() - d.get("submitted_at", j["created"]))
        if keep_pdf:
            output_pdf = client.download(book["id"], "PDF", self.lib.limit)
            if digest(output_pdf) != d["sha256"]:
                return self.finish(j, "review", "edition_mismatch")
        elif "edition" in d or "transfer" in d:
            try:
                original = client.download(book["id"], "EPUB", self.lib.limit)
                content, output = prepare_edition(original, {}, self.lib.limit)
                if d["format"] == "epub":
                    mismatch = reading_fingerprint(content) != d.get("reading_hash") or any(
                        output[k] != d["quality"][k]
                        for k in ("isbn", "language", "title", "author")
                    )
                else:
                    # For a conversion bind to the upload ticket and recheck the selected edition.
                    edition = d.get("edition", {})
                    mismatch = (
                        bool(edition.get("title"))
                        and normalized(output["title"]) != normalized(edition["title"])
                    ) or any(
                        edition.get(k) and output[k] and output[k] != edition[k]
                        for k in ("language", "isbn")
                    )
                    if d["format"] == "pdf":
                        try:
                            reading_fingerprint(content)
                        except InvalidBook:
                            return self.finish(j, "review", "no_readable_text")
                    d["quality"] = output
                if content != original or mismatch:
                    return self.finish(j, "review", "edition_mismatch")
                if not catalogue_only:
                    check_attachment(content, book)
                d["output_sha256"] = digest(content)
            except (Problem, InvalidBook) as exc:
                return self.finish(j, "review", exc.code)
            if not catalogue_only and (not output["toc"] or not d["quality"]["toc"]):
                return self.finish(j, "review", "check_toc")
        if d.get("normalization"):
            d["delivery_error"] = "metadata_review"
        else:
            d["delivery_ids"] = self.lib.automations(owner, j, book)
        logging.getLogger("uvicorn.error").info(
            json.dumps(
                dict(
                    event="import_ready",
                    elapsed_s=now() - j["created"],
                    conversion_s=d["conversion_seconds"],
                )
            )
        )
        self.finish(j, "ready")

    def deliver(self, j):
        owner, d = j["owner"], j["data"]
        direct = d.get("delivery_method") == "direct"
        if not direct:
            require(self.lib.mailer.enabled, "delivery_disabled")
        client = self.lib.clients[owner]
        if d["test"]:
            title = "Verificación Kindle"
            d["challenge"], content = challenge()
            fmt = "epub"
            checksum = digest(content)
        else:
            book = client.get_book(d["book_id"])
            require(self.lib.can_send(owner, book), "distribution_denied")
            require(book["last_modified"] == d["version"], "version_changed")
            if not useful_title(book["title"]):
                return self.finish(j, "review", "check_title")
            title = attachment_title(book["title"], d["book_id"])
            fmt = d["format"] if direct else "epub"
            if fmt.upper() not in book["formats"]:
                return self.finish(j, "review", "conversion_required")
            content = validate(
                client.download(book["id"], fmt.upper(), self.lib.limit), fmt, self.lib.limit
            )
            if fmt == "epub":
                try:
                    check_attachment(content, book)
                except Problem as exc:
                    return self.finish(j, "review", exc.code)
            checksum = digest(content)
            require(d.get("sha256", checksum) == checksum, "version_changed")
            payload = payload_id(content) if fmt == "epub" else checksum
            if direct:
                require(len(content) <= SEND_LIMIT, "kindle_direct_file_too_large")
            version_path = store(self.ledger.root, "versions", content, fmt)
        d.update(sha256=checksum, format=fmt)
        with self.ledger.tx() as db:
            if direct:
                account, revision, session = self.lib.kindle_direct.session(owner, db)
                require(
                    (account, revision) == (d["account"], d["direct_revision"]),
                    "kindle_direct_session_changed",
                )
            else:
                target = device(db, owner, d["device_id"], verified=not d["test"])
                require(not d["test"] or not target["verified"])
                account = target["account"]
            if d["rule"] and not direct:
                rule = db.execute(
                    "SELECT * FROM rules WHERE owner=? AND id=? AND device=? AND active=1",
                    (owner, d["rule"], target["id"]),
                ).fetchone()
                require(rule and matches(rule, d["source"], book), "rule_disabled")
            # An account normally needs just one archived copy, even with overlapping rules.
            token = f"{account}/{checksum}"
            if d["reason"] and ("mcp_credential" in d or self.lib.owner_library_id is not None):
                require(
                    not db.execute(
                        """SELECT 1 FROM jobs WHERE owner=? AND kind='send' AND id!=?
                    AND state='uncertain' AND json_extract(data,'$.account')=?
                    AND json_extract(data,'$.book_id')=?""",
                        (owner, j["id"], account, d["book_id"]),
                    ).fetchone(),
                    "delivery_unresolved",
                )
            if not d["reason"] and not d["test"]:
                if not claim(db, j, "delivery", token):
                    return
                if not claim(db, j, "delivery_payload", f"{account}/{payload}"):
                    return
            j["attempts"] += 1
            transition(db, j, "sending")
        if direct:
            result = self.lib.kindle_direct.deliver(
                session, version_path, title, " & ".join(book["authors"]), fmt
            )
            state = result.get("state")
            if state == "direct_accepted":
                d["direct_receipt"] = result["reference"]
                return self.finish(j, state)
            if state in ("no_devices", "unavailable", "too_large"):
                with self.ledger.tx() as db:
                    db.execute(
                        "DELETE FROM claims WHERE job=? AND category IN ('delivery','delivery_payload')",
                        (j["id"],),
                    )
                    transition(db, j, "failed", f"kindle_direct_{state}")
                return
            return self.finish(j, "uncertain", "kindle_direct_uncertain")
        status = self.lib.mailer.send(target["address"], d["message_id"], fmt, content, title)
        if status == "smtp_accepted":
            self.finish(j, "smtp_accepted")
        elif status == "uncertain":
            self.finish(j, "uncertain", "smtp_uncertain")
        elif status == "transient" and j["attempts"] < 4:
            self.finish(
                j,
                "queued",
                "smtp_transient",
                delay=30 * 2 ** (j["attempts"] - 1) + random.randint(1, 15),
            )
        else:
            self.finish(j, "failed", "smtp_" + status)

    def mutate(self, j):
        owner, d = j["owner"], j["data"]
        client = self.lib.clients[owner]
        if d.get("book_id"):
            book = client.get_book(d["book_id"])
            require(
                book["last_modified"] == d["version"] and book["title"] == d["title"],
                "version_changed",
            )
            if j["kind"] in ("delete", "metadata", "remove_format", "cover"):
                self.lib.require_private_book(owner, book)
            if j["kind"] == "remove_format":
                require(
                    d["format"] in book["formats"] and len(book["formats"]) > 1,
                    "format_unavailable",
                )
        if j["kind"] == "cover":
            cover = (self.ledger.root / "versions" / f"{d['staged']}.png").read_bytes()
            require(digest(cover) == d["staged"], "storage_integrity")
        if j["kind"] == "delete" and self.lib.owner_library_id is not None:
            require(d.get("kindle_deletion", {}).get("confirmed_at"), "delete_preview_required")
            with self.ledger.tx() as db:
                preview = deletion_preview(db, owner, d["book_id"])
                require(
                    all(
                        value == d["kindle_deletion"].get(field) for field, value in preview.items()
                    ),
                    "kindle_targets_changed",
                )
                transition(db, j, "mutating")
        else:
            self.finish(j, "mutating")
        if j["kind"] == "request":
            result = self.lib.catalog(owner).request(d["result_id"])
            d.update(remote=result["job_id"], request_status=result["status"])
        elif j["kind"] == "delete":
            client.delete_book(d["book_id"])
            if self.lib.owner_library_id is not None:
                try:
                    client.get_book(d["book_id"])
                except CWAError as exc:
                    if exc.code != "cwa_not_found":
                        raise Problem("cwa_delete_unconfirmed") from None
                else:
                    raise Problem("cwa_delete_unconfirmed")
                d["kindle_deletion"].update(local_deleted_at=now(), state="manual_action")
        elif j["kind"] == "metadata":
            client.update_metadata(d["book_id"], d["changes"])
        elif j["kind"] == "remove_format":
            client.remove_format(d["book_id"], d["format"])
        elif j["kind"] == "cover":
            client.update_cover(d["book_id"], cover)
        else:
            shelf = client.manage_shelves(
                d["action"], d.get("shelf_id"), d.get("book_id"), d.get("name")
            )
            if shelf:
                d["shelf_id"] = shelf.get("id") or shelf["shelf_id"]
        self.finish(j, "ready")

    def stage_cover(self, j, data):
        require(
            data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
            and data.endswith(b"IEND\xaeB\x60\x82")
            and b"IDAT" in data,
            "invalid_cover",
        )
        width, height = (int.from_bytes(data[i : i + 4], "big") for i in (16, 20))
        require(
            16 <= width <= 4096 and 16 <= height <= 4096 and width * height <= 12_000_000,
            "invalid_cover",
        )
        store(self.ledger.root, "versions", data, "png")
        checksum = digest(data)
        with self.ledger.tx() as db:
            current = job(db, j["owner"], j["id"])
            require(current["state"] == "downloading", "ticket_invalid")
            current["data"].update(staged=checksum, sha256=checksum, format="png")
            transition(db, current, "queued")

    def convert(self, j):
        owner, d = j["owner"], j["data"]
        client = self.lib.clients[owner]
        book = client.get_book(d["book_id"])
        self.lib.require_private_book(owner, book)
        if "remote" not in d:
            require(
                book["last_modified"] == d["version"] and book["title"] == d["title"],
                "version_changed",
            )
            require(
                d["source_format"] in book["formats"] and "EPUB" not in book["formats"],
                "format_unavailable",
            )
            with self.ledger.tx() as db:
                marker = f"{d['book_id']}/{d['source_format']}/{d['version']}"
                if not claim(db, j, "conversion", marker):
                    return
                transition(db, j, "submitting")
            d["remote"] = client.convert(d["book_id"], d["source_format"])
            return self.finish(j, "processing", delay=3)
        state, progress = client.conversion_status(d["remote"])
        if progress is not None:
            d["progress"] = progress
        if state == "pending" and now() - j["created"] < 7200:
            return self.finish(j, "processing", delay=5)
        if state == "failed":
            return self.finish(j, "failed", "conversion_failed")
        if state != "done" or "EPUB" not in book["formats"]:
            return self.finish(j, "review", "conversion_unconfirmed")
        try:
            raw = client.download(d["book_id"], "EPUB", self.lib.limit)
            cleaned, d["quality"] = prepare_edition(raw, {}, self.lib.limit)
            require(cleaned == raw and d["quality"]["toc"], "check_toc")
            if d["source_format"] == "PDF":
                try:
                    reading_fingerprint(raw)
                except InvalidBook:
                    return self.finish(j, "review", "no_readable_text")
            check_attachment(raw, book)
        except (InvalidBook, Problem) as exc:
            return self.finish(j, "review", exc.code)
        d.update(format="epub", sha256=digest(raw), progress=100)
        self.finish(j, "ready")
