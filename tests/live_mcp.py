"""Private, synthetic dev-only SDK and browserless HTTP acceptance."""

import asyncio
import io
import json
import os
import re
import zipfile

import httpx
import httpx2

from mcp import Client
from src.library.ledger import uid
from tests.live_cwa import FIXTURES, preflight, require

BASE = "http://127.0.0.1:18080"


class Bearer(httpx2.Auth):
    def __init__(self, key):
        self.key = key

    def auth_flow(self, request):
        request.headers["Authorization"] = "Bearer " + self.key
        yield request


def session(key):
    return Client(BASE + "/mcp", auth=Bearer(key), cache=None)


async def call(client, tool, error=False, **args):
    response = await client.call_tool("library_" + tool, args)
    require(bool(response.is_error) == error, f"{tool}: unexpected result")
    require("correlation_id" in response.structured_content, "missing correlation ID")
    return response.structured_content["error" if error else "result"]


def synthetic(title="Ensayo de biblioteca MCP", identifier="smoke"):
    out = io.BytesIO()
    with zipfile.ZipFile(FIXTURES / "valid.epub") as src, zipfile.ZipFile(out, "w") as archive:
        for entry in src.namelist():
            archive.writestr(
                entry,
                src.read(entry)
                .replace("El viaje de la brújula".encode(), title.encode())
                .replace(b"library:valid", f"library:{identifier}".encode()),
            )
    return out.getvalue()


async def main():
    preflight()
    first, second = json.loads(os.environ["LIBRARY_USERS"])
    async with httpx.AsyncClient(base_url=BASE, trust_env=False, timeout=20) as browser:
        require((await browser.get("/health")).status_code == 200, "bridge")
        require((await browser.post("/mcp")).status_code == 401, "anonymous access")
        async with session(first["write"]) as writer, session(second["read"]) as reader:
            tools = (await writer.list_tools()).tools
            require(
                len(tools) == 13
                and all(t.input_schema.get("additionalProperties") is False for t in tools),
                "discovery",
            )
            require(len((await reader.list_tools()).tools) == 7, "scope")
            print("SDK", writer.protocol_version, "tools", len(tools))
            require(
                await call(reader, "import", True, library_id=2, idempotency_key=uid())
                == "read_only",
                "read isolation",
            )
            require(
                await call(writer, "list", True, user_id=4) == "invalid_input", "identity injection"
            )
            library = next(
                lib for lib in (await call(writer, "list"))["libraries"] if lib["kind"] == "own"
            )
            params = dict(library_id=library["id"], idempotency_key="dev-upload-mcp-001")
            ticket = await call(writer, "import", **params)
            if ticket["state"] == "awaiting_upload":
                url = ticket["upload_url"]
                origin = os.environ.get("BOOKS_ORIGIN") or BASE
                require(url == origin + "/control?ticket=" + ticket["job_id"], "upload origin")
                # Exercise the separate private route using the same single-use ticket.
                # The integrated catalog route is exercised over the edge in live_edge.
                url = BASE + "/control?ticket=" + ticket["job_id"]
                browser.headers["Origin"] = BASE
                login = await browser.post(
                    url, data={"action": "login", "key": first["panel"]}, follow_redirects=True
                )
                require(login.status_code == 200, "panel login")
                csrf = re.search(r'name="csrf" value="([a-f0-9]+)"', login.text)[1]
                data = dict(action="upload", ticket=ticket["job_id"], csrf=csrf)
                files = {"file": ("test.epub", synthetic())}
                require(
                    (await browser.post(url, data=data, files=files)).status_code == 303, "upload"
                )
                require(
                    (await browser.post(url, data=data, files=files)).status_code == 400,
                    "ticket replay",
                )
            require(
                await call(reader, "job_status", True, job_id=ticket["job_id"]) == "not_found",
                "cross-user job",
            )
            for _ in range(35):
                status = await call(writer, "job_status", job_id=ticket["job_id"])
                if status["state"] not in ("queued", "processing", "submitting"):
                    break
                await asyncio.sleep(3)
            require(status["state"] == "ready", f"import {status['state']} {status['error']}")
            found = await call(writer, "search", query="Ensayo de biblioteca MCP")
            require(found["items"] and found["items"][0]["id"] == status["book_id"], "search")
            require(
                not (await call(reader, "search", query="Ensayo de biblioteca MCP"))["items"],
                "data leak",
            )
            require(
                await call(
                    writer,
                    "send_to_kindle",
                    True,
                    book_id=status["book_id"],
                    device_id=uid(),
                    idempotency_key=uid(),
                )
                == "delivery_disabled",
                "outgoing mail enabled",
            )
            print(
                "OK authenticated HTTP, read/write, import, isolation, search and disabled delivery"
            )


if __name__ == "__main__":
    asyncio.run(main())
