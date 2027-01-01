"""One process, transactional state changes. No transaction spans remote I/O."""

import fcntl
import json
import sqlite3
import time
from contextlib import contextmanager
from threading import RLock
from uuid import uuid4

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
PRAGMA user_version=1;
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


def reserve(db, owner, kind, idem, params, state, data=None):
    signature = json.dumps([kind, params], sort_keys=True)
    old = db.execute(
        "SELECT id,fingerprint FROM jobs WHERE owner=? AND idem=?", (owner, idem)
    ).fetchone()
    if old:
        require(signature == old["fingerprint"], "key_conflict")
        return job(db, owner, old["id"]), False
    ident = uid()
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
            json.dumps(data or params),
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
        self.db = sqlite3.connect(root / "library.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.tx() as db:
            require(db.execute("PRAGMA user_version").fetchone()[0] in (0, 1), "unknown_schema")
            db.executescript("PRAGMA foreign_keys=ON;PRAGMA synchronous=FULL;" + SCHEMA)
            for row in db.execute(
                "SELECT owner,id FROM jobs WHERE state IN ('sending','submitting','mutating')"
            ).fetchall():
                transition(db, job(db, *row), "uncertain", "interrupted")
            for row in db.execute("SELECT owner,id FROM jobs WHERE state='receiving'").fetchall():
                transition(db, job(db, *row), "failed", "upload_interrupted")

    @contextmanager
    def tx(self):
        with self.lock, self.db as db:
            yield db

    def close(self):
        self.db.close()
        self.guard.close()

    def metrics(self):
        with self.tx() as db:
            rows = db.execute(
                "SELECT state,count(*) AS n,min(created) AS since FROM jobs GROUP BY state"
            ).fetchall()
        counts = {r["state"]: r["n"] for r in rows}
        pending = [
            r
            for r in rows
            if r["state"] in {"queued", "processing", "sending", "submitting", "mutating"}
        ]
        return dict(
            queued=sum(r["n"] for r in pending),
            oldest_queued_seconds=max([now() - r["since"] for r in pending], default=0),
            **{s: counts.get(s, 0) for s in ("failed", "uncertain", "quarantined", "review")},
        )
