import asyncio
import ipaddress
import json
import socket
import sqlite3
import ssl
import tempfile
from contextlib import asynccontextmanager
from mmap import mmap
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from src.library import attachment_http, transfers
from src.library.attachment_http import OriginPolicy, ReferenceTrace
from src.library.ledger import Ledger, Problem
from src.library.transfers import Transfers

PDF = b"%PDF-1.7\n" + b"synthetic-payload" * 1024
TARGET = "/Us%2Fer/artefact.pdf?X-Signature=synthetic-secret&n=1&n=2"
URL = "https://sub-13.region.example.invalid" + TARGET


def trace(policy="public_https"):
    return ReferenceTrace(
        "test-correlation", "library_import_file", {"id": "synthetic"}, policy, {}
    )


def transfer(transport=None, limit=len(PDF)):
    library = SimpleNamespace(limit=limit, ledger=SimpleNamespace(root=Path(tempfile.gettempdir())))
    return Transfers(library, (), "public_https", transport)


def fetch(client, url, details, audit):
    with client.fetch(url, details, audit) as (name, data):
        assert isinstance(data, mmap)
        return name, data[:]


@pytest.mark.parametrize(
    "url",
    [URL, "https://Books.Example.Invalid:443", "https://xn--caf-dma.example.invalid./get"],
)
def test_public_origin_without_registration(url):
    audit = trace()
    OriginPolicy("public_https", ()).check(url, audit)
    assert audit.origin == "allowed"
    assert audit.port == 443


def test_exact_allowlist_and_disabled_mode():
    policy = OriginPolicy("allowlist", [" Books.Example.Invalid. "])
    policy.check("https://BOOKS.example.invalid:443/a", trace())
    for deceptive in ("books.example.invalid.evil.invalid", "other.books.example.invalid"):
        with pytest.raises(Problem, match="attachment_source_denied"):
            policy.check(f"https://{deceptive}/a", trace())
    with pytest.raises(Problem, match="attachment_source_disabled"):
        OriginPolicy("disabled", ()).check(URL, trace())
    with pytest.raises(Problem, match="invalid_attachment_hosts"):
        OriginPolicy("allowlist", ())


@pytest.mark.parametrize(
    ("url", "error"),
    [
        ("http://files.example.invalid/a", "attachment_scheme_denied"),
        ("file:///var/synthetic.pdf", "attachment_scheme_denied"),
        ("https://files.example.invalid:1443/a", "attachment_port_denied"),
        ("https://files.example.invalid:0443/a", "attachment_invalid_url"),
        ("https://files.example.invalid:/a", "attachment_invalid_url"),
        ("https://person:token@files.example.invalid/a", "attachment_invalid_url"),
        ("https://files%2eexample.invalid/a", "attachment_invalid_hostname"),
        ("https://files.example.invalid/a#fragment", "attachment_invalid_url"),
        ("https://files.example.invalid/a/../escape", "attachment_invalid_url"),
        ("https://files.example.invalid/\na", "attachment_invalid_url"),
        ("https://files.example.invalid\\/a", "attachment_invalid_url"),
        ("https://exam-ple._file.invalid/a", "attachment_invalid_hostname"),
        ("https://0177.0.0.01/a", "attachment_invalid_hostname"),
        ("https://[::1]/a", "attachment_address_denied"),
        ("https://[::ffff:7f00:1]/a", "attachment_address_denied"),
        ("https://127.0.0.1/a", "attachment_address_denied"),
    ],
)
def test_strict_input(url, error):
    with pytest.raises(Problem, match=error):
        OriginPolicy("public_https", ()).check(url, trace())


def records(*ips):
    return [
        (
            socket.AF_INET if ipaddress.ip_address(ip).version == 4 else socket.AF_INET6,
            socket.SOCK_STREAM,
            0,
            "",
            (ip, 443),
        )
        for ip in ips
    ]


@pytest.mark.parametrize("ip", ["93.184.215.14", "2606:4700::1111"])
def test_dns_pinning_keeps_tls_name_and_exact_signed_target(monkeypatch, ip):
    lookups = []

    def dns(host, port, **kwargs):
        lookups.append((host, port, kwargs))
        # A hypothetical second resolution would return a different address.
        return records(ip if len(lookups) == 1 else "127.0.0.1")

    async def wire(self, request):
        assert request.method == "GET" and ipaddress.ip_address(
            request.url.host
        ) == ipaddress.ip_address(ip)
        assert request.url.raw_path == TARGET.encode()
        assert (
            request.headers["Host"]
            == request.extensions["sni_hostname"]
            == "sub-13.region.example.invalid"
        )
        assert "Authorization" not in request.headers and "Cookie" not in request.headers
        assert request.headers["Accept-Encoding"] == "identity"
        return httpx.Response(
            200, stream=httpx.ByteStream(PDF), headers={"Content-Type": "application/pdf"}
        )

    monkeypatch.setattr(attachment_http.socket, "getaddrinfo", dns)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", wire)
    audit = trace()
    assert fetch(transfer(), URL, {"name": "", "size": len(PDF)}, audit) == ("attachment.pdf", PDF)
    assert audit.dns == "resolved" and audit.addresses == "public"
    assert lookups == [("sub-13.region.example.invalid.", 443, {"type": socket.SOCK_STREAM})]


@pytest.mark.parametrize(
    "blocked",
    [
        "0.0.0.0",
        "127.0.0.1",
        "10.20.30.40",
        "100.100.100.200",
        "169.254.169.254",
        "192.0.2.1",
        "168.63.129.16",
        "239.1.1.1",
        "::1",
        "fc00::42",
        "fe80::42",
        "2001:db8::1",
        "::ffff:5db8:d70e",
        "64:ff9b::a00:1",
        "64:ff9b:1::a00:1",
        "2002:7f00:1::",
    ],
)
def test_mixed_dns_rejects_all_addresses_before_connecting(monkeypatch, blocked):
    monkeypatch.setattr(attachment_http, "_resolve", lambda _: records("93.184.215.14", blocked))

    async def no_connection(*args):
        pytest.fail("HTTPS started with a denied DNS answer")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", no_connection)
    audit = trace()
    with pytest.raises(Problem, match="attachment_address_denied"):
        fetch(transfer(), URL, {}, audit)
    assert (audit.phase, audit.dns, audit.addresses) == ("address", "resolved", "denied")


def test_dns_failure(monkeypatch):
    def failure(_):
        raise socket.gaierror(socket.EAI_NONAME, "synthetic DNS error")

    monkeypatch.setattr(attachment_http, "_resolve", failure)
    audit = trace()
    with pytest.raises(Problem, match="attachment_dns_failed"):
        fetch(transfer(), URL, {}, audit)
    assert (audit.phase, audit.dns) == ("dns", "failed")


@pytest.mark.parametrize(
    "destination", ["https://other.example.invalid/next", "https://127.0.0.1/private"]
)
def test_never_follows_redirects(destination):
    seen = []

    def respond(request):
        seen.append(request)
        return httpx.Response(302, headers={"Location": destination})

    audit = trace()
    with pytest.raises(Problem, match="attachment_redirect_denied"):
        fetch(transfer(httpx.MockTransport(respond)), URL, {}, audit)
    assert len(seen) == 1 and audit.redirected and audit.phase == "response"


@pytest.mark.parametrize(
    ("status", "headers", "content", "details", "error"),
    [
        (410, {}, b"", {}, "attachment_expired"),
        (403, {}, b"", {}, "attachment_refresh_required"),
        (200, {"content-type": "application/epub+zip"}, PDF, {}, "mime_mismatch"),
        (200, {"content-encoding": "gzip"}, PDF, {}, "attachment_encoding"),
        (206, {}, PDF, {}, "download_failed"),
        (200, {"content-range": "bytes 0-3/8"}, PDF, {}, "download_failed"),
        (200, {"content-length": "bad"}, PDF, {}, "download_failed"),
        (200, {"content-length": "0"}, b"", {}, "download_failed"),
        (200, {"content-type": "text/html"}, b"<html>Error</html>", {}, "unsupported_mime"),
        (200, {}, PDF + b"x", {}, "file_too_large"),
        (200, {"content-length": str(len(PDF) + 1)}, PDF, {}, "file_too_large"),
        (200, {"content-length": str(len(PDF))}, PDF[:-1], {}, "download_truncated"),
        (200, {}, PDF, {"size": len(PDF) - 1}, "file_size_mismatch"),
        (200, {"content-length": str(len(PDF))}, PDF, {"size": len(PDF) - 1}, "file_size_mismatch"),
        (200, {}, PDF, {"sha256": "0" * 64}, "checksum_mismatch"),
    ],
)
def test_download_response_failures(status, headers, content, details, error):
    mock = httpx.MockTransport(
        lambda req: httpx.Response(status, headers=headers, stream=httpx.ByteStream(content))
    )
    with pytest.raises(Problem, match=error):
        fetch(transfer(mock), URL, dict(name="attachment.pdf", **details), trace())


@pytest.mark.parametrize("advertised", [False, True])
@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_body_limit_and_temp_cleanup(tmp_path, advertised, delta):
    payload = (PDF + b"x")[: len(PDF) + delta]
    headers = (
        {"Content-Length": str(len(payload))} if advertised else {"Transfer-Encoding": "chunked"}
    )
    mock = httpx.MockTransport(
        lambda req: httpx.Response(200, headers=headers, stream=httpx.ByteStream(payload))
    )
    client = transfer(mock)
    client.ledger.root = tmp_path
    audit = trace()
    if delta > 0:
        with pytest.raises(Problem, match="file_too_large"):
            fetch(client, URL, {"name": "attachment.pdf"}, audit)
        assert audit.diagnostic["limit_bytes"] == len(PDF)
        assert audit.diagnostic["received_bytes"] == (0 if advertised else len(payload))
        assert URL not in str(audit.diagnostic)
    else:
        assert fetch(client, URL, {"name": "attachment.pdf"}, audit) == ("attachment.pdf", payload)
    assert not list(tmp_path.iterdir())


def test_tls_failure_gets_a_distinct_code():
    def fail(_):
        try:
            try:
                raise ssl.SSLCertVerificationError("synthetic TLS error")
            except ssl.SSLCertVerificationError:
                raise httpx.ConnectError("transport suppressed TLS context") from None
        except httpx.ConnectError as exc:
            raise httpx.ConnectError("connection failed") from exc

    audit = trace()
    with pytest.raises(Problem, match="attachment_tls_failed"):
        fetch(transfer(httpx.MockTransport(fail)), URL, {}, audit)
    assert audit.phase == "tls"


def test_deadline_and_cleanup_when_stream_stops(monkeypatch):
    timeout = asyncio.timeout
    closed = []

    @asynccontextmanager
    async def short_deadline(seconds):
        assert seconds == 55
        async with timeout(0.02):
            yield

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"%PDF-"
            await asyncio.sleep(10)

        async def aclose(self):
            closed.append(True)

    monkeypatch.setattr(transfers.asyncio, "timeout", short_deadline)
    mock = httpx.MockTransport(lambda _: httpx.Response(200, stream=Slow()))
    audit = trace()
    with pytest.raises(Problem, match="attachment_timeout"):
        fetch(transfer(mock), URL, {"name": "attachment.pdf"}, audit)
    assert closed and audit.phase == "download"


def test_migration_preserves_disabled_upgrade_and_public_new_default(tmp_path):
    old = tmp_path / "old"
    old.mkdir()
    with sqlite3.connect(old / "library.db") as db:
        from src.library.ledger import SCHEMA

        db.executescript(
            "\n".join(
                line
                for line in SCHEMA.splitlines()
                if not line.startswith("CREATE TABLE IF NOT EXISTS bridge_settings")
                and "name TEXT PRIMARY KEY, value TEXT NOT NULL" not in line
            )
        )
    fresh = tmp_path / "fresh"
    for _ in range(2):
        for root, expected in ((old, "disabled"), (fresh, "public_https")):
            ledger = Ledger(root)
            assert ledger.default_attachment_policy == expected
            ledger.close()


def test_audit_has_only_normalized_metadata(caplog):
    with caplog.at_level("INFO", logger="uvicorn.error"):
        audit = trace()
        OriginPolicy("public_https", ()).check(URL, audit)
        audit.record()
    assert "synthetic-secret" not in caplog.text and TARGET not in caplog.text
    event = json.loads(caplog.records[-1].getMessage().removeprefix("attachment_transfer "))
    assert event["hostname"] == "sub-13.region.example.invalid"
    assert event["correlation_id"] == "test-correlation"
