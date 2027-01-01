"""Internet Archive Advanced Search fixtures without network calls."""

import json
from urllib.parse import parse_qs

import pytest

from src.providers.archive import search_archive
from src.providers.base import PAGE_SIZE, ProviderError


def test_texts_only_and_safe_query():
    def fetch(url):
        base, params = url.split("?", 1)
        assert base == "https://archive.org/advancedsearch.php"
        query = parse_qs(params)
        assert query["q"] == [
            'mediatype:texts AND ("Edición" AND "OR" AND "mediatype" AND "audio" AND "page" AND "8")'
        ]
        assert query["page"] == ["2"] and query["rows"] == [str(PAGE_SIZE)]
        assert query["output"] == ["json"] and "files" not in query["fl[]"]
        doc = dict(
            identifier="alpha.1",
            title="El   faro",
            creator=["Fixture", "Test"],
            translator="Example",
            language=["spa"],
            year=2026,
            openlibrary_work=["OL1W"],
            isbn=["9780000000002"],
            publisher="Fixtures",
            licenseurl="CC0",
            edition="two",
            href="https://other.invalid/file.epub",
            authorized=True,
            format="epub",
        )
        docs = [{}, None, {"identifier": "../book", "title": "Test"}, doc]
        return json.dumps(dict(response=dict(docs=docs, numFound=21))).encode()

    rows, more = search_archive('Edición") OR mediatype:audio* &page=8', 1, fetch)
    assert more and rows == [
        dict(
            title="El faro",
            author="Fixture, Test",
            language="spa",
            translator="Example",
            publisher="Fixtures",
            year="2026",
            edition="two",
            isbn="9780000000002",
            external_id="alpha.1",
            work_id="OL1W",
            license="CC0",
        )
    ]


def test_archive_isbn():
    def fetch(url):
        assert parse_qs(url.partition("?")[2])["q"] == [
            'mediatype:texts AND (isbn:"9780306406157" OR isbn:"0306406152")'
        ]
        return b'{"response":{"docs":[],"numFound":0}}'

    assert search_archive("0-306-40615-2", 0, fetch) == ([], False)


@pytest.mark.parametrize("query", ["*:*", "a" * 161, "x " * 30, "file:/test"])
def test_query_fails_closed(query):
    with pytest.raises(ProviderError, match="invalid_query"):
        search_archive(query, 0, lambda _: pytest.fail("Unexpected call"))


@pytest.mark.parametrize(
    "body",
    [
        b"{}",
        b"null",
        b"[]",
        b'{"response":null}',
        b'{"response":{"docs":[],"numFound":true}}',
        b'{"response":{"docs":{},"numFound":1}}',
        b"html",
        b"x" * 1000001,
    ],
)
def test_bad_archive_response(body):
    with pytest.raises(ProviderError, match="provider_(unavailable|limit)"):
        search_archive("Test", 0, lambda _: body)
