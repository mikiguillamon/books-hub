"""Edition identity and presentation. No fuzzy match can authorize a download."""

import re
import unicodedata
from difflib import SequenceMatcher

from .base import FORMATS, ProviderError

ALIASES = dict(
    spa="es",
    eng="en",
    cat="ca",
    fra="fr",
    fre="fr",
    deu="de",
    ger="de",
    ita="it",
    por="pt",
    glg="gl",
    eus="eu",
    baq="eu",
    rus="ru",
    jpn="ja",
    zho="zh",
    chi="zh",
    nld="nl",
    dut="nl",
    ara="ar",
    pol="pl",
    swe="sv",
    lat="la",
    kor="ko",
    hin="hi",
    ukr="uk",
    ell="el",
    gre="el",
    heb="he",
    tur="tr",
)


def normalize_language(value):
    lang = re.split("[-_]", str(value or "").strip().lower())[0]
    return ALIASES.get(lang, lang) if re.fullmatch("[a-z]{2,3}", lang) else ""


def isbn13(value):
    s = re.sub(
        r"[-\s]", "", str(value or "").upper().removeprefix("URN:ISBN:").removeprefix("ISBN:")
    )
    if re.fullmatch(r"[0-9]{9}[0-9X]", s):
        if sum((10 - i) * (10 if x == "X" else int(x)) for i, x in enumerate(s)) % 11:
            return ""
        s = "978" + s[:9]
        return s + str(-sum(int(x) * (1 + 2 * (i % 2)) for i, x in enumerate(s)) % 10)
    if (
        re.fullmatch("97[89][0-9]{10}", s)
        and not sum(int(x) * (1 + 2 * (i % 2)) for i, x in enumerate(s)) % 10
    ):
        return s
    return ""


def fold(value):
    return " ".join(
        re.findall(
            r"[^\W_]+",
            "".join(
                c
                for c in unicodedata.normalize("NFKD", value or "").casefold()
                if not unicodedata.combining(c)
            ),
        )
    )


def validate_query(query, language, formats, cursor):
    if (
        not query.strip()
        or len(query) > 160
        or not query.isprintable()
        or re.search(r"[/\\]|\b(?:file|https?|ftp|data):", query, re.IGNORECASE)
        or not 0 <= cursor < 500
        or (language and not normalize_language(language))
        or set(formats) - FORMATS
    ):
        raise ProviderError("invalid_query")


def ranked(rows, query, preferences, priorities, edition="", availability=""):
    """Build work groups with distinct editions and their alternative sources."""
    query_key = fold(query)

    def score(row):
        title = fold(row["title"])
        lang = normalize_language(row.get("language"))
        relevance = (
            4
            if isbn13(query) and isbn13(row.get("isbn")) == isbn13(query)
            else 3
            if title == query_key
            else 2
            if query_key in title
            else 1
            if query_key in fold(row.get("author"))
            else 0
        )
        return (
            -relevance,
            preferences.index(lang) if lang in preferences else len(preferences),
            priorities.get(row["result_id"].split(":")[0], 100),
            -int(row["action"] == "acquire"),
        )

    groups = {}
    aliases = {}
    for row in sorted(rows, key=score):
        if (
            availability
            and ("metadata" if row["action"] == "visit" else row["action"]) != availability
        ):
            continue
        if edition and fold(edition) not in fold(
            " ".join(
                str(row.get(k) or "")
                for k in ("edition", "publisher", "year", "translator", "isbn", "external_id")
            )
        ):
            continue
        source = row["result_id"].partition(":")[0]
        title, author = fold(row["title"]), fold(row["author"])
        isbn = isbn13(row.get("isbn"))
        work = row.get("work_id")
        ext = row.get("external_id")
        keys = []
        if work:
            ol = re.fullmatch(r"(?:/works/)?(OL[0-9]{1,14}W)", work)
            if source == "openlibrary" and ol:
                keys.append(("work", "openlibrary", ol[1]))
            else:
                keys.append(("work", source, work))
        if isbn:
            keys.append(("isbn", isbn))
        if ext:
            keys.append(("id", source, ext))
        if author:
            keys.append(("text", title, author))
        group = next((aliases[k] for k in keys if k in aliases), None)
        if group is None:
            group = {"title": row["title"], "author": row["author"], "editions": []}
            groups[len(groups)] = group
        for key in keys:
            aliases.setdefault(key, group)
        lang = normalize_language(row.get("language"))
        detail = tuple(
            fold(str(row.get(k) or "")) for k in ("translator", "edition", "publisher", "year")
        )
        # No collapse of anonymous editions. Retain every file option even with shared ISBN.
        ident = (isbn or (source, ext or row["result_id"]), lang, *detail)
        match = next((e for e in group["editions"] if e["_id"] == ident), None)
        if match is None:
            match = dict(
                _id=ident,
                offers=[],
                language=lang,
                isbn=isbn,
                approximate=bool(
                    query_key
                    and title != query_key
                    and SequenceMatcher(None, title, query_key).ratio() >= 0.8
                ),
                quality=sum(
                    bool(v) for v in (title, author, lang, isbn or ext, detail[2] or detail[3])
                )
                * 20,
            )
            group["editions"].append(match)
        if not any(o["result_id"] == row["result_id"] for o in match["offers"]):
            match["offers"].append(row)
    for group in groups.values():
        for item in group["editions"]:
            del item["_id"]
    return list(groups.values())
