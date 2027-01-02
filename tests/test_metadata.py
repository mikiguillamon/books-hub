import io
from zipfile import ZipFile

import pytest

from src.library.metadata import epub_series, suggest_metadata


@pytest.mark.parametrize(
    "elements",
    [
        '<meta name="calibre:series" content="Costa Norte"/>'
        '<meta name="calibre:series_index" content="2.5"/>',
        '<meta property="belongs-to-collection" id="s">Costa Norte</meta>'
        '<meta property="collection-type" refines="#s">series</meta>'
        '<meta property="group-position" refines="#s">2.5</meta>',
    ],
)
def test_suggest_series_and_title_only_from_consistent_evidence(elements):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(
            "META-INF/container.xml", '<container><rootfile full-path="p.opf"/></container>'
        )
        archive.writestr("p.opf", f"<package><metadata>{elements}</metadata></package>")
    source = epub_series(buffer.getvalue())
    book = {"title": "Cuaderno del árbol (Costa–Norte Libro 2.5)", "series": None}
    assert suggest_metadata(book, source) == {
        "changes": {"title": "Cuaderno del árbol", "series": "Costa Norte", "series_index": 2.5},
        "source": "epub",
        "confidence": "review",
    }
    assert not suggest_metadata(book)["changes"]
    assert not suggest_metadata(book | {"series": "Costa Norte", "series_index": 3}, source)[
        "changes"
    ]
    assert not suggest_metadata(book | {"series": "Costa Sur", "series_index": 2.5}, source)[
        "changes"
    ]
