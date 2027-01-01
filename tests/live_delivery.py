"""Cross the real CWA/MCP boundary with a private temporary ledger and an in-memory mailbox."""

import io
import random
import re
import secrets
import struct
import tempfile
import time
import zipfile
import zlib
from pathlib import Path
from unittest.mock import Mock

import httpx
from starlette.testclient import TestClient

from src.app import Identity, build
from src.library.cwa import CWA
from src.library.edition import prepare_edition, reading_fingerprint
from src.library.ingest import digest
from src.library.ledger import Ledger, uid
from src.library.service import Library
from src.library.worker import Worker
from src.providers import Catalog, ProviderError
from src.providers.registry import Config
from tests.epub_sample import synthetic
from tests.live_cwa import URL, preflight, require

BASE = "http://127.0.0.1:18080"


def approved_import(lib, worker, owner, device, call):
    """Run the full approved-folder path once per fresh development library."""
    client = lib.clients[owner]
    target = next(x["id"] for x in client.libraries() if x["kind"] == "own")
    title = "Ensayo de carpeta autorizada"
    approved = lib.ledger.root / "approved"
    approved.mkdir()
    content = synthetic(title, "approved")
    (approved / f"{title}.spa.epub").write_bytes(content)
    lib.catalogs[owner] = Catalog(approved, None, 1_000_000, scope=str(owner))
    result = call(
        "find_external",
        {"query": title, "provider": "folder", "formats": ["epub"], "availability": "acquire"},
    )
    ticket = result["items"][0]["result_id"]
    require(lib.catalog(owner).acquire(ticket)[1] == content, "acquired different bytes")
    existing = client.search(title, library_id=target)["items"]
    count = lib.mailer.send.call_count
    if not existing:
        rule = lib.configure(
            owner,
            "rule",
            dict(device_id=device, library_id=target, source="folder", language="spa"),
        )
        lib.configure(owner, "toggle_rule", dict(id=rule))
        args = dict(result_id=ticket, library_id=target, idempotency_key=uid())
        job = call("request_book", args)["job_id"]
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if not worker.tick():
                time.sleep(0.5)
            state = lib.status(owner, job)
            if state["state"] == "ready":
                break
            require(state["state"] in ("queued", "processing"), "approved import failed")
        else:
            raise SystemExit("approved import timeout")
        (delivery,) = state["delivery_ids"]
        require(worker.tick(), "missing automatic delivery")
        require(lib.status(owner, delivery)["state"] == "smtp_accepted", "rule failed")
        require(call("request_book", args)["job_id"] == job and not worker.tick(), "replayed job")
        require(lib.mailer.send.call_count == count + 1, "incorrect delivery count")
        require(
            lib.mailer.send.call_args.args[3] == client.download(state["book_id"], "EPUB", 1000000),
            "incorrect automatic attachment",
        )
        print("OK approved source, CWA import, automatic rule, mailbox and replay")
    else:
        require(len(existing) == 1 and existing[0]["title"] == title, "unexpected approved book")
        require(lib.mailer.send.call_count == count, "repeated delivery")
        print("OK approved source, existing book preserved (fresh install exercises rule)")
    lib.catalogs[owner] = Catalog(None, None, 1_000_000)
    try:
        lib.catalog(owner).acquire(ticket)
    except ProviderError as error:
        require(str(error) == "provider_disabled", "unexpected rejection")
    else:
        raise SystemExit("disabled source still available")
    require(len(client.search(title, library_id=target)["items"]) == 1, "catalog unavailable")


def federated_import(lib, worker, owner, device, form):
    """Simulated OPDS, actual reader client, CWA storage and delivery to memory."""
    client = lib.clients[owner]
    target = next(x["id"] for x in client.libraries() if x["kind"] == "own")
    title = "Ensayo federado de lectura"
    content = synthetic(title, "federated")
    if existing := client.search(title, library_id=target)["items"]:
        [book] = existing
        original = client.download(book["id"], "EPUB", lib.limit)
        validated, meta = prepare_edition(original, {}, lib.limit)
        require(
            validated == original
            and reading_fingerprint(validated) == reading_fingerprint(content)
            and meta["title"] == title
            and meta["language"] == "es"
            and meta["author"] == "Taller Sintético",
            "Catalog edition differs",
        )
        print("OK verified existing federated edition and payload")
        return

    def fixture(request):
        require(request.url.host == "feed.example.invalid", "unexpected feed")
        if request.url.path == "/demo.epub":
            return httpx.Response(200, content=content)
        return httpx.Response(
            200,
            json={
                "publications": [
                    {
                        "metadata": {"title": title, "language": "es", "author": "Taller"},
                        "links": [
                            {
                                "rel": "http://opds-spec.org/acquisition/open-access",
                                "type": "application/epub+zip",
                                "href": "demo.epub",
                            }
                        ],
                    }
                ]
            },
        )

    lib.manager.transport = httpx.MockTransport(fixture)
    lib.manager.registry.save(
        owner,
        Config(
            name="demo",
            kind="opds2",
            endpoint="https://feed.example.invalid/search",
            acquire=True,
            license="Synthetic",
        ),
        {},
    )
    page = form("search", source="catalog", query=title)
    result_id = re.search(r'name="result_id" value="(demo:[a-f0-9]+)"', page)[1]
    count = lib.mailer.send.call_count
    form("choose_book", result_id=result_id, library_id=target, destinations=device)
    with lib.ledger.tx() as db:
        ident = db.execute(
            "SELECT id FROM jobs WHERE owner=? AND json_extract(data,'$.provider')='demo'", (owner,)
        ).fetchone()[0]
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if not worker.tick():
            time.sleep(0.5)
        status = lib.status(owner, ident)
        if status["state"] == "ready":
            break
        require(
            status["state"] in ("queued", "processing"),
            "federated import failed: " + str(status["error"]),
        )
    else:
        raise SystemExit("federated timeout")
    [delivery] = status["delivery_ids"]
    require(
        worker.tick() and lib.status(owner, delivery)["state"] == "smtp_accepted",
        "missing selected delivery",
    )
    require(lib.mailer.send.call_count == count + 1, "duplicate delivery")
    require(len(client.search(title, library_id=target)["items"]) == 1, "missing edition")
    print("OK simulated OPDS, private panel, CWA, selected device in memory")


def main():
    users, _ = preflight()
    attached = {kind: secrets.token_urlsafe(32) for kind in ("individual", "shared")}
    credentials = [
        dict(
            id=f"dev-{kind}",
            kind=kind,
            token=token,
            permissions=["library:read", "library:import", "kindle:read", "kindle:send"],
        )
        for kind, token in attached.items()
    ]
    first = Identity.model_validate(dict(users[0], mcp_credentials=credentials))
    owner = first.cwa_id
    client = CWA(URL, first.name, first.password, expected_user_id=owner)
    mail = Mock(enabled=True, sender="test@example.invalid")
    mail.send.return_value = "smtp_accepted"
    with tempfile.TemporaryDirectory(dir=".audit") as temp:
        ledger = Ledger(Path(temp))
        lib = Library(ledger, {owner: client}, {}, mail, BASE)
        worker = Worker(lib)
        app = build(lib, [first], ["127.0.0.1:18080"], False)
        with TestClient(app, base_url=BASE) as session:
            session.headers["Origin"] = BASE
            page = session.post("/control", data={"action": "login", "key": first.panel})
            csrf = re.search(r'name="csrf" value="([a-f0-9]+)"', page.text)[1]

            def form(action, **values):
                r = session.post(
                    "/control", data=dict(action=action, csrf=csrf, key=uid(), **values)
                )
                require(r.status_code == 200, "panel " + action)
                return r.text

            page = form("account", label="Demo")
            account = re.search(r'name="account"><option value="([a-f0-9]+)"', page)[1]
            form("device", account=account, label="Paper", address="synthetic@kindle.com")
            device = lib.devices(owner)[0]["id"]
            form("test", device_id=device)
            require(worker.tick(), "probe not processed")
            with zipfile.ZipFile(io.BytesIO(mail.send.call_args.args[3])) as z:
                code = re.search(rb"<strong>([A-F0-9]+)</strong>", z.read("code.xhtml"))[1].decode()
            page = session.get("/control").text
            probe = re.search(r'name="id" value="([a-f0-9]+)">\s*<label>Código de prueba', page)[1]
            form("confirm", id=probe, reason=code)
            del session.headers["Origin"]
            book = client.search("Ensayo de biblioteca MCP con portada")["items"][0]
            args = dict(device_id=device, book_id=book["id"], idempotency_key=uid())

            def call(tool, arguments, key=first.write):
                response = session.post(
                    "/mcp",
                    headers={
                        "Authorization": "Bearer " + key,
                        "Accept": "application/json, text/event-stream",
                        "MCP-Protocol-Version": "2025-11-25",
                    },
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": "library_" + tool, "arguments": arguments},
                    },
                )
                response.raise_for_status()
                return response.json()["result"]["structuredContent"]["result"]

            def send():
                return call("send_to_kindle", args)["job_id"]

            job_id = send()
            require(worker.tick(), "delivery not processed")
            require(lib.status(owner, job_id)["state"] == "smtp_accepted", "delivery rejected")
            require(send() == job_id and not worker.tick(), "idempotency")
            require(mail.send.call_count == 2, "duplicates")
            require(
                mail.send.call_args.args[3] == client.download(book["id"], "EPUB", 1000000),
                "content mismatch",
            )
            approved_import(lib, worker, owner, device, call)
            direct_import(lib, worker, owner, device, call, session, attached)
            session.headers["Origin"] = BASE
            federated_import(lib, worker, owner, device, form)
        lib.manager.close()
        ledger.close()
        client.close()
    print("OK panel verification, MCP 2025-11-25, CWA EPUB, in-memory delivery, replay")


def direct_import(lib, worker, owner, device, call, session, keys):
    profile = lib.clients[owner]
    target = next(item["id"] for item in profile.libraries() if item["kind"] == "own")
    suffix = uid()[:10]
    title = f"Ensayo de adjunto MCP {suffix}"
    content = synthetic(title, suffix, cover=large_synthetic_cover())
    require(len(content) > 4_000_000, "Multi-megabyte fixture expected")
    lib.transfers.transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200, headers={"content-type": "application/epub+zip"}, stream=httpx.ByteStream(content)
        )
    )
    args = dict(
        library_id=target,
        file=dict(
            file_id="file_synthetic",
            download_url="https://attachments.example.invalid/file",
            file_name="test.epub",
            mime_type="application/epub+zip",
        ),
        idempotency_key=uid(),
        sha256=digest(content),
        size=len(content),
        delivery="device",
        device_id=device,
    )
    result = call("import_file", args, keys["individual"])
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if not worker.tick():
            time.sleep(0.5)
        status = call("job_status", {"job_id": result["job_id"]}, keys["individual"])
        if status["state"] == "ready":
            break
        require(status["state"] in ("queued", "downloading", "processing"), str(status["error"]))
    else:
        raise SystemExit("Direct reference import timed out")
    [delivery] = status["delivery_ids"]
    require(
        worker.tick() and lib.status(owner, delivery)["state"] == "smtp_accepted",
        "Missing selected delivery",
    )
    result = call(
        "upload_begin",
        dict(
            library_id=target,
            filename="test.epub",
            mime_type="application/epub+zip",
            size=len(content),
            sha256=digest(content),
            idempotency_key=uid(),
            delivery="none",
        ),
        keys["shared"],
    )
    split = len(content) // 2
    for offset, chunk in ((0, content[:split]), (split, content[split:])):
        request = session.build_request(
            "PATCH",
            result["transfer_path"],
            content=chunk,
            headers={
                "Authorization": "Bearer " + keys["shared"],
                "Upload-Offset": str(offset),
                "Content-Type": "application/octet-stream",
            },
        )
        request.headers.pop("cookie", None)
        response = session.send(request)
        response.raise_for_status()
    duplicate = response.json()
    require(
        duplicate["error"] == "duplicate" and duplicate["duplicate_of"] == status["job_id"],
        "Binary transfer did not detect the same book",
    )
    require(
        len(profile.search(title, library_id=target)["items"]) == 1, "Duplicate catalogue entry"
    )
    print("OK multi-megabyte attachment reference, real CWA, memory delivery, shared binary replay")


def large_synthetic_cover():
    def chunk(kind, data):
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    width, height = 1250, 1250
    random_pixels = random.Random(42)
    scanlines = b"".join(b"\0" + random_pixels.randbytes(3 * width) for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(scanlines))
        + chunk(b"IEND", b"")
    )


if __name__ == "__main__":
    main()
