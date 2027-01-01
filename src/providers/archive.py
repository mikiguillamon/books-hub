"""Public Internet Archive text metadata. No file URLs, account access or loans."""

import json
import re
import unicodedata
from collections.abc import Callable
from urllib.parse import urlencode

from .base import PAGE_SIZE, ProviderError
from .feeds import _first, _names, _row, _unique
from .normalize import isbn13, validate_query

ENDPOINT = "https://archive.org/advancedsearch.php"
USER_AGENT = "PersonalLibrary/1.0"
FIELDS = (
    "identifier",
    "title",
    "creator",
    "language",
    "year",
    "publisher",
    "isbn",
    "openlibrary_work",
    "licenseurl",
    "edition",
    "translator",
)


def _query(query: str, cursor: int):
    validate_query(query, None, (), cursor)
    isbn = isbn13(query)
    if isbn:
        original = re.sub(r"[-\s]", "", query.upper())
        terms = f'isbn:"{isbn}"'
        if len(original) == 10:
            terms += f' OR isbn:"{original}"'
    else:
        # Only quoted alphanumeric words. Never expose Lucene fields or operators.
        words = re.findall(r"[^\W_]+", unicodedata.normalize("NFC", query))
        if not words or len(words) > 20:
            raise ProviderError("invalid_query")
        terms = " AND ".join(f'"{word}"' for word in words)
    return urlencode(
        {
            "q": f"mediatype:texts AND ({terms})",
            "fl[]": FIELDS,
            "page": cursor + 1,
            "rows": PAGE_SIZE,
            "output": "json",
        },
        doseq=True,
    )


def _item(doc):
    if not isinstance(doc, dict):
        return None
    ident = doc.get("identifier")
    if not isinstance(ident, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}", ident):
        return None
    return _row(
        dict(
            title=_first(doc.get("title")),
            author=_names(doc.get("creator")),
            translator=_names(doc.get("translator")),
            language=_first(doc.get("language")),
            year=_first(doc.get("year")),
            publisher=_first(doc.get("publisher")),
            edition=_first(doc.get("edition")),
            isbn=_first(doc.get("isbn")),
            external_id=ident,
            work_id=_first(doc.get("openlibrary_work")),
            license=_first(doc.get("licenseurl")),
        )
    )


def search_archive(
    query: str, cursor: int, fetch: Callable[[str], bytes]
) -> tuple[list[dict], bool]:
    body = fetch(ENDPOINT + "?" + _query(query, cursor))
    if len(body) > 1_000_000:
        raise ProviderError("provider_limit")
    try:
        payload = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
        response = payload["response"]
        docs = response["docs"]
        count = response["numFound"]
        if not isinstance(docs, list) or type(count) is not int or count < 0:
            raise ValueError
        return (
            [row for doc in docs[:PAGE_SIZE] if (row := _item(doc))],
            count > (cursor + 1) * PAGE_SIZE,
        )
    except KeyError, ValueError, TypeError, RecursionError:
        raise ProviderError("provider_unavailable") from None
