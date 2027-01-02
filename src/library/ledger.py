"""One process, transactional state changes. No transaction spans remote I/O."""

import fcntl
import json
import sqlite3
import time
from contextlib import contextmanager
from contextvars import ContextVar
from threading import RLock
from uuid import uuid4

mcp_actor = ContextVar("mcp_actor", default=None)

SCHEMA = """
CREATE TABLE IF NOT EXISTS identities(owner INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS accounts(
 id TEXT PRIMARY KEY, owner INTEGER NOT NULL, label TEXT NOT NULL, UNIQUE(owner,label));
CREATE TABLE IF NOT EXISTS devices(
 id TEXT PRIMARY KEY, owner INTEGER NOT NULL, account TEXT REFERENCES accounts(id),
 label TEXT NOT NULL, address TEXT UNIQUE, enabled INTEGER DEFAULT 1, verified INTEGER);
CREATE TABLE IF NOT EXISTS rules(
 id TEXT PRIMARY KEY, owner INTEGER NOT NULL, device TEXT REFERENCES devices(id),
 library INTEGER, language TEXT, source TEXT, shelf INTEGER, priority INTEGER,
 active INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS pdf_rules(
 rule TEXT PRIMARY KEY REFERENCES rules(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS jobs(
 id TEXT PRIMARY KEY, owner INTEGER NOT NULL, kind TEXT, idem TEXT, fingerprint TEXT,
 state TEXT NOT NULL, data TEXT NOT NULL, created INTEGER, changed INTEGER,
 due INTEGER, attempts INTEGER DEFAULT 0, error TEXT, UNIQUE(owner,idem));
CREATE INDEX IF NOT EXISTS scheduling ON jobs(state,due);
CREATE INDEX IF NOT EXISTS history ON jobs(owner,created);
CREATE TABLE IF NOT EXISTS claims(
 owner INTEGER, category TEXT, token TEXT, job TEXT REFERENCES jobs(id),
 PRIMARY KEY(owner,category,token));
CREATE TABLE IF NOT EXISTS audit(
 id INTEGER PRIMARY KEY, owner INTEGER, object TEXT, event TEXT, at INTEGER);
CREATE TABLE IF NOT EXISTS bridge_settings(
 name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS kindle_inventory(
 owner INTEGER NOT NULL, account TEXT NOT NULL REFERENCES accounts(id), remote_id TEXT NOT NULL,
 remote_type TEXT NOT NULL, title TEXT NOT NULL, book_id INTEGER,
 linked_version TEXT, presence TEXT NOT NULL, observed INTEGER NOT NULL,
 PRIMARY KEY(owner,account,remote_type,remote_id));
CREATE INDEX IF NOT EXISTS kindle_inventory_book ON kindle_inventory(owner,account,book_id);
"""

FEDERATION = """
CREATE TABLE IF NOT EXISTS providers(
 name TEXT PRIMARY KEY, config TEXT NOT NULL, secret BLOB, revision TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS offers(
 owner INTEGER NOT NULL, ticket TEXT NOT NULL, provider TEXT NOT NULL, revision TEXT NOT NULL,
 item TEXT NOT NULL, path TEXT NOT NULL, expires INTEGER NOT NULL, PRIMARY KEY(owner,ticket));
CREATE INDEX IF NOT EXISTS offer_expiry ON offers(expires);
CREATE TABLE IF NOT EXISTS preferences(owner INTEGER PRIMARY KEY, languages TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS wishes(
 id TEXT PRIMARY KEY, owner INTEGER NOT NULL, criteria TEXT NOT NULL, due INTEGER NOT NULL,
 state TEXT NOT NULL, notice TEXT, job TEXT REFERENCES jobs(id), UNIQUE(owner,criteria));
CREATE INDEX IF NOT EXISTS wish_due ON wishes(state,due);
PRAGMA user_version=2;
"""


class Problem(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def require(condition, code="denied"):
    if not condition:
        raise Problem(code)


def now():
    return int(time.time())


def uid():
    return uuid4().hex


def event(db, owner, obj, name):
    db.execute(
        "INSERT INTO audit(owner,object,event,at) VALUES (?,?,?,?)", (owner, obj, name, now())
    )


def job(db, owner, job_id):
    row = db.execute("SELECT * FROM jobs WHERE owner=? AND id=?", (owner, job_id)).fetchone()
    require(row, "not_found")
    return dict(row, data=json.loads(row["data"]))


def transition(db, j, state, error=None, delay=0):
    db.execute(
        "UPDATE jobs SET state=?,data=?,error=?,changed=?,due=?,attempts=? WHERE id=? AND owner=?",
        (
            state,
            json.dumps(j["data"]),
            error,
            now(),
            now() + delay,
            j["attempts"],
            j["id"],
            j["owner"],
        ),
    )
    j.update(state=state, error=error)
    event(db, j["owner"], j["id"], state)


def existing_job(db, owner, kind, idem, params):
    signature = json.dumps([kind, params], sort_keys=True)
    old = db.execute(
        "SELECT id,fingerprint FROM jobs WHERE owner=? AND idem=?", (owner, idem)
    ).fetchone()
    if old:
        require(signature == old["fingerprint"], "key_conflict")
        return job(db, owner, old["id"])
    return None


def reserve(db, owner, kind, idem, params, state, data=None):
    if old := existing_job(db, owner, kind, idem, params):
        return old, False
    signature = json.dumps([kind, params], sort_keys=True)
    ident = uid()
    details = dict(data or params)
    if actor := mcp_actor.get():
        details["mcp_credential"] = actor
    db.execute(
        """INSERT INTO jobs(id,owner,kind,idem,fingerprint,state,data,created,changed,due)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            ident,
            owner,
            kind,
            idem,
            signature,
            state,
            json.dumps(details),
            now(),
            now(),
            now(),
        ),
    )
    event(db, owner, ident, state)
    return job(db, owner, ident), True


class Ledger:
    def __init__(self, root):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.guard = (root / ".lock").open("a")
        fcntl.flock(self.guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.lock = RLock()
        # Exclusive lock, before any worker starts. Only our interrupted temp files.
        for group in ("staging", "originals", "versions", "quarantine"):
            folder = root / group
            if not folder.is_symlink():
                for temp in folder.glob(".receiving-*"):
                    if temp.is_file() and not temp.is_symlink():
                        temp.unlink()
        self.db = sqlite3.connect(root / "library.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.tx() as db:
            require(db.execute("PRAGMA user_version").fetchone()[0] in (0, 1, 2), "unknown_schema")
            upgrading = db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='jobs' AND type='table'"
            ).fetchone()
            db.executescript(
                "PRAGMA foreign_keys=ON;PRAGMA synchronous=FULL;BEGIN IMMEDIATE;"
                + SCHEMA
                + FEDERATION
                + "COMMIT;"
            )
            db.execute(
                "INSERT OR IGNORE INTO bridge_settings VALUES('attachment_default',?)",
                ("disabled" if upgrading else "public_https",),
            )
            self.default_attachment_policy = db.execute(
                "SELECT value FROM bridge_settings WHERE name='attachment_default'"
            ).fetchone()[0]
            for row in db.execute(
                "SELECT owner,id FROM jobs WHERE state IN ('sending','submitting','mutating')"
            ).fetchall():
                transition(db, job(db, *row), "uncertain", "interrupted")
            db.execute(
                """UPDATE jobs SET state='awaiting_file',error='attachment_refresh_required'
                WHERE state IN ('queued','downloading','receiving') AND kind IN ('import','cover')
                  AND json_extract(data,'$.transfer.mode')='reference'
                  AND json_extract(data,'$.staged') IS NULL"""
            )
            db.execute(
                """UPDATE jobs SET state='awaiting_file',error='upload_interrupted'
                WHERE state='receiving' AND kind='import'
                  AND json_extract(data,'$.transfer.mode')='binary'"""
            )
            db.execute(
                "UPDATE jobs SET state='queued' WHERE state IN ('downloading','receiving') AND kind='import' AND json_extract(data,'$.result_id') IS NOT NULL"
            )
            db.execute(
                """UPDATE jobs SET state='queued',error=NULL WHERE state IN ('downloading','receiving')
                AND kind='import' AND json_extract(data,'$.transfer.mode')='quarantine'
                AND json_extract(data,'$.staged') IS NULL"""
            )
            for row in db.execute("SELECT owner,id FROM jobs WHERE state='receiving'").fetchall():
                transition(db, job(db, *row), "failed", "upload_interrupted")

    @contextmanager
    def tx(self):
        with self.lock:
            if self.db.in_transaction:
                nested = "nested_" + uid()
                self.db.execute("SAVEPOINT " + nested)
                try:
                    yield self.db
                except BaseException:
                    self.db.execute("ROLLBACK TO " + nested)
                    raise
                finally:
                    self.db.execute("RELEASE " + nested)
            else:
                with self.db as db:
                    yield db

    def close(self):
        self.db.close()
        self.guard.close()

    def activity(self):
        with self.tx() as db:
            row = db.execute("""SELECT
                coalesce(sum(error='duplicate'),0) AS duplicates,
                coalesce(sum(kind='send' AND state IN ('uncertain','failed','review')),0) AS delivery_errors,
                coalesce(sum(CASE WHEN kind='send' AND attempts>1 THEN attempts-1 ELSE 0 END),0) AS smtp_retries,
                avg(CASE WHEN kind='import' AND state='ready' THEN changed-created END) AS import_seconds,
                avg(json_extract(data,'$.conversion_seconds')) AS conversion_seconds
                FROM jobs""").fetchone()
        storage = sum(
            path.stat().st_size
            for group in ("originals", "staging", "quarantine", "versions")
            for path in (self.root / group).glob("*.*")
            if not path.name.startswith(".") and path.is_file() and not path.is_symlink()
        )
        return dict(row, storage_bytes=storage)

    def metrics(self):
        with self.tx() as db:
            rows = db.execute(
                "SELECT state,count(*) AS n,min(created) AS since FROM jobs GROUP BY state"
            ).fetchall()
        counts = {r["state"]: r["n"] for r in rows}
        pending = [
            r
            for r in rows
            if r["state"]
            in {"queued", "downloading", "processing", "sending", "submitting", "mutating"}
        ]
        return dict(
            queued=sum(r["n"] for r in pending),
            oldest_queued_seconds=max([now() - r["since"] for r in pending], default=0),
            **{s: counts.get(s, 0) for s in ("failed", "uncertain", "quarantined", "review")},
        )
