"""Periodic owner-scoped availability checks. Notifications live in the panel."""

import json

from src.providers.base import FORMATS
from src.providers.normalize import fold, isbn13, normalize_language, validate_query

from .ledger import event, now, require, uid
from .service import device


def languages(text):
    values = list(dict.fromkeys(normalize_language(x) for x in text.split(",") if x.strip()))
    require(len(values) <= 12 and all(values), "invalid_language")
    return values


class Wishlist:
    def __init__(self, lib):
        self.lib = lib

    def preferences(self, owner, text=None):
        with self.lib.ledger.tx() as db:
            if text is not None:
                prefs = languages(text)
                require(prefs, "invalid_language")
                db.execute(
                    "INSERT OR REPLACE INTO preferences VALUES(?,?)", (owner, ",".join(prefs))
                )
            row = db.execute("SELECT languages FROM preferences WHERE owner=?", (owner,)).fetchone()
        return row[0].split(",") if row else ["es", "en"]

    def entries(self, owner):
        with self.lib.ledger.tx() as db:
            return [
                dict(
                    row,
                    criteria=json.loads(row["criteria"]),
                    notice=json.loads(row["notice"] or "null"),
                )
                for row in db.execute(
                    "SELECT * FROM wishes WHERE owner=? ORDER BY rowid DESC", (owner,)
                )
            ]

    def remove(self, owner, ident):
        with self.lib.ledger.tx() as db:
            require(
                db.execute("DELETE FROM wishes WHERE owner=? AND id=?", (owner, ident)).rowcount,
                "not_found",
            )
            event(db, owner, ident, "wish_removed")

    def add(
        self,
        owner,
        query,
        library,
        *,
        isbn="",
        langs="",
        formats="epub",
        names=(),
        auto=False,
        destinations=(),
        external_id="",
    ):
        cat = self.lib.catalog(owner)
        selected = sorted(set(names))
        sources = self.lib.manager.sources(cat)
        require(
            all(n in sources and sources[n][1].scheduled for n in selected),
            "schedule_disabled",
        )
        require(
            any(x["id"] == library and x["can_upload"] for x in self.lib.clients[owner].libraries())
        )
        number = isbn13(isbn or query)
        require(not isbn or number, "invalid_isbn")
        require(len(external_id) <= 256 and (not external_id or len(selected) == 1))
        require(not auto or any(sources[n][1].acquire for n in selected), "schedule_disabled")
        wanted = sorted({x.strip().lower() for x in formats.split(",")})
        require(set(wanted) <= FORMATS and (not auto or wanted), "invalid_format")
        query = " ".join(query.split())
        validate_query(query, None, wanted, 0)
        data = dict(
            query=query,
            isbn=number,
            external_id=external_id,
            languages=languages(langs) or self.preferences(owner),
            formats=wanted,
            sources=selected,
            revisions={name: sources[name][2] for name in selected},
            auto=auto,
            library=library,
            destinations=sorted(set(destinations or ())),
            use_rules=destinations is None,
        )
        require(len(data["destinations"]) <= 20, "invalid_input")
        ident = uid()
        with self.lib.ledger.tx() as db:
            for d in data["destinations"]:
                require(self.lib.mailer.enabled, "delivery_disabled")
                device(db, owner, d)
            encoded = json.dumps(data, sort_keys=True)
            existing = db.execute(
                "SELECT id FROM wishes WHERE owner=? AND criteria=?", (owner, encoded)
            ).fetchone()
            if existing:
                return existing[0]
            require(
                db.execute("SELECT count(*) FROM wishes WHERE owner=?", (owner,)).fetchone()[0]
                < 100,
                "wish_limit",
            )
            db.execute(
                "INSERT INTO wishes VALUES(?,?,?,?,?,NULL,NULL)",
                (ident, owner, encoded, now(), "waiting" if selected else "paused"),
            )
            event(db, owner, ident, "wish_added")
        return ident

    def tick(self):
        with self.lib.ledger.tx() as db:
            db.execute("DELETE FROM offers WHERE expires<=?", (now(),))
            row = db.execute(
                "SELECT * FROM wishes WHERE state NOT IN ('ordered','paused') AND due<=? ORDER BY due,rowid LIMIT 1",
                (now(),),
            ).fetchone()
            if not row:
                return False
            owner, ident = row["owner"], row["id"]
            db.execute("UPDATE wishes SET state='checking',due=? WHERE id=?", (now() + 300, ident))
        criteria = json.loads(row["criteria"])
        state, notice = "waiting", None
        try:
            cat = self.lib.catalog(owner)
            result = self.lib.manager.start(
                cat,
                criteria["isbn"] or criteria["query"],
                formats=criteria["formats"],
                names=criteria["sources"],
                background=True,
                revisions=criteria["revisions"],
                preferences=criteria["languages"],
            ).result(True)
            candidates = []
            for item in result["items"]:
                if (
                    item["action"] != "acquire"
                    or normalize_language(item.get("language")) not in criteria["languages"]
                ):
                    continue
                if criteria["isbn"] and criteria["isbn"] != isbn13(item.get("isbn")):
                    continue
                if criteria["external_id"] and criteria["external_id"] != item.get("external_id"):
                    continue
                if not (criteria["isbn"] or criteria["external_id"]) and fold(
                    criteria["query"]
                ) not in fold(item["title"] + " " + item["author"]):
                    continue
                if notice is None:
                    state, notice = "available", json.dumps(item)
                if (
                    criteria["isbn"]
                    or criteria["external_id"]
                    or (fold(criteria["query"]) and fold(criteria["query"]) == fold(item["title"]))
                ):
                    candidates.append(item)
            if criteria["auto"] and candidates:
                item = candidates[0]
                # Display alternatives instead of guessing between homonyms or translations.
                preferred = [
                    x
                    for x in candidates
                    if normalize_language(x["language"]) == normalize_language(item["language"])
                ]
                if (
                    len(preferred) == 1
                    or criteria["isbn"]
                    and all(
                        all(
                            fold(x.get(field)) == fold(item.get(field))
                            for field in ("title", "author", "translator", "edition")
                        )
                        for x in preferred
                    )
                ):
                    name = item["result_id"].partition(":")[0]
                    _, cfg, revision = self.lib.manager.sources(cat)[name]
                    require(
                        cfg.scheduled and revision == criteria["revisions"][name], "config_changed"
                    )
                    self.lib.start_import(
                        owner,
                        "wish/" + ident,
                        criteria["library"],
                        item["result_id"],
                        destinations=None
                        if criteria.get("use_rules")
                        else criteria["destinations"],
                        wish=ident,
                    )
                    return True
            if result["unavailable"] and not notice:
                state = "offline"
        except Exception:
            state, notice = "offline", None
        with self.lib.ledger.tx() as db:
            db.execute(
                "UPDATE wishes SET state=?,notice=?,due=? WHERE owner=? AND id=? AND state='checking'",
                (state, notice, now() + 43200, owner, ident),
            )
            if state != row["state"]:
                event(db, owner, ident, "wish_" + state)
        return True
