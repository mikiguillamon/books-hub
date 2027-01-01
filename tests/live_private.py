"""Verify the read-only relay with synthetic identities, without a host port."""

import asyncio
import json
import os
import secrets
import sys
from pathlib import Path


async def probe(host):
    import httpx
    import httpx2

    from mcp import Client

    reader = json.loads(os.environ["LIBRARY_USERS"])[0]
    url = f"http://{host}:8080"
    with httpx.Client(base_url=url, trust_env=False, timeout=5) as client:
        for path in (
            "/control",
            "/metrics",
            "/mcp/",
            "/mcp?key=invalid",
            "/transfers/0123456789abcdef0123456789abcdef",
            "/files/1/epub",
            "/",
        ):
            assert client.get(path).status_code == 404
        assert client.get("/health").status_code == 403
        assert client.post("/mcp").status_code == 401
        for scope, code in (("panel", 401), ("write", 403)):
            headers = {
                "Authorization": "Bearer " + reader[scope],
                "X-Library-Read-Only": "",
                "X-Library-Public-Mcp": "1",
            }
            assert client.post("/mcp", headers=headers).status_code == code
        assert client.post("/mcp", headers={"Origin": "https://example.org"}).status_code == 403

    class Auth(httpx2.Auth):
        def auth_flow(self, request):
            request.headers["Authorization"] = "Bearer " + reader["read"]
            yield request

    async with Client(url + "/mcp", auth=Auth(), cache=None) as session:
        tools = (await session.list_tools()).tools
        assert len(tools) == 7
        assert all(t.annotations.read_only_hint for t in tools)
        assert not (await session.call_tool("library_list", {})).is_error
        assert (await session.call_tool("library_delete_book", {})).is_error
    print("OK isolated MCP, read-only discovery, private endpoints refused")


def run():
    from tests.docker_dev import docker, running_image

    running_image("bridge")
    image = docker("build", "-q", "--target", "mcp-read", "edge", timeout=240)
    name = "test-relay-" + secrets.token_hex(6)
    ident = docker(
        "run",
        "--rm",
        "-d",
        "--name",
        name,
        "--network",
        "personal-library-dev_delivery",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--tmpfs",
        "/tmp",
        image,
    )
    try:
        print(
            docker(
                "compose",
                "exec",
                "-T",
                "bridge",
                "python",
                "-",
                "--probe",
                name,
                body=Path(__file__).read_bytes(),
            )
        )
    finally:
        docker("stop", ident)


if __name__ == "__main__":
    if sys.argv[0] == "-" and sys.argv[1:2] == ["--probe"]:
        asyncio.run(probe(sys.argv[2]))
    else:
        run()
