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
from starlette.requests import ClientDisconnect
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from starlette.routing import Route

from .library.browser_upload import UPLOAD, UPLOADS, BrowserUpload
from .library.catalog_session import CatalogSession
from .library.cwa import CWA, CWAError
from .library.intake import CHUNK_LIMIT, DEFAULT_IMPORT_BYTES, MAX_IMPORT_BYTES, IntakeProblem
from .library.kindle import SEND_TO_KINDLE_WEB
from .library.kindle_direct import SESSION_LIMIT
from .library.kindle_inventory import deletion_status, inventory, record
from .library.ledger import Ledger, Problem, job, now, require, uid
from .library.mail import Mailer
from .library.service import Library, quarantined_epub
from .library.worker import Worker
from .mcp.auth import READ, Credential, legacy_grant
from .mcp.catalog import KindleObservation, MetadataBatch, MetadataPreview
from .mcp.tools import application
from .providers import Catalog, ProviderError
from .providers import panel as discovery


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
    provider_admin: bool = False
    shared_delivery: list[int] = Field(default_factory=list, max_length=100)
    mcp_credentials: list[Credential] = Field(default_factory=list, max_length=32)


class Guard:
    def __init__(self, app, mcp_keys, limit, owner_mode=False):
        self.app, self.mcp_keys, self.limit = app, mcp_keys, limit
        self.owner_mode = owner_mode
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
        if path == "/mcp" or path.startswith(("/transfers/", "/files/")):
            auth = headers.get("authorization", "")
            if not auth.startswith("Bearer ") or len(headers.getlist("authorization")) != 1:
                return await deny(401)
            identity = self.mcp_keys.get(auth[7:])
            if not identity:
                return await deny(401)
            # The two relays set their own markers and discard caller-supplied values.
            public_https = headers.getlist("x-library-public-mcp") == ["1"]
            if public_https and not identity.public_https and not self.owner_mode:
                return await deny(403)
            if (
                not public_https
                and headers.get("x-library-read-only")
                and (path != "/mcp" or not identity.permissions <= READ)
            ):
                return await deny(403)
            scope["library_identity"] = identity
        elif path not in ("/health", "/metrics", "/control", UPLOAD, UPLOADS):
            return await deny(404)
        if path in ("/control", UPLOAD) and scope["method"] == "POST":
            length = headers.get("content-length", "")
            ceiling = (
                min(64 * 1024**2, 2 * self.limit + 256 * 1024)
                if path == UPLOAD
                else self.limit + 16384
            )
            if (
                not length.isascii()
                or not length.isdigit()
                or len(length) > 10
                or int(length) > ceiling
            ):
                return await deny(413)
        return await self.app(scope, receive, send)


class Panel:
    def __init__(self, lib, keys, names, catalog):
        self.lib, self.keys, self.names = lib, keys, names
        self.catalog = catalog
        self.sessions = {}
        self.admins = set()
        self.forms = asyncio.Semaphore(2)
        self.actions = asyncio.Semaphore(8)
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
        templates = Environment(loader=FileSystemLoader(Path(__file__).parent), autoescape=True)
        templates.filters["utc"] = lambda value: (
            time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(value)) if value else "—"
        )
        self.template = templates.get_template("panel.html")

    def snapshot(self, owner, page, admin=False):
        with self.lib.ledger.tx() as db:
            accounts = db.execute("SELECT * FROM accounts WHERE owner=?", (owner,)).fetchall()
            rules = db.execute(
                """SELECT r.*,d.label
                    FROM rules r JOIN devices d ON r.device=d.id
                    WHERE r.owner=? ORDER BY priority""",
                (owner,),
            ).fetchall()
            jobs = [
                dict(r, data=json.loads(r["data"]))
                for r in db.execute(
                    """SELECT * FROM jobs WHERE owner=? AND kind!='job_action'
                    ORDER BY created DESC,rowid DESC LIMIT 50 OFFSET ?""",
                    (owner, (page - 1) * 50),
                )
            ]
            for entry in jobs:
                if outcome := entry["data"].get("kindle_deletion"):
                    entry["data"]["kindle_deletion"] = deletion_status(
                        db, owner, outcome, entry["data"]["book_id"]
                    )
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
            kindle_web_url=SEND_TO_KINDLE_WEB,
            kindle_direct=self.lib.kindle_direct.status(owner),
            can_revalidate=quarantined_epub,
            owner_mode=self.lib.owner_library_id is not None,
            kindle_inventory=inventory(self.lib, owner)
            if self.lib.owner_library_id is not None
            else {},
            **(
                discovery.context(self.lib, owner, admin)
                if owner in self.lib.catalogs
                else dict(provider_labels={})
            ),
        )

    def perform(self, owner, form, filedata, admin=False):
        action = form["action"]
        if action in discovery.ADMIN:
            require(admin and owner in self.admins)
            return discovery.administer(self.lib, owner, form)
        if action in discovery.READER:
            return discovery.reader_action(self.lib, owner, form)
        if action == "search":
            require(form.get("source", "catalog") == "catalog", "invalid_input")
            return discovery.reader_action(self.lib, owner, form)
        if action == "choose_book":
            result_id = form["result_id"]
            require(isinstance(result_id, str) and 1 <= len(result_id) <= 180, "invalid_input")
            dest = discovery.selections(form, "destinations")
            library_id = int(form["library_id"])
            if result_id.startswith("shelfmark:"):
                require(not dest)
                dest = None
            elif form.get("library_only"):
                dest = []
            elif not dest and not form.get("explicit"):
                dest = self.lib.default_delivery(owner, library_id)
            if result_id.startswith(("folder:", "shelfmark:")):
                self.lib.catalog(owner).resolve(result_id)
            return self.lib.start_import(
                owner,
                form["key"],
                library_id,
                result_id,
                destinations=dest,
                notice=form.get("wish"),
            )
        if action == "progress":
            ids = form["ids"].split(",")
            require(1 <= len(ids) <= 50 and all(map(uid_safe, ids)), "invalid_input")
            results = {}
            with self.lib.ledger.tx() as db:
                for ident in ids:
                    item = job(db, owner, ident)
                    require(item["kind"] == "import", "not_found")
                    results[ident] = {
                        "state": item["state"],
                        "error": item["error"],
                        "book_id": item["data"].get("book_id"),
                    }
            return results
        if action == "propose_delete":
            require(self.lib.owner_library_id is not None)
            book_id = int(form["book_id"])
            require(0 < book_id < 2**31, "invalid_id")
            return self.lib.propose(owner, form["key"], "delete", {"book_id": book_id})
        if action == "kindle_observe":
            params = KindleObservation(
                idempotency_key=form["key"],
                remote_id=form["remote_id"],
                remote_type=form["remote_type"],
                presence=form["presence"],
                title=form.get("title") or None,
                book_id=int(form["book_id"]) if form.get("book_id") else None,
                confirmed=form.get("confirmed") == "yes",
            ).model_dump(exclude_none=True)
            key = params.pop("idempotency_key")
            return record(self.lib, owner, key, params)
        if action in (
            "kindle_direct_connect",
            "kindle_direct_disconnect",
            "kindle_direct_send",
            "kindle_direct_begin",
            "kindle_direct_finish",
        ):
            require(self.lib.owner_library_id is not None)
            if action == "kindle_direct_connect":
                return self.lib.kindle_direct.connect(owner, filedata)
            if action == "kindle_direct_disconnect":
                return self.lib.kindle_direct.disconnect(owner)
            if action == "kindle_direct_begin":
                return self.lib.kindle_direct.begin_signin(owner, form["csrf"])
            if action == "kindle_direct_finish":
                return self.lib.kindle_direct.finish_signin(owner, form["csrf"], form["redirect"])
            book_id = int(form["book_id"])
            require(0 < book_id < 2**31, "invalid_id")
            return self.lib.send(
                owner, form["key"], book_id, delivery_method="direct", format=form["format"]
            )
        if action in ("metadata_preview", "metadata_apply"):
            require(self.lib.owner_library_id is not None)
            ids = [int(value) for value in form["book_ids"].split(",")]
            ids = list(dict.fromkeys(ids))
            select = MetadataPreview(book_ids=ids, read_epub=form.get("read_epub") == "yes")
            if action == "metadata_preview":
                client = self.lib.clients[owner]
                return {
                    "metadata_preview": [
                        self.lib.metadata_preview(
                            owner, client.get_book(ident), read_epub=select.read_epub
                        )
                        for ident in select.book_ids
                    ]
                }
            edits = []
            for ident in select.book_ids:
                if form.get(f"select_{ident}") != "yes":
                    continue
                fields = {
                    field: form[f"{field}_{ident}"].strip()
                    for field in ("title", "series", "series_index")
                    if form.get(f"{field}_{ident}")
                }
                if "series_index" in fields:
                    fields["series_index"] = float(fields["series_index"])
                edits.append(
                    {
                        "book_id": ident,
                        "expected_version": form[f"version_{ident}"],
                        "changes": fields,
                    }
                )
            batch = MetadataBatch.model_validate({"idempotency_key": form["key"], "items": edits})
            results = []
            for item in batch.items:
                try:
                    result = self.lib.metadata_update(
                        owner,
                        f"{batch.idempotency_key}/{item.book_id}",
                        item.model_dump(exclude_none=True),
                    )
                except (Problem, CWAError) as exc:
                    result = {"error": exc.code}
                results.append({"book_id": item.book_id, **result})
            return {"metadata_results": results}
        if action in ("device", "account", "toggle_device", "rule", "toggle_rule"):
            self.lib.configure(owner, action, form)
        elif action == "upload":
            ident = (
                form.get("ticket")
                or self.lib.start_import(owner, form["key"], int(form["library_id"]))["job_id"]
            )
            return self.lib.receive(owner, ident, form["file"].filename, filedata)
        elif action in ("test", "send", "resend"):
            reason = form.get("reason", "").strip() if action == "resend" else ""
            require(action != "resend" or 4 <= len(reason) <= 200, "reason_required")
            if action == "resend" and self.lib.owner_library_id is not None:
                # Only resend an identical EPUB from a known previous job.
                with self.lib.ledger.tx() as db:
                    previous = job(db, owner, form["delivery_id"])
                return self.lib.resend(owner, form["key"], previous, reason)
            self.lib.send(
                owner,
                form["key"],
                int(form["book_id"]) if action != "test" else None,
                form["device_id"],
                test=action == "test",
                reason=reason,
            )
        elif action == "confirm_all":
            self.lib.decide(
                owner, form["id"], "confirm", form["reason"], auto_library=int(form["library_id"])
            )
        else:
            self.lib.decide(
                owner,
                form["id"],
                action,
                form.get("reason", ""),
                confirm_kindle=form.get("confirm_kindle") == "yes",
            )

    async def handle(self, request):
        # A marked catalog request can never fall back to private panel login.
        markers = request.headers.getlist("x-books-catalog")
        integrated = bool(markers)
        if integrated and (not self.catalog or markers != ["1"]):
            return PlainTextResponse("Acceso restringido", 403)
        host = self.catalog.host if integrated else self.origin.netloc
        origin = self.catalog.origin if integrated else self.origin.geturl()
        if request.headers.getlist("host") != [host]:
            return PlainTextResponse("Host inválido", 403)
        if request.method == "POST" and request.headers.getlist("origin") != [origin]:
            return PlainTextResponse("Origen inválido", 403)
        if integrated:
            session = await self.catalog.resolve(request)
            if not session:
                return HTMLResponse(
                    '<!doctype html><html lang="es"><meta charset="utf-8">'
                    '<meta name="viewport" content="width=device-width, initial-scale=1">'
                    "<title>Mi biblioteca</title><h1>Mi biblioteca</h1>"
                    '<p><a href="/">Inicia sesión en la biblioteca</a> con tu cuenta de lector '
                    "para acceder a los envíos.</p></html>",
                    403,
                    headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
                )
        else:
            self.sessions = {k: v for k, v in self.sessions.items() if v[2] > now()}
            cookie = request.cookies.get(self.cookie)
            session = self.sessions.get(cookie)
        error = None
        admin = bool(session and not integrated and session[0] in self.admins)
        search = {}
        if request.method == "POST":
            try:
                if not session and (
                    request.headers.get("content-type") != "application/x-www-form-urlencoded"
                    or int(request.headers["content-length"]) > 1024
                ):
                    return PlainTextResponse("Acceso restringido", 401)
                small = (
                    request.headers.get("content-type", "").split(";")[0]
                    == "application/x-www-form-urlencoded"
                )
                if small and int(request.headers["content-length"]) > 65536:
                    return PlainTextResponse("Formulario demasiado grande", 413)
                async with (
                    self.actions if small else self.forms,
                    request.form(max_files=1, max_fields=64, max_part_size=8192) as form,
                ):
                    redirect = RedirectResponse("/control", 303)
                    if integrated and form["action"] in ("login", "logout"):
                        return PlainTextResponse("Acceso restringido", 403)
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
                    csrf = form.get("csrf", "")
                    if not (
                        session
                        and isinstance(csrf, str)
                        and csrf.isascii()
                        and secrets.compare_digest(session[1], csrf)
                    ):
                        if integrated:
                            return PlainTextResponse("Sesión inválida. Actualiza la página.", 403)
                        raise Problem("invalid_session")
                    if form["action"] == "logout":
                        self.sessions.pop(cookie, None)
                        redirect.delete_cookie(self.cookie, secure=self.secure)
                        return redirect
                    filedata = None
                    file_actions = {
                        "upload": self.lib.limit,
                        "kindle_direct_connect": SESSION_LIMIT,
                    }
                    if form["action"] in file_actions:
                        limit = file_actions[form["action"]]
                        filedata = await form["file"].read(limit + 1)
                        require(0 < len(filedata) <= limit, "file_size")
                    require(
                        all(
                            isinstance(value, str)
                            or (key == "file" and form["action"] in file_actions)
                            for key, value in form.multi_items()
                        ),
                        "invalid_input",
                    )
                    require(
                        len(form.multi_items()) <= 64
                        and all(len(v) <= 8192 for v in form.values() if isinstance(v, str)),
                        "invalid_input",
                    )
                    result = await run_in_threadpool(
                        self.perform, session[0], form, filedata, admin
                    )
                    if form["action"] == "kindle_direct_begin":
                        return RedirectResponse(
                            result,
                            303,
                            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
                        )
                    if form["action"] in ("discover", "poll", "stop_search"):
                        if form["action"] == "poll" and not result.get("cancelled"):
                            fragment = self.template.environment.get_template("results.html")
                            info = await run_in_threadpool(
                                discovery.search_context, self.lib, session[0]
                            )
                            result = {
                                "done": result["done"],
                                "next_cursor": result["next_cursor"],
                                "html": fragment.render(
                                    results=result, csrf=session[1], key=uid(), **info
                                ),
                            }
                        return JSONResponse(result, headers={"Cache-Control": "no-store"})
                    if (
                        form["action"] in ("progress", "upload")
                        and request.headers.get("accept") == "application/json"
                    ):
                        if form["action"] == "upload":
                            result = {k: result[k] for k in ("job_id", "state", "error")}
                        return JSONResponse(
                            result,
                            headers={"Cache-Control": "no-store"},
                        )
                    if form["action"] == "provider_test":
                        search = result
                    elif form["action"] in discovery.ADMIN:
                        redirect.headers["location"] = "/control#providers"
                    elif form["action"] in discovery.READER:
                        redirect.headers["location"] = "/control#wishes"
                    elif form["action"] in ("search", "metadata_preview", "metadata_apply"):
                        search = result
                    elif form["action"] in (
                        "kindle_direct_connect",
                        "kindle_direct_disconnect",
                        "kindle_direct_finish",
                        "account",
                        "device",
                        "toggle_device",
                        "rule",
                        "toggle_rule",
                        "confirm_all",
                        "kindle_observe",
                    ):
                        redirect.headers["location"] = "/control?kindle=1#kindle"
                    else:
                        redirect.headers["location"] = "/control#jobs"
                    if not search:
                        return redirect
            except (CWAError, ProviderError, Problem) as exc:
                error = exc.code
            except KeyError, ValueError, TypeError, AttributeError, sqlite3.IntegrityError:
                error = "invalid_input"
        ctx = {}
        if error and request.headers.get("accept") == "application/json":
            return JSONResponse({"error": error}, 400, headers={"Cache-Control": "no-store"})
        if session:
            raw = request.query_params.get("page", "1")
            page = max(1, int(raw)) if raw.isdecimal() and len(raw) <= 6 else 1
            ctx = await run_in_threadpool(self.snapshot, session[0], page, admin)
            ctx["page"] = page
            ctx.update(
                name=self.names[session[0]],
                csrf=session[1],
                ticket=uid_safe(request.query_params.get("ticket", "")),
            )
        script_nonce = secrets.token_urlsafe(24)
        return HTMLResponse(
            self.template.render(
                **ctx,
                **search,
                error=error,
                key=uid(),
                integrated=integrated,
                batch_upload=request.query_params.get("batch") == "1",
                show_kindle=request.query_params.get("kindle") == "1" or bool(error),
                script_nonce=script_nonce,
                file_limit=self.lib.limit,
            ),
            400 if error else 200,
            headers={
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": (
                    "default-src 'none'; style-src 'unsafe-inline'; "
                    f"script-src 'nonce-{script_nonce}'; connect-src 'self'; "
                    "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
                ),
            },
        )


def uid_safe(value):
    return value if len(value) == 32 and all(c in "abcdef0123456789" for c in value) else ""


def build(lib, users, hosts, run_worker=True, *, books_origin="", cwa_cookie="cwa_session"):
    require(not lib.owner_library_id or len(users) == 1, "single_owner_required")
    names = {}
    keys = {}
    mcp_keys = {}
    grants = {}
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
                if scope != "panel":
                    grant = legacy_grant(user.cwa_id, scope)
                    mcp_keys[token] = grants[grant.id] = grant
        for credential in user.mcp_credentials:
            grant = credential.grant(user.cwa_id)
            require(credential.token not in mcp_keys and grant.id not in grants, "duplicate_key")
            mcp_keys[credential.token] = grants[grant.id] = grant
    require(
        not any(scope == "panel" and token in mcp_keys for token, (_, scope) in keys.items()),
        "duplicate_key",
    )
    require(len(mcp_keys) == len(grants), "duplicate_key")
    lib.grants = grants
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
            if lib.owner_library_id is not None:
                require(
                    db.execute("SELECT COUNT(*) FROM accounts WHERE owner=?", (ident,)).fetchone()[
                        0
                    ]
                    <= 1,
                    "kindle_multiple_accounts",
                )
    catalog = CatalogSession(books_origin, cwa_cookie, names) if books_origin else None
    panel = Panel(lib, keys, names, catalog)
    browser_upload = BrowserUpload(lib, catalog, panel.forms)
    panel.admins = {u.cwa_id for u in users if u.provider_admin and u.cwa_id in lib.catalogs}
    lib.provider_admins = panel.admins
    if catalog:
        require(catalog.host != panel.origin.netloc, "duplicate_panel_host")
        # Library generates upload links. Panel retains its private origin.
        lib.url = catalog.origin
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
        return JSONResponse(
            dict(lib.ledger.metrics(), providers=lib.manager.metrics(), **lib.ledger.activity())
        )

    uploads = asyncio.Semaphore(2)
    downloads = asyncio.Semaphore(2)

    def private_file_request(request):
        return (
            not request.url.query
            and len(request.headers.getlist("host")) == 1
            and request.headers["host"] in hosts
            and "origin" not in request.headers
            and "cookie" not in request.headers
        )

    async def transfer(request):
        ident = uid_safe(request.path_params["id"])
        if not ident or not private_file_request(request):
            return JSONResponse({"error": "transfer_denied"}, 403)
        grant = request.scope["library_identity"]
        response_headers = {"Cache-Control": "no-store"}
        try:
            j = await run_in_threadpool(lib.transfers.binary_job, grant, ident)
            if request.method == "GET" or j["state"] != "awaiting_file":
                result = await run_in_threadpool(lib.transfers.binary, grant, ident)
            else:
                lengths = request.headers.getlist("content-length")
                offsets = request.headers.getlist("upload-offset")
                require(
                    len(lengths) == 1
                    and len(offsets) == 1
                    and all(
                        x.isascii() and x.isdecimal() and len(x) <= len(str(MAX_IMPORT_BYTES))
                        for x in [*lengths, *offsets]
                    ),
                    "invalid_input",
                )
                length, offset = int(lengths[0]), int(offsets[0])
                require(
                    request.headers.get("content-type") == "application/octet-stream"
                    and request.headers.get("content-encoding", "identity") == "identity"
                    and not request.headers.get("transfer-encoding"),
                    "invalid_input",
                )
                if length > CHUNK_LIMIT:
                    raise IntakeProblem(
                        "file_too_large", declared_bytes=length, limit_bytes=CHUNK_LIMIT
                    )
                require(offset + length <= j["data"]["transfer"]["size"], "upload_offset")
                async with uploads, asyncio.timeout(30):
                    body = bytearray()
                    async for part in request.stream():
                        if len(body) + len(part) > length:
                            raise IntakeProblem(
                                "file_size_mismatch",
                                declared_bytes=length,
                                received_bytes=len(body) + len(part),
                            )
                        body.extend(part)
                    if length != len(body):
                        raise IntakeProblem(
                            "download_truncated",
                            retryable=True,
                            declared_bytes=length,
                            received_bytes=len(body),
                        )
                    result = await run_in_threadpool(
                        lib.transfers.binary, grant, ident, offset, body
                    )
            return JSONResponse(result, headers=response_headers)
        except Problem as exc:
            status = {"not_found": 404, "denied": 403, "upload_offset": 409}.get(exc.code, 400)
            details = {"error": exc.code}
            if isinstance(exc, IntakeProblem):
                details.update(job_id=ident, phase="upload", diagnostic=exc.diagnostic)
            return JSONResponse(details, status, headers=response_headers)
        except TimeoutError, OSError, ClientDisconnect:
            return JSONResponse({"error": "upload_interrupted"}, 503, headers=response_headers)

    async def download(request):
        grant = request.scope["library_identity"]
        response_headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        fmt = request.path_params["format"]
        book_id = request.path_params["id"]
        if not private_file_request(request) or "library:download" not in grant.permissions:
            return JSONResponse({"error": "download_denied"}, 403, headers=response_headers)
        if fmt not in ("epub", "pdf") or not 0 < book_id < 2**31:
            return JSONResponse({"error": "not_found"}, 404, headers=response_headers)

        def contents():
            client = lib.clients[grant.owner]
            book = client.get_book(book_id)
            grant.book(book)
            require(fmt.upper() in book["formats"], "not_found")
            return client.download(book_id, fmt, lib.limit)

        try:
            async with downloads:
                body = await run_in_threadpool(contents)
            return Response(
                body,
                media_type="application/epub+zip" if fmt == "epub" else "application/pdf",
                headers=dict(
                    response_headers,
                    **{
                        "Content-Disposition": f'attachment; filename="book-{book_id}.{fmt}"',
                    },
                ),
            )
        except (Problem, CWAError) as exc:
            status = (
                403
                if exc.code in ("denied", "cwa_forbidden", "cwa_auth")
                or exc.code == "cwa_role_download_required"
                else (404 if exc.code in ("not_found", "cwa_not_found") else 502)
            )
            return JSONResponse({"error": exc.code}, status, headers=response_headers)

    routes = [
        Route("/control", panel.handle, methods=["GET", "POST"]),
        Route(UPLOAD, browser_upload.handle, methods=["POST"]),
        Route(UPLOADS, browser_upload.handle, methods=["GET"]),
        Route("/health", health),
        Route("/metrics", metrics),
        Route("/transfers/{id}", transfer, methods=["GET", "PATCH"]),
        Route("/files/{id:int}/{format}", download, methods=["GET"]),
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
                    await run_in_threadpool(lib.manager.close)
                    for client in lib.clients.values():
                        client.close()
                    lib.ledger.close()

    app.router.lifespan_context = lifecycle
    return Guard(app, mcp_keys, lib.limit, owner_mode=lib.owner_library_id is not None)


def create_app():
    os.umask(0o077)
    for name in ("mcp", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        users = TypeAdapter(list[Identity]).validate_json(os.environ["LIBRARY_USERS"])
    except Exception:
        raise ValueError("Invalid LIBRARY_USERS") from None
    limit = int(os.getenv("MAX_BYTES", str(DEFAULT_IMPORT_BYTES)))
    require(0 < limit <= MAX_IMPORT_BYTES, "invalid_limit")
    owner_library_id = int(os.getenv("BOOKS_OWNER_LIBRARY_ID") or 0) or None
    require(owner_library_id is None or 0 < owner_library_id < 2**31, "invalid_owner_library")
    require(owner_library_id is None or len(users) == 1, "single_owner_required")
    clients = {
        u.cwa_id: CWA(
            "http://cwa:8083",
            u.name,
            u.password,
            expected_user_id=u.cwa_id,
            library_id=owner_library_id,
        )
        for u in users
    }
    selected_source = os.getenv("DISCOVERY_PROVIDER", "").strip()
    catalogs = {
        u.cwa_id: Catalog(
            Path("/approved")
            if selected_source == "folder" and os.getenv("APPROVED_FOLDER") == "true"
            else None,
            os.getenv("SHELFMARK_API_KEY"),
            limit,
            metadata_provider=os.getenv("METADATA_PROVIDER")
            if selected_source == "shelfmark"
            else None,
            public_catalogs=tuple(
                name
                for name in os.getenv("PUBLIC_CATALOGS", "").split(",")
                if name == selected_source
            ),
            scope=str(u.cwa_id),
        )
        for u in users
        if selected_source and u.providers
    }
    attachment_hosts = os.getenv("MCP_ATTACHMENT_HOSTS", "__unset__")
    lib = Library(
        Ledger(Path("/state")),
        clients,
        catalogs,
        Mailer(),
        os.environ["PANEL_URL"],
        limit,
        owner_library_id=owner_library_id,
        provider_key=os.getenv("PROVIDER_KEY", ""),
        contact=os.getenv("PROVIDER_CONTACT", ""),
        attachment_hosts=(
            None
            if attachment_hosts == "__unset__"
            else tuple(host.strip() for host in attachment_hosts.split(",") if host.strip())
        ),
        attachment_policy=os.getenv("MCP_ATTACHMENT_POLICY") or None,
        kindle_direct_enabled=os.getenv("KINDLE_DIRECT_ENABLED") == "true",
        kindle_direct_seed=os.getenv("KINDLE_DIRECT_SEED", ""),
    )
    lib.manager.registry.only = selected_source or None
    lib.manager.registry.gutenberg_epub = os.getenv("GUTENBERG_EPUB") == "true"
    return build(
        lib,
        users,
        os.getenv("MCP_HOSTS", "bridge:8000").split(","),
        books_origin=os.getenv("BOOKS_ORIGIN", ""),
        cwa_cookie=os.getenv("CWA_SESSION_COOKIE", "cwa_session"),
    )
