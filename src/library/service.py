"""User-scoped operations shared by the private panel and MCP."""

import errno
import re
import secrets
from contextlib import ExitStack
from email.utils import make_msgid
from pathlib import Path
from threading import Lock

from src.providers.manager import Manager

from .book_zip import unpack_book
from .edition import prepare_edition
from .ingest import (
    EPUB_REPAIR_REVISION,
    ActiveBookContent,
    ArchiveLimitExceeded,
    InvalidBook,
    digest,
    store,
    validate,
)
from .intake import DEFAULT_IMPORT_BYTES, IntakeProblem
from .kindle import normalized
from .kindle_direct import KindleDirect
from .kindle_inventory import deletion_preview, deletion_status
from .ledger import Problem, event, existing_job, job, now, require, reserve, transition, uid
from .metadata import epub_series, suggest_metadata
from .transfers import Transfers


def device(db, owner, ident, verified=True):
    d = db.execute(
        "SELECT * FROM devices WHERE id=? AND owner=? AND enabled=1", (ident, owner)
    ).fetchone()
    require(d and (not verified or d["verified"]), "device_not_verified")
    return d


def public(j):
    data = j["data"]
    allowed = {
        "book_id",
        "archive_sha256",
        "library_id",
        "device_id",
        "sha256",
        "format",
        "duplicate_of",
        "request_status",
        "receipt",
        "repaired",
        "repairs",
        "recovery_of",
        "recovery_job_id",
        "delivery_ids",
        "provider",
        "quality",
        "delivery_error",
        "delivery_method",
        "version",
        "progress",
        "correlation_id",
        "error_phase",
        "diagnostic",
        "shelf_id",
        "rule_id",
        "kindle_deletion",
        "normalization",
        "no_change",
    }
    return dict(
        job_id=j["id"],
        kind=j["kind"],
        state=j["state"],
        error=j["error"],
        created=j["created"],
        attempts=j["attempts"],
        **{k: v for k, v in data.items() if k in allowed},
    )


KINDLE_DELETE_NOTICE = (
    "Eliminar un documento de la biblioteca de Amazon afecta a los dispositivos de la cuenta "
    "y puede hacerte perder el progreso, las notas y los subrayados. La propagación requiere "
    "identificar la copia exacta. La eliminación permanente de una compra exige una confirmación "
    "específica por la posible pérdida de acceso."
)


def quarantined_epub(j):
    data = j["data"]
    filename = data.get("browser_name") or data.get("transfer", {}).get("name", "")
    fmt = data.get("format") or Path(filename).suffix.lower()[1:]
    return (
        j["kind"] == "import"
        and j["state"] == "quarantined"
        and data.get("source") == "upload"
        and not data.get("remote")
        and not data.get("recovery_of")
        and fmt == "epub"
        and re.fullmatch(r"[a-f0-9]{64}", data.get("sha256", "")) is not None
    )


def claim(db, j, category, token):
    db.execute(
        "INSERT OR IGNORE INTO claims VALUES(?,?,?,?)", (j["owner"], category, token, j["id"])
    )
    owner = db.execute(
        "SELECT job FROM claims WHERE owner=? AND category=? AND token=?",
        (j["owner"], category, token),
    ).fetchone()[0]
    if owner != j["id"]:
        j["data"]["duplicate_of"] = owner
        transition(db, j, "cancelled", "duplicate")
        return False
    return True


class Library:
    def __init__(
        self,
        ledger,
        clients,
        catalogs,
        mailer,
        url,
        limit=DEFAULT_IMPORT_BYTES,
        *,
        owner_library_id=None,
        provider_key="",
        contact="",
        transport=None,
        attachment_hosts=None,
        attachment_policy=None,
        attachment_transport=None,
        kindle_direct_enabled=False,
        kindle_direct_seed="",
    ):
        self.manager = Manager(ledger, limit, provider_key, contact, transport)
        self.shared = {}
        self.ledger, self.clients, self.catalogs = ledger, clients, catalogs
        self.mailer, self.url, self.limit = mailer, url.rstrip("/"), limit
        self.owner_library_id = owner_library_id
        self.kindle_direct = KindleDirect(
            ledger,
            provider_key,
            enabled=kindle_direct_enabled and owner_library_id is not None,
            seed=kindle_direct_seed,
        )
        self.admission = Lock()
        self.grants = {}
        self.provider_admins = set()
        default = (
            ledger.default_attachment_policy
            if attachment_hosts is None
            else ("allowlist" if attachment_hosts else "disabled")
        )
        self.transfers = Transfers(
            self, attachment_hosts or (), attachment_policy or default, attachment_transport
        )

    def can_send(self, owner, book):
        own = {
            x["id"]
            for x in self.clients[owner].libraries()
            if x["kind"] == "own" and x["is_private"]
        }
        shared = () if self.owner_library_id is not None else self.shared.get(owner, ())
        return bool((own | set(shared)) & set(book["library_ids"]))

    def catalog(self, owner):
        require(owner in self.catalogs, "provider_disabled")
        self.manager.ledger = self.manager.registry.ledger = self.ledger
        cat = self.catalogs[owner]
        cat.manager, cat.owner = self.manager, owner
        return cat

    def set_provider_enabled(self, owner, key, name, enabled):
        require(owner in self.provider_admins)
        catalog = self.catalog(owner)
        registry = self.manager.registry
        params = dict(provider=name, enabled=enabled)
        with self.ledger.tx() as db:
            j, fresh = reserve(db, owner, "provider_change", key, params, "ready")
            if fresh:
                configured = registry.settings(catalog._sources).get(name)
                require(configured, "not_found")
                cfg, revision, _ = configured
                if cfg.enabled != enabled:
                    registry.save(
                        owner,
                        cfg.model_copy(update={"enabled": enabled}),
                        catalog._sources,
                        previous=revision,
                    )
        if fresh:
            self.manager.clear(name)
        return public(j) | {"enabled": enabled}

    def default_delivery(self, owner, library):
        """Use the reader's rules or one unambiguous Amazon account, never all devices."""
        if not self.mailer.enabled:
            return []
        with self.ledger.tx() as db:
            if db.execute(
                """SELECT 1 FROM rules r JOIN devices d ON d.id=r.device
                WHERE r.owner=? AND d.owner=? AND r.library=? AND r.active=1
                AND d.enabled=1 AND d.verified IS NOT NULL""",
                (owner, owner, library),
            ).fetchone():
                return None
            rows = db.execute(
                """SELECT id,account FROM devices WHERE owner=? AND enabled=1
                AND verified IS NOT NULL ORDER BY verified DESC,id""",
                (owner,),
            ).fetchall()
            return [rows[0]["id"]] if len({d["account"] for d in rows}) == 1 else []

    def devices(self, owner):
        with self.ledger.tx() as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT d.id,d.label,a.label AS account_label,
                d.enabled,d.verified FROM devices d JOIN accounts a ON a.id=d.account
                WHERE d.owner=? AND a.owner=? ORDER BY d.label""",
                    (owner, owner),
                )
            ]

    def configure(self, owner, action, form):
        ident = uid()
        with self.ledger.tx() as db:
            if action in ("account", "device"):
                label = form["label"].strip()
                require(0 < len(label) <= 60 and label.isprintable(), "invalid_label")
                if action == "account":
                    if self.owner_library_id is not None:
                        require(
                            not db.execute(
                                "SELECT 1 FROM accounts WHERE owner=?", (owner,)
                            ).fetchone(),
                            "kindle_account_exists",
                        )
                    db.execute("INSERT INTO accounts VALUES(?,?,?)", (ident, owner, label))
                else:
                    account = form["account"]
                    require(
                        db.execute(
                            "SELECT 1 FROM accounts WHERE id=? AND owner=?", (account, owner)
                        ).fetchone()
                    )
                    address = form["address"].strip().lower()
                    require(
                        re.fullmatch(r"[a-z0-9][a-z0-9._+-]{0,62}@kindle\.com", address),
                        "invalid_address",
                    )
                    db.execute(
                        "INSERT INTO devices(id,owner,account,label,address) VALUES(?,?,?,?,?)",
                        (ident, owner, account, label, address),
                    )
            elif action == "toggle_device":
                ident = form["id"]
                require(
                    db.execute(
                        "UPDATE devices SET enabled=1-enabled,verified=NULL WHERE owner=? AND id=?",
                        (owner, ident),
                    ).rowcount
                )
                db.execute("UPDATE rules SET active=0 WHERE owner=? AND device=?", (owner, ident))
            elif action == "rule":
                target = form["device_id"]
                device(db, owner, target)
                lang = form.get("language", "").strip().lower()
                require(not lang or re.fullmatch("[a-z]{3}", lang), "invalid_language")
                source = form.get("source", "")
                require(source in ("", "upload", "folder"))
                library = int(form["library_id"])
                shelf = int(form.get("shelf") or 0)
                priority = int(form.get("priority") or 100)
                require(0 <= priority <= 999 and shelf >= 0 and library > 0)
                db.execute(
                    "INSERT INTO rules VALUES(?,?,?,?,?,?,?,?,0)",
                    (ident, owner, target, library, lang, source, shelf, priority),
                )
            elif action == "toggle_rule":
                ident = form["id"]
                rule = db.execute(
                    "SELECT * FROM rules WHERE owner=? AND id=?", (owner, ident)
                ).fetchone()
                require(rule)
                if not rule["active"]:
                    device(db, owner, rule["device"])
                db.execute("UPDATE rules SET active=1-active WHERE id=?", (ident,))
            elif action == "set_rule":
                ident = form["id"]
                rule = db.execute(
                    "SELECT device FROM rules WHERE owner=? AND id=?", (owner, ident)
                ).fetchone()
                require(rule, "not_found")
                if form["active"]:
                    device(db, owner, rule["device"])
                db.execute(
                    "UPDATE rules SET active=? WHERE owner=? AND id=?",
                    (int(form["active"]), owner, ident),
                )
            else:
                raise Problem("invalid_action")
            event(db, owner, ident, action)
        return ident

    def status(self, owner, ident):
        with self.ledger.tx() as db:
            j = job(db, owner, ident)
            if j["state"] in ("awaiting_upload", "approval") and now() - j["created"] >= 900:
                transition(db, j, "cancelled", "expired")
            if outcome := j["data"].get("kindle_deletion"):
                j["data"]["kindle_deletion"] = deletion_status(
                    db, owner, outcome, j["data"]["book_id"]
                )
        result = public(j)
        if j["state"] == "awaiting_upload":
            result.update(
                upload_url=f"{self.url}/control?ticket={ident}", expires=j["created"] + 900
            )
        if j["kind"] == "request" and "remote" in j["data"]:
            result["request_status"] = self.catalog(owner).status(j["data"]["remote"])["status"]
        return result

    def require_upload(self, owner, library_id):
        require(
            any(
                lib["id"] == library_id and lib["can_upload"]
                for lib in self.clients[owner].libraries()
            )
        )

    def metadata_preview(self, owner, book, *, read_epub=False):
        embedded = None
        if read_epub and not book.get("series") and "EPUB" in book["formats"]:
            raw = self.clients[owner].download(book["id"], "EPUB", self.limit)
            try:
                embedded = epub_series(validate(raw, "epub", self.limit))
            except InvalidBook as exc:
                raise Problem(exc.code) from None
        return {
            "book": book,
            "version": book["last_modified"],
            **suggest_metadata(book, embedded),
        }

    def metadata_update(self, owner, key, params, *, approval=False, correlation_id=None):
        require(params["changes"], "invalid_input")
        return self.propose(
            owner, key, "metadata", params, approval=approval, correlation_id=correlation_id
        )

    def start_import(
        self,
        owner,
        key,
        library_id,
        result_id=None,
        *,
        destinations=None,
        wish=None,
        notice=None,
        browser_name=None,
    ):
        self.require_upload(owner, library_id)
        params = {"library_id": library_id}
        kind, state = "import", "awaiting_upload"
        if result_id:
            self.catalog(owner)
            params["result_id"] = result_id
            kind = "request" if result_id.startswith("shelfmark:") else "import"
            state = "queued"
        if destinations is not None:
            require(result_id and kind == "import" and len(destinations) <= 20)
            params["destinations"] = sorted(set(destinations))
        if notice:
            params["notice"] = notice
        if wish:
            params["wish"] = wish
        with self.ledger.tx() as db:
            if wish:
                require(
                    db.execute(
                        "SELECT id FROM wishes WHERE owner=? AND id=? AND state='checking'",
                        (owner, wish),
                    ).fetchone()
                )
            for ident in params.get("destinations", []):
                require(self.mailer.enabled, "delivery_disabled")
                device(db, owner, ident)
            data = params | {"browser_name": browser_name} if browser_name else None
            j, fresh = reserve(db, owner, kind, key, params, state, data)
            if fresh and notice:
                require(result_id and kind == "import")
                require(
                    db.execute(
                        """UPDATE wishes SET state='ordered',job=?
                    WHERE owner=? AND id=? AND state='available'
                    AND json_extract(notice,'$.result_id')=? AND json_extract(criteria,'$.library')=?""",
                        (j["id"], owner, notice, result_id, library_id),
                    ).rowcount,
                    "not_found",
                )
            if fresh and result_id and kind == "import":
                name = result_id.partition(":")[0]
                source = self.catalog(owner)._source(result_id)
                cfg, revision, _ = self.manager.registry.settings(self.catalog(owner)._sources)[
                    name
                ]
                require(cfg.acquire, "provider_disabled")
                j["data"].update(
                    provider=name,
                    revision=revision,
                    provenance=dict(adapter=cfg.kind, rights=cfg.license, selected_at=now()),
                )
                if name != "folder":
                    j["data"]["edition"] = source.resolve(result_id)

                if claim(db, j, "offer", f"{library_id}/{result_id}"):
                    transition(db, j, state)
            if wish:
                db.execute(
                    "UPDATE wishes SET state='ordered',job=? WHERE owner=? AND id=?",
                    (j["id"], owner, wish),
                )
        return self.status(owner, j["id"])

    def receive(self, owner, ident, filename, data, *, folder=False, agent=False):
        with self.ledger.tx() as db:
            j = job(db, owner, ident)
            require(j["kind"] == "import")
            if folder:
                require(j["state"] in ("queued", "downloading") and "result_id" in j["data"])
            elif agent:
                transfer = j["data"].get("transfer", {})
                require(
                    (j["state"] == "downloading" and transfer.get("mode") == "quarantine")
                    or (
                        (j["state"], transfer.get("mode"))
                        in {("awaiting_file", "binary"), ("downloading", "reference")}
                        and now() - j["created"] < 900
                    ),
                    "ticket_invalid",
                )
                if transfer.get("size") not in (None, len(data)):
                    raise IntakeProblem(
                        "file_size_mismatch",
                        declared_bytes=transfer["size"],
                        received_bytes=len(data),
                        limit_bytes=self.limit,
                    )
                require(transfer.get("sha256") in (None, digest(data)), "checksum_mismatch")
            else:
                require(
                    j["state"] == "awaiting_upload" and now() - j["created"] < 900, "ticket_invalid"
                )
            transition(db, j, "receiving")
        fmt = Path(filename).suffix.lower()[1:]
        input_size = len(data)
        meta = j["data"]
        meta.update(
            source=meta.get("provider", "folder") if folder else "upload",
            sha256=digest(data),
            format=fmt,
        )
        try:
            with self.admission, ExitStack() as resources:
                if agent and fmt == "zip":
                    try:
                        fmt, data = resources.enter_context(
                            unpack_book(data, self.limit, self.ledger.root)
                        )
                    except IntakeProblem as exc:
                        meta.update(diagnostic=exc.diagnostic, error_phase="admission")
                        with self.ledger.tx() as db:
                            transition(db, j, "failed", exc.code)
                        return public(j)
                    meta.update(archive_sha256=meta["sha256"], sha256=digest(data), format=fmt)
                return self._admit_received(j, fmt, data, agent)
        except OSError as exc:
            if agent and exc.errno in (errno.ENOSPC, errno.EDQUOT):
                problem = IntakeProblem(
                    "storage_quota_exceeded",
                    retryable=True,
                    component="books_hub_storage",
                    received_bytes=input_size,
                    limit_bytes=self.limit,
                )
                meta.update(diagnostic=problem.diagnostic, error_phase="admission")
                with self.ledger.tx() as db:
                    state = "failed" if "recovery_of" in meta else "awaiting_file"
                    transition(db, j, state, problem.code)
                return public(j)
            with self.ledger.tx() as db:
                transition(db, j, "failed", "storage_failure")
            raise Problem("storage_failure") from None

    def _admit_received(self, j, fmt, data, agent):
        meta = j["data"]
        try:
            repairs = []
            if agent and fmt == "epub":
                cleaned, meta["quality"] = prepare_edition(data, {}, self.limit)
                meta["edition"] = {"format": fmt}
            elif "edition" in meta and fmt == "epub":
                require(fmt == meta["edition"]["format"], "invalid_document")
                cleaned, meta["quality"] = prepare_edition(data, meta["edition"], self.limit)
            else:
                if "edition" in meta:
                    require(fmt == meta["edition"]["format"], "invalid_document")
                cleaned = validate(data, fmt, self.limit, repairs=repairs)
            repairs = meta.get("quality", {}).get("repairs", repairs)
            if repairs:
                meta["repairs"] = repairs
        except InvalidBook as exc:
            store(self.ledger.root, "quarantine", data, "blocked")
            with self.ledger.tx() as db:
                error = "invalid_document"
                if agent:
                    meta["error_phase"] = "admission"
                    if isinstance(exc, ArchiveLimitExceeded):
                        error = "decompression_limit_exceeded"
                    elif isinstance(exc, ActiveBookContent):
                        error = "active_epub_content"
                    elif fmt == "epub":
                        error = "invalid_epub"
                    if error != "invalid_document":
                        meta["diagnostic"] = IntakeProblem(
                            error,
                            component="books_hub_admission",
                            received_bytes=len(data),
                            limit_bytes=self.limit,
                        ).diagnostic
                transition(db, j, "quarantined", error)
            return public(j)
        store(self.ledger.root, "originals", data, fmt)
        store(self.ledger.root, "staging", cleaned, fmt)
        if self.owner_library_id is not None and fmt == "epub":
            meta["embedded_series"] = epub_series(cleaned)
        staged = meta["sha256"] if cleaned is data else digest(cleaned)
        meta.update(
            staged=staged,
            repaired=meta.get("quality", {}).get("repaired", staged != meta["sha256"]),
        )
        with self.ledger.tx() as db:
            quality = meta.get("quality", {})
            if {"language_mismatch", "isbn_mismatch"}.intersection(quality.get("warnings", [])) or (
                "wish" in meta
                and quality
                and not meta["edition"].get("isbn")
                and normalized(meta["edition"]["title"]) != normalized(quality["title"])
            ):
                transition(db, j, "review", "edition_mismatch")
            elif claim(db, j, "import", f"{meta['library_id']}/{meta['sha256']}"):
                transition(
                    db,
                    j,
                    "review" if meta.get("review_requested") else "queued",
                    "review_requested" if meta.get("review_requested") else None,
                )
        return public(j)

    def send(
        self,
        owner,
        key,
        book_id,
        device_id=None,
        *,
        test=False,
        reason="",
        rule=None,
        version=None,
        source=None,
        expected_hash=None,
        delivery_method="smtp",
        format="epub",
    ):
        require(delivery_method in ("smtp", "direct"))
        direct = delivery_method == "direct"
        if direct:
            require(self.owner_library_id is not None and not test and not device_id)
            require(format in ("epub", "pdf"), "unsupported_format")
        else:
            require(self.mailer.enabled, "delivery_disabled")
            require(format == "epub" and device_id, "device_required")
        if test:
            book_id = None
            book = {"last_modified": None}
        else:
            book = self.clients[owner].get_book(book_id)
            require(self.can_send(owner, book), "distribution_denied")
            require(format.upper() in book["formats"], "conversion_required")
        params = dict(book_id=book_id, device_id=device_id, test=test, reason=reason, rule=rule)
        if direct:
            params.update(delivery_method=delivery_method, format=format)
        with self.ledger.tx() as db:
            if direct:
                account, revision, _ = self.kindle_direct.session(owner, db)
            else:
                target = device(db, owner, device_id, verified=not test)
                account = target["account"]
            if test:
                require(not target["verified"])
                require(
                    not db.execute(
                        """SELECT 1 FROM jobs WHERE owner=? AND kind='send' AND idem!=?
                   AND json_extract(data,'$.device_id')=? AND json_extract(data,'$.test')=1
                   AND created>?""",
                        (owner, key, device_id, now() - 300),
                    ).fetchone(),
                    "probe_rate_limit",
                )
            data = dict(
                params,
                account=account,
                source=source,
                version=version or book["last_modified"],
            )
            if direct:
                data["direct_revision"] = revision
            else:
                data["message_id"] = make_msgid(domain=self.mailer.sender.split("@")[-1])
            if expected_hash:
                data["sha256"] = expected_hash
            j, _ = reserve(db, owner, "send", key, params, "queued", data)
        return public(j)

    def resend(self, owner, key, previous, reason):
        require(
            previous["kind"] == "send"
            and previous["state"] == "smtp_accepted"
            and not previous["data"]["test"],
            "resend_denied",
        )
        require(4 <= len(reason.strip()) <= 200, "reason_required")
        data = previous["data"]
        if self.owner_library_id is not None:
            require(data.get("sha256"), "delivery_version_unverified")
        return self.send(
            owner,
            key,
            data["book_id"],
            data["device_id"],
            reason=reason.strip(),
            expected_hash=data.get("sha256"),
        )

    def propose(self, owner, key, kind, params, *, approval=True, correlation_id=None):
        require(kind in ("delete", "metadata", "shelf", "convert", "remove_format"))
        with self.ledger.tx() as db:
            if previous := existing_job(db, owner, kind, key, params):
                return public(previous)
        data = dict(params, correlation_id=correlation_id or uid())
        if params.get("book_id"):
            book = self.clients[owner].get_book(params["book_id"])
            if self.owner_library_id is not None:
                status = self.clients[owner].owner_preflight()
                require(status["private_library"] and status["non_admin"], "cwa_owner_binding")
                role = {
                    "metadata": "edit",
                    "convert": "edit",
                    "delete": "delete_books",
                    "remove_format": "delete_books",
                }.get(kind)
                if role:
                    require(status["roles"][role], f"cwa_role_{role}_required")
            if "expected_version" in params:
                require(params["expected_version"] == book["last_modified"], "version_changed")
            if kind in {"metadata", "delete", "convert", "remove_format"} and not approval:
                self.require_private_book(owner, book)
            data.update(title=book["title"], version=book["last_modified"])
            if kind == "delete":
                if self.owner_library_id is not None:
                    require(book["last_modified"], "cwa_version_required")
                data["library_ids"] = book["library_ids"]
        with self.ledger.tx() as db:
            if kind == "delete" and self.owner_library_id is not None:
                require(approval, "approval_required")
                preview = deletion_preview(db, owner, params["book_id"])
                data["kindle_deletion"] = {
                    "marketplace": "amazon.es",
                    **preview,
                    "state": "preview" if preview["targets"] else "identity_unverified",
                    "notice": KINDLE_DELETE_NOTICE,
                }
            state = "approval" if approval else "queued"
            if kind == "metadata" and not approval:
                current = book | {"publisher": next(iter(book.get("publishers", ())), None)}
                if all(
                    field != "description" and value == current.get(field)
                    for field, value in params["changes"].items()
                ):
                    state = "ready"
                    data["no_change"] = True
            j, _ = reserve(db, owner, kind, key, params, state, data)
        return public(j)

    def require_private_book(self, owner, book):
        private_ids = {
            entry["id"]
            for entry in self.clients[owner].libraries()
            if entry["kind"] == "own" and entry["is_private"]
        }
        require(book["library_ids"] and set(book["library_ids"]) <= private_ids, "private_only")

    def decide(self, owner, ident, action, reason="", *, auto_library=None, confirm_kindle=False):
        if auto_library is not None:
            require(action == "confirm" and self.mailer.enabled, "delivery_disabled")
            require(
                any(
                    lib["id"] == auto_library
                    and lib["kind"] == "own"
                    and lib["is_private"]
                    and lib["can_upload"]
                    for lib in self.clients[owner].libraries()
                ),
                "distribution_denied",
            )
        with self.ledger.tx() as db:
            j = job(db, owner, ident)
            data, state = j["data"], j["state"]
            if action == "revalidate_import":
                require(quarantined_epub(j), "quarantine_not_recoverable")
                params = {"library_id": data["library_id"], "recovery_of": ident}
                result, fresh = reserve(
                    db,
                    owner,
                    "import",
                    f"quarantine/v{EPUB_REPAIR_REVISION}/{ident}",
                    params,
                    "queued",
                    dict(
                        params,
                        transfer={"mode": "quarantine", "sha256": data["sha256"]},
                        destinations=[],
                    ),
                )
                if fresh:
                    data["recovery_job_id"] = result["id"]
                    transition(db, j, state, j["error"])
                return public(result)
            if action == "confirm":
                require(state == "smtp_accepted" and not data.get("receipt"))
                d = device(db, owner, data["device_id"], False)
                require(auto_library is None or data["test"])
                if data["test"]:
                    require(
                        now() - j["changed"] < 86400
                        and secrets.compare_digest(
                            data["challenge"], digest(reason.strip().upper().encode())
                        ),
                        "invalid_code",
                    )
                    require(
                        not db.execute(
                            "SELECT 1 FROM audit WHERE object=? AND event='toggle_device' AND at>=?",
                            (d["id"], j["created"]),
                        ).fetchone()
                    )
                    db.execute("UPDATE devices SET verified=? WHERE id=?", (now(), d["id"]))
                    if auto_library is not None:
                        # The proof and opt-in are one transaction. Never replace a
                        # custom policy for this account or reuse an earlier proof.
                        require(
                            not db.execute(
                                """SELECT 1 FROM rules r JOIN devices d ON r.device=d.id
                               WHERE r.owner=? AND d.account=? AND r.library=?""",
                                (owner, d["account"], auto_library),
                            ).fetchone(),
                            "existing_rule",
                        )
                        rule_id = uid()
                        db.execute(
                            "INSERT INTO rules VALUES(?,?,?,?, '', '', 0, 100, 1)",
                            (rule_id, owner, d["id"], auto_library),
                        )
                        event(db, owner, rule_id, "auto_delivery_enabled")
                data["receipt"] = now()
                transition(db, j, state)
                event(db, owner, ident, "receipt_confirmed")
            elif action == "approve":
                require(state == "approval" and now() - j["created"] < 900)
                if j["kind"] == "delete" and self.owner_library_id is not None:
                    require(data.get("kindle_deletion"), "delete_preview_required")
                    require(confirm_kindle is True, "kindle_delete_confirmation_required")
                    data["kindle_deletion"]["confirmed_at"] = now()
                transition(db, j, "queued")
            elif action == "continue_import":
                require(
                    j["kind"] == "import"
                    and state == "review"
                    and j["error"] == "review_requested"
                    and "remote" not in data
                )
                transition(db, j, "queued")
            elif action == "cancel":
                require(
                    state
                    in (
                        "approval",
                        "awaiting_upload",
                        "awaiting_file",
                        "failed",
                        "review",
                        "queued",
                        "downloading",
                    )
                )
                if (
                    j["kind"] == "import"
                    and "remote" not in data
                    and state in ("queued", "failed", "downloading", "review")
                ):
                    db.execute(
                        "DELETE FROM claims WHERE job=? AND category IN ('import','epub_payload','offer')",
                        (ident,),
                    )
                transition(db, j, "cancelled")
            elif action == "reconcile":
                require(state == "uncertain" and 4 <= len(reason.strip()) <= 200, "reason_required")
                data["resolution"] = reason.strip()
                transition(db, j, "reconciled")
            elif action == "retry":
                require(j["kind"] == "send" and state in ("failed", "uncertain"))
                if self.owner_library_id is not None:
                    require(state == "failed" and j["error"] == "smtp_transient", "retry_not_safe")
                require(4 <= len(reason.strip()) <= 200, "reason_required")
                data.setdefault("reconciliations", []).append(
                    {"at": now(), "reason": reason, "from": state}
                )
                j["attempts"] = 0
                transition(db, j, "queued")
            else:
                raise Problem("invalid_action")
        return public(j)

    def automations(self, owner, j, book):
        data = j["data"]
        grant = self.grants.get(data.get("mcp_credential", {}).get("id"))
        if "mcp_credential" in data and (grant is None or "kindle:send" not in grant.permissions):
            return []
        if data.get("destinations") == []:
            return []
        if (
            not self.mailer.enabled
            or not self.can_send(owner, book)
            or "EPUB" not in book["formats"]
        ):
            if data.get("destinations"):
                data["delivery_error"] = "distribution_denied"
            return []
        if "destinations" in data:
            sent = {}
            for ident in data["destinations"]:
                try:
                    with self.ledger.tx() as db:
                        account = device(db, owner, ident)["account"]
                    if account not in sent:
                        sent[account] = self.send(
                            owner,
                            f"selected/{j['id']}/{ident}",
                            book["id"],
                            ident,
                            source=data["source"],
                            version=book["last_modified"],
                            expected_hash=data.get("output_sha256"),
                        )["job_id"]
                except Problem as exc:
                    data["delivery_error"] = exc.code
            return list(sent.values())
        with self.ledger.tx() as db:
            rules = db.execute(
                """SELECT r.*,d.account FROM rules r JOIN devices d ON d.id=r.device
              WHERE r.active=1 AND r.owner=? AND d.owner=? AND d.verified IS NOT NULL AND d.enabled=1
              AND r.library=?
              ORDER BY r.priority,r.id""",
                (owner, owner, data["library_id"]),
            ).fetchall()
        sent = {}
        for rule in rules:
            if grant and grant.devices is not None and rule["device"] not in grant.devices:
                continue
            if rule["account"] in sent or not matches(rule, data["source"], book):
                continue
            key = f"auto/{j['id']}/{rule['id']}"
            result = self.send(
                owner,
                key,
                book["id"],
                rule["device"],
                rule=rule["id"],
                expected_hash=data.get("output_sha256"),
                source=data["source"],
                version=book["last_modified"],
            )
            sent[rule["account"]] = result["job_id"]
        return list(sent.values())


def matches(rule, source, book):
    return (
        rule["library"] in book["library_ids"]
        and (not rule["language"] or rule["language"] in book["languages"])
        and (not rule["source"] or rule["source"] == source)
        and (not rule["shelf"] or rule["shelf"] in book["shelf_ids"])
    )
