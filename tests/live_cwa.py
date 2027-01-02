"""One isolated development stack only. Never run as an application startup hook.

uv run --frozen --env-file .env python -m tests.live_cwa [--bootstrap-only | --corpus]
"""

import argparse
import io
import json
import os
import tempfile
import time
import zipfile
from contextlib import ExitStack, closing
from pathlib import Path

import httpx
from defusedxml.ElementTree import fromstring

from src.library.cwa import CWA, CWAError
from src.library.edition import reading_fingerprint
from src.library.ingest import store, validate
from src.library.metadata import epub_series
from src.provision import configure_conversion
from tests.epub_sample import synthetic

URL = "http://127.0.0.1:18083"
FIXTURES = Path(__file__).parent / "fixtures"
TITLES = {
    "valid.epub": "El viaje de la brújula",
    "repair.epub": "El viento de poniente",
    "complex.pdf": "Cuaderno del arrecife",
    "example.fb2": "La ruta del albatros",
    "example.docx": "El atlas de las mareas",
    "example.mobi": "El faro de invierno",
}
CORPUS = tuple(TITLES)
SHARED = "Synthetic shared"


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def preflight():
    # Refuse the production compose, tunnels to other CWA servers and redirects.
    require(os.getenv("COMPOSE_PROJECT_NAME") == "personal-library-dev", "Expected dev compose")
    require(os.getenv("DELIVERY_ENABLED", "false") == "false", "Disable delivery in development")
    with httpx.Client(base_url=URL, trust_env=False, follow_redirects=False, timeout=5) as client:
        for _ in range(90):
            try:
                if client.get("/api/v1/health").status_code == 200:
                    break
            except httpx.TransportError:
                pass
            time.sleep(2)
        else:
            raise SystemExit("Local CWA did not become ready")
        result = client.get("/api/v1/auth/csrf")
        require(
            result.is_success and "personal_library_dev_session" in result.cookies,
            "Missing local development marker. Refusing bootstrap",
        )
    readers = json.loads(os.environ["LIBRARY_USERS"])
    require(
        [(r["name"], r["cwa_id"]) for r in readers] == [("reader1", 3), ("reader2", 4)],
        "Expected the two synthetic development accounts only",
    )
    password = os.environ["CWA_DEV_PASSWORD"]
    require(len(password) >= 16, "Missing generated development admin password")
    return readers, password


def local_api(cwa, method, path, **kwargs):
    # Only this fixture needs setup/admin operations. They are never exposed via MCP.
    with cwa._session():
        return cwa._json(method, path, **kwargs)


def bootstrap(readers, password, stack):
    admin = stack.enter_context(closing(CWA(URL, "admin", password, expected_user_id=1)))
    try:
        setup = local_api(admin, "GET", "/admin/library/setup")
    except CWAError as err:
        if err.status != 401:
            raise
        # The published image ships with this factory password on first boot.
        first_boot = stack.enter_context(closing(CWA(URL, "admin", "admin123", expected_user_id=1)))
        setup = local_api(first_boot, "GET", "/admin/library/setup")
        if not setup["configured"]:
            require(
                setup["suggested"] == "/calibre-library" and not setup["suggested_has_library"],
                "Unexpected library mount",
            )
            local_api(
                first_boot,
                "POST",
                "/admin/library/setup",
                json={"path": "/calibre-library", "create": True},
            )
        require(
            local_api(first_boot, "GET", "/admin/users")["total"] == 1
            and first_boot.search("")["total"] == 0,
            "Factory login on non-empty instance",
        )
        local_api(first_boot, "PATCH", "/admin/users/1", json={"password": password})
        setup = local_api(admin, "GET", "/admin/library/setup")
    require(
        setup["configured"] and setup["previous"].rstrip("/") == "/calibre-library",
        "Unexpected development catalog",
    )
    configure_conversion(admin)
    accounts = local_api(admin, "GET", "/admin/users")
    require(
        accounts["total"] == len(accounts["items"])
        and {u["name"] for u in accounts["items"]} <= {"admin", "reader1", "reader2"},
        "Unexpected existing accounts",
    )
    users = {u["name"]: u for u in accounts["items"]}
    for reader in readers:
        name = reader["name"]
        email = f"{name}@example.org"
        if name not in users:
            users[name] = local_api(
                admin,
                "POST",
                "/admin/users",
                json={
                    "name": name,
                    "email": email,
                    "password": reader["password"],
                    "roles": {
                        "admin": False,
                        "edit": False,
                        "delete_books": False,
                        "edit_shelfs": False,
                        "upload": True,
                        "download": True,
                        "viewer": True,
                    },
                },
            )
        require(
            users[name]["id"] == reader["cwa_id"]
            and users[name]["email"] == email
            and not users[name]["role"]["admin"],
            "Unexpected reader identity",
        )
    config = local_api(admin, "GET", "/admin/libraries")
    if not config["personal"] or config["loose_to_all"]:
        config = local_api(
            admin,
            "PATCH",
            "/admin/libraries/settings",
            json={"personal": True, "loose_to_all": False},
        )
    if not any(lib["name"] == SHARED for lib in config["items"]):
        local_api(
            admin, "POST", "/admin/libraries", json={"name": SHARED, "originals_folder": False}
        )
    clients = []
    for user in readers:
        client = stack.enter_context(
            closing(
                CWA(
                    URL,
                    user["name"],
                    user["password"],
                    expected_user_id=user["cwa_id"],
                )
            )
        )
        profile = local_api(client, "GET", "/auth/me/profile")["profile"]
        require(
            not profile["auto_send_enabled"] and not profile["kindle_mail"],
            "Native CWA delivery is configured",
        )
        if not any(lib["kind"] == "own" and lib["is_private"] for lib in client.libraries()):
            local_api(client, "PATCH", "/libraries/own", json={"is_private": True})
        clients.append(client)
    ids = []
    for client in clients:
        libraries = client.libraries()
        own = [
            lib["id"]
            for lib in libraries
            if lib["kind"] == "own" and lib["is_private"] and lib["can_upload"]
        ]
        require(
            len(own) == 1
            and any(lib["kind"] == "shared" and lib["name"] == SHARED for lib in libraries),
            "Library setup failed",
        )
        ids.extend(own)
    require(ids[0] != ids[1], "Missing private library separation")
    print(f"OK private libraries {ids}, shared library, native delivery off", flush=True)
    return clients, ids


def upload(client, source, target):
    # Resume the same synthetic import after interruption, within CWA's 24h history.
    recent = local_api(client, "GET", "/uploads")["items"]
    existing = next(
        (
            r["id"]
            for r in recent
            if r["name"] == source.name and r["state"] not in {"failed", "removed", "denied"}
        ),
        None,
    )
    handle = existing or client.upload(source, target)
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        status = client.upload_status(handle)
        if status["state"] in {"done", "duplicate"} and status["book_id"]:
            return status["book_id"]
        require(
            status["state"] in {"queued", "importing", "unknown"},
            f"{source.name} reached {status['state']}",
        )
        time.sleep(1)
    raise SystemExit(f"{source.name} timed out. Check CWA Tasks before retrying")


def check_epub(data):
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        require(
            book.testzip() is None and book.read("mimetype") == b"application/epub+zip",
            "Damaged EPUB output",
        )
        container = fromstring(book.read("META-INF/container.xml"))
        package = fromstring(book.read(container.find(".//{*}rootfile").get("full-path")))
        require(
            package.find(".//{*}title") is not None
            and package.find(".//{*}spine/{*}itemref") is not None,
            "Missing metadata or reading order",
        )
        pages = [
            fromstring(book.read(path))
            for path in book.namelist()
            if path.endswith((".html", ".xhtml", ".htm"))
        ]
        require(
            any(page.find(".//{*}nav") is not None for page in pages)
            or any(
                fromstring(book.read(path)).find(".//{*}navPoint") is not None
                for path in book.namelist()
                if path.endswith(".ncx")
            ),
            "Missing table of contents",
        )
        text = " ".join(" ".join(page.itertext()) for page in pages)
        require("brújula" in text and "¿Cuándo" in text, "Spanish text did not survive conversion")


def check_book(name, owner, other, target):
    source = FIXTURES / name
    original = source.read_bytes()
    if name == "complex.pdf":
        # A distinct synthetic edition also exercises upgrades of dev libraries
        # that still have the older PDF-only fixture.
        original = original.replace(b"Cuaderno del estuario", b"Cuaderno del arrecife")
    suffix = source.suffix[1:]
    with tempfile.TemporaryDirectory(dir=".data") as root:
        preserved = store(Path(root), "original", original, suffix)
        admitted = Path(root) / ("arrecife.pdf" if suffix == "pdf" else name)
        admitted.write_bytes(validate(original, suffix, 10_000_000))
        book_id = upload(owner, admitted, target)
        require(preserved.read_bytes() == original, "Original was changed")
    book = owner.get_book(book_id)
    fmt = "PDF" if name.endswith(".pdf") else "EPUB"
    require(
        target in book["library_ids"]
        and book["authors"] == ["Taller Sintético"]
        and book["title"] == TITLES[name]
        and fmt in book["formats"],
        f"Missing library, metadata or {fmt} for {name}",
    )
    require(
        any(
            row["id"] == book_id for row in owner.search(book["title"], library_id=target)["items"]
        ),
        f"Missing search result for {name}",
    )
    content = owner.download(book_id, fmt, 10_000_000)
    validate(content, fmt.lower(), 10_000_000)
    if fmt == "EPUB":
        require(book["language"] == "spa", f"Missing Spanish language in {name}")
        check_epub(content)
    else:
        validate(owner.download(book_id, "EPUB", 10_000_000), "epub", 10_000_000)
        require(
            content == original and "EPUB" in book["formats"],
            "The PDF must be unchanged",
        )
    check_denial(other, book_id, book, fmt)
    if name == "valid.epub":
        check_sharing(owner, other, book_id, book)
    print(f"OK {name} -> {fmt} ({len(content)} bytes), metadata, search and ACL", flush=True)


def check_denial(other, book_id, book, fmt):
    require(
        all(row["id"] != book_id for row in other.search(book["title"])["items"]),
        "Private book leaked through search",
    )
    for action in (
        lambda: other.get_book(book_id),
        lambda: other.download(book_id, fmt, 10_000_000),
    ):
        try:
            action()
        except CWAError as err:
            if err.status not in {403, 404}:
                raise
        else:
            raise SystemExit("Cross-user access to a private book")


def check_sharing(owner, other, book_id, book):
    """Grant and revoke synthetic catalog access without configuring any delivery."""
    shelf_name = "Synthetic private"
    shelf = next((s for s in owner.shelves() if s["name"] == shelf_name), None)
    shelf = shelf or owner.manage_shelves("create", name=shelf_name)
    owner.manage_shelves("add", shelf["id"], book_id)
    shared = next(lib["id"] for lib in owner.libraries() if lib["name"] == SHARED)
    require(shared not in book["library_ids"], "Expected private synthetic book")
    local_api(owner, "POST", "/libraries/add", json={"book_ids": [book_id], "libraries": [shared]})
    try:
        visible = other.get_book(book_id)
        require(shared in visible["library_ids"], "Missing shared book")
        require(shelf["id"] not in visible["shelf_ids"], "A private shelf leaked through sharing")
        require(shelf["id"] in owner.get_book(book_id)["shelf_ids"], "Missing owner shelf")
    finally:
        local_api(owner, "POST", f"/libraries/{shared}/remove", json={"book_ids": [book_id]})
        owner.manage_shelves("remove", shelf["id"], book_id)
    check_denial(other, book_id, book, "EPUB")
    print("OK shared access, private shelf and revocation", flush=True)


def check_owner(stack, reader, other, password, target):
    admin = stack.enter_context(closing(CWA(URL, "admin", password, expected_user_id=1)))
    client = stack.enter_context(
        closing(
            CWA(
                URL,
                reader["name"],
                reader["password"],
                expected_user_id=reader["cwa_id"],
                library_id=target,
            )
        )
    )
    user_path = f"/admin/users/{reader['cwa_id']}"
    roles = client.owner_preflight()["roles"]
    enabled = {role: True for role in roles}
    config = local_api(admin, "GET", "/admin/config")
    embed = config["features"]["embed_metadata"]
    local_api(admin, "PATCH", user_path, json={"roles": enabled})
    book_id = None
    shelf = None
    try:
        local_api(admin, "PATCH", "/admin/config", json={"features": {"embed_metadata": True}})
        status = client.owner_preflight()
        require(
            status["private_library"]
            and status["non_admin"]
            and status["upload_target"]
            and status["native_delivery_disabled"]
            and all(status["roles"].values()),
            "Owner roles are not effective",
        )
        with tempfile.TemporaryDirectory(dir=".data") as root:
            path = Path(root) / ("owner-" + Path(root).name + ".epub")
            original = synthetic("Apuntes de prueba " + Path(root).name, Path(root).name)
            path.write_bytes(original)
            book_id = upload(client, path, target)
        patch = {"title": "Cuaderno del taller", "series": "Costa norte", "series_index": 2.5}
        book = client.update_metadata(book_id, patch)
        require(all(book[key] == value for key, value in patch.items()), "Missing metadata change")
        out = validate(client.download(book_id, "EPUB", 10_000_000), "epub", 10_000_000)
        require(
            epub_series(out) == {"series": "Costa norte", "series_index": 2.5},
            "Stale series in export",
        )
        require(
            reading_fingerprint(out) == reading_fingerprint(original), "Export altered reading text"
        )
        shelf = client.manage_shelves("create", name="Colección sintética " + str(book_id))
        client.manage_shelves("add", shelf["id"], book_id)
        require(shelf["id"] in client.get_book(book_id)["shelf_ids"], "Missing shelf membership")
        check_denial(other, book_id, book, "EPUB")
        client.manage_shelves("remove", shelf["id"], book_id)
        require(
            shelf["id"] not in client.get_book(book_id)["shelf_ids"],
            "Shelf membership still present",
        )
        client.delete_book(book_id)
        try:
            client.get_book(book_id)
        except CWAError as exc:
            require(exc.code == "cwa_not_found", "Unexpected response after deletion")
            book_id = None
        else:
            raise SystemExit("Synthetic book still accessible after deletion")
        print(
            "OK owner roles, metadata CRUD, EPUB export, shelf membership and reader isolation",
            flush=True,
        )
    finally:
        if book_id is not None:
            client.delete_book(book_id)
        if shelf is not None:
            client.manage_shelves("delete", shelf["id"])
        local_api(admin, "PATCH", "/admin/config", json={"features": {"embed_metadata": embed}})
        local_api(admin, "PATCH", user_path, json={"roles": roles})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--bootstrap-only", action="store_true")
    modes.add_argument("--corpus", action="store_true")
    options = parser.parse_args()
    readers, password = preflight()
    with ExitStack() as stack:
        clients, ids = bootstrap(readers, password, stack)
        if not options.bootstrap_only:
            for index, name in enumerate(CORPUS if options.corpus else CORPUS[:1]):
                i = index % 2
                check_book(name, clients[i], clients[1 - i], ids[i])
        if options.corpus:
            check_owner(stack, readers[0], clients[1], password, ids[0])


if __name__ == "__main__":
    main()
