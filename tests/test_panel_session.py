import re
from unittest.mock import Mock

import httpx
import pytest
from starlette.testclient import TestClient

from src.app import Identity, build
from src.library.ledger import Ledger, Problem, uid
from src.library.service import Library

PRIVATE = "https://panel.example.org"
BOOKS = "https://books.example.org"
EDGE = {"X-Books-Catalog": "1", "X-Forwarded-For": "192.0.2.1", "Origin": BOOKS}
COOKIE = {"Cookie": "cwa_session=.synthetic.test"}
READER = {"id": 3, "name": "reader3", "anonymous": False, "role": {"admin": False}}


@pytest.fixture
def library(tmp_path):
    users = [
        Identity(name=f"reader{i}", cwa_id=i, password=uid(), panel=uid(), read=uid())
        for i in [3, 4]
    ]
    clients = {u.cwa_id: Mock() for u in users}
    for i, reader in clients.items():
        reader.libraries.return_value = [dict(id=i, kind="own", is_private=True, can_upload=True)]
        reader.shelves.return_value = []
    lib = Library(Ledger(tmp_path), clients, {}, Mock(enabled=False), PRIVATE)
    yield lib, users
    lib.ledger.close()


@pytest.fixture
def integrated(library, monkeypatch):
    upstream = Mock(return_value=httpx.Response(200, json=READER))

    async def transport(_self, request):
        return upstream(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)
    app = build(*library, ["bridge:8000"], run_worker=False, books_origin=BOOKS)
    with TestClient(app, base_url=BOOKS, headers=EDGE, follow_redirects=False) as client:
        yield client, upstream


def csrf(response):
    assert response.status_code == 200 and "set-cookie" not in response.headers
    return re.search(r'name="csrf" value="([a-f0-9]+)"', response.text)[1]


def test_catalog_identity_rechecked_on_every_request(integrated, library):
    client, upstream = integrated
    lib, users = library
    page = client.get(
        "/control",
        headers={
            "Cookie": COOKIE["Cookie"] + "; cwa_remember_token=ignored; __Host-library=ignored",
            "Authorization": "Bearer " + users[1].read,
            "Remote-User": "reader4",
        },
    )
    req = upstream.call_args.args[0]
    assert req.method == "GET" and str(req.url) == "http://cwa:8083/api/v1/auth/me"
    assert req.headers["cookie"] == COOKIE["Cookie"]
    assert req.headers["user-agent"] == client.headers["user-agent"]
    assert req.headers["x-forwarded-for"] == EDGE["X-Forwarded-For"]
    assert "authorization" not in req.headers and "remote-user" not in req.headers
    assert "reader3" in page.text and "reader4" not in page.text
    assert lib.start_import(3, uid(), 3)["upload_url"].startswith(BOOKS + "/control?ticket=")
    form = {"action": "account", "label": "Cuenta", "csrf": csrf(page)}
    assert client.post("/control", headers=COOKIE, data=form).status_code == 303
    upstream.return_value = httpx.Response(401)
    assert client.post("/control", headers=COOKIE, data=form | {"label": "B"}).status_code == 403
    assert client.get("/control", headers=COOKIE).status_code == 403
    assert upstream.call_count == 4
    with lib.ledger.tx() as db:
        assert [tuple(r) for r in db.execute("SELECT owner,label FROM accounts")] == [(3, "Cuenta")]


def test_no_session_or_origin_confusion(integrated, library):
    client, upstream = integrated
    session = csrf(client.get("/control", headers=COOKIE))
    data = {"action": "account", "label": "Cuenta", "csrf": session}
    for headers in ({"Origin": PRIVATE}, {"Host": "panel.example.org"}, {"X-Books-Catalog": "0"}):
        assert client.post("/control", headers=COOKIE | headers, data=data).status_code == 403
    other = {"Cookie": "cwa_session=session2"}
    assert client.post("/control", headers=other, data=data).status_code == 403
    for action in ("login", "logout"):
        form = data | {"action": action, "key": library[1][1].panel}
        assert client.post("/control", headers=COOKIE, data=form).status_code == 403
    upstream.return_value = httpx.Response(200, json=READER | {"id": 4, "name": "reader4"})
    assert client.post("/control", headers=COOKIE, data=data).status_code == 403
    with library[0].ledger.tx() as db:
        assert not db.execute("SELECT * FROM accounts").fetchall()
    assert client.post("/mcp", headers=COOKIE | {"Origin": ""}).status_code == 401


def test_no_legacy_or_forged_credentials(integrated):
    client, upstream = integrated
    for cookie in ("", "cwa_remember_token=r; __Host-library=c", "cwa_session=x; cwa_session=y"):
        response = client.get("/control", headers={"Cookie": cookie, "X-User": "reader3"})
        assert response.status_code == 403 and 'href="/"' in response.text
    upstream.assert_not_called()
    for data in (
        READER | {"role": {"admin": True}},
        READER | {"anonymous": True},
        READER | {"id": 4},
        READER | {"name": "unregistered"},
        READER | {"id": 3.0},
        READER | {"role": {}},
        {},
        [],
    ):
        upstream.return_value = httpx.Response(200, json=data)
        assert client.get("/control", headers=COOKIE).status_code == 403
    upstream.return_value = httpx.Response(302, headers={"Location": "https://other.invalid"})
    assert client.get("/control", headers=COOKIE).status_code == 403
    upstream.side_effect = httpx.ReadTimeout("timeout")
    assert client.get("/control", headers=COOKIE).status_code == 403


def test_opt_in_and_private_fallback(library):
    for origin in ("http://books.example.org", BOOKS + "/wrong", PRIVATE):
        with pytest.raises(Problem):
            build(*library, ["bridge:8000"], False, books_origin=origin)
    for origin in ("", BOOKS):
        app = build(*library, ["bridge:8000"], False, books_origin=origin)
        with TestClient(app, base_url=PRIVATE, headers={"Origin": PRIVATE}) as client:
            login = {"action": "login", "key": library[1][0].panel}
            assert client.post("/control", data=login).status_code == 200
            assert client.get("/control", headers=EDGE).status_code == 403
            assert client.get(BOOKS + "/control").status_code == 403


def test_integrated_upload_series(integrated):
    from pathlib import Path

    client, _ = integrated
    preferred = client.get("/control", headers=COOKIE)
    assert 'href="/upload">Subir archivos' in preferred.text and 'id="upload"' not in preferred.text
    page = client.get("/control?batch=1", headers=COOKIE)
    nonce = re.search(r'<script nonce="([^"]+)">', page.text)[1]
    assert f"'nonce-{nonce}'" in page.headers["content-security-policy"]
    assert "Volver a la biblioteca" in page.text and "Clave de acceso" not in page.text
    data = {"action": "upload", "library_id": 3, "csrf": csrf(page)}
    book = (Path(__file__).parent / "fixtures" / "valid.epub").read_bytes()
    for payload, state in ((book, "queued"), (book, "cancelled"), (b"bad", "quarantined")):
        result = client.post(
            "/control",
            headers=COOKIE | {"Accept": "application/json"},
            data=data | {"key": uid()},
            files={"file": ("sample.epub", payload)},
        )
        assert result.status_code == 200 and result.json()["state"] == state
        assert set(result.json()) == {"job_id", "state", "error"}
        assert "no-store" in result.headers["cache-control"]
    ticket = client.get("/control?ticket=" + uid(), headers=COOKIE)
    assert 'name="ticket"' in ticket.text and "<script" not in ticket.text


def test_native_upload_through_same_ledger_with_csrf_isolation_and_restart(
    integrated, library, tmp_path
):
    from tests.epub_sample import synthetic

    client, upstream = integrated
    lib, _ = library
    csrf_token = {"X-CSRFToken": "synthetic.csrf"}

    def cwa(request):
        if request.method == "GET":
            me = (
                READER
                if "reader4" not in request.headers["cookie"]
                else READER | {"id": 4, "name": "reader4"}
            )
            return httpx.Response(200, json=me)
        assert request.url.path == "/api/v1/upload" and request.content == b""
        token = request.headers["x-csrftoken"]
        return httpx.Response(
            400,
            json={
                "error": {"code": "invalid_request" if token == "synthetic.csrf" else "csrf_failed"}
            },
        )

    upstream.side_effect = cwa
    content = synthetic("Prueba de subida nativa")
    files = [("file", ("ensayo.epub", content))]
    assert client.post("/api/v1/upload", files=files).status_code == 403
    for extra in ({"X-CSRFToken": "wrong"}, {"Origin": PRIVATE}, {"X-Books-Catalog": "0"}):
        assert (
            client.post(
                "/api/v1/upload", files=files, headers=COOKIE | csrf_token | extra
            ).status_code
            == 403
        )
    assert (
        client.post(
            "/api/v1/upload", data={"libraries": "4"}, files=files, headers=COOKIE | csrf_token
        ).status_code
        == 403
    )
    assert client.get("/api/v1/uploads", headers=COOKIE).json() == {"items": []}

    result = client.post("/api/v1/upload", headers=COOKIE | csrf_token, files=files * 2)
    assert result.status_code == 202
    first, duplicate = result.json()["ids"]
    assert lib.status(3, first)["state"] == "queued"
    assert lib.status(3, duplicate)["error"] == "duplicate"
    lib.ledger.close()
    lib.ledger = Ledger(tmp_path)
    history = client.get("/api/v1/uploads", headers=COOKIE).json()["items"]
    assert [(x["id"], x["state"]) for x in history] == [(duplicate, "duplicate"), (first, "queued")]
    assert client.get("/api/v1/uploads", headers={"Cookie": "cwa_session=reader4"}).json() == {
        "items": []
    }
    assert (
        client.get(
            "/api/v1/uploads", headers={"Authorization": "Bearer " + library[1][0].read}
        ).status_code
        == 403
    )


def test_progress_is_private_and_bounded(integrated, library):
    client, _ = integrated
    lib, _ = library
    token = csrf(client.get("/control", headers=COOKIE))
    mine = lib.start_import(3, uid(), 3)["job_id"]
    other = lib.start_import(4, uid(), 4)["job_id"]

    def progress(ids, auth=token):
        return client.post(
            "/control",
            headers=COOKIE | {"Accept": "application/json"},
            data={"action": "progress", "csrf": auth, "ids": ids},
        )

    result = progress(mine)
    assert result.json() == {mine: {"state": "awaiting_upload", "error": None, "book_id": None}}
    assert "no-store" in result.headers["cache-control"]
    assert progress(mine, "invalid").status_code == 403
    for ids in (other, mine + "," + other, uid(), "", ",".join([mine] * 51)):
        rejected = progress(ids)
        assert rejected.status_code == 400
        assert set(rejected.json()) == {"error"}


def test_search_without_active_sources_keeps_the_reader_in_the_library(integrated):
    client, upstream = integrated
    page = client.get("/control", headers=COOKIE)
    assert 'href="/upload">Subir archivos' in page.text and 'id="discovery"' not in page.text
    for source in ("links", "catalog"):
        response = client.post(
            "/control",
            headers=COOKIE,
            data=dict(action="search", query="Ejemplo", source=source, csrf=csrf(page)),
        )
        assert response.status_code == 400
        assert "https://openlibrary.org/search" not in response.text
        assert "https://www.gutenberg.org/ebooks/search" not in response.text
    assert upstream.call_count == 3


def test_panel_provider_authorization_and_import(integrated, library, tmp_path):
    from pathlib import Path

    from src.providers import Catalog

    lib, _ = library
    client, upstream = integrated
    directory = tmp_path / "approved"
    directory.mkdir()
    (directory / "Ejemplo.epub").write_bytes(
        (Path(__file__).parent / "fixtures" / "valid.epub").read_bytes()
    )
    lib.catalogs[3] = Catalog(directory, None, 1000000, scope="3")
    page = client.get("/control", headers=COOKIE)
    assert 'id="discovery"' in page.text and '<select name="providers">' not in page.text
    assert 'value="epub" selected' in page.text and 'value="acquire" selected' in page.text
    data = {
        "action": "search",
        "source": "catalog",
        "query": "Ejemplo",
        "csrf": csrf(page),
    }
    response = client.post("/control", headers=COOKIE, data=data)
    assert response.status_code == 200
    ident = re.search(r'name="result_id" value="([^"]+)"', response.text)[1]
    form = dict(action="choose_book", csrf=csrf(response), key=uid(), library_id=3, result_id=ident)
    assert client.post("/control", headers=COOKIE, data=form | {"library_id": 4}).status_code == 400
    assert client.post("/control", headers=COOKIE, data=form).status_code == 303
    assert client.post("/control", headers=COOKIE, data=form).status_code == 303
    with lib.ledger.tx() as db:
        assert (
            db.execute("SELECT COUNT(*) FROM jobs WHERE owner=3 AND state='queued'").fetchone()[0]
            == 1
        )
    upstream.return_value = httpx.Response(200, json=READER | {"id": 4, "name": "reader4"})
    form.update(csrf=csrf(client.get("/control", headers=COOKIE)), library_id=4)
    assert client.post("/control", headers=COOKIE, data=form).status_code == 400


def test_one_step_private_delivery_from_panel(integrated, library):
    import io
    import zipfile

    from src.library.worker import Worker

    lib, _ = library
    client, _ = integrated
    lib.mailer.enabled = True
    lib.mailer.sender = "library@example.invalid"
    lib.mailer.send.return_value = "smtp_accepted"
    account = lib.configure(3, "account", {"label": "personal"})
    device = lib.configure(
        3, "device", {"account": account, "address": "test@kindle.com", "label": "Tablet"}
    )
    proof = lib.send(3, uid(), None, device, test=True)["job_id"]
    assert Worker(lib).tick()
    with zipfile.ZipFile(io.BytesIO(lib.mailer.send.call_args.args[3])) as z:
        code = re.search(rb"<strong>([A-F0-9]+)</strong>", z.read("code.xhtml"))[1].decode()
    page = client.get("/control", headers=COOKIE)
    assert 'value="confirm_all"' in page.text and "personal / Tablet" in page.text
    data = {
        "action": "confirm_all",
        "id": proof,
        "reason": code,
        "library_id": 3,
        "csrf": csrf(page),
    }
    assert client.post("/control", headers=COOKIE, data=data).status_code == 303
    page = client.get("/control?kindle=1", headers=COOKIE)
    assert (
        "Activo · Tablet · EPUB verificado" in page.text and 'value="confirm_all"' not in page.text
    )
    assert lib.mailer.send.call_count == 1
