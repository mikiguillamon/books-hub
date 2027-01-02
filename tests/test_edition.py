"""Reproducible checks for web EPUB admission and metadata enrichment."""

import io
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from src.library.edition import prepare_edition, reading_fingerprint
from src.library.ingest import InvalidBook, validate
from src.library.kindle import check_attachment, payload_id
from tests.epub_sample import synthetic

LIMIT = 1_000_000
FIX = Path(__file__).parent / "fixtures"
OPF = "Book/package.opf"
PAGE = "Book/text.xhtml"
TOC = "Book/toc.xhtml"


def parts():
    with ZipFile(io.BytesIO(synthetic())) as src:
        return {name: src.read(name) for name in src.namelist()}


def book(entries):
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        for path, content in entries.items():
            archive.writestr(ZipInfo(path), content)
    return data.getvalue()


def test_recovers_missing_container_and_xhtml_entities_without_changing_other_parts():
    entries = parts()
    del entries["META-INF/container.xml"]
    entries[PAGE] = entries[PAGE].replace(
        b"</p>", b"&nbsp;&euro;<![CDATA[&nbsp;]]><!-- &euro; --></p>"
    )
    original = book(entries)
    result, info = prepare_edition(original, {}, LIMIT)
    assert info["repaired"] and info["repairs"] == ["xhtml_entities", "container_descriptor"]
    assert reading_fingerprint(result)
    assert prepare_edition(result, {}, LIMIT)[0] == result
    with ZipFile(io.BytesIO(result)) as archive:
        assert b"Book/package.opf" in archive.read("META-INF/container.xml")
        assert b"&#160;&#8364;<![CDATA[&nbsp;]]><!-- &euro; -->" in archive.read(PAGE)
        assert all(archive.read(path) == entries[path] for path in (OPF, TOC, "Book/cover.png"))


@pytest.mark.parametrize("ambiguity", ["signed", "another_package", "unknown_entity"])
def test_repair_does_not_guess_at_content_or_change_a_signed_package(ambiguity):
    entries = parts()
    if ambiguity == "signed":
        entries["META-INF/signatures.xml"] = b"<signatures/>"
        del entries["META-INF/container.xml"]
    if ambiguity == "another_package":
        entries["Book/second.opf"] = entries[OPF]
        del entries["META-INF/container.xml"]
    if ambiguity == "unknown_entity":
        entries[PAGE] = entries[PAGE].replace(b"</p>", b"&nbsp;&unknown;</p>")
    with pytest.raises(InvalidBook):
        prepare_edition(book(entries), {}, LIMIT)


def test_enrichment_preserves_original_identifier_text_and_reading_order():
    entries = parts()
    entries[OPF] = (
        entries[OPF]
        .replace("<dc:creator>Taller Sintético</dc:creator>".encode(), b"")
        .replace(b"<dc:language>es</dc:language>", b"")
        .replace(b' properties="cover-image"', b"")
    )
    entries[PAGE] = entries[PAGE].replace(b'xml:lang="es"', b'xml:lang="ca-ES"')
    item = {
        "title": "Otro título",
        "author": "  Viajes &   <Relatos>  ",
        "language": "cat",
        "isbn": "0-306-40615-2",
        "url": "https://example.invalid/",
    }
    raw = book(entries)
    staged, info = prepare_edition(raw, item, LIMIT)
    assert raw == book(entries) and raw != staged
    assert payload_id(raw) == payload_id(staged)
    assert prepare_edition(raw, item, LIMIT) == (staged, info)
    assert info == {
        "title": "Ensayo de biblioteca MCP con portada",
        "author": "Viajes & <Relatos>",
        "language": "ca",
        "isbn": "9780306406157",
        "chapters": 1,
        "toc": True,
        "cover": True,
        "enriched": ["creator", "language", "identifier", "cover"],
        "warnings": [],
        "repaired": False,
    }
    assert "example.invalid" not in json.dumps(info)
    check_attachment(staged, info)
    with ZipFile(io.BytesIO(staged)) as archive:
        opf = archive.read(OPF)
        assert b"Viajes &amp; &lt;Relatos&gt;" in opf and b"urn:example:library:smoke" in opf
        assert archive.read(PAGE) == entries[PAGE] and archive.read(TOC) == entries[TOC]
    assert prepare_edition(staged, item, LIMIT)[0] == staged
    with pytest.raises(InvalidBook):
        prepare_edition(raw, item, len(raw))


def test_keep_embedded_metadata_and_flag_conflicting_edition():
    raw, _ = prepare_edition(synthetic(), {"isbn": "9780306406157"}, LIMIT)
    result, info = prepare_edition(
        raw, {"language": "en", "isbn": "9783161484100", "author": "Otro autor"}, LIMIT
    )
    assert result == raw and info["enriched"] == []
    assert info["warnings"] == ["language_mismatch", "isbn_mismatch"]
    assert info["language"] == "es" and info["author"] == "Taller Sintético"


def test_repair_and_local_cover_quality():
    raw = (FIX / "repair.epub").read_bytes()
    staged, info = prepare_edition(raw, {}, LIMIT)
    assert staged != raw and info["repaired"] and info["warnings"] == ["check_cover"]
    for cover in (None, b"broken"):
        assert not prepare_edition(synthetic(cover=cover), {}, LIMIT)[1]["cover"]


def test_reject_ambiguous_spine_and_flag_reordered_index():
    entries = parts()
    entries[OPF] = (
        entries[OPF]
        .replace(
            b"</manifest>",
            b'<item id="end" href="end.xhtml" media-type="application/xhtml+xml"/></manifest>',
        )
        .replace(b"</spine>", b'<itemref idref="end"/></spine>')
    )
    entries["Book/end.xhtml"] = entries[PAGE]
    entries[TOC] = entries[TOC].replace(b"<ol>", b'<ol><li><a href="end.xhtml">Fin</a></li>')
    info = prepare_edition(book(entries), {}, LIMIT)[1]
    assert info["chapters"] == 2 and not info["toc"] and "check_toc" in info["warnings"]
    entries[OPF] = entries[OPF].replace(b'idref="end"', b'idref="text"')
    with pytest.raises(InvalidBook):
        prepare_edition(book(entries), {}, LIMIT)


def test_epub2_ncx_and_recovered_cover():
    entries = parts()
    entries[OPF] = (
        entries[OPF]
        .replace(b'version="3.0"', b'version="2.0"')
        .replace(b' properties="cover-image"', b"")
        .replace(
            b'href="toc.xhtml" media-type="application/xhtml+xml" properties="nav"',
            b'href="index.ncx" media-type="application/x-dtbncx+xml"',
        )
        .replace(b"<spine>", b'<spine toc="toc">')
    )
    del entries[TOC]
    entries["Book/index.ncx"] = (
        b'<ncx><navMap><navPoint><content src="text.xhtml"/></navPoint></navMap></ncx>'
    )
    staged, info = prepare_edition(book(entries), {}, LIMIT)
    assert info["toc"] and info["enriched"] == ["cover"]
    check_attachment(staged, info)


def test_do_not_modify_signed_package():
    entries = parts()
    entries["META-INF/signatures.xml"] = b"<signatures/>"
    raw = book(entries)
    staged, info = prepare_edition(raw, {"isbn": "9780306406157"}, LIMIT)
    assert staged == raw and not info["isbn"] and not info["enriched"]


@pytest.mark.parametrize(
    "body",
    [
        '<svg:script xmlns:svg="http://www.w3.org/2000/svg"/>',
        '<a href="javascript&#58;void(0)">X</a>',
        '<img src="local.png" onload="void(0)"/>',
        '<meta http-equiv="refresh" content="0"/>',
        "<form/>",
        "<p>" * 129 + "</p>" * 129,
    ],
)
def test_reject_active_or_excessive_xml_after_decoding(body):
    entries = parts()
    entries[PAGE] = f"<html><body>{body}</body></html>".encode("utf-16")
    with pytest.raises(InvalidBook):
        validate(book(entries), "epub", LIMIT)


@pytest.mark.parametrize(
    "name", ["Book/%74ext.xhtml", "..%2fother", "Book/./test", "Book/sub%2Ejs"]
)
def test_reject_zip_aliases_and_encoded_paths(name):
    with pytest.raises(InvalidBook):
        prepare_edition(book(parts() | {name: b""}), {}, LIMIT)


def test_reject_excessive_deflate_ratio():
    raw = io.BytesIO(book(parts()))
    with ZipFile(raw, "a") as archive:
        archive.writestr("payload", b"0" * 2_000_000, compress_type=ZIP_DEFLATED)
    with pytest.raises(InvalidBook):
        prepare_edition(raw.getvalue(), {}, LIMIT)


@pytest.mark.parametrize(("target", "ok"), [("first", True), ("missing", False)])
def test_fragment_index_checks_the_referenced_chapter(target, ok):
    entries = parts()
    entries[PAGE] = entries[PAGE].replace(b"<p>", b'<p id="first">')
    entries[TOC] = entries[TOC].replace(b"text.xhtml", f"text.xhtml#{target}".encode())
    assert prepare_edition(book(entries), {}, LIMIT)[1]["toc"] is ok


@pytest.mark.parametrize(
    "css",
    [
        '@import "https://example.invalid/a.css";',
        "body{background:url(//example.invalid/)}",
        r"body{background:u\72 l(https://example.invalid/a.png)}",
        r"body{background:url(\68 ttps://example.invalid/a.png)}",
    ],
)
def test_block_remote_css_resources_in_stylesheets_and_inline(css):
    entries = parts()
    with pytest.raises(InvalidBook):
        validate(book(entries | {"Book/style.css": css.encode()}), "epub", LIMIT)
    entries[PAGE] = f"<html><head><style>{css}</style></head></html>".encode("utf-16")
    with pytest.raises(InvalidBook):
        validate(book(entries), "epub", LIMIT)


def test_allow_local_css_resources_and_utf16_markup():
    entries = parts()
    entries[PAGE] = '<html><body style="background:url(cover.png)"/></html>'.encode("utf-16")
    entries["Book/style.css"] = b"body{background:url('./cover.png')}"
    raw = book(entries)
    assert validate(raw, "epub", LIMIT) == raw


def test_reject_inconsistent_zip_directory_and_trailing_data():
    raw = synthetic()
    end = raw.rindex(b"PK\x05\x06")
    for damaged in (raw[: end + 10] + b"\x00\x00" + raw[end + 12 :], raw + b"trailing"):
        with pytest.raises(InvalidBook):
            validate(damaged, "epub", LIMIT)


def test_recover_blank_title_and_explicit_language_from_offer():
    entries = parts()
    entries[OPF] = (
        entries[OPF]
        .replace(b"Ensayo de biblioteca MCP con portada", b"")
        .replace(b"<dc:language>es</dc:language>", b"")
    )
    entries[PAGE] = entries[PAGE].replace(b'xml:lang="es"', b"")
    staged, info = prepare_edition(
        book(entries), {"title": "  Les  illes  ", "language": "cat"}, LIMIT
    )
    assert info["title"] == "Les illes" and info["language"] == "ca"
    assert info["enriched"] == ["title", "language"]
    check_attachment(staged, info)


@pytest.mark.parametrize("kind", [b"text/html", b"application/octet-stream", b"image/png"])
def test_web_editions_require_content_documents_in_the_spine(kind):
    entries = parts()
    entries[OPF] = entries[OPF].replace(b"application/xhtml+xml", kind)
    with pytest.raises(InvalidBook):
        prepare_edition(book(entries), {}, LIMIT)


def test_epub3_accepts_one_declared_image_despite_a_dangling_legacy_hint():
    entries = parts()
    entries[OPF] = entries[OPF].replace(
        b"</metadata>", b'<meta name="cover" content="coverpage"/></metadata>'
    )
    raw = book(entries)
    staged, info = prepare_edition(raw, {}, LIMIT)
    assert staged == raw and info["cover"] and not info["warnings"]
    check_attachment(staged, info)
    # Once both references resolve, the choice requires human review.
    entries[OPF] = entries[OPF].replace(
        b"</manifest>", b'<item id="coverpage" href="other.png" media-type="image/png"/></manifest>'
    )
    entries["Book/other.png"] = entries["Book/cover.png"]
    staged, info = prepare_edition(book(entries), {}, LIMIT)
    assert not info["cover"] and info["warnings"] == ["check_cover"]


@pytest.mark.parametrize(
    "markup",
    [
        '<img src="../../image.png"/>',
        '<a href="../../file">Fuera</a>',
        '<img src="%252e%252e%252f%252e%252e%252fimage.png"/>',
        '<p style="background:url(../../file.png)"/>',
        '<a ping="https://example.invalid/">Enlace</a>',
    ],
)
def test_reject_outbound_or_escaping_resources(markup):
    entries = parts()
    entries[PAGE] = f"<html><body>{markup}</body></html>".encode()
    with pytest.raises(InvalidBook):
        validate(book(entries), "epub", LIMIT)


def test_compare_chapters_after_repackaging():
    entries = parts()
    original = reading_fingerprint(book(entries))
    entries[PAGE] = (
        entries[PAGE].replace(b"<p>", b'   <p class="calibre">').replace(b"el norte", b"el  norte")
    )
    assert reading_fingerprint(book(entries)) == original
    entries[PAGE] = entries[PAGE].replace(b"norte", b"sur")
    assert reading_fingerprint(book(entries)) != original
    entries[PAGE] = b"<html><body/></html>"
    with pytest.raises(InvalidBook):
        reading_fingerprint(book(entries))
