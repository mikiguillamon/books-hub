"""Contract fixtures follow the JSON serializers in the upstream v5.0.0 tag."""

import json

import httpx
import pytest

from src.library.cwa import CWA, CWAError

OWN = {"id": 7, "name": "Mine", "kind": "own", "can_change": True, "is_private": True}
SHARED = {**OWN, "id": 8, "kind": "shared", "name": "Family", "is_private": False}
OFFER = {**OWN, "id": 9, "kind": "person", "name": "Invisible", "can_change": False}
ME = {
    "anonymous": False,
    "is_child": False,
    "id": 2,
    "name": "reader",
    "libraries": [OWN, SHARED],
    "library_targets": [{**lib, "asks": lib == OFFER} for lib in (OWN, SHARED, OFFER)],
    "role": {
        "upload": True,
        "download": True,
        "edit": False,
        "admin": False,
        "delete_books": False,
    },
}
BOOK = {
    "id": 17,
    "title": "Synthetic",
    "authors": ["A Reader"],
    "formats": ["EPUB"],
    "last_modified": "2026-12-27T13:00:00Z",
}
DETAIL = {
    **BOOK,
    "authors": [{"name": "A Reader", "id": 3}],
    "formats": [{"format": "EPUB", "download_url": "https://not-used.invalid/"}],
    "languages": [{"id": "spa", "name": "Spanish"}],
    "identifiers": [{"type": "ISBN", "val": "synthetic"}],
    "publishers": [{"id": 8, "name": "Synthetic Press"}],
    "series": {"id": 7, "name": "Example Series"},
    "series_index": 1.0,
    "pubdate": "2026-01-01",
    "description_html": "<p>Synthetic description</p>",
    "in_libraries": [OWN],
    "tags": [{"name": "Demo"}],
    "shelf_ids": [5],
    "added_by": "private",
}
PAGED = {"page": 1, "per_page": 20, "pages": 1, "total": 1, "items": [BOOK]}
SHELF = {"id": 5, "name": "Private", "is_public": False, "is_owner": True, "count": 1}


class Upstream:
    def __init__(self):
        self.calls = []
        self.routes = {}
        self.me = ME
        self.auto_send = False
        self.logins = 0

    def __call__(self, request):
        assert request.url.host == "cwa"
        path = request.url.path.removeprefix("/api/v1")
        if path == "/auth/csrf":
            return httpx.Response(
                200,
                json={"csrf_token": "csrf"},
                headers={"Set-Cookie": "cwa_session=test; Path=/; HttpOnly"},
            )
        assert request.headers.get("cookie") == "cwa_session=test"
        if request.method != "GET":
            assert request.headers["X-CSRFToken"] == "csrf"
        if path == "/auth/login":
            assert json.loads(request.content) == {
                "username": "reader",
                "password": "synthetic",
                "remember": False,
            }
            self.logins += 1
            return httpx.Response(200, json={"name": "reader"})
        if path == "/auth/me":
            return httpx.Response(200, json=self.me)
        if path == "/auth/me/profile":
            return httpx.Response(200, json={"profile": {"auto_send_enabled": self.auto_send}})
        self.calls.append(request)
        outcome = self.routes[request.method, path]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome if isinstance(outcome, httpx.Response) else httpx.Response(200, json=outcome)


@pytest.fixture()
def pair():
    server = Upstream()
    client = CWA(
        "http://cwa:8083",
        "reader",
        "synthetic",
        transport=httpx.MockTransport(server),
        expected_user_id=2,
    )
    try:
        yield client, server
    finally:
        client.close()


def test_catalog_search_and_download_respect_real_cwa_identity(pair):
    cwa, server = pair
    server.routes = {
        ("GET", "/search"): {**PAGED, "items": [{**BOOK, "cover_url": "/private"}]},
        ("GET", "/books"): PAGED,
        ("GET", "/books/17"): DETAIL,
        ("GET", "/download/17/epub"): httpx.Response(200, content=b"PK\x03\x04demo"),
    }
    assert [lib["id"] for lib in cwa.libraries() if lib["can_upload"]] == [7, 8]
    assert cwa.search("A Reader", library_id=7) == PAGED
    assert server.calls[-1].url.params["q"] == "A Reader"
    assert server.calls[-1].headers["X-CWA-Library"] == "7"
    assert cwa.search("") == PAGED
    assert server.calls[-1].headers["X-CWA-Library"] == "all"
    assert cwa.get_book(17) == {
        **BOOK,
        "library_ids": [7],
        "tags": ["Demo"],
        "isbn": "synthetic",
        "shelf_ids": [5],
        "languages": ["spa"],
        "language": "spa",
        "publishers": ["Synthetic Press"],
        "series": "Example Series",
        "series_index": 1.0,
        "pubdate": "2026-01-01",
        "description_html": "<p>Synthetic description</p>",
    }
    assert cwa.download(17, "epub", 80) == b"PK\x03\x04demo"
    assert server.logins == 1
    server.me = {**ME, "id": 3}
    with pytest.raises(CWAError, match="cwa_identity"):
        cwa.get_book(17)
    assert len(server.calls) == 4


def test_private_library_targets_are_not_accessible(pair, tmp_path):
    cwa, server = pair
    for func in [
        lambda: cwa.search("test", library_id=9),
        lambda: cwa.upload(tmp_path / "x.epub", 9),
    ]:
        with pytest.raises(CWAError, match="cwa_forbidden"):
            func()
    server.me = {**ME, "anonymous": True}
    with pytest.raises(CWAError, match="cwa_identity"):
        cwa.libraries()
    assert not server.calls


def test_native_auto_send_blocks_both_sides_of_the_delivery_flow(pair, tmp_path):
    cwa, server = pair
    cwa.libraries()
    server.auto_send = True
    with pytest.raises(CWAError, match="cwa_native_delivery"):
        cwa.upload(tmp_path / "synthetic.epub", 7)
    with pytest.raises(CWAError, match="cwa_native_delivery"):
        cwa.download(17, "EPUB", 80)
    assert not server.calls


def test_import_and_follow_up(pair, tmp_path):
    cwa, server = pair
    source = tmp_path / "synthetic.fb2"
    source.write_bytes(b"<FictionBook/>")
    server.routes = {
        ("POST", "/upload"): httpx.Response(
            202,
            json={
                "status": "queued_for_ingest",
                "ids": ["new_2_staged.fb2"],
                "held_for_review": True,
            },
        ),
        ("GET", "/uploads"): {
            "items": [
                {"id": "new_2_staged.fb2", "state": "held", "book": None},
                {"id": "some-other.fb2", "state": "done", "book": {"id": 17, "title": "Synthetic"}},
            ]
        },
    }
    stage_id = cwa.upload(source, 7)
    body = server.calls[-1].content
    assert b'name="libraries"\r\n\r\n7' in body
    assert b'name="file"; filename="synthetic.fb2"' in body
    assert b"<FictionBook/>" in body
    assert cwa.upload_status(stage_id) == {"state": "held", "book_id": None}
    assert cwa.upload_status("gone") == {"state": "unknown", "book_id": None}
    assert cwa.upload_status("some-other.fb2") == {"state": "done", "book_id": 17}


def test_upload_timeout_does_not_repeat_or_reveal_private_data(pair, tmp_path):
    cwa, server = pair
    source = tmp_path / "synthetic.epub"
    source.write_bytes(b"synthetic")
    server.routes[("POST", "/upload")] = httpx.ReadTimeout("private path")
    with pytest.raises(CWAError) as err:
        cwa.upload(source, 8)
    assert str(err.value) == "cwa_timeout" and err.value.status == 504
    assert len(server.calls) == 1


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(302, headers={"Location": "http://outside.invalid/"}), "cwa_unavailable"),
        (httpx.Response(200, content=b"<html/>"), "cwa_invalid_document"),
        (httpx.Response(404, text="private"), "cwa_not_found"),
        (httpx.Response(200, content=b"%PDF-1234567"), "cwa_too_large"),
        (httpx.Response(200, stream=httpx.ByteStream(b"%PDF-1234567")), "cwa_too_large"),
    ],
)
def test_bad_downloads(pair, response, error):
    cwa, server = pair
    server.routes[("GET", "/download/17/pdf")] = response
    with pytest.raises(CWAError, match=error):
        cwa.download(17, "PDF", 10)
    assert len(server.calls) == 1


def test_shelves_are_private_and_not_shared(pair):
    cwa, server = pair
    server.routes = {
        ("GET", "/shelves"): {
            "items": [
                SHELF,
                {**SHELF, "id": 6, "is_public": True},
                {**SHELF, "id": 7, "is_owner": False},
            ]
        },
        ("POST", "/shelves"): SHELF,
        ("POST", "/shelves/5/books"): {"results": [{"book_id": 17, "status": "added"}]},
        ("DELETE", "/shelves/5/books/17"): httpx.Response(204),
    }
    assert cwa.manage_shelves("list") == {"items": [{"id": 5, "name": "Private", "count": 1}]}
    assert cwa.manage_shelves("create", name="Private")["id"] == 5
    assert json.loads(server.calls[-1].content)["is_public"] is False
    assert cwa.manage_shelves("add", 5, 17)["status"] == "added"
    assert json.loads(server.calls[-1].content) == {"book_ids": [17]}
    assert cwa.manage_shelves("remove", 5, 17)["status"] == "removed"
    for shelf_id in (6, 7):
        with pytest.raises(CWAError, match="cwa_forbidden"):
            cwa.manage_shelves("add", shelf_id, 17)


def test_update_and_delete_recheck_roles_and_limit_fields(pair):
    cwa, server = pair
    with pytest.raises(CWAError, match="cwa_role_delete_books_required"):
        cwa.delete_book(17)
    with pytest.raises(CWAError, match="cwa_role_edit_required"):
        cwa.update_metadata(17, {"title": "Updated"})
    with pytest.raises(CWAError, match="invalid_metadata"):
        cwa.update_metadata(17, {"cover_url": "http://invalid/"})
    assert not server.calls
    server.me = {**ME, "role": {**ME["role"], "edit": True, "delete_books": True}}
    server.routes = {
        ("GET", "/books/17"): {
            **DETAIL,
            "identifiers": [
                {"type": "ISBN", "val": "previous"},
                {"type": "doi", "val": "10.0000/demo"},
            ],
        },
        ("PATCH", "/books/17"): {**DETAIL, "title": "Updated"},
        ("DELETE", "/books/17"): httpx.Response(204),
        ("GET", "/duplicates"): {
            **PAGED,
            "items": [{"books": [BOOK]}],
            "needs_full_scan": False,
            "removed": [{"backup": "/private/path"}],
        },
    }
    assert cwa.update_metadata(17, {"title": "Updated"})["title"] == "Updated"
    cwa.update_metadata(17, {"isbn": "978-1-4028-9462-6", "description": "Notes <review>"})
    assert json.loads(server.calls[-1].content) == {
        "identifiers": {"doi": "10.0000/demo", "isbn": "9781402894626"},
        "description": "Notes &lt;review&gt;",
    }
    assert "private" not in repr(cwa.find_duplicates())
    assert cwa.delete_book(17) == {"deleted": True, "book_id": 17}


def test_convert_cover_and_remove_format_upstream_contract(pair):
    cwa, server = pair
    with pytest.raises(CWAError, match="cwa_role_edit_required"):
        cwa.convert(17, "PDF")
    server.me = {**ME, "role": {**ME["role"], "edit": True, "delete_books": True}}
    server.routes = {
        ("POST", "/books/17/convert"): httpx.Response(
            202,
            json={
                "queued": True,
                "task_id": "test-task",
                "book_id": 17,
            },
        ),
        ("GET", "/tasks"): {
            "items": [
                {
                    "task_id": "test-task",
                    "stat": 2,
                    "progress": "72 %",
                    "status": "En curso",
                    "error": "private path",
                }
            ]
        },
        ("POST", "/books/17/cover"): {**DETAIL, "cover_url": "/cover/17/md"},
        ("DELETE", "/books/17/formats/PDF"): httpx.Response(204),
    }
    assert cwa.convert(17, "PDF") == "test-task"
    assert json.loads(server.calls[-1].content) == {"from": "PDF", "to": "EPUB"}
    assert cwa.conversion_status("test-task") == ("pending", 72)
    assert cwa.conversion_status("missing") == ("unknown", None)
    assert cwa.update_cover(17, b"synthetic-image")["id"] == 17
    assert b'name="cover"; filename="cover.png"' in server.calls[-1].content
    assert cwa.remove_format(17, "PDF") == {}
