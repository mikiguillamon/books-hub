"""User-scoped operations shared by the private panel and MCP."""

import re
import secrets
from email.utils import make_msgid
from pathlib import Path

from .ingest import InvalidBook, digest, store, validate
from .ledger import Problem, event, job, now, require, reserve, transition, uid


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
        "library_id",
        "device_id",
        "sha256",
        "format",
        "duplicate_of",
        "request_status",
        "receipt",
        "repaired",
        "delivery_ids",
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
    def __init__(self, ledger, clients, catalogs, mailer, url, limit=30_000_000):
        self.shared = {}
        self.ledger, self.clients, self.catalogs = ledger, clients, catalogs
        self.mailer, self.url, self.limit = mailer, url.rstrip("/"), limit

    def can_send(self, owner, book):
        own = {
            x["id"]
            for x in self.clients[owner].libraries()
            if x["kind"] == "own" and x["is_private"]
        }
        return bool((own | set(self.shared.get(owner, ()))) & set(book["library_ids"]))

    def catalog(self, owner):
        require(owner in self.catalogs, "provider_disabled")
        return self.catalogs[owner]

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
                if form.get("include_pdf") == "1":
                    db.execute("INSERT INTO pdf_rules VALUES(?)", (ident,))
            elif action == "toggle_rule":
                ident = form["id"]
                rule = db.execute(
                    "SELECT * FROM rules WHERE owner=? AND id=?", (owner, ident)
                ).fetchone()
                require(rule)
                if not rule["active"]:
                    device(db, owner, rule["device"])
                db.execute("UPDATE rules SET active=1-active WHERE id=?", (ident,))
            else:
                raise Problem("invalid_action")
            event(db, owner, ident, action)
        return ident

    def status(self, owner, ident):
        with self.ledger.tx() as db:
            j = job(db, owner, ident)
            if j["state"] in ("awaiting_upload", "approval") and now() - j["created"] >= 900:
                transition(db, j, "cancelled", "expired")
        result = public(j)
        if j["state"] == "awaiting_upload":
            result.update(
                upload_url=f"{self.url}/control?ticket={ident}", expires=j["created"] + 900
            )
        if j["kind"] == "request" and "remote" in j["data"]:
            result["request_status"] = self.catalog(owner).status(j["data"]["remote"])["status"]
        return result

    def start_import(self, owner, key, library_id, result_id=None):
        require(
            any(
                lib["id"] == library_id and lib["can_upload"]
                for lib in self.clients[owner].libraries()
            )
        )
        params = {"library_id": library_id}
        kind, state = "import", "awaiting_upload"
        if result_id:
            self.catalog(owner)
            params["result_id"] = result_id
            kind = "request" if result_id.startswith("shelfmark:") else "import"
            state = "queued"
        with self.ledger.tx() as db:
            j, _ = reserve(db, owner, kind, key, params, state)
        return self.status(owner, j["id"])

    def receive(self, owner, ident, filename, data, *, folder=False):
        with self.ledger.tx() as db:
            j = job(db, owner, ident)
            require(j["kind"] == "import")
            if folder:
                require(j["state"] == "queued" and "result_id" in j["data"])
            else:
                require(
                    j["state"] == "awaiting_upload" and now() - j["created"] < 900, "ticket_invalid"
                )
            transition(db, j, "receiving")
        fmt = Path(filename).suffix.lower()[1:]
        meta = j["data"]
        meta.update(source="folder" if folder else "upload", sha256=digest(data))
        try:
            try:
                cleaned = validate(data, fmt, self.limit)
            except InvalidBook:
                store(self.ledger.root, "quarantine", data, "blocked")
                with self.ledger.tx() as db:
                    transition(db, j, "quarantined", "invalid_document")
                return public(j)
            store(self.ledger.root, "originals", data, fmt)
            store(self.ledger.root, "staging", cleaned, fmt)
            meta.update(format=fmt, staged=digest(cleaned), repaired=data != cleaned)
            with self.ledger.tx() as db:
                if claim(db, j, "import", f"{meta['library_id']}/{meta['sha256']}"):
                    transition(db, j, "queued")
        except OSError:
            with self.ledger.tx() as db:
                transition(db, j, "failed", "storage_failure")
            raise Problem("storage_failure") from None
        return public(j)

    def send(
        self,
        owner,
        key,
        book_id,
        device_id,
        *,
        test=False,
        reason="",
        rule=None,
        version=None,
        source=None,
        prefer_pdf=False,
    ):
        require(self.mailer.enabled, "delivery_disabled")
        if test:
            book_id = None
            book = {"last_modified": None}
        else:
            book = self.clients[owner].get_book(book_id)
            require(self.can_send(owner, book), "distribution_denied")
            require({"EPUB", "PDF"}.intersection(book["formats"]), "unsupported_format")
        params = dict(book_id=book_id, device_id=device_id, test=test, reason=reason, rule=rule)
        with self.ledger.tx() as db:
            target = device(db, owner, device_id, verified=not test)
            if rule and (prefer_pdf or "EPUB" not in book["formats"]):
                require(
                    prefer_pdf
                    and "PDF" in book["formats"]
                    and db.execute(
                        """SELECT 1 FROM pdf_rules p JOIN rules r ON r.id=p.rule
                       WHERE r.id=? AND r.owner=? AND r.device=? AND r.active=1""",
                        (rule, owner, device_id),
                    ).fetchone(),
                    "unsupported_format",
                )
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
                account=target["account"],
                source=source,
                prefer_pdf=prefer_pdf,
                version=version or book["last_modified"],
                message_id=make_msgid(domain=self.mailer.sender.split("@")[-1]),
            )
            j, _ = reserve(db, owner, "send", key, params, "queued", data)
        return public(j)

    def propose(self, owner, key, kind, params):
        require(kind in ("delete", "metadata", "shelf"))
        data = dict(params)
        if params.get("book_id"):
            book = self.clients[owner].get_book(params["book_id"])
            data.update(title=book["title"], version=book["last_modified"])
        with self.ledger.tx() as db:
            j, _ = reserve(db, owner, kind, key, params, "approval", data)
        return public(j)

    def decide(self, owner, ident, action, reason="", *, auto_library=None):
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
                        db.execute("INSERT INTO pdf_rules VALUES(?)", (rule_id,))
                        event(db, owner, rule_id, "auto_delivery_enabled")
                data["receipt"] = now()
                transition(db, j, state)
                event(db, owner, ident, "receipt_confirmed")
            elif action == "approve":
                require(state == "approval" and now() - j["created"] < 900)
                transition(db, j, "queued")
            elif action == "cancel":
                require(state in ("approval", "awaiting_upload", "failed", "review", "queued"))
                if j["kind"] == "import" and "remote" not in data and state in ("queued", "failed"):
                    db.execute("DELETE FROM claims WHERE job=? AND category='import'", (ident,))
                transition(db, j, "cancelled")
            elif action == "reconcile":
                require(state == "uncertain" and 4 <= len(reason.strip()) <= 200, "reason_required")
                data["resolution"] = reason.strip()
                transition(db, j, "reconciled")
            elif action == "retry":
                require(j["kind"] == "send" and state in ("failed", "uncertain"))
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
        pdf = data["format"] == "pdf"
        if (
            not self.mailer.enabled
            or not self.can_send(owner, book)
            or ("PDF" if pdf else "EPUB") not in book["formats"]
            or data["format"] == "cbz"
        ):
            return []
        with self.ledger.tx() as db:
            rules = db.execute(
                """SELECT r.*,d.account FROM rules r JOIN devices d ON d.id=r.device
              WHERE r.active=1 AND r.owner=? AND d.owner=? AND d.verified IS NOT NULL AND d.enabled=1
              AND r.library=? AND (?=0 OR EXISTS (SELECT 1 FROM pdf_rules WHERE rule=r.id))
              ORDER BY r.priority,r.id""",
                (owner, owner, data["library_id"], pdf),
            ).fetchall()
        sent = {}
        for rule in rules:
            if rule["account"] in sent or not matches(rule, data["source"], book):
                continue
            key = f"auto/{j['id']}/{rule['id']}"
            result = self.send(
                owner,
                key,
                book["id"],
                rule["device"],
                rule=rule["id"],
                source=data["source"],
                version=book["last_modified"],
                prefer_pdf=pdf,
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
