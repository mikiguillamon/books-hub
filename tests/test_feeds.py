"""Only synthetic documents. Feed decoding must never follow links or disclose errors."""

import json
from pathlib import Path

import pytest

from src.providers.base import ProviderError
from src.providers.feeds import parse_feed, parse_xml

OPEN = "http://opds-spec.org/acquisition/open-access"
EPUB = "application/epub+zip"
LINK = dict(rel=OPEN, type=EPUB, href="books/story.epub")
ATOM = """<feed xmlns="http://www.w3.org/2005/Atom" xmlns:dc="http://purl.org/dc/terms/"
        xmlns:opds="http://opds-spec.org/2010/catalog">
    <link rel="next" href="https://other.invalid/private"/>
    <entry>
        <title>El   faro</title><id>edition1</id><author><name>Test</name></author>
        <contributor role="trl"><name>Example</name></contributor>
        <dc:language>es</dc:language><dc:identifier>urn:isbn:9780000000002</dc:identifier>
        <dc:publisher>Fixtures</dc:publisher><dc:issued>2026-03-14</dc:issued>
        <dc:license>CC0-1.0</dc:license><dc:isVersionOf>first</dc:isVersionOf>
        <link rel="http://opds-spec.org/acquisition/open-access"
              type="application/epub+zip" href="story.epub"/>
    </entry></feed>"""


def document(**props):
    return json.dumps(props).encode()


def test_atom_metadata():
    rows, more = parse_feed("opds1", ATOM.encode())
    assert more and len(rows) == 1
    assert rows[0] == dict(
        title="El faro",
        author="Test",
        external_id="edition1",
        translator="Example",
        language="es",
        isbn="9780000000002",
        publisher="Fixtures",
        year="2026",
        license="CC0-1.0",
        href="story.epub",
        work_id="first",
        edition="",
    )


@pytest.mark.parametrize(
    "old,new",
    [
        ("open-access", "borrow"),
        ("open-access", "buy"),
        ("open-access", "sample"),
        (EPUB, "application/pdf"),
        ("<entry>", '<entry xml:base="https://other.invalid">'),
        (
            'story.epub"/>',
            'story.epub"><opds:indirectAcquisition type="application/epub+zip"/></link>',
        ),
        ('story.epub"/>', 'story.epub"><opds:price currencycode="USD">0</opds:price></link>'),
    ],
)
def test_atom_non_open_access(old, new):
    rows, _ = parse_feed("opds1", ATOM.replace(old, new).encode())
    assert "href" not in rows[0]


def test_opds2_groups():
    metadata = dict(
        title={"ca": "El far"},
        author=[{"name": "Test"}, "Fixture"],
        language=["ca"],
        translator={"name": "Example"},
        identifier="urn:isbn:9780000000002",
        publisher="Fixtures",
        published="2024-12",
        rights="CC0-1.0",
    )
    item = dict(metadata=metadata, links=[dict(LINK, rel=[OPEN])])
    rows, more = parse_feed(
        "opds2",
        document(
            groups=[dict(publications=[item])],
            links=[{"rel": ["next"], "href": "https://other.invalid/"}],
        ),
    )
    assert more and rows == [
        dict(
            title="El far",
            author="Test, Fixture",
            language="ca",
            translator="Example",
            external_id=metadata["identifier"],
            isbn="9780000000002",
            publisher="Fixtures",
            year="2024",
            license="CC0-1.0",
            href=LINK["href"],
            edition="",
            work_id="",
        )
    ]


@pytest.mark.parametrize(
    "patch",
    [
        dict(rel="http://opds-spec.org/acquisition"),
        dict(rel=[OPEN, "buy"]),
        dict(type="application/lcp"),
        dict(properties={"indirectAcquisition": [dict(type=EPUB)]}),
        dict(templated=True),
        dict(properties={"availability": {"state": "unavailable"}}),
        dict(drm=True),
        dict(price=0),
        dict(href="secret\nnew"),
        dict(href="file/{id}"),
        dict(href=123),
    ],
)
def test_opds2_non_open_access(patch):
    pub = dict(metadata={"title": "Test"}, links=[dict(LINK, **patch)])
    rows, more = parse_feed("opds2", document(publications=[pub]))
    assert not more and "href" not in rows[0]


def test_gutendex_is_always_metadata():
    book = dict(
        id=1342,
        title="Test",
        authors=[dict(name="Example")],
        languages=["es"],
        translators=[dict(name="Test")],
        copyright=False,
        formats={EPUB: "book.epub"},
        authorized=True,
        format="epub",
        href="book.epub",
    )
    rows, more = parse_feed("gutendex", document(results=[book], next="https://other.invalid/"))
    assert more and rows[0]["external_id"] == "1342" and "href" not in rows[0]
    assert rows[0]["author"] == "Example" and rows[0]["translator"] == "Test"


def test_documented_rest_example():
    path = Path(__file__).parents[1] / "docs/provider-inventory.md"
    example = path.read_text().split("```json\n", 1)[1].split("```", 1)[0]
    rows, more = parse_feed("json", example.encode())
    assert not more and len(rows) == 2
    assert rows[0]["href"].endswith("faro-es-2.epub") and "href" not in rows[1]
    assert rows[0]["work_id"] == rows[1]["work_id"] == "faro"
    assert rows[0]["isbn"] == "9780000000002"


@pytest.mark.parametrize(
    "patch",
    [
        {"authorized": 1},
        {"authorized": "true"},
        {"format": "pdf"},
        {"drm": True},
        {"href": "x" * 2049},
        {"authorized": False},
    ],
)
def test_rest_non_open_access(patch):
    book = dict(title="Test", authorized=True, format="epub", href="/file.epub")
    book.update(patch)
    rows, _ = parse_feed("json", document(results=[book]))
    assert "href" not in rows[0]


def test_mixed_fields_and_size_limits():
    results = [
        None,
        {"title": "  "},
        {"title": "\ud800"},
        {"title": "x" * 513},
        {"title": True},
        {"title": "Test", "year": 2024, "author": {"name": "ignored"}, "isbn": "9780000000000"},
    ]
    rows, more = parse_feed("json", document(results=results, next=True))
    assert more and len(rows) == 1 and rows[0]["author"] == rows[0]["isbn"] == ""
    assert len(parse_feed("json", document(results=[{"title": "Test"}] * 101))[0]) == 100


@pytest.mark.parametrize(
    "kind,body",
    [
        ("json", b"[]"),
        ("json", b'{"results":[],"results":[]}'),
        ("json", b'{"results":[]'),
        ("opds2", b'{"publications":null}'),
        ("gutendex", b"{}"),
        ("json", b"[" * 5000 + b"]" * 5000),
        ("opds1", b"<feed/>"),
        ("opds1", b"<feed"),
        ("opds1", b"<feed>" * 40),
        ("opds1", b'<!DOCTYPE feed [<!ENTITY x SYSTEM "file:///private">]><feed>&x;</feed>'),
        ("opds1", b'<?xml version="1.0" encoding="invalid"?><feed/>'),
        ("json", b"x" * 1000001),
    ],
)
def test_bad_feeds(kind, body):
    with pytest.raises(ProviderError, match=r"^provider_(limit|unavailable)$"):
        parse_feed(kind, body)


def test_shared_xml_parser():
    assert parse_xml(b'<book xmlns="urn:book"/>').tag == "{urn:book}book"
    with pytest.raises(ProviderError, match="provider_limit"):
        parse_xml(b'<book xmlns="' + b"x" * 257 + b'"/>')
    with pytest.raises(ProviderError, match="provider_unavailable"):
        parse_xml(b"<!DOCTYPE book><book/>")


def test_opds_prefers_epub_but_accepts_sources_for_conversion():
    fb2 = dict(LINK, type="application/x-fictionbook+xml", href="story.fb2")
    pub = dict(metadata={"title": "Test"}, links=[fb2])
    [row], _ = parse_feed("opds2", document(publications=[pub]))
    assert row["format"] == "fb2" and row["href"] == "story.fb2"
    pub["links"].append(LINK)
    [row], _ = parse_feed("opds2", document(publications=[pub]))
    assert row["href"] == LINK["href"]
    [row], _ = parse_feed("opds1", ATOM.replace(EPUB, "application/x-mobipocket-ebook").encode())
    assert row["format"] == "mobi"
