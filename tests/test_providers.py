"""Contract tests with synthetic data only. No external traffic."""

import json
import os

import httpx
import pytest

from src.providers import Catalog, ProviderError


def test_folder_scoped_approval_and_version(tmp_path):
    book = tmp_path / "Muestra - Encuentro.es.epub"
    book.write_bytes(b"synthetic")
    (tmp_path / "Encuentro.en.pdf").write_bytes(b"synthetic")
    (tmp_path / "Encuentro too big.epub").write_bytes(bytes(301))
    (tmp_path / "Encuentro link.epub").symlink_to(book)
    (tmp_path / "Encuentro folder.epub").mkdir()
    (tmp_path / ".Encuentro.epub").write_bytes(b"synthetic")
    os.mkfifo(tmp_path / "Encuentro fifo.epub")
    catalog = Catalog(tmp_path, None, 300, scope="a")
    assert catalog.health() == {"folder": True}
    assert len(catalog.search("encuentro")["items"]) == 2
    [item] = catalog.search("encuentro", "es", ["EPUB"])["items"]
    assert item["title"] == "Encuentro" and item["author"] == "Muestra"
    ticket = item["result_id"]
    assert item == catalog.resolve(ticket)
    assert catalog.acquire(ticket) == (book.name, b"synthetic")
    assert str(tmp_path) not in repr(item) and book.name not in ticket
    with pytest.raises(ProviderError, match="result_not_found"):
        Catalog(tmp_path, None, 300, scope="b").acquire(ticket)
    with pytest.raises(ProviderError, match="unsupported_operation"):
        catalog.request(ticket)
    book.write_bytes(b"new")
    with pytest.raises(ProviderError, match="result_not_found"):
        catalog.acquire(ticket)
    with pytest.raises(ProviderError, match="result_not_found"):
        catalog.acquire("folder:../../outside")


def test_paging_and_disabling(tmp_path):
    for i in range(13):
        (tmp_path / f"Muestra {i}.epub").write_bytes(b"book")
    cat = Catalog(tmp_path, None, 4)
    first = cat.search("muestra")
    second = cat.search("muestra", cursor=first["next_cursor"])
    assert len(first["items"]) == 10 and len(second["items"]) == 3
    assert second["next_cursor"] is None
    disabled = Catalog(None, None, 4)
    assert not disabled.capabilities()
    with pytest.raises(ProviderError, match="provider_disabled"):
        disabled.search("muestra")
    with pytest.raises(ProviderError, match="provider_disabled"):
        disabled.acquire(first["items"][0]["result_id"])


def _catalog(api, scope="a", folder=None):
    return Catalog(
        folder,
        "k" * 40,
        4,
        metadata_provider="synthetic",
        scope=scope,
        transport=httpx.MockTransport(api),
    )


class API:
    def __init__(self):
        self.book = {
            "provider": "synthetic",
            "provider_id": "work_1",
            "title": "Synthetic",
            "authors": ["Author"],
            "language": "es",
            "cover_url": "private",
            "owned": True,
            "description": "private note",
        }
        self.calls = []
        self.pending = {}
        self.mode = "request_book"
        self.timeout = False
        self.enabled = True

    def __call__(self, request):
        path = request.url.path
        self.calls.append((request.method, path))
        assert request.url.host == "shelfmark"
        assert request.url.port == 8084
        assert request.headers["X-Api-Key"] == "k" * 40
        if path == "/api/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/api/metadata/config":
            return httpx.Response(
                200, json={"provider": "synthetic", "enabled": self.enabled, "available": True}
            )
        if path == "/api/request-policy":
            return httpx.Response(
                200,
                json={"requests_enabled": True, "is_admin": True, "defaults": {"ebook": self.mode}},
            )
        if path == "/api/metadata/search":
            assert request.url.params["provider"] == "synthetic"
            assert request.url.params["page"] == "1"
            return httpx.Response(200, json={"books": [self.book], "has_more": True})
        if path == "/api/metadata/book/synthetic/work_1":
            return httpx.Response(200, json=self.book)
        if path == "/api/requests" and request.method == "POST":
            body = json.loads(request.content)
            assert body["context"]["request_level"] == "book"
            assert "release_data" not in body and "on_behalf_of_user_id" not in body
            self.pending = {"id": 27, "status": "pending", **body}
            if self.timeout:
                raise httpx.ReadTimeout("private note")
            return httpx.Response(201, json=self.pending)
        if path == "/api/requests" and request.method == "GET":
            return httpx.Response(200, json=[{"id": 2, "note": "private"}, self.pending])
        if path == "/api/requests/27" and request.method == "DELETE":
            return httpx.Response(200, json={"status": "cancelled"})
        pytest.fail("unapproved API call")


def test_request_and_status_isolation():
    api = API()
    cat = _catalog(api)
    assert cat.health() == {"shelfmark": True}
    result = cat.search("Synthetic", "es")
    assert result["next_cursor"] == 1
    assert "private" not in repr(result)
    ticket = result["items"][0]["result_id"]
    assert cat.resolve(ticket)["action"] == "request"
    with pytest.raises(ProviderError, match="unsupported_operation"):
        cat.acquire(ticket)
    with pytest.raises(ProviderError, match="result_not_found"):
        _catalog(api, "other").request(ticket)
    job = cat.request(ticket)
    assert job["status"] == "pending"
    assert cat.status(job["job_id"]) == job
    with pytest.raises(ProviderError, match="result_not_found"):
        _catalog(api, "other").status(job["job_id"])
    with pytest.raises(ProviderError, match="result_not_found"):
        cat.status(ticket)
    assert cat.cancel(job["job_id"])["status"] == "cancelled"
    api.pending["book_data"].pop("library_request")
    with pytest.raises(ProviderError, match="result_not_found"):
        cat.status(job["job_id"])


def test_no_download_policy_or_repeat_on_timeout():
    api = API()
    cat = _catalog(api)
    ticket = cat.search("Synthetic")["items"][0]["result_id"]
    api.mode = "download"
    with pytest.raises(ProviderError, match="provider_refused"):
        cat.request(ticket)
    api.mode, api.timeout = "request_book", True
    with pytest.raises(ProviderError, match="provider_uncertain") as err:
        cat.request(ticket)
    assert "private" not in str(err.value)
    assert api.calls.count(("POST", "/api/requests")) == 1


def test_disabled_metadata_source_invalidates_previous_ticket():
    api = API()
    cat = _catalog(api)
    ticket = cat.search("Synthetic")["items"][0]["result_id"]
    api.enabled = False
    assert cat.health() == {"shelfmark": False}
    with pytest.raises(ProviderError, match="provider_disabled"):
        cat.request(ticket)
    assert ("GET", "/api/metadata/book/synthetic/work_1") not in api.calls
    assert ("POST", "/api/requests") not in api.calls


@pytest.mark.parametrize("query", ["http://169.254.169.254", "//internal", "file:x", "a\nb", " "])
def test_untrusted_inputs_do_not_reach_shelfmark(query):
    api = API()
    cat = _catalog(api)
    with pytest.raises(ProviderError, match="invalid_query"):
        cat.search(query)
    with pytest.raises(ProviderError, match="result_not_found"):
        cat.request("shelfmark:../../secret:notasignature")
    assert api.calls == []


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(302, headers={"Location": "http://169.254.169.254/"}),
        httpx.Response(200, content=b"x" * (2 * 1024 * 1024 + 1)),
        httpx.Response(503, json={"error": "secret"}),
        httpx.Response(200, json={"books": [{"provider_id": "../path"}]}),
    ],
)
def test_failures_do_not_block_other_providers(reply, tmp_path):
    calls = []

    def fail(request):
        calls.append(request)
        return reply

    (tmp_path / "Synthetic.pdf").write_bytes(b"test")
    result = _catalog(fail, folder=tmp_path).search("Synthetic")
    assert result["items"][0]["action"] == "acquire"
    assert result["unavailable"] == ["shelfmark"]
    assert len(calls) == 1
    assert "secret" not in repr(result)


@pytest.mark.parametrize(("timeout", "state"), [(True, "uncertain"), (False, "ready")])
def test_request_survives_restart_without_resubmission(tmp_path, timeout, state):
    from types import SimpleNamespace

    from src.library.ledger import Ledger, Problem
    from src.library.service import Library
    from src.library.worker import Worker

    api = API()
    api.timeout = timeout
    cat = _catalog(api)
    client = SimpleNamespace(libraries=lambda: [{"id": 7, "can_upload": True}])

    def open_library():
        return Library(Ledger(tmp_path), {1: client}, {1: cat}, None, "https://service.invalid")

    lib = open_library()
    try:
        ticket = cat.search("Synthetic")["items"][0]["result_id"]
        job_id = lib.start_import(1, "request-once", 7, ticket)["job_id"]
        assert Worker(lib).tick()
        with pytest.raises(Problem, match="not_found"):
            lib.status(2, job_id)
    finally:
        lib.ledger.close()

    lib = open_library()
    try:
        result = lib.start_import(1, "request-once", 7, ticket)
        assert result["job_id"] == job_id and result["state"] == state
        if timeout:
            assert result["error"] == "provider_uncertain"
        else:
            assert result["request_status"] == "pending"
            assert "remote" not in result
        assert not Worker(lib).tick()
        assert api.calls.count(("POST", "/api/requests")) == 1
    finally:
        lib.ledger.close()


def test_public_search_metadata_only_with_isolated_failure():
    def api(request):
        assert request.method == "GET" and not any(
            k in request.headers for k in ("authorization", "cookie", "x-api-key")
        )
        if request.url.host == "openlibrary.org":
            assert request.url.params["q"] == "Ejemplo" and request.url.params["page"] == "1"
            return httpx.Response(
                200,
                json={
                    "docs": [
                        {"key": "/works/OL22W", "title": "Obra", "author_name": ["Una autora"]},
                        {"key": "https://other.invalid", "title": "Untrusted"},
                    ],
                    "numFound": 11,
                },
            )
        assert request.url.host == "www.gutenberg.org"
        assert request.url.params["start_index"] == "1"
        return httpx.Response(
            200,
            content=b"""<feed xmlns="http://www.w3.org/2005/Atom">
        <entry><id>https://www.gutenberg.org/ebooks/12.opds</id><title>Obra</title>
        <content>Un autor</content><link href="https://untrusted.invalid/"/></entry>
        <entry><id>http://untrusted.invalid/9.opds</id><title>X</title></entry></feed>""",
        )

    cat = Catalog(
        None,
        None,
        100,
        public_catalogs=("openlibrary", "gutenberg"),
        transport=httpx.MockTransport(api),
    )
    assert not any(cat.health().values())
    result = cat.search("Ejemplo")
    assert result["next_cursor"] == 1 and all(cat.health().values())
    assert [r["url"] for r in result["items"]] == [
        "https://openlibrary.org/works/OL22W",
        "https://www.gutenberg.org/ebooks/12",
    ]
    assert all(r["action"] == "visit" for r in result["items"])
    for item in result["items"]:
        for fn in (cat.resolve, cat.request, cat.acquire):
            with pytest.raises(ProviderError, match="unsupported_operation"):
                fn(item["result_id"])
    assert cat.search("Ejemplo", formats=["epub"])["items"] == []
    with pytest.raises(ProviderError):
        Catalog(None, None, 100, public_catalogs=("other",))

    def partial(request):
        return (
            api(request)
            if request.url.host == "openlibrary.org"
            else httpx.Response(302, headers={"Location": "https://other.invalid"})
        )

    cat = Catalog(
        None,
        None,
        100,
        public_catalogs=("openlibrary", "gutenberg"),
        transport=httpx.MockTransport(partial),
    )
    found = cat.search("Ejemplo")
    assert len(found["items"]) == 1 and found["unavailable"] == ["gutenberg"]


def test_catalog_dns_restrictions_and_xml_limits(monkeypatch):
    import socket

    from src.providers.public import _pin

    def answer(ip):
        monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, "", (ip, 443))])

    req = httpx.Request("GET", "https://openlibrary.org/search.json")
    for address in ("127.0.0.1", "169.254.169.254", "::1", "fc00::1", "192.0.2.1"):
        answer(address)
        with pytest.raises(ProviderError):
            _pin(req)
    answer("1.1.1.1")
    _pin(req)
    assert (
        req.url.host == "1.1.1.1"
        and req.extensions["sni_hostname"] == req.headers["host"] == "openlibrary.org"
    )
    for payload in (b"<!DOCTYPE feed><feed/>", b"[" * 5000, b"x" * 1000001):
        cat = Catalog(
            None,
            None,
            1,
            public_catalogs=("gutenberg",),
            transport=httpx.MockTransport(lambda req: httpx.Response(200, content=payload)),
        )
        assert cat.search("test")["unavailable"] == ["gutenberg"]
