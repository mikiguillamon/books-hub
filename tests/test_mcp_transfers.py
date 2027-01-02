import io
import re
import struct
import zlib
from unittest.mock import Mock
from zipfile import ZIP_DEFLATED, ZipFile

import httpx
import pytest
from starlette.testclient import TestClient

from src.app import Identity, build
from src.library.attachment_http import REFERENCE_TOOLS, OriginPolicy
from src.library.cwa import CWAError
from src.library.ingest import ActiveBookContent, InvalidBook, digest, store, validate
from src.library.intake import MAX_IMPORT_BYTES
from src.library.kindle_inventory import inventory, record
from src.library.ledger import Ledger, job, now, reserve, transition
from src.library.service import Library
from src.library.worker import Worker
from src.providers import Catalog
from tests.epub_sample import synthetic
from tests.test_library import FIX, Reader, verify

HOST = "bridge:8000"
SOURCE = "attachments.example.invalid"
URL = f"https://{SOURCE}/download?sig=synthetic-secret"
EPUB = synthetic("Edición sintética de transferencia", "transfer")
PDF = (FIX / "complex.pdf").read_bytes()


def headers(key, **extra):
    return {"Authorization": f"Bearer {key * 32}", **extra}


def rpc(client, key, method, params, **extra):
    response = client.post(
        "/mcp",
        headers=headers(key, Accept="application/json, text/event-stream", **extra),
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
    )
    assert response.status_code == 200
    return response.json()["result"]


def call(client, key, tool_name, **args):
    return rpc(client, key, "tools/call", {"name": tool_name, "arguments": args})[
        "structuredContent"
    ]


def check_patch(client, key, path, offset, part, expected=200, **extra):
    response = client.patch(
        path,
        headers=headers(
            key,
            **{
                "Content-Type": "application/octet-stream",
                "Upload-Offset": str(offset),
                **extra,
            },
        ),
        content=part,
    )
    assert response.status_code == expected
    return response.json()


def user(ident, **kwargs):
    return Identity.model_validate(
        dict(name=f"reader{ident}", cwa_id=ident, password="synthetic", **kwargs)
    )


class CWA(Reader):
    def upload(self, path, library_id):
        assert library_id == self.owner
        self.uploads += 1
        self.raw = path.read_bytes()
        return "ticket"

    def get_book(self, book_id):
        return dict(super().get_book(book_id), title="Edición sintética de transferencia")

    def download(self, *args):
        return EPUB

    def update_cover(self, book_id, cover):
        self.cover = book_id, cover

    def update_metadata(self, book_id, changes):
        self.changes = book_id, changes

    def manage_shelves(self, action, shelf_id, book_id, name):
        self.shelf = action, shelf_id, book_id, name
        return {"id": 8}


@pytest.fixture
def setup(tmp_path):
    gateway = Mock(
        side_effect=lambda request: httpx.Response(
            200,
            headers={"content-type": "application/epub+zip", "content-length": str(len(EPUB))},
            stream=httpx.ByteStream(EPUB),
        )
    )
    mailer = Mock(enabled=True, sender="synthetic@example.invalid")
    mailer.send.return_value = "smtp_accepted"
    lib = Library(
        Ledger(tmp_path),
        {i: CWA(i) for i in [1, 2]},
        {},
        mailer,
        "http://127.0.0.1:18080",
        attachment_hosts=[SOURCE],
        attachment_transport=httpx.MockTransport(gateway),
    )
    sc = ["library:read", "library:import", "kindle:read", "kindle:send"]
    profiles = [
        user(
            1,
            panel="p" * 32,
            read="r" * 32,
            write="w" * 32,
            providers=True,
            provider_admin=True,
            mcp_credentials=[
                dict(
                    id="individual",
                    token="i" * 32,
                    kind="individual",
                    permissions=sc,
                    libraries=[1],
                    public_https=True,
                ),
                dict(
                    id="shared",
                    token="s" * 32,
                    kind="shared",
                    permissions=sc,
                    libraries=[1],
                    devices=[],
                ),
                dict(id="shared-read", token="b" * 32, kind="shared", permissions=["library:read"]),
                dict(
                    id="admin",
                    token="a" * 32,
                    kind="shared",
                    permissions=[
                        *sc,
                        "admin:manage",
                        "library:edit",
                        "library:download",
                        "library:organize",
                        "kindle:manage",
                        "library:delete",
                        "library:convert",
                        "providers:manage",
                    ],
                ),
            ],
        ),
        user(
            2,
            panel="o" * 32,
            read="d" * 32,
            mcp_credentials=[
                dict(id="other", token="x" * 32, kind="service", permissions=sc, libraries=[2]),
            ],
        ),
    ]

    def app():
        return TestClient(build(lib, profiles, [HOST], run_worker=False), base_url=f"http://{HOST}")

    yield lib, gateway, profiles, app
    lib.ledger.close()


def reference(**kwargs):
    return dict(
        library_id=1,
        idempotency_key="attached-ebook",
        file={
            "file_id": "file_synthetic",
            "download_url": URL,
            "file_name": "sample.epub",
            **kwargs,
        },
    )


def tick(lib, lane="all"):
    with lib.ledger.tx() as db:
        db.execute("UPDATE jobs SET due=0")
    return Worker(lib).tick(lane)


def historical_quarantine(lib, content):
    saved = store(lib.ledger.root, "quarantine", content, "blocked")
    with lib.ledger.tx() as db:
        j, _ = reserve(
            db,
            1,
            "import",
            "historic-attachment",
            {},
            "quarantined",
            {
                "library_id": 1,
                "source": "upload",
                "sha256": digest(content),
                "transfer": {"mode": "reference", "name": "attachment.epub"},
            },
        )
        transition(db, j, "quarantined", "invalid_document")
    return j["id"], saved


def test_revalidate_quarantined_epub_is_durable_and_uses_same_admission(setup):
    lib, source, _, app = setup
    content = rewrite_epub(EPUB, chapter=lambda data: data.replace(b"</p>", b"&nbsp;</p>"))
    original, saved = historical_quarantine(lib, content)
    lib.clients[1].download = lambda *args: lib.clients[1].raw
    args = dict(job_id=original, action="revalidate_import", idempotency_key="revalidate-original")
    with app() as client:
        assert "error" in call(client, "b", "library_manage_job", **args)
        assert call(client, "x", "library_manage_job", **args)["error"] == "not_found"
        recovery = call(client, "a", "library_manage_job", **args)["result"]
        assert recovery["state"] == "queued" and recovery["recovery_of"] == original
        retry = call(
            client, "a", "library_manage_job", **(args | {"idempotency_key": "another-key"})
        )
        assert retry["result"]["job_id"] == recovery["job_id"]
    with lib.ledger.tx() as db:
        transition(db, job(db, 1, recovery["job_id"]), "receiving")
        db.execute("UPDATE jobs SET created=? WHERE id=?", (now() - 1800, recovery["job_id"]))
    lib.ledger.close()
    lib.ledger = Ledger(lib.ledger.root)
    with app() as client:
        assert tick(lib, "download") and tick(lib, "effects") and tick(lib, "effects")
        checked = call(client, "a", "library_job_status", job_id=recovery["job_id"])["result"]
        assert checked["state"] == "ready", checked
        assert checked["repairs"] == ["xhtml_entities"]
        assert checked["sha256"] == digest(content) and saved.read_bytes() == content
        assert lib.clients[1].uploads == 1 and not lib.mailer.send.called and not source.called
        older = call(client, "a", "library_job_status", job_id=original)["result"]
        assert older["state"] == "quarantined" and older["recovery_job_id"] == checked["job_id"]


def test_revalidate_rejects_modified_quarantine_bytes(setup):
    lib, _, _, app = setup
    original, saved = historical_quarantine(lib, EPUB)
    saved.chmod(0o600)
    saved.write_bytes(EPUB + b"changed")
    with app() as client:
        started = call(
            client,
            "a",
            "library_manage_job",
            job_id=original,
            action="revalidate_import",
            idempotency_key="revalidate-synthetic",
        )["result"]
        assert tick(lib, "download")
        checked = call(client, "a", "library_job_status", job_id=started["job_id"])["result"]
        assert (checked["state"], checked["error"]) == ("failed", "storage_integrity")
        assert lib.clients[1].uploads == 0


def test_web_handoff_returns_private_download_and_official_upload_without_sending(setup):
    lib, _, _, app = setup
    with app() as client:
        output = call(client, "a", "library_download_book", book_id=9, kindle_web=True)["result"]
        assert output["download_path"] == "/files/9/epub"
        assert output["kindle_web"] == {
            "state": "manual_action",
            "upload_url": "https://www.amazon.es/sendtokindle",
            "max_file_bytes": 200_000_000,
            "add_to_library": True,
        }
        assert client.get(output["download_path"], headers=headers("a")).content == EPUB
        assert "error" in call(client, "b", "library_download_book", book_id=9, kindle_web=True)
        assert not lib.mailer.send.called


def rewrite_epub(book, *, chapter, ncx=None, large_member=None):
    out = io.BytesIO()
    with ZipFile(io.BytesIO(book)) as original, ZipFile(out, "w") as archive:
        for entry in original.infolist():
            data = original.read(entry)
            if entry.filename == "Book/text.xhtml":
                data = chapter(data)
            archive.writestr(entry, data)
        if ncx:
            archive.writestr("Book/legacy.ncx", ncx)
        if large_member:
            archive.writestr("Book/large.txt", large_member, compress_type=ZIP_DEFLATED)
    return out.getvalue()


XHTML11_MARKER = (
    b'<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" '
    b'"http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">\n'
)
NCX_MARKER = (
    b'<!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN" '
    b'"http://www.daisy.org/z3986/2005/ncx-2005-1.dtd">\n'
)


def book_with_empty_callback_and_font(
    *,
    function_body=b"",
    font_algorithm=b"http://www.idpf.org/2008/embedding",
    cipher_target=b"Book/demo.ttf",
):
    out = io.BytesIO()
    with ZipFile(io.BytesIO(EPUB)) as original, ZipFile(out, "w") as archive:
        for entry in original.infolist():
            data = original.read(entry)
            if entry.filename == "Book/text.xhtml":
                data = data.replace(b"</head><body>", b'</head><body onload="startup();">')
                data = data.replace(b"</head>", b'<script src="noop.js"></script></head>')
            elif entry.filename == "Book/package.opf":
                data = data.replace(b'<item id="text" ', b'<item id="text" properties="scripted" ')
                data = data.replace(
                    b"</manifest>",
                    b'<item id="font" href="demo.ttf" media-type="font/ttf"/>'
                    b'<item id="js" href="noop.js" media-type="text/javascript"/></manifest>',
                )
            archive.writestr(entry, data)
        archive.writestr("Book/noop.js", b"function startup() {" + function_body + b"}")
        archive.writestr("Book/demo.ttf", b"synthetic-font-placeholder")
        archive.writestr(
            "META-INF/encryption.xml",
            b'<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
            b'xmlns:e="http://www.w3.org/2001/04/xmlenc#">'
            b'<e:EncryptedData><e:EncryptionMethod Algorithm="' + font_algorithm + b'"/>'
            b'<e:CipherData><e:CipherReference URI="'
            + cipher_target
            + b'"/></e:CipherData></e:EncryptedData></encryption>',
        )
    return out.getvalue()


def test_mcp_stages_a_static_copy_and_keeps_original(setup):
    lib, source, _, app = setup
    book = book_with_empty_callback_and_font()
    source.side_effect = lambda _: httpx.Response(200, stream=httpx.ByteStream(book))
    lib.clients[1].download = lambda *args: lib.clients[1].raw
    with app() as client:
        queued = call(client, "a", "library_import_file", **reference(), delivery="none")["result"]
        assert tick(lib, "download") and tick(lib, "effects") and tick(lib, "effects")
        result = call(client, "a", "library_job_status", job_id=queued["job_id"])["result"]
        assert result["state"] == "ready", result
        assert result["repaired"] and result["sha256"] == digest(book)
        assert (lib.ledger.root / "originals" / f"{digest(book)}.epub").read_bytes() == book
        with ZipFile(io.BytesIO(lib.clients[1].raw)) as archive:
            assert "Book/noop.js" not in archive.namelist()
            assert b"onload=" not in archive.read("Book/text.xhtml")
            assert archive.read("Book/demo.ttf") == b"synthetic-font-placeholder"


def test_active_code_and_encrypted_non_font_content_remain_blocked():
    with pytest.raises(ActiveBookContent):
        validate(
            book_with_empty_callback_and_font(function_body=b"return 123;"), "epub", 30_000_000
        )
    with pytest.raises(InvalidBook):
        validate(
            book_with_empty_callback_and_font(font_algorithm=b"urn:unknown"), "epub", 30_000_000
        )
    with pytest.raises(InvalidBook):
        validate(
            book_with_empty_callback_and_font(cipher_target=b"Book/text.xhtml"), "epub", 30_000_000
        )


def test_legacy_epub_is_available_and_editable_after_mcp_import(setup):
    lib, source, _, app = setup
    book = rewrite_epub(
        EPUB,
        chapter=lambda data: (
            XHTML11_MARKER + data.replace(b"<p>", b'<p title="One&nbsp;two">One&nbsp;')
        ),
        ncx=NCX_MARKER + b'<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"/>',
    )
    source.side_effect = lambda _: httpx.Response(200, stream=httpx.ByteStream(book))
    lib.clients[1].download = lambda *args: lib.clients[1].raw
    with app() as client:
        queued = call(client, "a", "library_import_file", **reference(), delivery="none")["result"]
        assert tick(lib, "download") and tick(lib, "effects") and tick(lib, "effects")
        result = call(client, "a", "library_job_status", job_id=queued["job_id"])["result"]
        assert result["state"] == "ready", result
        assert result["sha256"] == digest(book)
        assert lib.clients[1].raw == book and lib.clients[1].uploads == 1
        assert not result.get("delivery_ids") and not lib.mailer.send.called
        edit = call(
            client,
            "a",
            "library_update_metadata",
            book_id=result["book_id"],
            idempotency_key="tag-legacy-synthetic-epub",
            changes={"tags": ["Prueba sintética"]},
        )["result"]
        assert tick(lib, "effects")
        assert lib.clients[1].changes == (result["book_id"], {"tags": ["Prueba sintética"]})
        assert (
            call(client, "a", "library_job_status", job_id=edit["job_id"])["result"]["state"]
            == "ready"
        )


@pytest.mark.parametrize("delivery, expected", [("none", "ready"), ("rules", "review")])
def test_catalogue_epub_reaches_ready_without_a_kindle_cover(setup, delivery, expected):
    lib, source, _, app = setup
    book = (FIX / "valid.epub").read_bytes()
    source.side_effect = lambda _: httpx.Response(200, stream=httpx.ByteStream(book))
    reader = lib.clients[1]
    reader.download = lambda *args: reader.raw
    reader.get_book = lambda book_id: dict(
        Reader.get_book(reader, book_id), title="El viaje de la brújula"
    )
    with app() as client:
        queued = call(client, "a", "library_import_file", **reference(), delivery=delivery)[
            "result"
        ]
        assert tick(lib, "download") and tick(lib, "effects") and tick(lib, "effects")
        status = call(client, "a", "library_job_status", job_id=queued["job_id"])["result"]
        assert status["state"] == expected, status
        assert status["error"] == (None if expected == "ready" else "check_cover")
        assert status["book_id"] == 5
        assert "check_cover" in status["quality"]["warnings"]
        assert not lib.mailer.send.called


@pytest.mark.parametrize(
    ("formats", "download", "expected"),
    [
        (["PDF"], PDF, ("ready", None)),
        (["PDF", "EPUB"], PDF + b"x", ("review", "edition_mismatch")),
        (["EPUB"], EPUB, ("review", "check_original_format")),
    ],
)
def test_catalogue_pdf_verifies_the_original_format_and_bytes(setup, formats, download, expected):
    lib, source, _, app = setup
    reader = lib.clients[1]
    reader.get_book = lambda book_id: dict(Reader.get_book(reader, book_id), formats=formats)
    reader.download = Mock(return_value=download)
    source.side_effect = lambda _: httpx.Response(200, stream=httpx.ByteStream(PDF))
    with app() as client:
        queued = call(
            client,
            "a",
            "library_import_file",
            **reference(file_name="synthetic.pdf"),
            delivery="none",
        )["result"]
        assert tick(lib, "download") and tick(lib, "effects") and tick(lib, "effects")
        status = call(client, "a", "library_job_status", job_id=queued["job_id"])["result"]
        assert (status["state"], status["error"]) == expected
        assert status["book_id"] == 5 and reader.raw == PDF
        if "PDF" in formats:
            reader.download.assert_called_once_with(5, "PDF", lib.limit)
        assert not lib.mailer.send.called


@pytest.mark.parametrize(
    ("chapter", "member", "error"),
    [
        (
            lambda data: (
                XHTML11_MARKER.replace(b">\n", b' [<!ENTITY notAllowed "test">]>\n') + data
            ),
            None,
            "invalid_epub",
        ),
        (
            lambda data: XHTML11_MARKER.replace(b"www.w3.org", b"example.invalid") + data,
            None,
            "invalid_epub",
        ),
        (
            lambda data: XHTML11_MARKER + data.replace(b"<p>", b'<p title="&undefined;">'),
            None,
            "invalid_epub",
        ),
        (lambda data: data, b"zero" * 400_000, "decompression_limit_exceeded"),
    ],
)
def test_mcp_still_quarantines_unsafe_or_invalid_epubs(setup, chapter, member, error):
    lib, source, _, app = setup
    book = rewrite_epub(EPUB, chapter=chapter, large_member=member)
    source.side_effect = lambda _: httpx.Response(200, stream=httpx.ByteStream(book))
    with app() as client:
        queued = call(client, "a", "library_import_file", **reference(), delivery="none")["result"]
        assert tick(lib, "download")
        result = call(client, "a", "library_job_status", job_id=queued["job_id"])["result"]
        assert (result["state"], result["error"], result["error_phase"]) == (
            "quarantined",
            error,
            "admission",
        )
        assert result["diagnostic"]["component"] == "books_hub_admission"
        assert lib.clients[1].uploads == 0


def test_public_https_requires_an_explicit_grant(setup):
    _, _, _, app = setup
    with app() as client:
        edge = {"X-Library-Public-Mcp": "1", "X-Library-Read-Only": "1"}
        tools = rpc(client, "i", "tools/list", {}, **edge)["tools"]
        assert "library_upload_begin" in {tool["name"] for tool in tools}
        assert "library_admin_health" not in {tool["name"] for tool in tools}
        for key in ("s", "w", "a"):
            assert client.post("/mcp", headers=headers(key, **edge)).status_code == 403
        assert client.post("/mcp", headers=headers("p", **edge)).status_code == 401
        assert (
            client.post("/mcp", headers=headers("i", **{"X-Library-Read-Only": "1"})).status_code
            == 403
        )


@pytest.mark.parametrize("channel", ["mcp", "web"])
def test_owner_delete_requires_informed_approval_and_records_manual_action(tmp_path, channel):
    class Owner(CWA):
        def owner_preflight(self):
            return {"private_library": True, "non_admin": True, "roles": {"delete_books": True}}

        def get_book(self, book_id):
            if book_id in self.deleted:
                raise CWAError("cwa_not_found", 404)
            return super().get_book(book_id)

    owner = Owner(1)
    lib = Library(
        Ledger(tmp_path),
        {1: owner},
        {},
        Mock(enabled=False),
        "http://127.0.0.1:18080",
        owner_library_id=1,
    )
    lib.configure(1, "account", {"label": "Synthetic Amazon.es"})
    for kind, remote in (
        ("personal_document", "synthetic-personal-001"),
        ("purchase", "synthetic-purchase-001"),
    ):
        record(
            lib,
            1,
            remote,
            dict(
                remote_id=remote,
                remote_type=kind,
                presence="present",
                title="Edición sintética de transferencia",
                book_id=7,
                confirmed=True,
            ),
        )
    profile = user(
        1,
        panel="p" * 32,
        read="r" * 32,
        mcp_credentials=[
            dict(
                id="owner",
                kind="individual",
                token="a" * 32,
                permissions=["library:delete"],
            )
        ],
    )
    try:
        app = build(lib, [profile], [HOST], run_worker=False)
        edge = {"X-Library-Public-Mcp": "1", "X-Library-Read-Only": "1"}
        with TestClient(app, base_url="http://127.0.0.1:18080") as client:
            if channel == "mcp":

                def invoke(token, name, **args):
                    return rpc(
                        client,
                        token,
                        "tools/call",
                        {"name": name, "arguments": args},
                        Host=HOST,
                        **edge,
                    )["structuredContent"]

                proposal = invoke(
                    "a", "library_delete_book", book_id=7, idempotency_key="delete-0001"
                )
                ident = proposal["result"]["job_id"]
                assert proposal["result"]["correlation_id"] == proposal["correlation_id"]
                targets = proposal["result"]["kindle_deletion"]["targets"]
                assert [item["remote_id"] for item in targets] == ["synthetic-personal-001"]
                args = dict(job_id=ident, action="approve", idempotency_key="approve-0001")
                assert invoke("r", "library_manage_job", **args)["error"] == "read_only"
                assert (
                    invoke("a", "library_manage_job", **args)["error"]
                    == "kindle_delete_confirmation_required"
                )
                assert not tick(lib)
                assert (
                    invoke("a", "library_manage_job", **args, confirm_kindle=True)["result"][
                        "state"
                    ]
                    == "queued"
                )
            else:
                origin = {"Origin": "http://127.0.0.1:18080"}
                auth = client.post(
                    "/control", headers=origin, data={"action": "login", "key": "p" * 32}
                )
                csrf = re.search(r'name="csrf" value="([^"]+)"', auth.text)[1]
                review = client.post(
                    "/control",
                    headers=origin,
                    data={
                        "action": "propose_delete",
                        "book_id": "7",
                        "key": "delete-0001",
                        "csrf": csrf,
                    },
                )
                assert "puede hacerte perder el progreso" in review.text
                approval_form = review.text.split("Eliminar «", 1)[1]
                assert "synthetic-personal-001" in approval_form
                assert "synthetic-purchase-001" not in approval_form
                with lib.ledger.tx() as db:
                    ident = db.execute("SELECT id FROM jobs WHERE kind='delete'").fetchone()[0]
                form = {"action": "approve", "id": ident, "csrf": csrf}
                assert client.post("/control", headers=origin, data=form).status_code == 400
                assert not tick(lib)
                accepted = client.post(
                    "/control", headers=origin, data=form | {"confirm_kindle": "yes"}
                )
                assert accepted.status_code == 200
            assert tick(lib)
            assert owner.deleted == [7]
            result = lib.status(1, ident)
            assert result["state"] == "ready"
            assert result["kindle_deletion"]["state"] == "manual_action"
            assert result["kindle_deletion"]["local_deleted_at"]
            missing = dict(
                remote_id="synthetic-personal-001",
                remote_type="personal_document",
                presence="absent",
                confirmed=True,
            )
            reply = record(lib, 1, "report-absence-001", missing)
            assert reply == record(lib, 1, "report-absence-001", missing)
            assert lib.status(1, ident)["kindle_deletion"]["state"] == "owner_observed_absent"
            items = inventory(lib, 1)["items"]
            assert {item["remote_type"]: item["presence"] for item in items} == {
                "personal_document": "absent",
                "purchase": "present",
            }
            if channel == "mcp":
                assert (
                    invoke("a", "library_delete_book", book_id=7, idempotency_key="delete-0001")[
                        "result"
                    ]["job_id"]
                    == ident
                )
                assert (
                    invoke("a", "library_manage_job", **args, confirm_kindle=True)["result"][
                        "job_id"
                    ]
                    == ident
                )
            assert not tick(lib)
    finally:
        lib.ledger.close()


def test_native_mcp_discovery_and_verified_delivery(setup):
    lib, source, _, app = setup
    _, device = verify(lib)
    with app() as client:
        init = rpc(
            client,
            "i",
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "tests", "version": "1"},
            },
        )
        assert init["serverInfo"]["name"] == "books-hub"
        tools = {t["name"]: t for t in rpc(client, "i", "tools/list", {})["tools"]}
        assert tools["library_import_file"]["_meta"]["openai/fileParams"] == ["file"]
        file_schema = tools["library_import_file"]["inputSchema"]["$defs"]["Attachment"]
        assert set(file_schema["required"]) == {"file_id", "download_url"}
        assert "library_admin_health" not in tools
        assert "library_find_duplicates" not in tools
        assert call(client, "a", "library_admin_health")["result"]["ledger"] == "ok"
        assert call(client, "b", "library_import_file", **reference())["error"] == "denied"
        assert "library_import_file" not in {
            t["name"] for t in rpc(client, "b", "tools/list", {})["tools"]
        }
        assert (
            client.post(
                "/mcp",
                headers=headers(
                    "s",
                    **{
                        "x-library-read-only": "1",
                    },
                ),
            ).status_code
            == 403
        )
        assert (
            call(client, "i", "library_import_file", **(reference() | {"library_id": 2}))["error"]
            == "denied"
        )
        assert (
            call(
                client,
                "s",
                "library_import_file",
                **reference(),
                delivery="device",
                device_id=device,
            )["error"]
            == "denied"
        )
        params = dict(**reference(), delivery="device", device_id=device, sha256=digest(EPUB))
        queued = call(client, "i", "library_import_file", **params)["result"]
        assert queued["state"] == "queued" and URL not in str(queued)
        assert (
            call(client, "x", "library_job_status", job_id=queued["job_id"])["error"] == "not_found"
        )
        assert tick(lib, "download")
        assert tick(lib, "effects")
        assert tick(lib, "effects")
        result = call(client, "i", "library_job_status", job_id=queued["job_id"])["result"]
        assert result["state"] == "ready" and result["sha256"] == digest(EPUB)
        assert (lib.ledger.root / "originals" / f"{digest(EPUB)}.epub").read_bytes() == EPUB
        assert tick(lib, "effects")
        assert (
            call(client, "i", "library_job_status", job_id=result["delivery_ids"][0])["result"][
                "state"
            ]
            == "smtp_accepted"
        )
        assert (
            call(client, "i", "library_import_file", **params)["result"]["job_id"]
            == queued["job_id"]
        )
        duplicate = call(client, "s", "library_import_file", **reference())["result"]
        assert tick(lib, "download")
        assert (
            call(client, "s", "library_job_status", job_id=duplicate["job_id"])["result"][
                "duplicate_of"
            ]
            == queued["job_id"]
        )
        assert lib.mailer.send.call_count == 1
        assert lib.clients[1].uploads == 1
        with lib.ledger.tx() as db:
            assert db.execute(
                "SELECT event FROM audit WHERE event LIKE 'mcp/shared/shared/%'"
            ).fetchall()
            assert not any(URL in text for text in db.iterdump())
        assert source.call_count == 2


def test_reference_refresh_revocation_and_negative_responses(setup):
    lib, source, profiles, app = setup
    with app() as client:
        assert (
            call(
                client,
                "s",
                "library_import_file",
                **reference(
                    download_url="https://other.example.invalid/file",
                ),
            )["error"]
            == "attachment_source_denied"
        )
        assert (
            call(
                client,
                "s",
                "library_import_file",
                **reference(
                    file_name="../sample.epub",
                ),
            )["error"]
            == "invalid_filename"
        )
        queued = call(client, "s", "library_import_file", **reference())["result"]
    lib.ledger.close()
    lib.ledger = Ledger(lib.ledger.root)
    lib.transfers.pending.clear()
    with app() as client:
        ident = queued["job_id"]
        assert call(client, "s", "library_job_status", job_id=ident)["result"]["error"] == (
            "attachment_refresh_required"
        )
        refreshed = reference(download_url=f"https://{SOURCE}/download?sig=reissued")
        assert call(client, "s", "library_import_file", **refreshed)["result"]["job_id"] == ident
        source.side_effect = None
        source.return_value = httpx.Response(
            302, headers={"location": "https://other.example.invalid/a"}
        )
        assert tick(lib, "download")
        assert call(client, "s", "library_job_status", job_id=ident)["result"]["error"] == (
            "attachment_redirect_denied"
        )
        assert source.call_count == 1
        assert call(client, "s", "library_import_file", **refreshed)["result"]["job_id"] == ident
    profiles[0].mcp_credentials = [c for c in profiles[0].mcp_credentials if c.kind != "shared"]
    with app() as client:
        assert client.post("/mcp", headers=headers("s")).status_code == 401
        assert tick(lib, "download")
        assert call(client, "i", "library_job_status", job_id=ident)["result"]["error"] == (
            "credential_revoked"
        )
    assert source.call_count == 1


def test_binary_resumes_across_restart_and_binds_credential_and_checksum(setup):
    lib, _, _, app = setup
    content = PDF.replace(b"%%EOF", b"%synthetic padding\n" * 250_000 + b"%%EOF")
    assert len(content) > 4_000_000
    with app() as client:
        params = dict(
            library_id=1,
            idempotency_key="large-pdf",
            filename="sample.pdf",
            mime_type="application/pdf",
            size=len(content),
            sha256=digest(content),
            delivery="none",
            review=True,
        )
        result = call(client, "i", "library_upload_begin", **params)["result"]
        path = result["transfer_path"]
        assert re.fullmatch(r"/transfers/[a-f0-9]{32}", path)
        assert client.get(path, headers=headers("s")).status_code == 404
        assert client.get(path, headers=headers("x")).status_code == 404
        assert check_patch(client, "i", path, 1, b"x", 409)["error"] == "upload_offset"
        boundary = 3_000_000
        assert check_patch(client, "i", path, 0, content[:boundary])["offset"] == boundary
    lib.ledger.close()
    lib.ledger = Ledger(lib.ledger.root)
    with app() as client:
        assert client.get(path, headers=headers("i")).json()["offset"] == boundary
        assert check_patch(client, "i", path, 0, content[:boundary])["offset"] == boundary
        assert check_patch(client, "i", path, boundary, content[boundary:])["state"] == "review"
        assert check_patch(client, "i", path, boundary, content[boundary:])["state"] == "review"
        assert not list(lib.transfers.folder.iterdir())
        assert (
            call(
                client,
                "i",
                "library_manage_job",
                job_id=result["job_id"],
                action="continue_import",
                idempotency_key="continue-file",
            )["result"]["state"]
            == "queued"
        )
        assert tick(lib, "effects") and tick(lib, "effects")
        assert lib.clients[1].raw == content
        bad = call(
            client,
            "i",
            "library_upload_begin",
            **(
                params
                | {
                    "size": len(EPUB),
                    "filename": "different.epub",
                    "mime_type": "application/epub+zip",
                    "idempotency_key": "wrong-digest",
                    "sha256": "1" * 64,
                }
            ),
        )["result"]
        assert check_patch(client, "i", bad["transfer_path"], 0, EPUB, 400)["error"] == (
            "checksum_mismatch"
        )
        with lib.ledger.tx() as db:
            db.execute("UPDATE jobs SET created=? WHERE id=?", (now() - 901, bad["job_id"]))
        tick(lib, "download")
        assert client.get(bad["transfer_path"], headers=headers("i")).json()["state"] == "cancelled"


def test_interrupted_binary_admission_can_finish_without_resending_verified_chunks(setup):
    lib, _, _, app = setup
    with app() as client:
        result = call(
            client,
            "s",
            "library_upload_begin",
            library_id=1,
            idempotency_key="interrupt",
            filename="good.epub",
            size=len(EPUB),
            sha256=digest(EPUB),
        )["result"]
        ident = result["job_id"]
        with lib.ledger.tx() as db:
            transition(db, job(db, 1, ident), "receiving")
    lib.transfers.folder.mkdir()
    (lib.transfers.folder / ident).write_bytes(EPUB)
    lib.ledger.close()
    lib.ledger = Ledger(lib.ledger.root)
    with app() as client:
        assert (
            check_patch(client, "s", result["transfer_path"], len(EPUB), b"")["state"] == "queued"
        )


def test_catalogue_cover_metadata_rules_and_destructive_approval(setup):
    lib, source, _, app = setup
    _, device = verify(lib)

    def png_chunk(name, data):
        return (
            struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
        )

    png = (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 24, 32, 8, 2, 0, 0, 0))
        + png_chunk(b"IDAT", zlib.compress(b"\0" * (1 + 3 * 24) * 32))
        + png_chunk(b"IEND", b"")
    )
    source.side_effect = lambda _: httpx.Response(
        200,
        headers={"content-type": "image/png"},
        stream=httpx.ByteStream(png),
    )
    with app() as client:
        edit = call(
            client,
            "a",
            "library_update_metadata",
            book_id=9,
            idempotency_key="metadata-edit",
            changes={"title": "Synthetic title"},
        )["result"]
        assert edit["state"] == "queued" and tick(lib, "effects")
        assert lib.clients[1].changes == (9, {"title": "Synthetic title"})
        book_args = dict(
            book_id=9,
            idempotency_key="change-cover",
            file=reference(file_name="cover.png", mime_type="image/png")["file"],
        )
        cover = call(client, "a", "library_update_cover", **book_args)["result"]
        assert tick(lib, "download") and tick(lib, "effects")
        assert lib.clients[1].cover == (9, png)
        assert (
            call(client, "a", "library_job_status", job_id=cover["job_id"])["result"]["state"]
            == "ready"
        )
        assert (
            call(client, "a", "library_update_cover", **book_args)["result"]["job_id"]
            == cover["job_id"]
        )
        download = call(client, "a", "library_download_book", book_id=9)["result"]["download_path"]
        assert client.get(download, headers=headers("b")).status_code == 403
        assert client.get(download, headers=headers("a")).content == EPUB
        result = call(
            client,
            "a",
            "library_manage_shelves",
            action="rename",
            name="Synthetic",
            shelf_id=8,
            idempotency_key="rename-shelf",
        )["result"]
        assert result["state"] == "queued" and tick(lib, "effects")
        assert lib.clients[1].shelf == ("rename", 8, None, "Synthetic")
        removal = call(
            client, "a", "library_delete_shelf", shelf_id=8, idempotency_key="delete-shelf"
        )["result"]
        assert removal["state"] == "approval" and not tick(lib, "effects")
        assert (
            call(
                client,
                "a",
                "library_manage_job",
                job_id=removal["job_id"],
                action="continue_import",
                idempotency_key="cannot-approve",
            )["error"]
            == "denied"
        )
        rule = call(
            client,
            "a",
            "library_manage_delivery_rules",
            action="create",
            library_id=1,
            device_id=device,
            idempotency_key="rule-create",
        )["result"]
        args = dict(action="enable", rule_id=rule["rule_id"], idempotency_key="rule-enable")
        first = call(client, "a", "library_manage_delivery_rules", **args)["result"]
        assert call(client, "a", "library_manage_delivery_rules", **args)["result"] == first
        [configured] = call(client, "a", "library_list_delivery_rules")["result"]["rules"]
        assert configured["active"] == 1
        assert call(client, "s", "library_list_delivery_rules")["result"]["rules"] == []


def test_standalone_conversion_resumes_without_submitting_twice(setup):
    lib, _, _, app = setup
    profile = lib.clients[1]
    original = profile.get_book(9) | {"formats": ["PDF"]}
    profile.get_book = Mock(return_value=original)
    profile.convert = Mock(return_value="conversion-task")
    profile.conversion_status = Mock(return_value=("pending", 70))
    with app() as client:
        result = call(
            client,
            "a",
            "library_convert_book",
            book_id=9,
            source_format="pdf",
            idempotency_key="new-conversion",
        )["result"]
        assert tick(lib, "effects")
        with lib.ledger.tx() as db:
            assert job(db, 1, result["job_id"])["data"]["remote"] == "conversion-task"
    lib.ledger.close()
    lib.ledger = Ledger(lib.ledger.root)
    with app() as client:
        assert tick(lib, "effects")
        status = call(client, "a", "library_job_status", job_id=result["job_id"])["result"]
        assert status["state"] == "processing" and status["progress"] == 70
        profile.get_book.return_value = original | {"formats": ["PDF", "EPUB"]}
        profile.conversion_status.return_value = ("done", 100)
        assert tick(lib, "effects")
        status = call(client, "a", "library_job_status", job_id=result["job_id"])["result"]
        assert status["state"] == "ready" and status["sha256"] == digest(EPUB)
    profile.convert.assert_called_once_with(9, "PDF")


def test_provider_change_requires_administrator_and_replays_idempotently(setup):
    lib, _, _, app = setup
    lib.catalogs[1] = Catalog(FIX, None, lib.limit, scope="1")
    args = dict(provider="folder", enabled=False, idempotency_key="pause-provider")
    with app() as client:
        assert call(client, "s", "library_set_provider_enabled", **args)["error"] == "denied"
        first = call(client, "a", "library_set_provider_enabled", **args)["result"]
        assert first["state"] == "ready" and first["enabled"] is False
        assert lib.catalog(1).capabilities() == {}
        assert call(client, "a", "library_set_provider_enabled", **args)["result"] == first
        enabled = call(
            client,
            "a",
            "library_set_provider_enabled",
            **(
                args
                | {
                    "enabled": True,
                    "idempotency_key": "enable-provider",
                }
            ),
        )["result"]
        assert enabled["state"] == "ready" and "folder" in lib.catalog(1).capabilities()


def test_resend_requires_accepted_delivery_and_blocks_unresolved_effect(setup):
    lib, _, _, app = setup
    _, device = verify(lib)
    with app() as client:
        first = call(
            client,
            "i",
            "library_send_to_kindle",
            book_id=9,
            device_id=device,
            idempotency_key="first-delivery",
        )["result"]
        assert tick(lib, "effects")
        args = dict(
            delivery_id=first["job_id"],
            reason="Requested second copy",
            idempotency_key="first-resend",
        )
        second = call(client, "i", "library_resend_to_kindle", **args)["result"]
        lib.mailer.send.return_value = "uncertain"
        assert tick(lib, "effects")
        assert (
            call(client, "i", "library_job_status", job_id=second["job_id"])["result"]["state"]
            == "uncertain"
        )
        assert (
            call(
                client,
                "i",
                "library_resend_to_kindle",
                **(
                    args
                    | {
                        "delivery_id": second["job_id"],
                    }
                ),
            )["error"]
            == "resend_denied"
        )
        queued = call(
            client,
            "i",
            "library_resend_to_kindle",
            **(
                args
                | {
                    "idempotency_key": "blocked-resend",
                }
            ),
        )["result"]
        assert tick(lib, "effects")
        assert (
            call(client, "i", "library_job_status", job_id=queued["job_id"])["result"]["error"]
            == "delivery_unresolved"
        )
        assert lib.mailer.send.call_count == 2


def test_public_policy_handles_native_batch_url_and_disabled_keeps_binary(setup):
    lib, source, _, app = setup
    external = "https://bucket-abcdef.region.example.invalid/nuevo?sig=synthetic-secret-v2"
    with app() as client:
        params = reference(download_url=external, file_name="Edición sintética.epub")
        failure = call(client, "s", "library_import_file", **params)
        assert (failure["error"], failure["phase"]) == ("attachment_source_denied", "origin")
        assert source.call_count == 0
        with lib.ledger.tx() as db:
            assert (
                db.execute("SELECT 1 FROM jobs WHERE idem LIKE '%attached-ebook'").fetchone()
                is None
            )

        lib.transfers.policy = OriginPolicy("public_https", ())
        queued = call(client, "s", "library_import_file", **params, delivery="none", review=True)
        assert queued["result"]["correlation_id"] == queued["correlation_id"]
        assert tick(lib, "download")
        ident = queued["result"]["job_id"]
        checked = call(client, "s", "library_job_status", job_id=ident)["result"]
        assert checked["state"] == "review" and checked["sha256"] == digest(EPUB)

        batch = call(
            client,
            "s",
            "library_import_batch",
            library_id=1,
            idempotency_key="batch-example",
            delivery="none",
            files=[
                dict(params["file"], size=len(EPUB), sha256=digest(EPUB)),
                dict(params["file"], download_url="http://regional.example.invalid/book"),
            ],
        )
        first, second = batch["result"]["items"]
        assert first["state"] == "queued"
        assert second == {
            "error": "attachment_scheme_denied",
            "phase": "url",
            "correlation_id": batch["correlation_id"],
        }

        direct = dict(
            library_id=1,
            idempotency_key="direct-example",
            filename="edición.epub",
            download_url="https://files.regional.example.invalid/epub",
            reference_id="edition-1",
            size=len(EPUB),
            sha256=digest(EPUB),
            delivery="none",
        )
        assert call(client, "s", "library_import_from_url", **direct)["result"]["state"] == "queued"
        assert tick(lib, "download") and tick(lib, "download")
        assert source.call_count == 3

        lib.transfers.policy = OriginPolicy("disabled", ())
        tool_names = {t["name"] for t in rpc(client, "s", "tools/list", {})["tools"]}
        assert tool_names.isdisjoint(REFERENCE_TOOLS) and "library_upload_begin" in tool_names
        assert (
            call(client, "s", "library_import_from_url", **direct)["error"]
            == "attachment_source_disabled"
        )
        assert call(client, "b", "library_import_file", **params)["error"] == "denied"
        direct.pop("reference_id")
        direct.pop("download_url")
        direct.update(idempotency_key="binary-example", review=True)
        binary = call(client, "s", "library_upload_begin", **direct)["result"]
        assert check_patch(client, "s", binary["transfer_path"], 0, EPUB)["state"] == "cancelled"


def test_effective_limit_in_discovery_and_all_intake_routes(setup):
    lib, source, _, app = setup
    lib.limit = len(EPUB)
    too_large = len(EPUB) + 1
    options = dict(
        library_id=1, idempotency_key="over-effective-limit", size=too_large, sha256=digest(EPUB)
    )
    with app() as client:
        tools = {t["name"]: t for t in rpc(client, "a", "tools/list", {})["tools"]}
        for name in (
            "library_import_file",
            "library_import_batch",
            "library_import_from_url",
            "library_upload_begin",
        ):
            schema = tools[name]["inputSchema"]
            field = (
                schema["$defs"]["Attachment"]
                if name in ("library_import_file", "library_import_batch")
                else schema
            )
            size = field["properties"]["size"]
            assert next(
                item["maximum"] for item in size.get("anyOf", [size]) if item["type"] == "integer"
            ) == len(EPUB)
        file = reference(size=too_large)["file"]
        responses = [
            call(client, "a", "library_import_file", file=file, **options),
            call(
                client,
                "a",
                "library_import_batch",
                library_id=1,
                idempotency_key="batch-over-limit",
                files=[file],
            )["result"]["items"][0],
            call(
                client,
                "a",
                "library_import_from_url",
                reference_id="example",
                filename="example.epub",
                download_url=URL,
                **options,
            ),
            call(client, "a", "library_upload_begin", filename="example.epub", **options),
        ]
        for response in responses:
            assert response["error"] == "file_too_large"
            assert response["diagnostic"]["limit_bytes"] == len(EPUB)
            assert response["diagnostic"]["declared_bytes"] == too_large
        assert not source.called


def test_binary_finalize_accepts_the_offset_at_100_mb(setup):
    import hashlib

    lib, _, _, app = setup
    lib.limit = MAX_IMPORT_BYTES
    lib.transfers.folder.mkdir()
    specimen = lib.ledger.root / "large.pdf"
    with specimen.open("w+b") as output:
        output.write(b"%PDF-1.7\n")
        output.seek(MAX_IMPORT_BYTES - 6)
        output.write(b"%%EOF\n")
        output.seek(0)
        checksum = hashlib.file_digest(output, "sha256").hexdigest()
    with app() as client:
        queued = call(
            client,
            "a",
            "library_upload_begin",
            filename="large.pdf",
            size=MAX_IMPORT_BYTES,
            sha256=checksum,
            idempotency_key="resume-100-mb",
            delivery="none",
            library_id=1,
        )["result"]
        specimen.rename(lib.transfers.folder / queued["job_id"])
        result = check_patch(client, "a", queued["transfer_path"], MAX_IMPORT_BYTES, b"")
    assert result["state"] == "queued" and result["sha256"] == checksum
    assert result["offset"] == MAX_IMPORT_BYTES
    assert not list(lib.transfers.folder.iterdir())
    assert (lib.ledger.root / "originals" / (checksum + ".pdf")).stat().st_size == MAX_IMPORT_BYTES


def archive_with(*members, compression=ZIP_DEFLATED):
    stream = io.BytesIO()
    with ZipFile(stream, "w", compression=compression) as archive:
        for name, body in members:
            archive.writestr(name, body)
    return stream.getvalue()


@pytest.mark.parametrize(("extension", "book"), [("epub", EPUB), ("pdf", PDF)])
def test_zip_reference_and_direct_binary_share_the_book_identity(setup, extension, book):
    lib, source, _, app = setup
    wrapper = archive_with((f"Edición/Libro.{extension}", book), ("metadata.opf", b"auxiliary"))
    source.side_effect = lambda _: httpx.Response(
        200, headers={"content-type": "application/zip"}, stream=httpx.ByteStream(wrapper)
    )
    args = reference(mime_type="application/zip", size=len(wrapper), sha256=digest(wrapper))
    args["file"]["file_name"] = "books.zip"
    with app() as client:
        queued = call(client, "a", "library_import_file", delivery="none", **args)["result"]
        assert tick(lib, "download")
        staged = call(client, "a", "library_job_status", job_id=queued["job_id"])["result"]
        assert staged["state"] == "queued"
        assert staged["archive_sha256"] == digest(wrapper)
        assert staged["sha256"] == digest(book) and staged["format"] == extension
        assert (lib.ledger.root / "originals" / f"{digest(book)}.{extension}").read_bytes() == book
        direct = call(
            client,
            "a",
            "library_upload_begin",
            filename=f"book.{extension}",
            size=len(book),
            sha256=digest(book),
            idempotency_key="direct-copy",
            delivery="none",
            library_id=1,
        )["result"]
        duplicate = check_patch(client, "a", direct["transfer_path"], 0, book)
        assert duplicate["error"] == "duplicate" and duplicate["duplicate_of"] == queued["job_id"]
    assert lib.clients[1].uploads == 0


@pytest.mark.parametrize(
    ("members", "error"),
    [
        ([("a.epub", EPUB), ("b.pdf", PDF)], "zip_multiple_books"),
        ([("metadata.opf", b"metadata")], "zip_no_supported_book"),
        ([("../guide.pdf", PDF)], "invalid_zip"),
        ([("%2e%2e/guide.pdf", PDF)], "invalid_zip"),
        ([("subdir/archive.zip", b"nested")], "invalid_zip"),
        ([("subdir/Guide.pdf", PDF), ("subdir/guide.PDF", PDF)], "invalid_zip"),
        ([("a/b/c/d/guide.pdf", PDF)], "decompression_limit_exceeded"),
        ([("guide.pdf", b"0" * 500_000)], "decompression_limit_exceeded"),
        ([(f"{i}.txt", b"a") for i in range(65)], "decompression_limit_exceeded"),
    ],
)
def test_zip_rejects_entire_unsafe_or_ambiguous_intake(setup, members, error):
    lib, _, _, app = setup
    wrapper = archive_with(*members)
    with app() as client:
        upload = call(
            client,
            "a",
            "library_upload_begin",
            filename="batch.zip",
            size=len(wrapper),
            sha256=digest(wrapper),
            idempotency_key="bad-wrapper",
            delivery="none",
            library_id=1,
        )["result"]
        result = check_patch(client, "a", upload["transfer_path"], 0, wrapper)
        assert (result["state"], result["error"], result["error_phase"]) == (
            "failed",
            error,
            "admission",
        )
        assert result["diagnostic"]["component"] == "books_hub_admission"
    assert not list(lib.transfers.folder.iterdir())
    assert not (lib.ledger.root / "staging").exists()
    assert lib.clients[1].uploads == 0


def test_expired_reference_can_rotate_file_id_with_same_verified_digest(setup):
    lib, source, _, app = setup
    params = dict(**reference(), delivery="none", review=True, size=len(EPUB), sha256=digest(EPUB))
    source.side_effect = None
    source.return_value = httpx.Response(410)
    with app() as client:
        initial = call(client, "s", "library_import_file", **params)["result"]
        ident = initial["job_id"]
        assert tick(lib, "download")
        status = call(client, "s", "library_job_status", job_id=ident)["result"]
        assert (status["state"], status["error"], status["error_phase"]) == (
            "awaiting_file",
            "attachment_expired",
            "response",
        )
        assert status["diagnostic"]["retryable"]
        changed = dict(
            file_id="new-host-file-id", download_url=f"https://{SOURCE}/download?sig=new"
        )
        params["file"].update(changed)
        assert (
            call(client, "s", "library_import_file", **(params | {"sha256": "1" * 64}))["error"]
            == "key_conflict"
        )
        refreshed = call(client, "s", "library_import_file", **params)
        assert refreshed["result"]["job_id"] == ident
        assert refreshed["result"]["correlation_id"] == refreshed["correlation_id"]
        assert refreshed["correlation_id"] != initial["correlation_id"]
        source.return_value = httpx.Response(200, stream=httpx.ByteStream(EPUB))
        assert tick(lib, "download")
        assert call(client, "s", "library_job_status", job_id=ident)["result"]["sha256"] == digest(
            EPUB
        )
        assert call(client, "s", "library_import_file", **params)["result"]["job_id"] == ident
