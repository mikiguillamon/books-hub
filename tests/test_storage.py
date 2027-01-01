"""Synthetic one-page catalogs. No outbound traffic or reusable credentials."""

import json
from datetime import datetime
from unittest.mock import Mock, patch

import httpx
import pytest
from cryptography.fernet import Fernet

from src.library.ledger import Ledger
from src.providers import ProviderError
from src.providers.manager import Manager
from src.providers.registry import Config
from src.providers.remote import Remote
from src.providers.storage import OAI, S3, list_books, sign_s3

ENDPOINT = "https://store.example.invalid/books/"


def _dav_entry(href, status=200, resource=""):
    return f"""<response><href>{href}</href><propstat><prop>
        <resourcetype>{resource}</resourcetype><getetag>"v1"</getetag></prop>
        <status>HTTP/1.1 {status} Status</status></propstat></response>"""


def test_dav_only_successful_epub_children():
    name = "Taller%20-%20Br%C3%BAjula.spa.epub"
    entries = [
        _dav_entry("/books/" + name),
        _dav_entry(ENDPOINT + name),
        _dav_entry("/books/Brújula.epub", resource="<collection/>"),
        _dav_entry("/books/Brújula.epub", status=403),
        _dav_entry("/books/Brújula.es.pdf"),
        _dav_entry("/books/Brújula%2Ftitle.epub"),
        _dav_entry("/books/Brújula%5Ctitle.epub"),
        _dav_entry("/books/Brújula%252Ftitle.epub"),
        _dav_entry("/books/../Brújula.epub"),
        _dav_entry("/books/Brújula.epub?debug=1"),
        _dav_entry("/books/%2eBrújula.epub"),
        _dav_entry("/books-old/Brújula.epub"),
        _dav_entry("https://other.example.invalid/books/Brújula.epub"),
        _dav_entry("//store.example.invalid/books/Brújula.epub"),
    ]
    fetch = Mock(
        return_value=f'<multistatus xmlns="DAV:">{"".join(entries)}</multistatus>'.encode()
    )
    [item], more = list_books("webdav", ENDPOINT, "brujula", fetch)
    assert not more
    assert item["title"] == "Brújula" and item["author"] == "Taller" and item["language"] == "es"
    assert item["href"] == ENDPOINT + name
    assert item["etag"] == '"v1"'
    fetch.assert_called_once()
    assert fetch.call_args.args == (ENDPOINT,)
    assert fetch.call_args.kwargs["method"] == "PROPFIND"
    assert fetch.call_args.kwargs["headers"]["Depth"] == "1"
    assert b"resourcetype" in fetch.call_args.kwargs["content"]


def _bucket(names, truncated="false", etag="v1"):
    body = "".join(f"<Contents><Key>{n}</Key><ETag>{etag}</ETag></Contents>" for n in names)
    return (
        f'<ListBucketResult xmlns="{S3[1:-1]}"><IsTruncated>{truncated}</IsTruncated>'
        f"{body}</ListBucketResult>"
    ).encode()


def test_s3_names_are_keys_not_urls():
    name = "Taller - L'illa + mar.ca.epub"
    names = [
        name,
        "../mar.epub",
        ".mar.epub",
        "lib/mar.epub",
        "mar%20a.epub",
        "mar.pdf",
        "otra.epub",
    ]
    fetch = Mock(return_value=_bucket(names, "true"))
    [item], more = list_books("s3", ENDPOINT, "mar", fetch)
    assert more and item["language"] == "ca"
    assert item["href"] == ENDPOINT + "Taller%20-%20L%27illa%20%2B%20mar.ca.epub"
    fetch.assert_called_once_with(ENDPOINT + "?delimiter=%2F&list-type=2&max-keys=1000")
    fetch.return_value = _bucket([name], etag="v2")
    [other], more = list_books("s3", ENDPOINT, "mar", fetch)
    assert not more and other["external_id"] != item["external_id"]


def test_storage_capped_after_filtering():
    fetch = Mock(return_value=_bucket([f"Libro {i}.epub" for i in range(130)]))
    books, more = list_books("s3", ENDPOINT, "libro", fetch)
    assert len(books) == 100 and more
    [item], more = list_books("s3", ENDPOINT, "libro 129", fetch)
    assert item["title"] == "Libro 129" and not more


@pytest.mark.parametrize(
    "bad", ['W/"weak"', "*", '"one","two"', '"bad&#13;&#10;X: y"', '"x' + "a" * 257 + '"']
)
def test_untrusted_or_weak_etag_cannot_be_forwarded(bad):
    fetch = Mock(return_value=_bucket(["Libro.epub"], etag=bad))
    [item], _ = list_books("s3", ENDPOINT, "libro", fetch)
    assert "etag" not in item


def test_oai_dc_deleted_record_and_resume_token_are_never_followed():
    fetch = Mock(
        return_value=f"""
    <OAI-PMH xmlns="{OAI[1:-1]}" xmlns:oai_dc="http://www.openarchives.org/OAI/2.0/oai_dc/"
      xmlns:dc="http://purl.org/dc/elements/1.1/">
      <ListRecords>
        <record><header status="deleted"><identifier>old</identifier></header>
          <metadata><oai_dc:dc><dc:title>Obra anterior</dc:title></oai_dc:dc></metadata>
        </record>
        <record><header><identifier>oai:example.invalid:1</identifier></header>
          <metadata><oai_dc:dc>
            <dc:title> Obra   nueva </dc:title><dc:creator>Taller</dc:creator>
            <dc:language>eng</dc:language><dc:date>2023-02-01</dc:date>
            <dc:publisher>Editorial</dc:publisher>
            <dc:identifier>https://store.example.invalid/books/example.epub</dc:identifier>
            <dc:identifier>urn:isbn:9780306406157</dc:identifier>
          </oai_dc:dc></metadata>
        </record>
        <resumptionToken>https://other.example.invalid/</resumptionToken>
      </ListRecords>
    </OAI-PMH>""".encode()
    )
    [item], more = list_books("oai", ENDPOINT, "Obra", fetch)
    assert more and item == dict(
        title="Obra nueva",
        author="Taller",
        language="en",
        publisher="Editorial",
        year="2023",
        isbn="9780306406157",
        external_id="oai:example.invalid:1",
    )
    fetch.assert_called_once_with(ENDPOINT + "?verb=ListRecords&metadataPrefix=oai_dc")
    assert list_books("oai", ENDPOINT, "0-306-40615-2", fetch) == ([item], True)
    assert list_books("oai", ENDPOINT, "ausente", fetch) == ([], True)
    fetch.return_value = (
        f'<OAI-PMH xmlns="{OAI[1:-1]}"><error code="noRecordsMatch"/></OAI-PMH>'.encode()
    )
    assert list_books("oai", ENDPOINT, "ausente", fetch) == ([], False)


@pytest.mark.parametrize("kind", ["webdav", "s3", "oai"])
@pytest.mark.parametrize(
    "invalid",
    [
        b"not xml",
        b"<invalid/>",
        b'<!DOCTYPE test [<!ENTITY x "private">]><test>&x;</test>',
        b'<root xmlns="urn:bad"/>',
    ],
)
def test_malformed_and_unsafe_xml(kind, invalid):
    with pytest.raises(ProviderError, match="provider_unavailable"):
        list_books(kind, ENDPOINT, "book", Mock(return_value=invalid))


@pytest.mark.parametrize(
    "invalid",
    [
        b"x" * 1_000_001,
        b"<x>" * 33 + b"</x>" * 33,
        b"<x>" + b"<y/>" * 21_000 + b"</x>",
        b'<x xmlns="urn:' + b"x" * 257 + b'"/>',
    ],
)
def test_resource_limits(invalid):
    with pytest.raises(ProviderError, match="provider_limit"):
        list_books("webdav", ENDPOINT, "book", Mock(return_value=invalid))


@pytest.mark.parametrize(
    "endpoint", ["http://store.example.invalid/", ENDPOINT + "?x=1", ENDPOINT[:-1]]
)
def test_invalid_endpoints_are_rejected_before_fetch(endpoint):
    fetch = Mock()
    with pytest.raises(ProviderError, match="invalid_provider_config"):
        list_books("s3", endpoint, "book", fetch)
    fetch.assert_not_called()


def test_sigv4_list_objects_vector():
    # AWS GET Bucket example with synthetic host and key. Reference computed with node:crypto.
    credentials = dict(
        region="us-east-1",
        access_key="EXAMPLE",
        secret_key="synthetic",
    )
    url = "https://bucket.example.invalid/?prefix=J&max-keys=2"
    with patch("src.providers.storage.datetime") as clock:
        clock.now.return_value = datetime(2013, 5, 24)
        headers = sign_s3(url, json.dumps(credentials))
        signed = sign_s3(url, json.dumps(dict(credentials, session_token="temporary")))
        assert signed["x-amz-security-token"] == "temporary"
        assert ";x-amz-security-token," in signed["Authorization"]
        assert credentials["secret_key"] not in str(headers)
        assert headers["Authorization"].endswith(
            "Signature=701f65ed9ebd2a8b4a09bf4cf16a729ec1b3d2e07b72883d922faf4a3efda187"
        )
        assert signed["Authorization"] != headers["Authorization"]


@pytest.mark.parametrize(
    "bad",
    [
        "private",
        "[]",
        "{}",
        json.dumps(
            dict(
                region="region",
                access_key="id",
                secret_key="private",
                session_token="x\r\nY: z",
            )
        ),
    ],
)
def test_invalid_credentials_do_not_leak(bad):
    with pytest.raises(ProviderError, match="^invalid_provider_config$"):
        sign_s3(ENDPOINT, bad)


@pytest.mark.parametrize("kind", ["webdav", "s3"])
def test_private_storage_integration(tmp_path, kind):
    seen = []

    def server(request):
        seen.append((request.method, request.url.path))
        assert request.url.host == "store.example.invalid"
        assert request.headers["authorization"].startswith(
            "AWS4-HMAC-SHA256 " if kind == "s3" else "Basic "
        )
        if request.url.path.endswith(".epub"):
            assert request.headers["If-Match"] == '"v1"'
            return httpx.Response(200, content=b"synthetic download")
        if kind == "s3":
            assert request.url.params["list-type"] == "2"
            return httpx.Response(200, content=_bucket(["Libro.es.epub"], etag='"v1"'))
        assert request.method == "PROPFIND" and request.headers["Depth"] == "1"
        entry = _dav_entry("/books/Libro.es.epub")
        return httpx.Response(207, text=f'<multistatus xmlns="DAV:">{entry}</multistatus>')

    secret = (
        json.dumps(dict(region="region", access_key="reader", secret_key="synthetic"))
        if kind == "s3"
        else "reader:synthetic"
    )
    cfg = Config(
        name="storage",
        kind=kind,
        endpoint=ENDPOINT,
        auth="s3" if kind == "s3" else "basic",
        acquire=True,
        license="Synthetic",
    )
    ledger = Ledger(tmp_path)
    manager = Manager(ledger, 1024, Fernet.generate_key(), transport=httpx.MockTransport(server))
    try:
        version = manager.registry.save(1, cfg, {}, secret)
        reader = Remote(manager, 2, cfg, version)
        other = Remote(manager, 3, cfg, version)
        [item], more = reader.search("libro", "es", {"epub"}, 0)
        assert not more and item["action"] == "acquire"
        assert "etag" not in item and "href" not in item and secret not in repr(item)
        ticket = item["result_id"]
        with pytest.raises(ProviderError, match="result_not_found"):
            other.acquire(ticket)
        assert len(seen) == 1
        assert reader.resolve(ticket) == item
        assert reader.acquire(ticket)[1] == b"synthetic download"
        assert seen[-1] == ("GET", "/books/Libro.es.epub")
        manager.registry.save(1, cfg.model_copy(update={"enabled": False}), {}, previous=version)
        with pytest.raises(ProviderError, match="provider_disabled"):
            reader.acquire(ticket)
        assert len(seen) == 2
    finally:
        manager.close()
        ledger.close()
