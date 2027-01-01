import io
import os
import re
import smtplib
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from src.library.ingest import InvalidBook, validate
from src.library.ledger import Ledger, Problem, job, now, transition, uid
from src.library.mail import Mailer
from src.library.service import Library
from src.library.worker import Worker
from src.mcp.tools import execute
from src.providers import Catalog, ProviderError
from tests.epub_sample import synthetic

FIX = Path(__file__).parent / "fixtures"
BOOK = (FIX / "valid.epub").read_bytes()


class Reader:
    def __init__(self, owner):
        self.owner = owner
        self.uploads = 0
        self.deleted = []
        self.version = "v1"

    def get_book(self, book_id):
        return dict(
            id=book_id,
            title="Ejemplo",
            authors=["Taller"],
            formats=["EPUB"],
            library_ids=[self.owner],
            languages=["spa"],
            shelf_ids=[10],
            last_modified=self.version,
        )

    def shelves(self):
        return []

    def upload(self, path, library_id):
        assert library_id == self.owner and path.read_bytes() == BOOK
        self.uploads += 1
        return "ticket"

    def upload_status(self, ticket):
        assert ticket == "ticket"
        return dict(state="done", book_id=5)

    def download(self, *args):
        return synthetic("Ejemplo")

    def libraries(self):
        return [dict(id=self.owner, kind="own", is_private=True, can_upload=True)]

    def delete_book(self, book_id):
        self.deleted.append(book_id)


@pytest.fixture()
def lib(tmp_path):
    mailer = Mock(enabled=True, sender="test@example.invalid")
    mailer.send.return_value = "smtp_accepted"
    catalog = Catalog(FIX, None, 1000000, scope="1")
    app = Library(
        Ledger(tmp_path),
        {i: Reader(i) for i in [1, 2]},
        {1: catalog},
        mailer,
        "http://127.0.0.1:18080",
    )
    yield app
    app.ledger.close()


def advance(lib):
    with lib.ledger.tx() as db:
        db.execute("UPDATE jobs SET due=0")
    assert Worker(lib).tick()


def verify(lib, owner=1, account=None, label="one"):
    account = account or lib.configure(owner, "account", dict(label=label))
    ident = lib.configure(
        owner,
        "device",
        dict(account=account, label=label, address=label + str(owner) + "@kindle.com"),
    )
    with pytest.raises(Problem):
        lib.send(owner, uid(), 1, ident)
    result = lib.send(owner, uid(), 1, ident, test=True)
    advance(lib)
    assert lib.status(owner, result["job_id"])["state"] == "smtp_accepted"
    assert not any(d["verified"] for d in lib.devices(owner) if d["id"] == ident)
    with zipfile.ZipFile(io.BytesIO(lib.mailer.send.call_args.args[3])) as z:
        code = re.search(rb"<strong>([A-F0-9]+)</strong>", z.read("code.xhtml"))[1].decode()
    with pytest.raises(Problem, match="invalid_code"):
        lib.decide(owner, result["job_id"], "confirm", "BAD")
    lib.decide(owner, result["job_id"], "confirm", code)
    lib.mailer.send.reset_mock()
    return account, ident


def test_account_and_identity_isolation(lib):
    account, d = verify(lib)
    _, other = verify(lib, 2)
    with pytest.raises(Problem):
        lib.configure(2, "device", dict(account=account, label="x", address="x@kindle.com"))
    with pytest.raises(Problem):
        lib.send(2, uid(), 1, d)
    assert d not in str(lib.devices(2)) and "@" not in str(lib.devices(1))
    first = lib.send(1, "same_key", 1, d)
    assert first == lib.send(1, "same_key", 1, d)
    with pytest.raises(Problem, match="key_conflict"):
        lib.send(1, "same_key", 2, d)
    second = lib.send(2, "same_key", 1, other)
    with pytest.raises(Problem):
        lib.status(1, second["job_id"])
    advance(lib)
    advance(lib)
    assert {c.args[0] for c in lib.mailer.send.call_args_list} == {
        "one1@kindle.com",
        "one2@kindle.com",
    }
    duplicate = lib.send(1, uid(), 1, d)
    advance(lib)
    assert lib.status(1, duplicate["job_id"])["duplicate_of"] == first["job_id"]
    assert lib.mailer.send.call_count == 2
    lib.send(1, uid(), 1, d, reason="Explicit repeat")
    advance(lib)
    assert lib.mailer.send.call_count == 3


def test_authorized_provider_to_rule_and_restart(lib, tmp_path):
    account, first = verify(lib)
    _, second = verify(lib, account=account, label="two")
    _, third = verify(lib, 2)
    for owner, ident, priority, language in [
        (1, first, 30, "spa"),
        (1, second, 20, "spa"),
        (2, third, 1, "spa"),
        (1, first, 1, "eng"),
    ]:
        rule = lib.configure(
            owner,
            "rule",
            dict(
                device_id=ident,
                library_id=owner,
                source="folder",
                shelf=10,
                priority=priority,
                language=language,
            ),
        )
        lib.configure(owner, "toggle_rule", dict(id=rule))
    found = execute(lib, (1, "read"), "library_find_external", {"query": "valid"})
    result_id = found["items"][0]["result_id"]
    resp = execute(
        lib,
        (1, "write"),
        "library_request_book",
        dict(result_id=result_id, library_id=1, idempotency_key="private_test"),
    )
    advance(lib)
    advance(lib)
    assert lib.clients[1].uploads == 1
    lib.ledger.close()
    lib.ledger = Ledger(tmp_path)
    advance(lib)
    advance(lib)
    assert lib.clients[1].uploads == 1
    assert (
        lib.mailer.send.call_count == 1 and lib.mailer.send.call_args.args[0] == "two1@kindle.com"
    )
    state = lib.status(1, resp["job_id"])
    assert state["state"] == "ready" and len(state["delivery_ids"]) == 1
    assert (tmp_path / "originals" / (state["sha256"] + ".epub")).read_bytes() == BOOK
    lib.catalogs[1] = Catalog(None, None, 100000)
    with pytest.raises(ProviderError, match="provider_disabled"):
        lib.catalog(1).search("book")


def test_tickets_and_quarantine(lib, tmp_path):
    def ticket():
        return lib.start_import(1, uid(), 1)["job_id"]

    bad = ticket()
    with pytest.raises(Problem):
        lib.receive(2, bad, "test.epub", BOOK)
    result = lib.receive(1, bad, "safe.epub", (FIX / "malicious.epub").read_bytes())
    assert result["state"] == "quarantined" and not Worker(lib).tick()
    assert len(list((tmp_path / "quarantine").iterdir())) == 1
    t = ticket()
    assert lib.receive(1, t, "../test.epub", BOOK)["state"] == "queued"
    with pytest.raises(Problem):
        lib.receive(1, t, "test.epub", BOOK)
    assert lib.receive(1, ticket(), "other.epub", BOOK)["duplicate_of"] == t
    expired = ticket()
    with lib.ledger.tx() as db:
        db.execute("UPDATE jobs SET created=0 WHERE id=?", (expired,))
    with pytest.raises(Problem):
        lib.receive(1, expired, "test.epub", BOOK)
    assert not (tmp_path.parent / "test.epub").exists()


@pytest.mark.parametrize(
    "filename",
    ["valid.epub", "repair.epub", "complex.pdf", "example.fb2", "example.mobi", "example.docx"],
)
def test_corpus(filename):
    data = (FIX / filename).read_bytes()
    fmt = filename.split(".")[-1]
    result = validate(data, fmt, 1000000)
    assert (result != data) == (filename == "repair.epub")
    assert validate(result, fmt, 1000000) == result
    with pytest.raises(InvalidBook):
        validate(data, fmt, len(data) - 1)
    with pytest.raises(InvalidBook):
        validate(data, "pdf" if fmt != "pdf" else "epub", 1000000)


def test_durable_ambiguous_and_retry(lib, tmp_path):
    _, dev = verify(lib)
    ident = lib.send(1, uid(), 2, dev)["job_id"]
    with lib.ledger.tx() as db:
        j = job(db, 1, ident)
        transition(db, j, "sending")
    lib.ledger.close()
    lib.ledger = Ledger(tmp_path)
    assert lib.status(1, ident)["state"] == "uncertain"
    assert not Worker(lib).tick()
    with pytest.raises(Problem):
        lib.decide(1, ident, "retry")
    lib.decide(1, ident, "retry", "Provider confirmed refusal")
    lib.mailer.send.side_effect = ["transient", "uncertain"]
    advance(lib)
    with lib.ledger.tx() as db:
        assert now() + 25 < job(db, 1, ident)["due"] <= now() + 45
    advance(lib)
    assert lib.status(1, ident)["state"] == "uncertain"
    assert not Worker(lib).tick()
    assert len({c.args[1] for c in lib.mailer.send.call_args_list}) == 1


def test_bounded_retries_and_revocation(lib):
    _, dev = verify(lib)
    ident = lib.send(1, uid(), 2, dev)["job_id"]
    lib.mailer.send.return_value = "transient"
    for _ in range(4):
        advance(lib)
    assert lib.status(1, ident)["state"] == "failed"
    lib.decide(1, ident, "retry", "Repaired destination")
    lib.configure(1, "toggle_device", dict(id=dev))
    advance(lib)
    assert lib.mailer.send.call_count == 4


def test_approval_owner_and_version(lib):
    ident = lib.propose(1, uid(), "delete", dict(book_id=7))["job_id"]
    assert not Worker(lib).tick()
    with pytest.raises(Problem):
        lib.decide(2, ident, "approve")
    lib.decide(1, ident, "approve")
    lib.clients[1].version = "changed"
    advance(lib)
    assert not lib.clients[1].deleted
    ident = lib.propose(1, uid(), "delete", dict(book_id=7))["job_id"]
    lib.decide(1, ident, "approve")
    advance(lib)
    assert lib.clients[1].deleted == [7]


@pytest.mark.parametrize(
    "data,expected",
    [
        (250, "smtp_accepted"),
        (421, "transient"),
        (550, "permanent"),
        (TimeoutError(), "uncertain"),
        (smtplib.SMTPServerDisconnected(), "uncertain"),
    ],
)
def test_smtp(data, expected):
    with (
        patch.dict(
            os.environ,
            SMTP_HOST="smtp.example.invalid",
            SMTP_FROM="test@example.invalid",
            SMTP_USER="example",
            SMTP_PASSWORD=uid(),
            DELIVERY_ENABLED="true",
        ),
        patch("smtplib.SMTP") as factory,
    ):
        connection = factory.return_value
        connection.mail.return_value = connection.rcpt.return_value = (250, b"")
        if isinstance(data, int):
            connection.data.return_value = (data, b"")
        else:
            connection.data.side_effect = data
        assert (
            Mailer().send("test@kindle.com", "<abc@example.invalid>", "epub", BOOK, "Libro")
            == expected
        )
        connection.starttls.assert_called_once()
        connection.login.assert_called_once()
        assert b"Message-ID: <abc@example.invalid>" in connection.data.call_args.args[0]


def test_shared_not_distribution_and_revocation(lib):
    _, dev = verify(lib)
    client = lib.clients[1]
    client.libraries = lambda: [dict(id=1, kind="shared", is_private=False, can_upload=True)]
    with pytest.raises(Problem, match="distribution_denied"):
        lib.send(1, uid(), 1, dev)
    lib.shared[1] = [1]
    queued = lib.send(1, uid(), 1, dev)
    lib.shared[1] = []
    advance(lib)
    assert lib.status(1, queued["job_id"])["error"] == "distribution_denied"
    lib.mailer.send.assert_not_called()


def test_cancel_before_post_and_reconcile(lib):
    ticket = lib.start_import(1, uid(), 1)["job_id"]
    lib.receive(1, ticket, "test.epub", BOOK)
    lib.decide(1, ticket, "cancel")
    second = lib.start_import(1, uid(), 1)["job_id"]
    assert lib.receive(1, second, "test.epub", BOOK)["state"] == "queued"
    with lib.ledger.tx() as db:
        transition(db, job(db, 1, second), "uncertain")
    lib.decide(1, second, "reconcile", "Verified in catalog")
    assert lib.status(1, second)["state"] == "reconciled"
    assert not Worker(lib).tick()


def test_panel_auth_and_binding(lib):
    from starlette.testclient import TestClient

    from src.app import Identity, build

    user = Identity(name="reader", password=uid(), cwa_id=1, panel=uid(), write=uid(), read=uid())
    base = "http://127.0.0.1:18080"
    app = build(lib, [user], ["127.0.0.1:18080"], False)
    with TestClient(app, base_url=base) as session:
        assert (
            session.post("/control", data={"action": "login", "key": user.panel}).status_code == 403
        )
        session.headers["Origin"] = base
        assert session.post("/control", files={"a": ("x", BOOK)}).status_code == 401
        assert (
            session.post("/control", data={"action": "login", "key": user.write}).status_code == 400
        )
        response = session.post("/control", data={"action": "login", "key": user.panel})
        assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
        csrf = re.search(r'name="csrf" value="([a-f0-9]+)"', response.text)[1]
        assert session.post("/control", data={"action": "account", "label": "A"}).status_code == 400
        assert (
            session.post(
                "/control", data={"action": "account", "label": "A", "csrf": csrf}
            ).status_code
            == 200
        )
        assert (
            session.post("/mcp", headers={"Authorization": "Bearer " + user.panel}).status_code
            == 401
        )
    with pytest.raises(Problem, match="identity_changed"):
        build(lib, [user.model_copy(update={"name": "different"})], ["127.0.0.1:18080"], False)


def test_one_writer_only(lib, tmp_path):
    with pytest.raises(BlockingIOError):
        Ledger(tmp_path)


def test_multiple_accounts_one_reader_and_reconciliation(lib):
    _, one = verify(lib)
    _, two = verify(lib, label="other")
    for destination in (one, two):
        item = lib.configure(1, "rule", dict(device_id=destination, library_id=1))
        lib.configure(1, "toggle_rule", dict(id=item))
    ticket = lib.start_import(1, uid(), 1)["job_id"]
    lib.receive(1, ticket, "test.epub", BOOK)
    for _ in range(4):
        advance(lib)
    assert len(lib.status(1, ticket)["delivery_ids"]) == 2
    assert {c.args[0] for c in lib.mailer.send.call_args_list} == {
        "one1@kindle.com",
        "other1@kindle.com",
    }


def test_process_exit_after_data_and_while_converting(lib, tmp_path):
    """Abruptly exit a separate local worker. Its mailer never opens a socket."""
    import subprocess
    import sys

    _, dev = verify(lib)
    ticket = lib.start_import(1, uid(), 1)["job_id"]
    lib.receive(1, ticket, "test.epub", BOOK)
    advance(lib)
    delivery = lib.send(1, uid(), 2, dev)["job_id"]
    lib.ledger.close()
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os,sys
from pathlib import Path
from unittest.mock import Mock
from src.library.worker import Worker
from src.library.ledger import Ledger
from src.library.service import Library
from tests.test_library import Reader
ledger=Ledger(Path(sys.argv[1]))
mail=Mock(enabled=True,sender="test@example.invalid")
mail.send.side_effect=lambda *a:os._exit(47)
lib=Library(ledger,{1:Reader(1)},{},mail,"https://panel.invalid")
Worker(lib).tick()
""",
            str(tmp_path),
        ],
        timeout=15,
        check=False,
    )
    lib.ledger = Ledger(tmp_path)
    assert process.returncode == 47
    assert lib.status(1, delivery)["state"] == "uncertain"
    advance(lib)
    assert lib.status(1, ticket)["state"] == "ready"
    assert not Worker(lib).tick()
    lib.mailer.send.assert_not_called()


def test_confirm_all_requires_private_proof_then_sends_each_format_once(lib):
    account = lib.configure(1, "account", {"label": "Personal"})
    kindle, ios = [
        lib.configure(
            1, "device", dict(account=account, label=label, address=label + "@kindle.com")
        )
        for label in ("ereader", "ios")
    ]
    proof = lib.send(1, uid(), None, kindle, test=True)["job_id"]
    advance(lib)
    with zipfile.ZipFile(io.BytesIO(lib.mailer.send.call_args.args[3])) as z:
        code = re.search(rb"<strong>([A-F0-9]+)</strong>", z.read("code.xhtml"))[1].decode()
    lib.mailer.send.reset_mock()
    for expected, library, token in (("distribution_denied", 2, code), ("invalid_code", 1, "BAD")):
        with pytest.raises(Problem, match=expected):
            lib.decide(1, proof, "confirm", token, auto_library=library)
    assert not any(d["verified"] for d in lib.devices(1))
    with lib.ledger.tx() as db:
        assert not db.execute("SELECT id FROM rules").fetchall()
    lib.decide(1, proof, "confirm", code, auto_library=1)
    with pytest.raises(Problem):
        lib.decide(1, proof, "confirm", code, auto_library=1)
    assert not next(d for d in lib.devices(1) if d["id"] == ios)["verified"]
    assert not lib.mailer.send.called
    reader = lib.clients[1]
    pdf = (FIX / "complex.pdf").read_bytes()
    book = reader.get_book(8) | {"formats": ["EPUB", "PDF"]}
    reader.get_book = Mock(return_value=book)
    reader.download = Mock(
        side_effect=lambda _, fmt, limit: pdf if fmt == "PDF" else synthetic("Ejemplo")
    )
    for fmt in ("epub", "pdf", "pdf"):
        assert (
            len(
                lib.automations(
                    1,
                    {"data": {"library_id": 1, "source": "upload", "format": fmt}, "id": uid()},
                    book,
                )
            )
            == 1
        )
        advance(lib)
    lib.mailer.send.assert_called_once()
    assert lib.mailer.send.call_args.args[2] == "epub"
    assert lib.mailer.send.call_args.args[4] == "Ejemplo"
    assert lib.mailer.send.call_args.args[0] == "ereader@kindle.com"
    assert all(call.args[1] == "EPUB" for call in reader.download.call_args_list)


def test_pdf_only_never_sent_even_with_legacy_rule(lib):
    _, dev = verify(lib)
    reader = lib.clients[1]
    book = reader.get_book(1) | {"formats": ["PDF"]}
    reader.get_book = Mock(return_value=book)
    reader.download = Mock()
    rule = lib.configure(1, "rule", dict(device_id=dev, library_id=1))
    with lib.ledger.tx() as db:
        db.execute("INSERT INTO pdf_rules VALUES(?)", (rule,))
    lib.configure(1, "toggle_rule", dict(id=rule))
    j = {"data": {"library_id": 1, "source": "upload", "format": "pdf"}, "id": uid()}
    assert lib.automations(1, j, book) == []
    with pytest.raises(Problem, match="conversion_required"):
        lib.send(1, uid(), 1, dev)
    reader.download.assert_not_called()
    lib.mailer.send.assert_not_called()


def test_synthetic_verification_has_valid_epub_identifier():
    from uuid import UUID

    from src.library.verification import challenge

    _, payload = challenge()
    assert validate(payload, "epub", 1000000) == payload
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        opf = archive.read("package.opf").decode()
        ident = re.search(r'<dc:identifier id="id">([^<]+)</dc:identifier>', opf)[1]
        assert UUID(ident).urn == ident


@pytest.mark.parametrize(
    "title,content,issue",
    [
        ("Ejemplo", BOOK, "check_title"),
        ("Document (2).epub", synthetic("Document (2).epub"), "check_title"),
        ("Ejemplo", synthetic("Ejemplo", cover=b"\x89PNG\r\n\x1a\n"), "check_cover"),
        ("document", synthetic("document"), "check_title"),
        ("Ejemplo", synthetic("Ejemplo", cover=None), "check_cover"),
        ("Ejemplo", synthetic("Ejemplo", cover=b"wrong"), "check_cover"),
    ],
)
def test_incomplete_edition_stops_before_smtp(lib, title, content, issue):
    _, dev = verify(lib)
    reader = lib.clients[1]
    reader.get_book = Mock(return_value=reader.get_book(1) | {"title": title})
    reader.download = Mock(return_value=content)
    ident = lib.send(1, uid(), 1, dev)["job_id"]
    advance(lib)
    result = lib.status(1, ident)
    assert (result["state"], result["error"], result["attempts"]) == ("review", issue, 0)
    lib.mailer.send.assert_not_called()


def test_repacked_epub_not_uploaded_twice(lib):
    first = lib.start_import(1, uid(), 1)["job_id"]
    lib.receive(1, first, "first.epub", BOOK)
    advance(lib)
    advance(lib)
    variant = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(BOOK)) as src, zipfile.ZipFile(variant, "w") as out:
        for name in src.namelist():
            out.writestr(name, src.read(name).replace(b"library:valid", b"library:changed"))
    assert variant.getvalue() != BOOK
    second = lib.start_import(1, uid(), 1)["job_id"]
    lib.receive(1, second, "new.epub", variant.getvalue())
    advance(lib)
    assert lib.status(1, second)["duplicate_of"] == first
    assert lib.clients[1].uploads == 1


def test_repacked_delivery_avoids_duplicate_with_new_metadata(lib):
    _, dev = verify(lib)
    first = lib.send(1, uid(), 1, dev)["job_id"]
    advance(lib)
    lib.clients[1].download = Mock(return_value=synthetic("Ejemplo", identifier="another"))
    second = lib.send(1, uid(), 2, dev)["job_id"]
    advance(lib)
    assert lib.status(1, second)["duplicate_of"] == first
    lib.mailer.send.assert_called_once()
