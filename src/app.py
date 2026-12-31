"""Private ASGI entrypoint. A panel session never authorizes MCP, or vice versa."""

import asyncio
import json
import logging
import os
import secrets
import sqlite3
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from jinja2 import Environment, FileSystemLoader
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Route

from .library.cwa import CWA, CWAError
from .library.ledger import Ledger, Problem, now, require, uid
from .library.mail import Mailer
from .library.service import Library
from .library.worker import Worker
from .mcp.tools import application
from .providers import Catalog, ProviderError


class Identity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    name: str = Field(min_length=1, max_length=64)
    cwa_id: int = Field(gt=0)
    password: str = Field(min_length=1)
    panel: str = Field(min_length=32, max_length=128, pattern="^[a-zA-Z0-9_-]+$")
    read: str = Field(min_length=32, max_length=128, pattern="^[a-zA-Z0-9_-]+$")
    write: str | None = Field(
        default=None, min_length=32, max_length=128, pattern="^[a-zA-Z0-9_-]+$"
    )
    providers: bool = False
    shared_delivery: list[int] = Field(default_factory=list, max_length=100)


class Guard:
    def __init__(self, app, keys, limit):
        self.app, self.keys, self.limit = app, keys, limit
        self.windows = defaultdict(deque)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        path = scope["path"]

        def deny(status):
            return PlainTextResponse("Acceso restringido", status)(scope, receive, send)

        if path not in ("/health", "/metrics"):
            client = scope.get("client") or ("local",)
            queue = self.windows[client[0]]
            while queue and queue[0] < time.monotonic() - 60:
                queue.popleft()
            if len(queue) >= 120:
                return await deny(429)
            queue.append(time.monotonic())
        if path.startswith("/mcp"):
            auth = headers.get("authorization", "")
            if not auth.startswith("Bearer ") or len(headers.getlist("authorization")) != 1:
                return await deny(401)
            identity = self.keys.get(auth[7:])
            if not identity or identity[1] == "panel":
                return await deny(401)
            # The private relay overwrites this flag. It can only narrow access.
            if headers.get("x-library-read-only") and identity[1] != "read":
                return await deny(403)
            scope["library_identity"] = identity
        elif path not in ("/health", "/metrics", "/control"):
            return await deny(404)
        if path == "/control" and scope["method"] == "POST":
            length = headers.get("content-length", "")
            if (
                not length.isascii()
                or not length.isdigit()
                or len(length) > 10
                or int(length) > self.limit + 16384
            ):
                return await deny(413)
        return await self.app(scope, receive, send)


class Panel:
    def __init__(self, lib, keys, names):
        self.lib, self.keys, self.names = lib, keys, names
        self.sessions = {}
        self.forms = asyncio.Semaphore(2)
        self.origin = urlsplit(lib.url)
        require(
            self.origin.scheme == "https"
            or (
                self.origin.scheme == "http" and self.origin.hostname in ("127.0.0.1", "localhost")
            ),
            "panel_https_required",
        )
        require(
            self.origin.netloc and self.origin.path == "" and not self.origin.username,
            "invalid_origin",
        )
        self.secure = self.origin.scheme == "https"
        self.cookie = "__Host-library" if self.secure else "library_dev"
        self.template = Environment(
            loader=FileSystemLoader(Path(__file__).parent), autoescape=True
        ).get_template("panel.html")

    def snapshot(self, owner, page):
        with self.lib.ledger.tx() as db:
            accounts = db.execute("SELECT * FROM accounts WHERE owner=?", (owner,)).fetchall()
            rules = db.execute(
                """SELECT r.*,d.label FROM rules r JOIN devices d ON r.device=d.id
                                WHERE r.owner=? ORDER BY priority""",
                (owner,),
            ).fetchall()
            jobs = [
                dict(r, data=json.loads(r["data"]))
                for r in db.execute(
                    "SELECT * FROM jobs WHERE owner=? ORDER BY created DESC,rowid DESC LIMIT 50 OFFSET ?",
                    (owner, (page - 1) * 50),
                )
            ]
        try:
            libraries = self.lib.clients[owner].libraries()
            shelves = self.lib.clients[owner].shelves()
            offline = False
        except CWAError:
            libraries, shelves, offline = [], [], True
        return dict(
            accounts=accounts,
            devices=self.lib.devices(owner),
            rules=rules,
            jobs=jobs,
            libraries=libraries,
            shelves=shelves,
            offline=offline,
            delivery=self.lib.mailer.enabled,
            providers=self.lib.catalogs[owner].health() if owner in self.lib.catalogs else {},
        )

    def perform(self, owner, form, filedata):
        action = form["action"]
        if action in ("device", "account", "toggle_device", "rule", "toggle_rule"):
            self.lib.configure(owner, action, form)
        elif action == "upload":
            ident = (
                form.get("ticket")
                or self.lib.start_import(owner, form["key"], int(form["library_id"]))["job_id"]
            )
            self.lib.receive(owner, ident, form["file"].filename, filedata)
        elif action in ("test", "send", "resend"):
            reason = form.get("reason", "").strip() if action == "resend" else ""
            require(action != "resend" or 4 <= len(reason) <= 200, "reason_required")
            self.lib.send(
                owner,
                form["key"],
                int(form["book_id"]) if action != "test" else None,
                form["device_id"],
                test=action == "test",
                reason=reason,
            )
        else:
            self.lib.decide(owner, form["id"], action, form.get("reason", ""))

    async def handle(self, request):
        if request.headers.get("host") != self.origin.netloc:
            return PlainTextResponse("Host inválido", 403)
        if request.method == "POST" and request.headers.get("origin") != self.lib.url:
            return PlainTextResponse("Origen inválido", 403)
        self.sessions = {k: v for k, v in self.sessions.items() if v[2] > now()}
        cookie = request.cookies.get(self.cookie)
        session = self.sessions.get(cookie)
        error = None
        if request.method == "POST":
            try:
                if not session and (
                    request.headers.get("content-type") != "application/x-www-form-urlencoded"
                    or int(request.headers["content-length"]) > 1024
                ):
                    return PlainTextResponse("Acceso restringido", 401)
                async with (
                    self.forms,
                    request.form(max_files=1, max_fields=16, max_part_size=8192) as form,
                ):
                    redirect = RedirectResponse("/control", 303)
                    if form["action"] == "login":
                        key = self.keys.get(form["key"])
                        require(key and key[1] == "panel", "invalid_login")
                        token = secrets.token_urlsafe(32)
                        self.sessions[token] = (key[0], uid(), now() + 3600)
                        redirect.set_cookie(
                            self.cookie,
                            token,
                            secure=self.secure,
                            httponly=True,
                            samesite="strict",
                            max_age=3600,
                        )
                        if request.query_params.get("ticket"):
                            redirect.headers["location"] = "/control?ticket=" + uid_safe(
                                request.query_params["ticket"]
                            )
                        return redirect
                    require(
                        session and secrets.compare_digest(session[1], form.get("csrf", "")),
                        "invalid_session",
                    )
                    if form["action"] == "logout":
                        self.sessions.pop(cookie, None)
                        redirect.delete_cookie(self.cookie, secure=self.secure)
                        return redirect
                    filedata = None
                    if form["action"] == "upload":
                        filedata = await form["file"].read(self.lib.limit + 1)
                        require(0 < len(filedata) <= self.lib.limit, "file_size")
                    await run_in_threadpool(self.perform, session[0], form, filedata)
                    return redirect
            except (CWAError, ProviderError, Problem) as exc:
                error = exc.code
            except KeyError, ValueError, TypeError, AttributeError, sqlite3.IntegrityError:
                error = "invalid_input"
        ctx = {}
        if session:
            raw = request.query_params.get("page", "1")
            page = max(1, int(raw)) if raw.isdecimal() and len(raw) <= 6 else 1
            ctx = await run_in_threadpool(self.snapshot, session[0], page)
            ctx["page"] = page
            ctx.update(
                name=self.names[session[0]],
                csrf=session[1],
                ticket=uid_safe(request.query_params.get("ticket", "")),
            )
        return HTMLResponse(
            self.template.render(**ctx, error=error, key=uid()),
            400 if error else 200,
            headers={
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
            },
        )


def uid_safe(value):
    return value if len(value) == 32 and all(c in "abcdef0123456789" for c in value) else ""


def build(lib, users, hosts, run_worker=True):
    names = {}
    keys = {}
    for user in users:
        require(
            user.cwa_id not in names
            and user.name.casefold() not in {n.casefold() for n in names.values()},
            "duplicate_identity",
        )
        names[user.cwa_id] = user.name
        lib.shared[user.cwa_id] = user.shared_delivery
        for scope in ("panel", "read", "write"):
            token = getattr(user, scope)
            if token:
                require(token not in keys, "duplicate_key")
                keys[token] = (user.cwa_id, scope)
    require(names, "no_users")
    with lib.ledger.tx() as db:
        for ident, name in names.items():
            db.execute("INSERT OR IGNORE INTO identities VALUES(?,?)", (ident, name.casefold()))
            require(
                db.execute(
                    "SELECT 1 FROM identities WHERE owner=? AND name=?", (ident, name.casefold())
                ).fetchone(),
                "identity_changed",
            )
    panel = Panel(lib, keys, names)
    worker = Worker(lib)

    def upstream_ready():
        if not lib.ledger.metrics()["queued"]:
            return False
        try:
            return httpx.get("http://cwa:8083/api/v1/health", timeout=5, trust_env=False).is_success
        except httpx.HTTPError:
            return False

    worker.ready = upstream_ready

    def health(request):
        ok = (
            not run_worker or worker.thread.is_alive() and time.monotonic() - worker.heartbeat < 180
        )
        with lib.ledger.tx() as db:
            db.execute("SELECT 1 FROM jobs LIMIT 1")
        return JSONResponse({"ok": ok}, 200 if ok else 503)

    def metrics(request):
        return JSONResponse(lib.ledger.metrics())

    routes = [
        Route("/control", panel.handle, methods=["GET", "POST"]),
        Route("/health", health),
        Route("/metrics", metrics),
    ]
    app = application(lib, hosts, routes)
    sdk_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifecycle(instance):
        async with sdk_lifespan(instance):
            if run_worker:
                worker.thread.start()
            try:
                yield
            finally:
                if run_worker:
                    worker.stop.set()
                    await run_in_threadpool(worker.thread.join)
                    for client in lib.clients.values():
                        client.close()
                    lib.ledger.close()

    app.router.lifespan_context = lifecycle
    return Guard(app, keys, lib.limit)


def create_app():
    os.umask(0o077)
    for name in ("mcp", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        users = TypeAdapter(list[Identity]).validate_json(os.environ["LIBRARY_USERS"])
    except Exception:
        raise ValueError("Invalid LIBRARY_USERS") from None
    limit = int(os.getenv("MAX_BYTES", "30000000"))
    require(0 < limit <= 50_000_000, "invalid_limit")
    clients = {
        u.cwa_id: CWA("http://cwa:8083", u.name, u.password, expected_user_id=u.cwa_id)
        for u in users
    }
    catalogs = {
        u.cwa_id: Catalog(
            Path("/approved") if os.getenv("APPROVED_FOLDER") == "true" else None,
            os.getenv("SHELFMARK_API_KEY"),
            limit,
            metadata_provider=os.getenv("METADATA_PROVIDER"),
            scope=str(u.cwa_id),
        )
        for u in users
        if u.providers
    }
    lib = Library(
        Ledger(Path("/state")), clients, catalogs, Mailer(), os.environ["PANEL_URL"], limit
    )
    return build(lib, users, os.getenv("MCP_HOSTS", "bridge:8000").split(","))
