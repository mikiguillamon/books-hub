"""Run with 'python -m tests.live_shelfmark'. Uses a new, offline, disposable container."""

import os
import secrets
import subprocess
import sys
import time
from pathlib import Path


def run_isolated():
    from tests.docker_dev import running_image

    # Keep the HTTP probe inside the isolated network namespace. The key exists only
    # inside this process tree and no host paths, sockets, or production data are mounted.
    entrypoint = """
set -eu
export SHELFMARK_API_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
/app/entrypoint.sh > /tmp/shelfmark-test.log 2>&1 &
python - --probe || { tail -n 40 /tmp/shelfmark-test.log; exit 1; }
"""
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--user=1000:1000",
            "--read-only",
            "--tmpfs",
            "/home/shelfmark:size=16m,uid=1000,gid=1000,mode=0700,nosuid,nodev,noexec",
            "--tmpfs",
            "/tmp:rw,size=128m,nosuid,nodev",
            "--tmpfs",
            "/config:rw,uid=1000,gid=1000,size=32m",
            "--tmpfs",
            "/books:rw,uid=1000,gid=1000,size=32m",
            "--cap-drop=ALL",
            "--security-opt",
            "no-new-privileges",
            "-e",
            "AUTH_METHOD=builtin",
            "-e",
            "ENABLE_LOGGING=false",
            "-e",
            "DIRECT_DOWNLOAD_ENABLED=false",
            "-e",
            "LOG_LEVEL=WARNING",
            "-e",
            'GUNICORN_CMD_ARGS=--access-logformat "%(m)s %(s)s %(L)s"',
            "-i",
            "--entrypoint",
            "/bin/bash",
            running_image("shelfmark"),
            "-c",
            entrypoint,
        ],
        input=Path(__file__).read_bytes(),
        check=True,
    )


def probe():
    import requests  # Supplied by the upstream image, not required on the host.

    base = "http://127.0.0.1:8084/api/"
    session = requests.Session()
    session.headers.update({"X-Api-Key": os.environ["SHELFMARK_API_KEY"]})
    for _ in range(60):
        try:
            if requests.get(base + "health", timeout=2).status_code == 200:
                break
        except requests.RequestException:
            pass
        time.sleep(0.5)
    else:
        raise SystemExit("Shelfmark startup failed")

    def req(method, path, status=200, **body):
        response = session.request(method, base + path, json=body or None, timeout=4)
        print(method, path, response.status_code)
        assert response.status_code == status
        return response.json()

    assert requests.get(base + "status", timeout=3).status_code == 401
    assert req("GET", "health")["coordinator"] == "running"
    assert not req("GET", "admin/users")
    req(
        "POST",
        "admin/users",
        201,
        role="admin",
        username="test-admin",
        password=secrets.token_urlsafe(32),
    )
    req("PUT", "settings/users", REQUESTS_ENABLED=True, REQUEST_POLICY_DEFAULT_EBOOK="request_book")
    policy = req("GET", "request-policy")
    assert policy["requests_enabled"] and policy["defaults"]["ebook"] == "request_book"
    data = {
        "provider": "openlibrary",
        "provider_id": "OLTEST",
        "title": "Synthetic Book",
        "author": "Synthetic Author",
        "content_type": "ebook",
        "library_request": "abcde",
    }
    context = {"content_type": "ebook", "source": "*", "request_level": "book"}
    created = req("POST", "requests", 201, book_data=data, context=context)
    assert created["status"] == "pending" and created["book_data"]["library_request"] == "abcde"
    req("POST", "requests", 409, book_data=data, context=context)
    assert req("GET", "requests?limit=100&offset=0")[0]["id"] == created["id"]
    assert req("DELETE", "requests/" + str(created["id"]))["status"] == "cancelled"
    req("GET", "metadata/search?query=Synthetic&provider=openlibrary", 503)
    assert req("GET", "metadata/config?provider=openlibrary")["enabled"] is False
    print("Shelfmark isolated smoke PASS")


if __name__ == "__main__":
    if sys.argv == ["-", "--probe"]:
        probe()
    elif len(sys.argv) == 1:
        run_isolated()
    else:
        raise SystemExit("Run without arguments. Only the disposable container may run probes.")
