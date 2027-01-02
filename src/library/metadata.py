"""Conservative suggestions from validated EPUB metadata and existing catalogue data."""

import re
import unicodedata
from decimal import Decimal
from zipfile import ZipFile

from .ingest import zip_stream
from .kindle import package


def series_key(name):
    text = unicodedata.normalize("NFC", name or "").casefold()
    text = re.sub(r"[‐‑‒–—−_-]+", " ", text)
    return " ".join(text.split())


def _position(value):
    text = (value or "").strip()
    if re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,6})?", text):
        return Decimal(text)
    return None


def epub_series(data):
    with ZipFile(zip_stream(data)) as archive:
        _, root = package(archive)
        metadata = root.find("{*}metadata")
        if metadata is None:
            return None
        meta = metadata.findall("{*}meta")
        candidates = set()
        for node in meta:
            if node.get("name") == "calibre:series":
                name = (node.get("content") or "").strip()
                positions = {
                    _position(other.get("content"))
                    for other in meta
                    if other.get("name") == "calibre:series_index"
                }
            elif node.get("property") == "belongs-to-collection" and node.get("id"):
                name = (node.text or "").strip()
                refinements = [
                    other for other in meta if other.get("refines") == "#" + node.get("id")
                ]
                if {
                    other.text
                    for other in refinements
                    if other.get("property") == "collection-type"
                } != {"series"}:
                    continue
                positions = {
                    _position(other.text)
                    for other in refinements
                    if other.get("property") == "group-position"
                }
            else:
                continue
            if name and len(name) <= 160 and name.isprintable() and len(positions) <= 1:
                candidates.add((name, next(iter(positions), None)))
        if len(candidates) == 1:
            name, position = candidates.pop()
            return {
                "series": name,
                "series_index": float(position) if position is not None else None,
            }
    return None


def suggest_metadata(book, embedded=None):
    series = book.get("series")
    index = book.get("series_index") if series else None
    title = book["title"]
    changes = {}
    source = "calibre" if series else None
    if embedded and not series:
        series, index = embedded["series"], embedded["series_index"]
        changes["series"] = series
        if index is not None:
            changes["series_index"] = index
        source = "epub"
    if series:
        suffix = re.fullmatch(r"(.+?)\s+\((.+?)\s+(?:Book|Libro)\s+([0-9.]+)\)", title, re.I)
        prefix = re.fullmatch(r"(.+?)\s+([0-9.]+)\s+[-–—:]\s+(.+)", title)
        if suffix or prefix:
            clean, label, number = (
                suffix.groups()
                if suffix
                else (
                    prefix[3],
                    prefix[1],
                    prefix[2],
                )
            )
            position = _position(number)
            if (
                series_key(label) == series_key(series)
                and position is not None
                and (index is None or index == float(position))
            ):
                changes["title"] = clean
                if index is None:
                    changes["series_index"] = float(position)
    return {"changes": changes, "source": source, "confidence": "review" if changes else None}
