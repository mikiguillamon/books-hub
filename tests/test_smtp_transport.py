"""Wire-level SMTP and TLS tests. The peer holds only one synthetic message in memory."""

import base64
import os
import socket
import ssl
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from email import policy
from email.parser import BytesParser
from ipaddress import ip_address
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from src.library.mail import Mailer

HOST = "127.0.0.1"
BOOK = (Path(__file__).parent / "fixtures" / "valid.epub").read_bytes()
MESSAGE_ID = "<transport@example.invalid>"


@pytest.fixture(scope="module")
def server_tls():
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "SMTP test peer")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address(HOST))]), False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    scratch = Path(".audit")
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as root:
        ca = Path(root) / "peer.pem"
        ca.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        with tempfile.NamedTemporaryFile(dir=root) as private:
            private.write(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            private.flush()
            context.load_cert_chain(ca, private.name)
        yield context, ca


def connected_pair():
    # The default works in a sandbox without bind permissions. CI can also exercise TCP.
    if os.getenv("LIBRARY_TEST_SMTP_TCP") != "1":
        return socket.socketpair()
    with socket.create_server((HOST, 0)) as listener:
        listener.settimeout(5)
        client = socket.create_connection(listener.getsockname(), timeout=5)
        peer, _ = listener.accept()
        return client, peer


def exchange(peer, context, port, result):
    if port == 587:
        with peer.makefile("rwb", buffering=0) as plain:
            plain.write(b"220 loopback\r\n")
            assert plain.readline().upper().startswith(b"EHLO ")
            if result == "no_starttls":
                plain.write(b"250 loopback\r\n")
                assert not plain.readline()  # Never fall back to cleartext AUTH.
                return
            plain.write(b"250-loopback\r\n250 STARTTLS\r\n")
            assert plain.readline().upper() == b"STARTTLS\r\n"
            plain.write(b"220 Ready\r\n")

    if result == "untrusted":
        with pytest.raises(ssl.SSLError):
            context.wrap_socket(peer, server_side=True)
        return

    with (
        context.wrap_socket(peer, server_side=True) as tls,
        tls.makefile("rwb", buffering=0) as wire,
    ):
        if port == 465:
            wire.write(b"220 loopback\r\n")
        assert wire.readline().upper().startswith(b"EHLO ")
        wire.write(b"250-loopback\r\n250 AUTH PLAIN\r\n")
        auth = wire.readline()
        assert auth.startswith(b"AUTH PLAIN ")
        assert base64.b64decode(auth.split()[2]) == b"\0fixture\0synthetic"
        wire.write(b"235 Authenticated\r\n")
        assert wire.readline().lower() == b"mail from:<sender@example.invalid>\r\n"
        wire.write(b"250 Sender OK\r\n")
        assert wire.readline().lower() == b"rcpt to:<reader@example.invalid>\r\n"
        wire.write(b"250 Recipient OK\r\n")
        assert wire.readline().upper() == b"DATA\r\n"
        wire.write(b"354 Proceed\r\n")
        lines = []
        while (line := wire.readline()) != b".\r\n":
            assert line
            lines.append(line.removeprefix(b"."))
        if result == "timeout":
            # Withhold the final reply until the client's read timeout closes the connection.
            with suppress(BrokenPipeError, ConnectionResetError):
                assert not wire.readline()
        elif result != "disconnect":
            wire.write(f"{result} test reply\r\n".encode())
        return BytesParser(policy=policy.default).parsebytes(b"".join(lines))


@pytest.mark.parametrize(
    ("port", "result", "expected"),
    [
        (465, 250, "smtp_accepted"),
        (587, 250, "smtp_accepted"),
        (587, 451, "transient"),
        (587, 550, "permanent"),
        (587, "disconnect", "uncertain"),
        (587, "timeout", "uncertain"),
        (587, "no_starttls", "tls_error"),
        (587, "untrusted", "tls_error"),
        (465, "untrusted", "tls_error"),
    ],
)
def test_smtp_transport(server_tls, monkeypatch, port, result, expected):
    context, ca = server_tls
    if result != "untrusted":
        monkeypatch.setenv("SSL_CERT_FILE", str(ca))
    for k, v in dict(
        DELIVERY_ENABLED="true",
        SMTP_HOST=HOST,
        SMTP_PORT=str(port),
        SMTP_USER="fixture",
        SMTP_PASSWORD="synthetic",
        SMTP_FROM="sender@example.invalid",
        SMTP_MAX_BYTES="1000000",
    ).items():
        monkeypatch.setenv(k, v)

    client, peer = connected_pair()

    def connect(address, timeout, source_address):
        assert address == (HOST, port)
        client.settimeout(1 if result == "timeout" else 5)
        return client

    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(socket, "getfqdn", lambda: "loopback.invalid")
    with client, peer, ThreadPoolExecutor(max_workers=1) as pool:
        peer.settimeout(5)
        pending = pool.submit(exchange, peer, context, port, result)
        status = Mailer().send("reader@example.invalid", MESSAGE_ID, "epub", BOOK, "La canción")
        message = pending.result(timeout=6)
    assert status == expected
    if expected == "tls_error":
        assert message is None
    else:
        assert message["Message-ID"] == MESSAGE_ID
        (attachment,) = message.iter_attachments()
        assert attachment.get_content_type() == "application/epub+zip"
        assert attachment.get_filename() == "La cancion.epub"
        assert attachment.get_param("name") == attachment.get_filename()
        assert attachment.get_payload(decode=True) == BOOK


def test_pdf_attachment_uses_safe_catalog_title_without_changing_content(monkeypatch):
    from unittest.mock import patch

    from src.library.mail import attachment_title

    for key in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM"):
        monkeypatch.setenv(key, "sender@example.invalid")
    monkeypatch.setenv("SMTP_PORT", "465")
    monkeypatch.setenv("DELIVERY_ENABLED", "true")
    title = attachment_title("../La cancio\u0301n:\r\n del mar.PDF", 42)
    assert title == "La canción del mar"
    pdf = (Path(__file__).parent / "fixtures" / "complex.pdf").read_bytes()
    with patch("smtplib.SMTP_SSL") as smtp:
        server = smtp.return_value
        server.mail.return_value = server.rcpt.return_value = server.data.return_value = (250, b"")
        assert (
            Mailer().send("reader@example.invalid", MESSAGE_ID, "pdf", pdf, title)
            == "smtp_accepted"
        )
    message = BytesParser(policy=policy.default).parsebytes(server.data.call_args.args[0])
    assert message["Subject"] == "Documento personal"
    (attachment,) = message.iter_attachments()
    assert attachment.get_filename() == "La cancion del mar.pdf"
    assert attachment.get_param("name") == attachment.get_filename()
    assert attachment.get_content_type() == "application/pdf"
    assert attachment.get_payload(decode=True) == pdf


def test_attachment_name_fallback_and_bound():
    from src.library.mail import attachment_title

    for title in ("", "a" * 64 + ".pdf", "../", "\u202e"):
        assert attachment_title(title, 42) == "Libro 42"
    assert attachment_title("漢" * 100, 1) == "漢" * 46
