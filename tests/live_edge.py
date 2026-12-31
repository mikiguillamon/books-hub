"""Probe the private Compose proxy from bridge. Do not publish a test port."""

import subprocess
import sys
from pathlib import Path


def check():
    import httpx

    # Verify only anonymous responses on the isolated Compose network.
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
            ("/upload", 403),
        ):
            response = client.get(path)
            assert response.status_code == status, (path, response.status_code)
            assert response.headers["cache-control"] == "private, no-store"
            assert response.headers["x-content-type-options"] == "nosniff"
            assert response.headers["strict-transport-security"] == "max-age=31536000"
        csrf = client.get("/api/v1/auth/csrf")
        csrf.raise_for_status()
        cookies = csrf.headers.get_list("set-cookie")
        assert cookies
        for line in cookies:
            attrs = {part.strip().lower() for part in line.split(";")[1:]}
            if not {"httponly", "samesite=lax", "secure"} <= attrs:
                raise SystemExit("Unsafe cookie flags")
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
