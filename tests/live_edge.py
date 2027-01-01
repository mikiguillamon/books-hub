"""Probe the private Compose proxy from bridge. Do not publish a test port."""

import subprocess
import sys
from pathlib import Path


def check_reader(client):
    """Reuse the browser cookie through the proxy, inside the Docker network."""
    import json
    import os
    import re

    origin = os.environ.get("BOOKS_ORIGIN")
    if not origin:
        return
    assert origin == "https://books.example.invalid"
    user = json.loads(os.environ["LIBRARY_USERS"])[0]
    name = os.environ["CWA_SESSION_COOKIE"]

    def post(path, **payload):
        csrf = client.get("/api/v1/auth/csrf").json()["csrf_token"]
        # The test hop is plain HTTP on Docker; a browser uses these Secure
        # cookies over the TLS endpoint only.
        client.headers["Cookie"] = name + "=" + client.cookies[name]
        response = client.post(path, json=payload, headers={"X-CSRFToken": csrf, "Origin": origin})
        return response

    login = post("/api/v1/auth/login", username=user["name"], password=user["password"])
    assert login.status_code == 200 and login.json()["id"] == user["cwa_id"]
    client.headers["Cookie"] = name + "=" + client.cookies[name]
    assert login.json()["role"]["upload"] is False
    assert client.get("/api/v1/auth/me").json()["role"]["upload"] is False
    panel = client.get(
        "/control", headers={"X-Books-Catalog": "0", "X-Forwarded-For": "203.0.113.1"}
    )
    assert panel.status_code == 200 and "Volver a la biblioteca" in panel.text
    assert "Clave de acceso" not in panel.text and user["name"] in panel.text
    assert "no-store" in panel.headers["cache-control"]
    assert 'id="upload"' in panel.text and "Añadir a mi biblioteca" in panel.text
    assert client.get("/control?page=1").status_code == 200
    assert client.get("/control/").status_code == 403
    csrf = re.search(r'name="csrf" value="([a-f0-9]+)"', panel.text)[1]
    # Exercise Origin and CSRF without creating persistent devices or jobs.
    form = {"action": "account", "label": "", "csrf": csrf}
    assert client.post("/control", data=form).status_code == 403
    denied = client.post("/control", data={**form, "csrf": "wrong"}, headers={"Origin": origin})
    assert denied.status_code == 403
    accepted = client.post("/control", data=form, headers={"Origin": origin})
    assert accepted.status_code == 400  # empty label is rejected by the business layer
    assert post("/api/v1/auth/logout").status_code == 204
    client.headers.pop("Cookie")
    assert client.get("/control").status_code == 403
    print("OK CWA reader session, proxy identity, CSRF, origin and logout")


def check():
    import json
    import os

    import httpx

    # Never leave the isolated Compose network.
    with httpx.Client(
        base_url="http://edge:8080",
        headers={"Host": "books.example.invalid"},
        follow_redirects=False,
        trust_env=False,
        timeout=10,
    ) as client:
        for path, status in (
            ("/", 200),
            ("/api/v1/health", 200),
            ("/api/v1/books", 401),
            ("/control", 403),
            ("/metrics", 403),
            ("/mcp", 403),
            ("/api/v1/upload", 403),
            ("/upload", 302),
        ):
            response = client.get(path)
            assert response.status_code == status, (path, response.status_code)
            assert response.headers["cache-control"] == "private, no-store"
            assert response.headers["x-content-type-options"] == "nosniff"
            assert response.headers["strict-transport-security"] == "max-age=31536000"
        assert client.get("/upload?test=1").headers["location"] == "/control"
        assert client.post("/upload", content=b"test").status_code == 403
        direct = client.post("/api/v1/upload", content=b"test")
        assert direct.status_code == 403 and "/control" in direct.json()["error"]["message"]
        csrf = client.get("/api/v1/auth/csrf")
        csrf.raise_for_status()
        cookies = csrf.headers.get_list("set-cookie")
        assert cookies
        for line in cookies:
            attrs = {part.strip().lower() for part in line.split(";")[1:]}
            if not {"httponly", "samesite=lax", "secure"} <= attrs:
                raise SystemExit("Unsafe cookie flags")
        check_reader(client)
    with httpx.Client(base_url="http://edge:8081", trust_env=False, timeout=10) as client:
        assert client.get("/mcp").status_code == 401
        assert client.get("/mcp?key=invalid").status_code == 404
        for path in ("/", "/control", "/metrics", "/api/v1/books"):
            assert client.get(path).status_code == 404
        user = json.loads(os.environ["LIBRARY_USERS"])[0]
        for scope in ("panel", "read", "write"):
            assert client.post(
                "/mcp",
                headers={"Authorization": "Bearer " + user[scope], "X-Library-Public-Mcp": "0"},
            ).status_code == (401 if scope == "panel" else 403)
    print("OK edge, anonymous access, blocked routes, cache and cookie flags")


if __name__ == "__main__":
    if sys.argv[0] == "-" and sys.argv[1:] == ["--probe"]:
        check()
    else:
        from tests.docker_dev import running_image

        running_image("bridge")
        running_image("edge")
        subprocess.run(
            ["docker", "compose", "exec", "-T", "bridge", "python", "-", "--probe"],
            input=Path(__file__).read_bytes(),
            timeout=45,
            check=True,
        )
