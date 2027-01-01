import json
import logging
import random
import threading
import time

from src.providers import ProviderError

from .cwa import CWAError
from .edition import prepare_edition, reading_fingerprint
from .ingest import InvalidBook, digest, store, validate
from .kindle import check_attachment, normalized, payload_id, useful_title
from .ledger import Problem, job, now, require, transition
from .mail import attachment_title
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
        with self.ledger.tx() as db:
            db.execute(
                "UPDATE jobs SET state='cancelled',error='expired' WHERE state IN ('approval','awaiting_upload') AND created<=?",
                (now() - 900,),
            )
            row = db.execute(
                """SELECT owner,id FROM jobs WHERE state IN ('queued','processing')
               AND due<=? AND (?='all' OR ?=CASE WHEN kind='import'
                AND json_extract(data,'$.result_id') IS NOT NULL AND json_extract(data,'$.staged') IS NULL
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
            transition(db, j, "downloading" if folder else "processing")
        owner = j["owner"]
        try:
            require(owner in self.lib.clients, "identity_disabled")
            if folder:
                self.check_provider(j)
                filename, data = self.lib.catalog(owner).acquire(j["data"]["result_id"])
                self.check_provider(j)
                self.lib.receive(owner, j["id"], filename, data, folder=True)
            elif j["kind"] == "import":
                self.ingest(j)
            elif j["kind"] == "send":
                self.deliver(j)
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
                    ambiguous = current["state"] in ("sending", "submitting", "mutating")
                    if isinstance(exc, CWAError) and exc.status in (400, 401, 403, 404, 413, 429):
                        ambiguous = False
                    if isinstance(exc, ProviderError) and exc.code != "provider_uncertain":
                        ambiguous = False
                    if not expected:
                        logging.error("job_failure id=%s type=%s", j["id"], type(exc).__name__)
                    if (
                        current["state"] == "processing"
                        and "remote" in current["data"]
                        and now() - current["created"] < 86400
                        and isinstance(exc, CWAError)
                        and exc.status >= 500
                    ):
                        transition(db, current, "processing", error, delay=30)
                    else:
                        transition(db, current, "uncertain" if ambiguous else "failed", error)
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
            raw = path.read_bytes()
            require(digest(raw) == d["staged"], "storage_integrity")
            if d["format"] == "epub":
                if "edition" in d:
                    d["reading_hash"] = reading_fingerprint(raw)
                d["payload"] = payload_id(raw)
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
        if d["library_id"] not in book["library_ids"] or not book["title"] or not book["authors"]:
            return self.finish(j, "review", "check_metadata")
        if "EPUB" not in book["formats"]:
            return self.finish(j, "review", "conversion_required")
        d["conversion_seconds"] = max(0, now() - d.get("submitted_at", j["created"]))
        if "edition" in d:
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
                    edition = d["edition"]
                    mismatch = normalized(output["title"]) != normalized(edition["title"]) or any(
                        edition.get(k) and output[k] and output[k] != edition[k]
                        for k in ("language", "isbn")
                    )
                    d["quality"] = output
                if content != original or mismatch:
                    return self.finish(j, "review", "edition_mismatch")
                check_attachment(content, book)
                d["output_sha256"] = digest(content)
            except (Problem, InvalidBook) as exc:
                return self.finish(j, "review", exc.code)
            if not output["toc"] or not d["quality"]["toc"]:
                return self.finish(j, "review", "check_toc")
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
            if "EPUB" not in book["formats"]:
                return self.finish(j, "review", "conversion_required")
            fmt = "epub"
            content = validate(
                client.download(book["id"], "EPUB", self.lib.limit), fmt, self.lib.limit
            )
            try:
                check_attachment(content, book)
            except Problem as exc:
                return self.finish(j, "review", exc.code)
            checksum = digest(content)
            require(d.get("sha256", checksum) == checksum, "version_changed")
            payload = payload_id(content)
            store(self.ledger.root, "versions", content, fmt)
        d.update(sha256=checksum, format=fmt)
        with self.ledger.tx() as db:
            target = device(db, owner, d["device_id"], verified=not d["test"])
            require(not d["test"] or not target["verified"])
            if d["rule"]:
                rule = db.execute(
                    "SELECT * FROM rules WHERE owner=? AND id=? AND device=? AND active=1",
                    (owner, d["rule"], target["id"]),
                ).fetchone()
                require(rule and matches(rule, d["source"], book), "rule_disabled")
            # An account normally needs just one archived copy, even with overlapping rules.
            token = f"{target['account']}/{checksum}"
            if not d["reason"] and not d["test"]:
                if not claim(db, j, "delivery", token):
                    return
                if not claim(db, j, "delivery_payload", f"{target['account']}/{payload}"):
                    return
            j["attempts"] += 1
            transition(db, j, "sending")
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
            if j["kind"] in ("delete", "metadata"):
                own = {
                    x["id"] for x in client.libraries() if x["kind"] == "own" and x["is_private"]
                }
                require(book["library_ids"] and set(book["library_ids"]) <= own, "private_only")
        self.finish(j, "mutating")
        if j["kind"] == "request":
            result = self.lib.catalog(owner).request(d["result_id"])
            d.update(remote=result["job_id"], request_status=result["status"])
        elif j["kind"] == "delete":
            client.delete_book(d["book_id"])
        elif j["kind"] == "metadata":
            client.update_metadata(d["book_id"], d["changes"])
        else:
            client.manage_shelves(d["action"], d.get("shelf_id"), d.get("book_id"), d.get("name"))
        self.finish(j, "ready")
