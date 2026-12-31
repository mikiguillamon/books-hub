"""Synthetic XML admission cases. No URI in these fixtures needs to be resolved."""

import io
from pathlib import Path
from zipfile import ZipFile

import pytest

from src.library.ingest import InvalidBook, validate

FIXTURES = Path(__file__).parent / "fixtures"
LIMIT = 1_000_000


def archive(filename, changes):
    out = io.BytesIO()
    with ZipFile(FIXTURES / filename) as source, ZipFile(out, "w") as target:
        parts = {path: source.read(path) for path in source.namelist()}
        for path, body in (parts | changes).items():
            target.writestr(path, body)
    return out.getvalue()


def test_html5_doctype_and_links_are_allowed_without_touching_other_data():
    page = """<?xml version="1.0"?>
    <!DOCTYPE html>
    <html xmlns="http://www.w3.org/1999/xhtml">
      <body><img src="../images/cover.png"/>
      <a href="https://example.invalid/">Índice &amp; fuentes</a></body>
    </html>"""
    data = archive(
        "valid.epub",
        {
            "Book/text.xhtml": page.encode("utf-16"),
            "images/cover.png": b"\x89PNG",
            "Book/notes.txt": b"<!DOCTYPE example>",
        },
    )
    assert validate(data, "epub", LIMIT) == data


@pytest.mark.parametrize(
    "declaration",
    [
        "<!DOCTYPE FictionBook>",
        "<!DOCTYPE FictionBook [<!ATTLIST FictionBook lang CDATA #IMPLIED>]>",
        '<!DOCTYPE FictionBook [<!ENTITY title "example">]>',
        '<!DOCTYPE FictionBook SYSTEM "https://example.invalid/book.dtd">',
        '<!DOCTYPE FictionBook [<!ENTITY ref SYSTEM "file:///example.invalid">]>',
    ],
)
def test_fb2_forbids_dtd_and_entity_declarations(declaration):
    data = f"{declaration}<FictionBook/>".encode("utf-16")
    with pytest.raises(InvalidBook):
        validate(data, "fb2", LIMIT)


@pytest.mark.parametrize(
    "declaration",
    [
        "<!DOCTYPE html []>",
        "<!DOCTYPE html [<!ELEMENT html ANY>]>",
        '<!DOCTYPE html SYSTEM "">',
        '<!DOCTYPE html PUBLIC "Example" "https://example.invalid/page.dtd">',
        '<!DOCTYPE html [<!ENTITY title "example">]>',
        "<!DOCTYPE svg>",
    ],
)
def test_xhtml_exception_never_allows_a_dtd(declaration):
    page = f"{declaration}<html/>".encode("utf-16")
    data = archive("valid.epub", {"Book/text.xhtml": page})
    with pytest.raises(InvalidBook):
        validate(data, "epub", LIMIT)


@pytest.mark.parametrize(
    ("filename", "path"),
    [
        ("valid.epub", "META-INF/container.xml"),
        ("valid.epub", "Book/package.opf"),
        ("valid.epub", "Book/navigation.ncx"),
        ("valid.epub", "Book/illustration.svg"),
        ("example.docx", "[Content_Types].xml"),
        ("example.docx", "word/document.xml"),
        ("example.docx", "docProps/core.xml"),
        ("example.docx", "_rels/.rels"),
    ],
)
def test_internal_subset_forbidden_across_package_parts(filename, path):
    with ZipFile(FIXTURES / filename) as source:
        body = source.read(path) if path in source.namelist() else b"<doc/>"
    data = archive(filename, {path: b"<!DOCTYPE doc [<!ELEMENT doc ANY>]>" + body})
    with pytest.raises(InvalidBook):
        validate(data, filename.split(".")[-1], LIMIT)


def test_xhtml_mime_type_checked_even_without_a_known_extension():
    with ZipFile(FIXTURES / "valid.epub") as source:
        opf = source.read("Book/package.opf").replace(b"text.xhtml", b"text.part")
    data = archive(
        "valid.epub",
        {"Book/package.opf": opf, "Book/text.part": b"<!DOCTYPE html []><html/>"},
    )
    with pytest.raises(InvalidBook):
        validate(data, "epub", LIMIT)


@pytest.mark.parametrize(
    "part",
    [
        '<Default Extension="part" ContentType="application/xml"/>',
        '<Override PartName="/word/data.part" ContentType="application/custom+xml"/>',
    ],
)
def test_docx_checks_xml_content_type_for_custom_parts(part):
    with ZipFile(FIXTURES / "example.docx") as source:
        types = source.read("[Content_Types].xml").replace(b"</Types>", part.encode() + b"</Types>")
    data = archive(
        "example.docx",
        {"[Content_Types].xml": types, "word/data.part": b"<!DOCTYPE doc><doc/>"},
    )
    with pytest.raises(InvalidBook):
        validate(data, "docx", LIMIT)


@pytest.mark.parametrize(
    "body",
    [
        '<xi:include xmlns:xi="http://www.w3.org/2001/XInclude" href="ref.xml"/>',
        '<?xml-stylesheet type="text/xsl" href="https://example.invalid/style.xsl"?>',
        '<image xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="//example.invalid/img"/>',
        '<img src="https&#58;//example.invalid/img"/>',
        '<p xml:base="https://example.invalid/">Test</p>',
    ],
)
def test_external_xml_resource_is_refused(body):
    data = archive("valid.epub", {"Book/text.xhtml": f"<html><body>{body}</body></html>"})
    with pytest.raises(InvalidBook):
        validate(data, "epub", LIMIT)


@pytest.mark.parametrize(
    "attributes",
    [
        'TargetMode="Exter&#110;al" Target="example.xml"',
        'Target="https://example.invalid/image.png"',
        'Target="file:///example.invalid"',
    ],
)
def test_docx_relationship_references_are_checked_as_xml(attributes):
    rels = f"<Relationships><Relationship {attributes}/></Relationships>"
    data = archive("example.docx", {"word/_rels/document.xml.rels": rels.encode("utf-16")})
    with pytest.raises(InvalidBook):
        validate(data, "docx", LIMIT)
