"""Cross the real CWA/MCP boundary with a private temporary ledger and an in-memory mailbox."""

import io
import re
import tempfile
import time
import zipfile
from pathlib import Path
from unittest.mock import Mock

from starlette.testclient import TestClient

from src.app import Identity, build
from src.library.cwa import CWA
from src.library.ledger import Ledger, uid
from src.library.service import Library
from src.library.worker import Worker
from src.providers import Catalog, ProviderError
from tests.live_cwa import URL, preflight, require
from tests.live_mcp import synthetic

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
    result = call("find_external", {"query": title})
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


def main():
    users, _ = preflight()
    first = Identity.model_validate(users[0])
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
            probe = re.search(
                r'name="action" value="confirm".*?name="id" value="([a-f0-9]+)"', page
            )[1]
            form("confirm", id=probe, reason=code)
            del session.headers["Origin"]
            book = client.search("Ensayo de biblioteca MCP")["items"][0]
            args = dict(device_id=device, book_id=book["id"], idempotency_key=uid())

            def call(tool, arguments):
                response = session.post(
                    "/mcp",
                    headers={
                        "Authorization": "Bearer " + first.write,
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
        ledger.close()
        client.close()
    print("OK panel verification, MCP 2025-11-25, CWA EPUB, in-memory delivery, replay")


if __name__ == "__main__":
    main()
