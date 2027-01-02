"""Small, user-bound client for Calibre-Web Automated v5.0.0.

Each instance owns one session. Never use an administrator session to serve readers.
Policy and approval decisions belong to the caller. CWA enforces its own ACLs too.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from html import escape
from pathlib import Path
from threading import RLock

import httpx

from src.providers.normalize import isbn13

from .metadata import series_key

_API = "/api/v1"
_UPLOAD_STATES = {
    "queued",
    "importing",
    "failed",
    "done",
    "duplicate",
    "held",
    "asked",
    "denied",
    "removed",
}
_FIELDS = {
    "title",
    "authors",
    "tags",
    "languages",
    "publisher",
    "pubdate",
    "isbn",
    "series",
    "series_index",
    "description",
}


class CWAError(RuntimeError):
    """Stable public code only. Upstream bodies, paths and filenames may be sensitive."""

    def __init__(self, code: str, status: int = 502):
        self.code = code
        self.status = status
        super().__init__(code)


def _positive(value: int) -> int:
    if type(value) is not int or value < 1:
        raise CWAError("invalid_id", 400)
    return value


def _paging(page: int, per_page: int) -> dict:
    return {"page": _positive(page), "per_page": min(_positive(per_page), 200)}


def _book(row: dict, *, detail: bool = False) -> dict:
    # Detail and list serializers deliberately differ in v5.
    book = {
        "id": row["id"],
        "title": row["title"],
        "authors": [a["name"] for a in row["authors"]] if detail else row["authors"],
        "formats": [(f["format"] if detail else f).upper() for f in row["formats"]],
        "last_modified": row.get("last_modified"),
    }
    if detail:
        languages = [lang["id"] for lang in row["languages"]]
        book.update(
            languages=languages,
            language=languages[0] if languages else "",
            library_ids=[lib["id"] for lib in row["in_libraries"]],
            shelf_ids=row["shelf_ids"],
            tags=[tag["name"] for tag in row["tags"]],
            isbn=next((i["val"] for i in row["identifiers"] if i["type"].lower() == "isbn"), ""),
            publishers=[p["name"] for p in row.get("publishers", ())],
            pubdate=row.get("pubdate"),
            series=(row.get("series") or {}).get("name"),
            series_index=row.get("series_index"),
            description_html=(row.get("description_html") or "")[:4000],
        )
    return book


def _catalog(me: dict) -> list[dict]:
    # library_targets may include *invisible* libraries to which offers can be made.
    # Only use targets to narrow the user's visible choices. Never return their names.
    targets = {
        target["id"]
        for target in me["library_targets"]
        if target["kind"] in {"own", "shared"} and target["can_change"] and not target["asks"]
    }
    visible = list(me["libraries"])
    if not visible and me["is_child"]:
        # CWA suppresses the selector when a limited account only has its own library.
        visible = [lib for lib in me["library_targets"] if lib["kind"] == "own"]
    return [
        {
            "id": lib["id"],
            "name": lib["name"],
            "kind": lib["kind"],
            "is_private": lib["is_private"],
            "can_upload": me["role"]["upload"] and lib["id"] in targets,
        }
        for lib in visible
    ]


def _check(response: httpx.Response) -> None:
    if response.is_success:
        return
    status = response.status_code
    code = {
        400: "cwa_invalid_request",
        401: "cwa_auth",
        403: "cwa_forbidden",
        404: "cwa_not_found",
        409: "cwa_conflict",
        413: "cwa_too_large",
        429: "cwa_rate_limited",
    }.get(status, "cwa_unavailable")
    raise CWAError(code, status if 400 <= status < 500 else 502)


class CWA:
    def __init__(
        self,
        url: str,
        username: str,
        password: str,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30,
        expected_user_id: int | None = None,
        library_id: int | None = None,
    ):
        base = httpx.URL(url)
        if (
            base.scheme not in {"https", "http"}
            or not base.host
            or base.userinfo
            or base.query
            or base.fragment
        ):
            raise CWAError("cwa_config", 500)
        if not username or not password:
            raise CWAError("cwa_config", 500)
        self._user = username
        self._password = password
        self._user_id = _positive(expected_user_id) if expected_user_id is not None else None
        self.library_id = _positive(library_id) if library_id is not None else None
        self._lock = RLock()
        self._client = httpx.Client(
            base_url=base,
            timeout=timeout,
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            headers={"Accept-Encoding": "identity"},
        )

    def close(self) -> None:
        with self._lock:
            self._client.close()

    def _json(self, method: str, path: str, **kwargs) -> dict:
        if method != "GET":
            # Fetch a fresh token before every mutation. Never replay a mutation on error.
            token = self._json("GET", "/auth/csrf")["csrf_token"]
            if not token:
                raise CWAError("cwa_csrf")
            kwargs["headers"] = {"X-CSRFToken": token}
        response = self._client.request(method, _API + path, **kwargs)
        _check(response)
        if response.status_code == 204:
            return {}
        data = response.json()
        if not isinstance(data, dict):
            raise CWAError("cwa_protocol")
        return data

    @contextmanager
    def _session(self) -> Iterator[dict]:
        """Keep identity, CSRF and cookies together throughout one operation."""
        with self._lock:
            try:
                me = None
                if self._client.cookies:
                    try:
                        me = self._json("GET", "/auth/me")
                    except CWAError as exc:
                        if exc.status != 401:
                            raise
                if not me or me.get("anonymous"):
                    self._client.cookies.clear()
                    self._json(
                        "POST",
                        "/auth/login",
                        json={
                            "username": self._user,
                            "password": self._password,
                            "remember": False,
                        },
                    )
                    me = self._json("GET", "/auth/me")
                if (
                    me["anonymous"]
                    or me["name"].casefold() != self._user.casefold()
                    or (self._user_id is not None and me["id"] != self._user_id)
                ):
                    self._client.cookies.clear()
                    raise CWAError("cwa_identity", 403)
                self._user_id = me["id"]
                yield me
            except httpx.TimeoutException:
                raise CWAError("cwa_timeout", 504) from None
            except httpx.HTTPError:
                raise CWAError("cwa_unavailable") from None
            except KeyError, ValueError, TypeError, AttributeError, IndexError:
                raise CWAError("cwa_protocol") from None

    def libraries(self) -> list[dict]:
        with self._session() as me:
            return self._libraries(me)

    def _libraries(self, me):
        libraries = _catalog(me)
        if self.library_id is None:
            return libraries
        return [
            lib
            for lib in libraries
            if lib["id"] == self.library_id and lib["kind"] == "own" and lib["is_private"]
        ]

    def owner_preflight(self):
        with self._session() as me:
            roles = me["role"]
            libraries = self._libraries(me)
            return {
                "library_id": self.library_id,
                "private_library": bool(libraries),
                "non_admin": roles["admin"] is False,
                "roles": {
                    role: roles[role] is True
                    for role in (
                        "viewer",
                        "edit",
                        "delete_books",
                        "upload",
                        "download",
                        "edit_shelfs",
                    )
                },
                "upload_target": any(lib["can_upload"] for lib in libraries),
                "native_delivery_disabled": self._json("GET", "/auth/me/profile")["profile"][
                    "auto_send_enabled"
                ]
                is False,
            }

    @staticmethod
    def _require_role(me, role, *, allow_admin=False):
        if not (me["role"][role] or (allow_admin and me["role"]["admin"])):
            raise CWAError(f"cwa_role_{role}_required", 403)

    def search(
        self,
        query: str,
        page: int = 1,
        per_page: int = 20,
        library_id: int | None = None,
    ) -> dict:
        with self._session() as me:
            selected = "all"
            if library_id is None:
                library_id = self.library_id
            if library_id is not None:
                # CWA silently falls back to the default on an invalid selector.
                if _positive(library_id) not in {lib["id"] for lib in self._libraries(me)}:
                    raise CWAError("cwa_forbidden", 403)
                selected = str(library_id)
            params = _paging(page, per_page)
            if query.strip():
                params["q"] = query
            data = self._json(
                "GET",
                "/search" if "q" in params else "/books",
                params=params,
                headers={"X-CWA-Library": selected},
            )
            return {
                "items": [_book(row) for row in data["items"]],
                **{k: data[k] for k in ("page", "per_page", "total", "pages")},
            }

    def get_book(self, book_id: int) -> dict:
        with self._session():
            return self._get_book(book_id)

    def _get_book(self, book_id):
        book = _book(self._json("GET", f"/books/{_positive(book_id)}"), detail=True)
        if self.library_id is not None and self.library_id not in book["library_ids"]:
            raise CWAError("cwa_not_found", 404)
        return book

    def _require_single_sender(self) -> None:
        # A profile can change while the bridge is running. Do not cache this setting.
        profile = self._json("GET", "/auth/me/profile")["profile"]
        if profile["auto_send_enabled"] is not False:
            raise CWAError("cwa_native_delivery", 403)

    def upload(self, path: str | Path, library_id: int) -> str:
        """Only for files already validated and staged by the importer."""
        with self._session() as me:
            self._require_role(me, "upload")
            if _positive(library_id) not in {
                lib["id"] for lib in self._libraries(me) if lib["can_upload"]
            }:
                raise CWAError("cwa_forbidden", 403)
            self._require_single_sender()
            source = Path(path)
            with source.open("rb") as stream:
                data = self._json(
                    "POST",
                    "/upload",
                    files={"file": (source.name, stream)},
                    data={"libraries": str(library_id)},
                )
            if data["status"] != "queued_for_ingest" or len(data["ids"]) != 1 or not data["ids"][0]:
                raise CWAError("cwa_protocol")
            return data["ids"][0]

    def upload_status(self, upload_id: str) -> dict:
        with self._session():
            for row in self._json("GET", "/uploads")["items"]:
                if row["id"] == upload_id and row["state"] in _UPLOAD_STATES:
                    return {"state": row["state"], "book_id": (row.get("book") or {}).get("id")}
            # This endpoint is a recent history, not a durable queue.
            return {"state": "unknown", "book_id": None}

    def download(self, book_id: int, fmt: str, max_bytes: int) -> bytes:
        fmt = fmt.upper()
        if fmt not in {"EPUB", "PDF"} or max_bytes < 1:
            raise CWAError("invalid_download", 400)
        with self._session() as me:
            self._require_role(me, "download")
            if self.library_id is not None:
                self._get_book(book_id)
            self._require_single_sender()
            path = f"/download/{_positive(book_id)}/{fmt.lower()}"
            with self._client.stream("GET", path) as response:
                _check(response)
                if int(response.headers.get("content-length", 0)) > max_bytes:
                    raise CWAError("cwa_too_large", 413)
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise CWAError("cwa_protocol")
                buf = bytearray()
                for chunk in response.iter_bytes(chunk_size=65536):
                    if len(buf) + len(chunk) > max_bytes:
                        raise CWAError("cwa_too_large", 413)
                    buf.extend(chunk)
                if not buf.startswith(b"PK\x03\x04" if fmt == "EPUB" else b"%PDF-"):
                    raise CWAError("cwa_invalid_document")
                return bytes(buf)

    def _private_shelves(self) -> list[dict]:
        return [
            {k: row[k] for k in ("id", "name", "count")}
            for row in self._json("GET", "/shelves")["items"]
            if row["is_owner"] and not row["is_public"]
        ]

    def shelves(self) -> list[dict]:
        with self._session():
            return self._private_shelves()

    def manage_shelves(
        self,
        action: str,
        shelf_id: int | None = None,
        book_id: int | None = None,
        name: str | None = None,
    ) -> dict:
        with self._session():
            if action == "list":
                return {"items": self._private_shelves()}
            if action == "create" and name and name.strip():
                if self.library_id is not None:
                    same = [
                        shelf
                        for shelf in self._private_shelves()
                        if series_key(shelf["name"]) == series_key(name)
                    ]
                    if len(same) == 1:
                        return same[0]
                    if same:
                        raise CWAError("cwa_shelf_ambiguous", 409)
                row = self._json("POST", "/shelves", json={"name": name, "is_public": False})
                return {k: row[k] for k in ("id", "name", "count")}
            if not shelf_id:
                raise CWAError("invalid_shelf_action", 400)
            if _positive(shelf_id) not in {s["id"] for s in self._private_shelves()}:
                raise CWAError("cwa_forbidden", 403)
            if action == "rename" and name and name.strip():
                row = self._json("PATCH", f"/shelves/{shelf_id}", json={"name": name})
                return {k: row[k] for k in ("id", "name", "count")}
            if action == "delete":
                self._json("DELETE", f"/shelves/{shelf_id}")
                return {"shelf_id": shelf_id, "status": "deleted"}
            if action not in {"add", "remove"} or not book_id:
                raise CWAError("invalid_shelf_action", 400)
            path = f"/shelves/{shelf_id}/books"
            if action == "add":
                data = self._json("POST", path, json={"book_ids": [_positive(book_id)]})
                result = data["results"][0]["status"]
                if result not in {"added", "already_present"}:
                    raise CWAError("cwa_not_found", 404)
            else:
                self._json("DELETE", f"{path}/{_positive(book_id)}")
                result = "removed"
            return {"shelf_id": shelf_id, "book_id": book_id, "status": result}

    def update_metadata(self, book_id: int, changes: dict) -> dict:
        if not changes or changes.keys() - _FIELDS:
            raise CWAError("invalid_metadata", 400)
        with self._session() as me:
            self._require_role(me, "edit", allow_admin=True)
            path = f"/books/{_positive(book_id)}"
            changes = dict(changes)
            if "isbn" in changes:
                identifier = isbn13(changes.pop("isbn"))
                if not identifier:
                    raise CWAError("invalid_isbn", 400)
                current = self._json("GET", path)["identifiers"]
                changes["identifiers"] = {
                    row["type"]: row["val"] for row in current if row["type"].lower() != "isbn"
                } | {"isbn": identifier}
            if "description" in changes:
                changes["description"] = escape(changes["description"])
            data = self._json("PATCH", path, json=changes)
            return _book(data, detail=True)

    def update_cover(self, book_id: int, cover: bytes) -> dict:
        with self._session() as me:
            self._require_role(me, "edit")
            data = self._json(
                "POST",
                f"/books/{_positive(book_id)}/cover",
                files={"cover": ("cover.png", cover, "image/png")},
            )
            cover_url = data.get("cover_url")
            if not isinstance(cover_url, str) or not cover_url:
                raise CWAError("cwa_cover_unconfirmed")
            return _book(data, detail=True)

    def convert(self, book_id: int, source: str) -> str:
        if source not in {"PDF", "DOCX", "MOBI", "FB2", "CBZ"}:
            raise CWAError("invalid_format", 400)
        with self._session() as me:
            self._require_role(me, "edit", allow_admin=True)
            self._require_single_sender()
            result = self._json(
                "POST", f"/books/{_positive(book_id)}/convert", json={"from": source, "to": "EPUB"}
            )
            task_id = result.get("task_id")
            if result.get("queued") is not True or not isinstance(task_id, str) or not task_id:
                raise CWAError("cwa_conversion_unconfirmed")
            return task_id

    def conversion_status(self, task_id: str) -> tuple[str, int | None]:
        # CWA localizes status text. v5.0.0 also returns a numeric code.
        with self._session():
            for row in self._json("GET", "/tasks")["items"]:
                if row["task_id"] == task_id:
                    state = {
                        0: "pending",
                        1: "failed",
                        2: "pending",
                        3: "done",
                        4: "unknown",
                        5: "failed",
                    }.get(row["stat"], "unknown")
                    token = str(row.get("progress", "")).split(" ", 1)[0]
                    progress = (
                        int(token)
                        if token.isascii() and token.isdecimal() and len(token) <= 3
                        else None
                    )
                    return state, progress if progress is None or progress <= 100 else None
        return "unknown", None

    def remove_format(self, book_id: int, fmt: str):
        if fmt not in {"EPUB", "PDF", "DOCX", "MOBI", "FB2", "CBZ"}:
            raise CWAError("invalid_format", 400)
        with self._session() as me:
            self._require_role(me, "delete_books")
            return self._json("DELETE", f"/books/{_positive(book_id)}/formats/{fmt}")

    def delete_book(self, book_id: int) -> dict:
        """Irreversible for all readers. Caller must first verify human approval."""
        with self._session() as me:
            self._require_role(me, "delete_books")
            self._json("DELETE", f"/books/{_positive(book_id)}")
            return {"deleted": True, "book_id": book_id}

    def find_duplicates(self, page: int = 1, per_page: int = 20) -> dict:
        with self._session():
            data = self._json("GET", "/duplicates", params=_paging(page, per_page))
            return {
                "items": [{"books": [_book(book) for book in g["books"]]} for g in data["items"]],
                **{k: data[k] for k in ("page", "per_page", "total", "pages", "needs_full_scan")},
            }
