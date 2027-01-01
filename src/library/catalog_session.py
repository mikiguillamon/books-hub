"""Use CWA as the authority for browser access to the reader's panel."""

import hmac
import re
import secrets
from ipaddress import ip_address
from urllib.parse import urlsplit

import httpx

from .ledger import require


class CatalogSession:
    def __init__(self, origin, cookie, names):
        require(
            re.fullmatch(r"https://[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?", origin),
            "invalid_books_origin",
        )
        require(re.fullmatch(r"[a-zA-Z0-9_]{1,64}", cookie), "invalid_session_cookie")
        self.origin = origin
        self.host = urlsplit(origin).netloc
        self.cookie = cookie
        self.names = names
        self.csrf_key = secrets.token_bytes(32)

    async def resolve(self, request, *, upload=False):
        # Forward exactly one session cookie. In particular, never exchange a
        # remember-me token for a new session or pass any proxy login header.
        values = []
        for line in request.headers.getlist("cookie"):
            for entry in line.split(";"):
                name, _, value = entry.strip().partition("=")
                if name.strip() == self.cookie:
                    values.append(value)
        if len(values) != 1 or not re.fullmatch(r"[A-Za-z0-9._-]{1,4096}", values[0]):
            return None

        # Strong CWA sessions bind the browser's User-Agent and the IP that
        # edge supplies to ProxyFix. Edge replaces X-Forwarded-For on both routes.
        session = values[0]
        try:
            peer = request.headers.getlist("x-forwarded-for")
            if len(peer) != 1 or "%" in peer[0]:
                return None
            headers = {
                "Cookie": f"{self.cookie}={session}",
                "User-Agent": request.headers.get("user-agent", "").encode("latin-1"),
                "X-Forwarded-For": str(ip_address(peer[0])),
            }
            async with httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False) as c:
                response = await c.get("http://cwa:8083/api/v1/auth/me", headers=headers)
                if response.status_code != 200:
                    return None
                me = response.json()
                if upload:
                    tokens = request.headers.getlist("x-csrftoken")
                    if len(tokens) != 1 or not re.fullmatch(r"[A-Za-z0-9._-]{1,512}", tokens[0]):
                        return None
                    # The pinned CWA contract rejects an empty upload after checking
                    # its own CSRF token and upload permissions. No file is forwarded.
                    probe = await c.post(
                        "http://cwa:8083/api/v1/upload",
                        headers=headers | {"X-CSRFToken": tokens[0]},
                    )
                    if probe.status_code != 400:
                        return None
                    body = probe.json()
                    problem = body.get("error") if isinstance(body, dict) else None
                    if not isinstance(problem, dict) or problem.get("code") != "invalid_request":
                        return None
        except httpx.HTTPError, ValueError:
            return None
        if not isinstance(me, dict):
            return None
        owner = me.get("id")
        if (
            type(owner) is not int
            or owner not in self.names
            or self.names[owner] != me.get("name")
            or self.names[owner].casefold() == "guest"
            or me.get("anonymous") is not False
            or not isinstance(me.get("role"), dict)
            or me["role"].get("admin") is not False
        ):
            return None
        # No session cache: revocation in CWA takes effect on the next request.
        binding = f"{owner}:{session}".encode("ascii")
        return owner, hmac.digest(self.csrf_key, binding, "sha256").hex()
