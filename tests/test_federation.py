"""Network-free contract and end-to-end tests across discovery, queue and panel."""

import io
import re
import sqlite3
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from unittest.mock import Mock, patch

import httpx
import pytest
from cryptography.fernet import Fernet
from starlette.testclient import TestClient

from src.app import Identity, build
from src.library.ledger import SCHEMA, Ledger, Problem, job, transition, uid
from src.library.service import Library
from src.library.wishes import Wishlist
from src.library.worker import Worker
from src.mcp.auth import Grant
from src.mcp.tools import execute
from src.providers import Catalog, ProviderError
from src.providers.normalize import isbn13, normalize_language, ranked
from src.providers.public import _pin
from src.providers.registry import Config, safe_url
from tests.epub_sample import synthetic
from tests.test_library import Reader, advance, verify
from tests.test_panel_session import BOOKS, COOKIE, EDGE, PRIVATE, READER, csrf

ISBN = "9780306406157"
ROW = dict(
    title="Ejemplo",
    author="Taller",
    language="spa",
    isbn=ISBN,
    format="epub",
    authorized=True,
    href="sample.epub",
)
CFG = Config(
    name="editor",
    kind="json",
    endpoint="https://publisher.example.invalid/books/search",
    acquire=True,
    license="Synthetic",
    scheduled=True,
)


def epub():
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(synthetic("Ejemplo"))) as src, zipfile.ZipFile(out, "w") as dst:
        for path in src.namelist():
            dst.writestr(
                zipfile.ZipInfo(path),
                src.read(path).replace(
                    b"</metadata>",
                    f"<dc:identifier>urn:isbn:{ISBN}</dc:identifier></metadata>".encode(),
                ),
            )
    return out.getvalue()


class Client(Reader):
    def upload(self, path, library_id):
        assert library_id == self.owner and path.read_bytes() == epub()
        self.uploads += 1
        return "ticket"

    def download(self, *args):
        return epub()


def server(request):
    if request.url.path.endswith("sample.epub"):
        return httpx.Response(200, content=epub())
    return httpx.Response(200, json=dict(results=[ROW]))


@pytest.fixture
def library(tmp_path):
    api = Mock(side_effect=server)
    mail = Mock(enabled=True, sender="test@example.invalid")
    mail.send.return_value = "smtp_accepted"
    lib = Library(
        Ledger(tmp_path),
        {i: Client(i) for i in [1, 2]},
        {i: Catalog(None, None, 1000000, scope=str(i)) for i in [1, 2]},
        mail,
        PRIVATE,
        provider_key=Fernet.generate_key(),
        transport=httpx.MockTransport(api),
    )
    lib.api = api
    lib.rev = lib.manager.registry.save(1, CFG, {})
    # Deterministic clock-free HTTP tests. The throttle is tested separately.
    lib.manager.throttle = lambda *_: None
    yield lib
    lib.manager.close()
    lib.ledger.close()


def ticket(lib):
    return lib.catalog(1).search("Ejemplo")["items"][0]["result_id"]


def test_reader_to_kindle_two_accounts_and_restart(library, tmp_path):
    lib = library
    account, d1 = verify(lib)
    _, d2 = verify(lib, account=account, label="second")
    _, d3 = verify(lib, label="third")
    _, foreign = verify(lib, 2)
    result = ticket(lib)
    with pytest.raises(Problem):
        lib.start_import(1, uid(), 1, result, destinations=[foreign])
    with pytest.raises(ProviderError):
        lib.start_import(2, uid(), 2, result)
    with lib.ledger.tx() as db:
        assert not db.execute("SELECT id FROM jobs WHERE kind='import'").fetchall()

    def order(_):
        return lib.start_import(1, uid(), 1, result, destinations=[d1, d2, d3])

    with ThreadPoolExecutor(8) as pool:
        orders = list(pool.map(order, range(16)))
    [ident] = [o["job_id"] for o in orders if o["state"] == "queued"]
    assert sum(o["error"] == "duplicate" for o in orders) == 15
    with lib.ledger.tx() as db:
        transition(db, job(db, 1, ident), "downloading")
    lib.ledger.close()
    lib.ledger = Ledger(tmp_path)
    assert Worker(lib).tick("download")
    assert lib.status(1, ident)["quality"]["chapters"]
    advance(lib)
    advance(lib)
    state = lib.status(1, ident)
    assert state["state"] == "ready" and len(state["delivery_ids"]) == 2
    advance(lib)
    advance(lib)
    assert lib.clients[1].uploads == 1 and lib.mailer.send.call_count == 2
    assert lib.ledger.activity()["duplicates"] == 15
    assert not Worker(lib).tick()


def test_cancel_download_and_revoke_after_staging(library):
    lib = library
    result = ticket(lib)
    task = lib.start_import(1, uid(), 1, result)

    def cancel(request):
        lib.decide(1, task["job_id"], "cancel")
        return server(request)

    lib.api.side_effect = cancel
    advance(lib)
    assert lib.status(1, task["job_id"])["state"] == "cancelled"
    lib.api.side_effect = server
    task = lib.start_import(1, uid(), 1, result)
    advance(lib)
    lib.manager.registry.save(1, CFG.model_copy(update={"enabled": False}), {}, previous=lib.rev)
    advance(lib)
    assert lib.status(1, task["job_id"])["error"] == "provider_disabled"
    assert lib.clients[1].uploads == 0
    with pytest.raises(ProviderError):
        lib.catalog(1).acquire(result)


def test_mcp_search_one_source_and_acquire_with_scoped_kindle(library, tmp_path):
    lib = library
    _, device = verify(lib)
    _, other_device = verify(lib, label="other-device")
    _, foreign = verify(lib, 2)
    lib.manager.registry.save(
        1, CFG.model_copy(update={"name": "other", "endpoint": "https://other.example.invalid"}), {}
    )
    reader = Grant(1, "reader", "individual", frozenset({"providers:read"}))
    args = dict(query="Ejemplo", provider="editor", formats=["epub"], availability="acquire")
    [hit] = execute(lib, reader, "library_find_external", args)["items"]
    assert hit["action"] == "acquire"
    [query] = lib.api.call_args_list
    assert query.args[0].url.host == "publisher.example.invalid"
    with pytest.raises(ProviderError, match="provider_disabled"):
        execute(lib, reader, "library_find_external", args | {"provider": "missing"})
    writer = replace(
        reader,
        id="writer",
        permissions=reader.permissions | {"library:import", "kindle:send"},
        libraries=frozenset({1}),
        devices=frozenset({device, foreign}),
    )
    lib.grants[writer.id] = writer
    request = dict(
        result_id=hit["result_id"],
        library_id=1,
        idempotency_key="acquire_sample",
        delivery="device",
        device_id=device,
    )
    for grant, overrides in [
        (reader, {}),
        (replace(writer, permissions=writer.permissions - {"kindle:send"}), {}),
        (writer, {"library_id": 2}),
        (writer, {"device_id": other_device}),
        (writer, {"device_id": foreign}),
    ]:
        with pytest.raises(Problem):
            execute(lib, grant, "library_request_book", request | overrides)
    with pytest.raises(ProviderError, match="result_not_found"):
        execute(
            lib,
            replace(writer, owner=2, libraries=frozenset({2})),
            "library_request_book",
            request | {"library_id": 2, "device_id": foreign},
        )
    assert lib.ledger.metrics()["queued"] == 0
    imported = execute(lib, writer, "library_request_book", request)
    ident = imported["job_id"]
    assert execute(lib, writer, "library_request_book", request)["job_id"] == ident
    with pytest.raises(Problem, match="device_required"):
        execute(lib, writer, "library_request_book", request | {"delivery": "none"})
    with lib.ledger.tx() as db:
        transition(db, job(db, 1, ident), "downloading")
    lib.ledger.close()
    lib.ledger = Ledger(tmp_path)
    for _ in range(4):
        advance(lib)
    [delivery] = lib.status(1, ident)["delivery_ids"]
    assert lib.status(1, delivery)["state"] == "smtp_accepted"
    assert lib.clients[1].uploads == lib.mailer.send.call_count == 1
    assert not Worker(lib).tick()


@pytest.mark.parametrize("revoke", [False, True])
def test_mcp_acquisition_without_delivery_or_after_revocation(library, revoke):
    lib = library
    _, device = verify(lib)
    rule = lib.configure(1, "rule", {"device_id": device, "library_id": 1})
    lib.configure(1, "toggle_rule", {"id": rule})
    grant = Grant(
        1, "writer", "individual", frozenset({"providers:read", "library:import", "kindle:send"})
    )
    lib.grants[grant.id] = grant
    args = dict(
        result_id=ticket(lib),
        library_id=1,
        idempotency_key="only_in_library",
        delivery="none",
    )
    imported = execute(lib, grant, "library_request_book", args)
    if revoke:
        del lib.grants[grant.id]
    for _ in range(1 if revoke else 3):
        advance(lib)
    status = lib.status(1, imported["job_id"])
    assert status["state"] == ("failed" if revoke else "ready")
    assert status["error"] == ("credential_revoked" if revoke else None)
    assert lib.clients[1].uploads == int(not revoke) and not lib.mailer.send.called
    assert not Worker(lib).tick()


def test_wishes_notification_and_auto(library):
    lib = library
    wishes = Wishlist(lib)
    wishes.preferences(1, "cat,spa,eng")
    assert wishes.preferences(1) == ["ca", "es", "en"] and wishes.preferences(2) == ["es", "en"]
    args = dict(names=["editor"])
    key = wishes.add(1, "Ejemplo", 1, **args)
    assert wishes.add(1, "Ejemplo", 1, **args) == key
    with pytest.raises(Problem):
        wishes.remove(2, key)
    assert wishes.tick() and not wishes.tick()
    assert wishes.entries(1)[0]["state"] == "available" and not wishes.entries(2)
    assert not Worker(lib).tick()
    wishes.add(1, ISBN, 1, auto=True, **args)
    assert wishes.tick() and not wishes.tick()
    order = wishes.entries(1)[0]
    assert order["state"] == "ordered"
    for _ in range(3):
        advance(lib)
    assert lib.status(1, order["job"])["state"] == "ready"
    assert not lib.mailer.send.called
    assert lib.clients[1].uploads == 1


def test_missing_original_isbn_enriched_for_auto(library):
    lib = library
    wishes = Wishlist(lib)
    wishes.add(1, ISBN, 1, names=["editor"], auto=True)
    wishes.tick()
    lib.api.side_effect = lambda r: httpx.Response(200, content=synthetic("Ejemplo"))
    advance(lib)
    state = lib.status(1, wishes.entries(1)[0]["job"])
    assert state["state"] == "queued" and "identifier" in state["quality"]["enriched"]


def test_groups_edition_aliases_and_approximate():
    assert isbn13("0-306-40615-2") == ISBN and not isbn13(ISBN[:-1] + "1")
    assert normalize_language("CA-es") == "ca"
    row = dict(ROW, result_id="one:1", action="acquire")
    rows = [
        row,
        row,
        row | dict(result_id="two:2", language="es"),
        row | dict(result_id="one:3", language="eng"),
        row | dict(result_id="one:4", translator="Otro"),
    ]
    [group] = ranked(rows, "Ejemplos", ["es", "en"], {"two": 0})
    editions = group["editions"]
    assert len(editions) == 3 and editions[0]["approximate"]
    assert [o["result_id"] for o in editions[0]["offers"]] == ["two:2", "one:1"]
    assert len(ranked(rows, "ejemplo", [], {}, "otro")[0]["editions"]) == 1


def test_partial_results_cancel_and_limit(library):
    lib = library
    lib.manager.registry.save(
        1, Config(name="slow", kind="json", endpoint="https://slow.example.invalid/feed"), {}
    )
    started, release = threading.Event(), threading.Event()

    def slow(request):
        if request.url.host.startswith("slow"):
            started.set()
            release.wait(5)
            raise httpx.ReadTimeout("private")
        return server(request)

    lib.api.side_effect = slow
    task = lib.manager.start(lib.catalog(1), "Ejemplo")
    token = lib.manager.remember(task)
    try:
        assert started.wait(1)
        task.futures["editor"].result(1)
        state = lib.manager.poll(1, token)
        assert not state["done"] and len(state["items"]) == 1
        assert lib.manager.start(lib.catalog(1), "Ejemplo", names=["editor"]).result(True)["items"]
        assert lib.manager.metrics()["editor"]["cache_hits"] == 1
        with pytest.raises(Problem):
            lib.manager.poll(2, token, True)
        assert lib.manager.poll(1, token, True)["cancelled"]
    finally:
        release.set()


def test_retry_circuit_and_rate_limit(library):
    lib = library
    del lib.manager.throttle
    lib.manager.pause(CFG, "120")
    assert lib.catalog(1).search("Ejemplo")["unavailable"] == ["editor"]
    assert not lib.api.called
    lib.manager.throttle = lambda *_: None
    lib.manager.wait = lambda _: None
    lib.api.side_effect = [
        httpx.ReadTimeout("private"),
        httpx.Response(503),
        httpx.Response(200, json={"results": [ROW]}),
    ]
    ticket(lib)
    assert lib.manager.metrics()["editor"]["retries"] == 2
    lib.api.side_effect = lambda r: httpx.Response(200, content=b"not JSON")
    for n in range(4):
        assert lib.catalog(1).search(str(n))["unavailable"] == ["editor"]
    assert lib.api.call_count == 6
    assert lib.manager.metrics()["editor"]["provider_paused"] == 1


def test_credentials_and_prefix(library):
    lib = library
    cfg = CFG.model_copy(update={"auth": "bearer"})
    secret = "synthetic-sensitive-value"
    rev = lib.manager.registry.save(1, cfg, {}, secret, previous=lib.rev)

    def respond(r):
        assert r.headers["authorization"] == "Bearer " + secret
        return httpx.Response(
            200,
            json={
                "results": [
                    ROW | {"href": href}
                    for href in [
                        "/outside.epub",
                        "../outside.epub",
                        "https://else.example.invalid/book.epub",
                        "/books/%2e%2e/book.epub",
                    ]
                ]
            },
        )

    lib.api.side_effect = respond
    results = lib.catalog(1).search("Ejemplo")
    assert results["items"] and all(r["action"] == "metadata" for r in results["items"])
    with lib.ledger.tx() as db:
        assert secret.encode() not in db.execute("SELECT secret FROM providers").fetchone()[0]
    with pytest.raises(Problem):
        lib.manager.registry.save(
            1,
            cfg.model_copy(update={"endpoint": "https://other.example.invalid"}),
            {},
            previous=rev,
        )
    assert secret not in repr(results) and secret not in repr(lib.manager.metrics())
    lib.api.side_effect = lambda r: httpx.Response(302, headers={"Location": "http://127.0.0.1"})
    assert lib.catalog(1).search("otro")["unavailable"] == ["editor"]
    assert lib.api.call_count == 2


@pytest.mark.parametrize(
    "target",
    [
        "http://example.invalid",
        "https://user@domain.invalid",
        "https://test.invalid:8080",
        "https://test.invalid/?key=abc",
        "https://test.invalid/%252e%252e",
    ],
)
def test_endpoint(target):
    with pytest.raises(ProviderError):
        safe_url(target)


@pytest.mark.parametrize(
    "addr",
    [
        "fec0::1",
        "168.63.129.16",
        "::ffff:127.0.0.1",
        "64:ff9b::a00:1",
        "2002:7f00:1::",
        "169.254.169.254",
        "127.0.0.1",
    ],
)
def test_mixed_dns(addr):
    with (
        patch(
            "socket.getaddrinfo",
            return_value=[(0, 0, 0, "", (ip, 443)) for ip in ["1.1.1.1", addr]],
        ),
        pytest.raises(ProviderError),
    ):
        _pin(httpx.Request("GET", CFG.endpoint))


def test_migration_preserves_ledger(tmp_path):
    for version in (1, 2):
        if version == 1:
            db = sqlite3.connect(tmp_path / "library.db")
            db.executescript(
                SCHEMA + "PRAGMA user_version=1; INSERT INTO identities VALUES(5,'demo');"
            )
            db.close()
        ledger = Ledger(tmp_path)
        with ledger.tx() as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 2
            assert db.execute("SELECT name FROM identities WHERE owner=5").fetchone()[0] == "demo"
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        ledger.close()


def test_private_admin_and_progressive_panel(library, monkeypatch):
    lib = library
    admin = Identity(
        name="reader3",
        cwa_id=1,
        password=uid(),
        panel=uid(),
        read=uid(),
        providers=True,
        provider_admin=True,
    )
    app = build(lib, [admin], ["bridge:8000"], False, books_origin=BOOKS)

    async def transport(_self, request):
        return httpx.Response(200, json=READER | {"id": 1})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)
    with TestClient(app, base_url=BOOKS, headers=EDGE) as c:
        page = c.get("/control", headers=COOKIE)
        token = csrf(page)
        assert "Guardar fuente" not in page.text
        assert (
            c.post(
                "/control",
                data=dict(action="provider_clear", name="editor", csrf=token),
                headers=COOKIE,
            ).status_code
            == 400
        )
    lib.url = PRIVATE
    app = build(lib, [admin], ["bridge:8000"], False, books_origin=BOOKS)
    with TestClient(app, base_url=PRIVATE, headers={"Origin": PRIVATE}) as c:
        page = c.post("/control", data=dict(action="login", key=admin.panel))
        token = csrf(page)
        assert "Guardar fuente" in page.text
        data = dict(
            action="provider_save",
            csrf=token,
            name="otra",
            kind="json",
            endpoint="https://other.example.invalid/search",
            enabled="on",
            auth="basic",
            credential="demo:private",
        )
        response = c.post("/control", data=data)
        assert "demo:private" not in response.text and "otra" in response.text
        lib.api.side_effect = lambda r: httpx.Response(
            200, json={"results": [ROW | dict(author="<script>alert(1)</script>")]}
        )
        headers = {"Accept": "application/json"}
        start = c.post(
            "/control", headers=headers, data=dict(action="discover", query="Ejemplo", csrf=token)
        )
        for _ in range(50):
            poll = c.post(
                "/control",
                headers=headers,
                data=dict(action="poll", id=start.json()["id"], csrf=token),
            ).json()
            if poll["done"]:
                break
            time.sleep(0.01)
        assert poll["done"] and "&lt;script&gt;" in poll["html"] and "<script>" not in poll["html"]
        ident = re.search(r'name="result_id" value="([^"]+)"', poll["html"])[1]
        assert (
            c.post(
                "/control",
                data=dict(
                    action="choose_book", csrf=token, key=uid(), library_id=1, result_id=ident
                ),
            ).status_code
            == 200
        )
        assert lib.ledger.metrics()["queued"] == 1


def test_offline_rollback_copy_reopens_without_losing_ledger(library, tmp_path):
    from scripts.ledger_rollback import compatible_copy

    lib = library
    Wishlist(lib).add(1, "Ejemplo", 1, names=["editor"])
    selected = lib.start_import(1, uid(), 1, ticket(lib))
    destination = tmp_path / "rollback"
    destination.mkdir()
    target = destination / "library.db"
    with pytest.raises(BlockingIOError):
        compatible_copy(tmp_path, target)
    lib.ledger.close()
    with pytest.raises(ValueError):
        compatible_copy(tmp_path, target)
    lib.ledger = Ledger(tmp_path)
    lib.decide(1, selected["job_id"], "cancel")
    lib.ledger.close()
    compatible_copy(tmp_path, target)
    with pytest.raises(FileExistsError):
        compatible_copy(tmp_path, target)
    raw = sqlite3.connect(target)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 1
    assert raw.execute("SELECT state FROM wishes").fetchone()[0] == "paused"
    assert raw.execute("SELECT json_extract(config,'$.enabled') FROM providers").fetchone()[0] == 0
    assert raw.execute("SELECT state FROM jobs").fetchone()[0] == "cancelled"
    raw.close()
    lib.ledger = Ledger(destination)
    assert lib.status(1, selected["job_id"])["state"] == "cancelled"


def test_wish_cannot_move_to_replacement_endpoint(library):
    wishes = Wishlist(library)
    wishes.add(1, "Ejemplo", 1, names=["editor"], auto=True, isbn=ISBN)
    library.manager.registry.save(
        1,
        CFG.model_copy(update={"endpoint": "https://other.example.invalid/feed"}),
        {},
        previous=library.rev,
    )
    assert wishes.tick()
    assert not library.api.called and not Worker(library).tick()
    assert wishes.entries(1)[0]["state"] == "offline"


def test_paused_wish_and_preference_order(library):
    wishes = Wishlist(library)
    wishes.add(1, "Libro pendiente", 1)
    assert not wishes.tick()
    assert wishes.entries(1)[0]["state"] == "paused"
    assert not library.api.called


def test_expiry_and_limit_after_429(library):
    lib = library
    result = ticket(lib)
    with lib.ledger.tx() as db:
        db.execute("UPDATE offers SET expires=0")
    with pytest.raises(ProviderError):
        lib.start_import(1, uid(), 1, result)
    lib.api.side_effect = lambda r: httpx.Response(429, headers={"Retry-After": "120"})
    del lib.manager.throttle
    assert lib.catalog(1).search("new")["unavailable"] == ["editor"]
    assert lib.catalog(1).search("other")["unavailable"] == ["editor"]
    assert lib.api.call_count == 2


def test_public_editions_keep_language_and_book_id():
    def api(req):
        return httpx.Response(
            200,
            json={
                "docs": [
                    {
                        "key": "/works/OL1W",
                        "title": "Work",
                        "editions": {
                            "docs": [
                                {"key": "/books/OL1M", "title": "Obra", "language": ["spa"]},
                                {"key": "/books/OL2M", "title": "Book", "language": ["eng"]},
                            ]
                        },
                    }
                ]
            },
        )

    cat = Catalog(
        None, None, 1000, public_catalogs=("openlibrary",), transport=httpx.MockTransport(api)
    )
    assert len(cat.search("Work")["items"]) == 2
    [item] = cat.search("Work", "es")["items"]
    assert item["title"] == "Obra" and item["url"].endswith("/books/OL1M")


def test_provider_saturation_keeps_other_origins_available(library):
    lib = library
    lib.manager.registry.save(
        1,
        Config(
            name="fast",
            kind="direct",
            endpoint="https://fast.example.invalid/a.epub",
            title="Libro",
        ),
        {},
    )
    ready = threading.Event()
    release = threading.Event()

    def blocked(r):
        ready.set()
        release.wait(5)
        return httpx.Response(200, json={"results": []})

    lib.api.side_effect = blocked
    try:
        for i in range(2):
            lib.manager.start(lib.catalog(1), str(i), names=["editor"])
        assert ready.wait(1)
        result = lib.catalog(2).search("Libro")
        assert result["unavailable"] == ["editor"]
        assert result["items"][0]["title"] == "Libro"
    finally:
        release.set()


def test_wrong_cwa_output_never_goes_to_selected_device(library):
    lib = library
    _, target = verify(lib)
    wishes = Wishlist(lib)
    wishes.add(1, ISBN, 1, names=["editor"], auto=True, destinations=[target])
    assert wishes.tick()
    advance(lib)
    advance(lib)
    lib.clients[1].download = lambda *a: synthetic("Ejemplo")
    advance(lib)
    state = lib.status(1, wishes.entries(1)[0]["job"])
    assert state["state"] == "review" and state["error"] == "edition_mismatch"
    assert not Worker(lib).tick() and not lib.mailer.send.called


def test_filter_changes_apply_to_previously_issued_requests(library):
    from tests.test_providers import API, _catalog

    api = API()
    library.catalogs[1] = _catalog(api)
    cat = library.catalog(1)
    result = cat.search("Synthetic")["items"][0]["result_id"]
    cfg = Config(name="shelfmark", kind="shelfmark", languages="en")
    library.manager.registry.save(1, cfg, cat._sources)
    with pytest.raises(ProviderError, match="provider_disabled"):
        cat.request(result)
    assert ("POST", "/api/requests") not in api.calls


def test_attachment_replacement_after_selection_stops_mail(library):
    lib = library
    _, target = verify(lib)
    order = lib.start_import(1, uid(), 1, ticket(lib), destinations=[target])
    for _ in range(3):
        advance(lib)
    [delivery] = lib.status(1, order["job_id"])["delivery_ids"]
    lib.clients[1].download = lambda *a: synthetic("Ejemplo")
    advance(lib)
    assert lib.status(1, delivery)["error"] == "version_changed"
    assert not lib.mailer.send.called


def test_public_domain_mirror_uses_only_bound_file_and_validates_rights(library):
    from src.library.edition import prepare_edition
    from src.library.ingest import InvalidBook
    from tests.test_edition import OPF, book, parts

    lib = library
    lib.catalogs[1] = Catalog(None, None, 1000000, public_catalogs=("gutenberg",))
    lib.manager.registry.gutenberg_epub = True
    entries = parts()
    entries[OPF] = entries[OPF].replace(
        b"</metadata>",
        b"<dc:identifier>http://www.gutenberg.org/11</dc:identifier><dc:rights>Public domain in the USA.</dc:rights></metadata>",
    )

    def respond(r):
        if r.url.host == "www.gutenberg.org":
            return httpx.Response(
                200,
                content=b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>https://www.gutenberg.org/ebooks/11.opds</id><title>Ejemplo</title><link href="https://other.invalid/file"/></entry></feed>',
            )
        assert str(r.url) == "https://gutenberg.pglaf.org/cache/epub/11/pg11-images-3.epub"
        return httpx.Response(200, content=book(entries))

    lib.api.side_effect = respond
    cat = lib.catalog(1)
    [item] = lib.manager.start(cat, "Ejemplo", names=["gutenberg"]).result(True)["items"]
    assert item["action"] == "acquire"
    _, raw = cat.acquire(item["result_id"])
    assert prepare_edition(raw, item, 1000000)[1]["cover"]
    with pytest.raises(InvalidBook):
        prepare_edition(raw, item | {"external_id": "12"}, 1000000)
    with pytest.raises(InvalidBook):
        prepare_edition(synthetic(), item, 1000000)


@pytest.mark.parametrize("use_rule,only", [(False, False), (True, False), (True, True)])
def test_single_action_with_no_isbn(library, use_rule, only):
    lib = library
    _, target = verify(lib)
    verify(lib, 2)
    if use_rule:
        rule = lib.configure(1, "rule", {"device_id": target, "library_id": 1})
        lib.configure(1, "toggle_rule", {"id": rule})
    reader = Identity(
        name="reader3", cwa_id=1, password=uid(), panel=uid(), read=uid(), providers=True
    )
    lib.api.side_effect = lambda r: (
        httpx.Response(200, content=synthetic("Ejemplo"))
        if r.url.path.endswith("epub")
        else httpx.Response(200, json={"results": [ROW | dict(isbn="")]})
    )
    lib.clients[1].upload = lambda path, library_id: "ticket"
    lib.clients[1].download = lambda *a: synthetic("Ejemplo")
    app = build(lib, [reader], ["bridge:8000"], False, books_origin=BOOKS)
    with TestClient(app, base_url=PRIVATE, headers={"Origin": PRIVATE}) as c:
        page = c.post("/control", data=dict(action="login", key=reader.panel))
        token = csrf(page)
        page = c.post(
            "/control", data=dict(action="search", csrf=token, source="catalog", query="Ejemplo")
        )
        assert "Añadir y enviar a Kindle" in page.text and "ISBN exacto" not in page.text
        ident = re.search(r'name="result_id" value="([^"]+)"', page.text)[1]
        args = dict(action="choose_book", csrf=token, key=uid(), library_id=1, result_id=ident)
        if only:
            args["library_only"] = "1"
        for _ in range(2):
            assert c.post("/control", data=args).status_code == 200
        for _ in range(3 if only else 4):
            advance(lib)
        assert not Worker(lib).tick()
        assert lib.mailer.send.call_count == int(not only)


def test_auto_without_identifier_avoids_ambiguous_editions(library):
    lib = library
    w = Wishlist(lib)
    lib.api.side_effect = lambda r: httpx.Response(
        200, json={"results": [ROW | dict(isbn="", translator=t) for t in ("Ana", "Eva")]}
    )
    w.add(1, "Ejemplo", 1, names=["editor"], auto=True)
    assert w.tick() and w.entries(1)[0]["state"] == "available" and not Worker(lib).tick()
    lib.manager.clear("editor")
    lib.api.side_effect = lambda r: httpx.Response(200, json={"results": [ROW | dict(isbn="")]})
    with lib.ledger.tx() as db:
        db.execute("UPDATE wishes SET due=0")
    assert w.tick() and w.entries(1)[0]["state"] == "ordered"


def test_default_does_not_send_to_multiple_accounts_without_rules(library):
    verify(library)
    verify(library, label="second")
    assert library.default_delivery(1, 1) == []


@pytest.mark.parametrize("fmt", ["fb2", "docx", "mobi"])
def test_authorized_conversion_to_epub(library, fmt):
    from tests.test_library import FIX

    lib = library
    _, target = verify(lib)
    raw = (FIX / f"example.{fmt}").read_bytes()
    item = ROW | dict(isbn="", format=fmt, href=f"source.{fmt}")
    lib.api.side_effect = lambda r: (
        httpx.Response(200, content=raw)
        if r.url.path.endswith("." + fmt)
        else httpx.Response(200, json={"results": [item]})
    )

    def upload(path, library_id):
        assert path.suffix == "." + fmt and path.read_bytes() == raw
        return "ticket"

    lib.clients[1].upload = upload
    [hit] = lib.catalog(1).search("Ejemplo", formats=[fmt])["items"]
    assert hit["format"] == fmt
    order = lib.start_import(1, uid(), 1, hit["result_id"], destinations=[target])
    for _ in range(4):
        advance(lib)
    status = lib.status(1, order["job_id"])
    assert status["state"] == "ready" and status["quality"]["cover"]
    assert lib.mailer.send.call_args.args[2:4] == ("epub", epub())


def test_gutenberg_language_filter_preserves_title(library):
    lib = library
    lib.catalogs[1] = Catalog(None, None, 1000000, public_catalogs=("gutenberg",))
    lib.manager.registry.gutenberg_epub = True

    def respond(r):
        assert r.url.params["query"] == "Ejemplo l.es"
        return httpx.Response(
            200,
            content=b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>https://www.gutenberg.org/ebooks/12.opds</id><title>Ejemplo (Spanish)</title></entry></feed>',
        )

    lib.api.side_effect = respond
    [hit] = lib.manager.start(lib.catalog(1), "Ejemplo", "spa", names=["gutenberg"]).result(True)[
        "items"
    ]
    assert hit["language"] == "es" and hit["title"] == "Ejemplo"
