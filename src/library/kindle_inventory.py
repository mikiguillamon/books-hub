"""Observations entered by the owner after inspecting the official Amazon.es library."""

import re

from .ledger import existing_job, now, require, reserve

TYPES = frozenset({"personal_document", "purchase", "loan", "sample", "other"})


def account_id(db, owner):
    rows = db.execute("SELECT id FROM accounts WHERE owner=?", (owner,)).fetchall()
    return rows[0]["id"] if len(rows) == 1 else None


def for_book(db, owner, account, book_id):
    return [
        dict(row)
        for row in db.execute(
            """SELECT remote_id,remote_type,title,linked_version,presence FROM kindle_inventory
            WHERE owner=? AND account=? AND book_id=? ORDER BY remote_type,remote_id""",
            (owner, account, book_id),
        )
    ]


def deletion_preview(db, owner, book_id):
    account = account_id(db, owner)
    observed = for_book(db, owner, account, book_id)
    targets = [
        row
        for row in observed
        if row["presence"] == "present" and row["remote_type"] == "personal_document"
    ]
    return dict(account_id=account, targets=targets, observed_items=observed)


def deletion_status(db, owner, result, book_id):
    targets = result["targets"]
    if result["state"] != "manual_action" or not targets:
        return result
    absent = {
        row["remote_id"]
        for row in db.execute(
            """SELECT remote_id FROM kindle_inventory WHERE owner=? AND account=? AND book_id=?
            AND remote_type='personal_document' AND presence='absent' AND observed>=?""",
            (owner, result["account_id"], book_id, result["local_deleted_at"]),
        )
    }
    return result | {
        "state": "owner_observed_absent"
        if all(t["remote_id"] in absent for t in targets)
        else "manual_action",
        "remaining_targets": [t["remote_id"] for t in targets if t["remote_id"] not in absent],
    }


def record(lib, owner, key, params):
    require(lib.owner_library_id is not None, "single_owner_required")
    remote_id, remote_type = params["remote_id"], params["remote_type"]
    presence, title = params["presence"], params.get("title", "").strip()
    book_id = params.get("book_id")
    require(
        re.fullmatch(r"[a-zA-Z0-9._-]{6,120}", remote_id)
        and remote_type in TYPES
        and presence in {"present", "absent"}
        and params["confirmed"] is True,
        "kindle_observation_invalid",
    )
    require(
        presence == "absent"
        and not title
        and book_id is None
        or presence == "present"
        and 0 < len(title) <= 160
        and title.isprintable(),
        "kindle_observation_invalid",
    )
    book = None
    with lib.ledger.tx() as db:
        if previous := existing_job(db, owner, "kindle_observation", key, params):
            return previous["data"]["observation"]
    if book_id is not None:
        book = lib.clients[owner].get_book(book_id)
        lib.require_private_book(owner, book)
        require(book["last_modified"], "cwa_version_required")
    with lib.ledger.tx() as db:
        if previous := existing_job(db, owner, "kindle_observation", key, params):
            return previous["data"]["observation"]
        account = account_id(db, owner)
        require(account, "kindle_account_required")
        identity = (owner, account, remote_type, remote_id)
        old = db.execute(
            """SELECT book_id,linked_version,title FROM kindle_inventory
            WHERE owner=? AND account=? AND remote_type=? AND remote_id=?""",
            identity,
        ).fetchone()
        if old is not None:
            require(book_id is None or old["book_id"] in (None, book_id), "kindle_link_exists")
        require(presence == "present" or old is not None, "kindle_item_unknown")
        linked_book = book_id if book_id is not None else old["book_id"] if old else None
        linked_version = (
            old["linked_version"]
            if old and old["book_id"] is not None
            else (book["last_modified"] if book else None)
        )
        if linked_book is not None:
            require(
                not db.execute(
                    """SELECT 1 FROM jobs WHERE owner=? AND kind='delete' AND state='mutating'
                    AND json_extract(data,'$.book_id')=?""",
                    (owner, linked_book),
                ).fetchone(),
                "kindle_delete_in_progress",
            )
        timestamp = now()
        title = title or old["title"]
        db.execute(
            """INSERT INTO kindle_inventory
            (owner,account,remote_type,remote_id,title,book_id,linked_version,presence,observed)
            VALUES(?,?,?,?,?,?,?,?,?)
            ON CONFLICT(owner,account,remote_type,remote_id)
            DO UPDATE SET title=excluded.title, book_id=excluded.book_id,
                linked_version=excluded.linked_version, presence=excluded.presence, observed=excluded.observed""",
            (*identity, title, linked_book, linked_version, presence, timestamp),
        )
        observation = dict(
            remote_id=remote_id,
            remote_type=remote_type,
            title=title,
            book_id=linked_book,
            linked_version=linked_version,
            presence=presence,
            observed=timestamp,
        )
        reserve(
            db,
            owner,
            "kindle_observation",
            key,
            params,
            "ready",
            {"book_id": linked_book, "observation": observation},
        )
        return observation


def inventory(lib, owner, page=1, per_page=20):
    require(lib.owner_library_id is not None, "single_owner_required")
    with lib.ledger.tx() as db:
        account = account_id(db, owner)
        rows = db.execute(
            """SELECT remote_id,remote_type,title,book_id,linked_version,presence,observed
            FROM kindle_inventory WHERE owner=? AND account=?
            ORDER BY remote_type,remote_id LIMIT ? OFFSET ?""",
            (owner, account, per_page + 1, (page - 1) * per_page),
        ).fetchall()
    return dict(
        source="owner_observation",
        marketplace="amazon.es",
        account_id=account,
        items=[dict(row) for row in rows[:per_page]],
        next_page=page + 1 if len(rows) > per_page else None,
    )
