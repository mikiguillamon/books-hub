"""The same strict models generate discovery schemas and validate every call."""

import json
from dataclasses import replace

from mcp.server import Server
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from mcp import types
from src.library.attachment_http import REFERENCE_TOOLS, ReferenceTrace
from src.library.cwa import CWAError
from src.library.edition import prepare_edition
from src.library.ingest import InvalidBook, digest, validate
from src.library.intake import CHUNK_LIMIT, COVER_LIMIT, IntakeProblem
from src.library.kindle import web_delivery
from src.library.kindle_inventory import inventory, record
from src.library.ledger import Problem, event, job, mcp_actor, require, reserve, transition, uid
from src.library.service import public
from src.library.transfers import TTL, filename
from src.providers import ProviderError

from .auth import JOB_PERMISSION, Grant, check_job, legacy_grant
from .catalog import LEGACY_TOOLS, PERMISSIONS, TOOLS, Write


def allowed(lib, grant, name):
    if name == "kindle_sync_status" and lib.owner_library_id is None:
        return False
    if name in {"kindle_list_inventory", "kindle_record_observation"} and (
        lib.owner_library_id is None or grant.libraries is not None or grant.devices is not None
    ):
        return False
    if grant.legacy:
        if name not in LEGACY_TOOLS and name != "library_import_file":
            return False
    if grant.libraries is not None and name in {
        "library_find_duplicates",
        "library_manage_shelves",
        "library_delete_shelf",
        "library_admin_health",
    }:
        return False
    if name == "library_request_book" and "providers:read" not in grant.permissions:
        return False
    if grant.owner not in lib.catalogs and name in {
        "library_find_external",
        "library_request_book",
        "library_get_external_result",
        "library_set_provider_enabled",
    }:
        return False
    if name == "library_set_provider_enabled" and (
        grant.owner not in lib.provider_admins
        or "admin:manage" not in grant.permissions
        or grant.libraries is not None
    ):
        return False
    if name == "library_manage_job":
        return bool(grant.permissions.intersection(JOB_PERMISSION.values()))
    if name in {"library_job_status", "library_list_jobs"}:
        return bool(
            grant.permissions.intersection(
                {"library:read", "kindle:read", *JOB_PERMISSION.values()}
            )
        )
    return PERMISSIONS[name] in grant.permissions


def scoped_job(lib, grant, ident, *, effect=False):
    with lib.ledger.tx() as db:
        j = job(db, grant.owner, ident)
    if not grant.legacy:
        permission = JOB_PERMISSION.get(j["kind"])
        read_permission = {
            "send": "kindle:read",
            "rule": "kindle:read",
            "provider_change": "admin:manage",
            "kindle_observation": "kindle:read",
        }.get(j["kind"], "library:read")
        require(
            permission in grant.permissions
            or (not effect and read_permission in grant.permissions),
            "not_found",
        )
    check_job(lib, grant, j, effect=effect)
    return j


def attempt(fn):
    try:
        return fn()
    except IntakeProblem as exc:
        return {"error": exc.code, "diagnostic": exc.diagnostic}
    except (Problem, CWAError, ProviderError) as exc:
        return {"error": exc.code}


def import_ref(lib, grant, key, trace, *, file, library_id, sha256=None, size=None, **options):
    trace.phase = "file"
    require(sha256 is None or file.get("sha256") in (None, sha256), "checksum_mismatch")
    if size is not None and file.get("size") not in (None, size):
        raise IntakeProblem(
            "file_size_mismatch",
            declared_bytes=size,
            attachment_descriptor_bytes=file["size"],
            limit_bytes=lib.limit,
        )
    name = filename(file["file_name"], file["mime_type"])
    return lib.transfers.begin(
        grant,
        key,
        library_id,
        dict(
            mode="reference",
            name=name,
            size=size if size is not None else file.get("size"),
            sha256=sha256 or file.get("sha256"),
            reference=digest(file["file_id"].encode()),
        ),
        url=file["download_url"],
        trace=trace,
        **options,
    )


def manage_rule(lib, grant, key, p):
    owner = grant.owner
    action = p["action"]
    if action == "create":
        require({"library_id", "device_id"} <= p.keys() and "rule_id" not in p, "invalid_input")
        require(
            any(
                row["id"] == p["library_id"] and row["is_private"] and row["kind"] == "own"
                for row in lib.clients[owner].libraries()
            ),
            "distribution_denied",
        )
        if p.get("shelf_id"):
            require(
                grant.libraries is None
                and p["shelf_id"] in {row["id"] for row in lib.clients[owner].shelves()},
                "not_found",
            )
    else:
        require(
            "rule_id" in p and not {"library_id", "device_id", "shelf_id"} & p.keys(),
            "invalid_input",
        )
    with lib.ledger.tx() as db:
        data = dict(p)
        if action != "create":
            rule = db.execute(
                "SELECT library, device FROM rules WHERE owner=? AND id=?", (owner, p["rule_id"])
            ).fetchone()
            require(rule, "not_found")
            grant.library(rule["library"])
            grant.device(rule["device"])
            data.update(library_id=rule["library"], device_id=rule["device"])
        j, fresh = reserve(db, owner, "rule", key, p, "ready", data)
        if fresh:
            if action == "create":
                j["data"]["rule_id"] = lib.configure(
                    owner, "rule", dict(p, shelf=p.get("shelf_id"))
                )
            else:
                lib.configure(owner, "set_rule", dict(id=p["rule_id"], active=action == "enable"))
            transition(db, j, "ready")
    return public(j)


def file_fields(file):
    return {
        field: isinstance(file, dict) and field in file
        for field in ("file_id", "download_url", "file_name", "mime_type", "size", "sha256")
    }


def execute(lib, identity, name, args, correlation_id=None):
    grant = identity if isinstance(identity, Grant) else legacy_grant(*identity)
    require(name in TOOLS, "unknown_tool")
    model = TOOLS[name][0]
    trace = None
    if name in REFERENCE_TOOLS:
        fields = file_fields(args if name == "library_import_from_url" else args.get("file"))
        for field in ("size", "sha256"):
            fields[field] |= field in args
        if name == "library_import_from_url":
            fields.update(file_id="reference_id" in args, file_name="filename" in args)
        if name == "library_import_batch":
            files = args.get("files")
            fields = {
                "files": [file_fields(f) for f in files[:4]] if isinstance(files, list) else []
            }
        trace = ReferenceTrace(
            correlation_id or uid(), name, grant.actor, lib.transfers.policy.mode, fields
        )
    actor = mcp_actor.set(grant.actor if isinstance(identity, Grant) else None)
    try:
        if trace:
            trace.phase = "authorization"
        require(allowed(lib, grant, name), "read_only" if grant.legacy == "read" else "denied")
        if trace:
            if not lib.transfers.policy.enabled:
                trace.phase = "origin"
                raise Problem("attachment_source_disabled")
            trace.phase = "input"
        p = model.model_validate(args).model_dump(exclude_none=True)
        if trace:
            trace.phase = "authorization"
        result = dispatch(lib, grant, name, p, trace, correlation_id=correlation_id)
        if trace and name != "library_import_batch":
            trace.record(job_id=result["job_id"])
        return result
    except (ValidationError, Problem, CWAError, ProviderError, InvalidBook) as exc:
        if trace:
            if isinstance(exc, IntakeProblem):
                trace.diagnostic = exc.diagnostic
            trace.record("invalid_input" if isinstance(exc, ValidationError) else exc.code)
            if not isinstance(exc, ValidationError):
                exc.phase = trace.phase
        raise
    finally:
        mcp_actor.reset(actor)


def dispatch(lib, grant, name, p, trace=None, *, correlation_id=None):
    owner = grant.owner
    client = lib.clients[owner]
    key = p.pop("idempotency_key", None)
    if key:
        key = grant.key(key)
    if p.get("library_id"):
        grant.library(p["library_id"])
    if p.get("device_id"):
        grant.device(p["device_id"])
    if (
        p.get("book_id")
        and name != "kindle_record_observation"
        and not (name == "library_delete_book" and grant.libraries is None)
    ):
        book = client.get_book(p["book_id"])
        grant.book(
            book,
            edit=name
            in {
                "library_delete_book",
                "library_update_metadata",
                "library_convert_book",
                "library_remove_format",
                "library_update_cover",
            },
        )
        if grant.libraries is not None:
            book["library_ids"] = sorted(set(book["library_ids"]) & grant.libraries)
            book.pop("shelf_ids", None)
    if name in {"library_search", "library_get_stats"} and grant.libraries is not None:
        if "library_id" not in p:
            require(len(grant.libraries) == 1, "library_required")
            p["library_id"] = next(iter(grant.libraries))
    match name:
        case "library_list":
            libraries = client.libraries()
            if grant.libraries is not None:
                libraries = [item for item in libraries if item["id"] in grant.libraries]
            return dict(
                libraries=libraries, shelves=client.shelves() if grant.libraries is None else []
            )
        case "library_search":
            return client.search(**p)
        case "library_get_stats":
            result = client.search("", per_page=1, **p)
            return {
                "book_count": result["total"],
                "library_id": p.get("library_id", lib.owner_library_id),
            }
        case "library_get_book":
            return book
        case "library_list_formats":
            return {"formats": book["formats"]}
        case "library_download_book":
            require(p["format"].upper() in book["formats"], "format_not_found")
            result = {
                "download_path": f"/files/{p['book_id']}/{p['format']}",
                "format": p["format"],
            }
            if p["kindle_web"]:
                require("kindle:send" in grant.permissions)
                lib.require_private_book(owner, book)
                result["kindle_web"] = web_delivery()
            return result
        case "library_convert_book" | "library_remove_format":
            convert = name == "library_convert_book"
            field = "source_format" if convert else "format"
            p[field] = p[field].upper()
            require(
                p[field] in book["formats"]
                and ("EPUB" not in book["formats"] if convert else len(book["formats"]) > 1),
                "format_unavailable",
            )
            return lib.propose(
                owner, key, "convert" if convert else "remove_format", p, approval=not convert
            )
        case "library_validate_book":
            fmt = p["format"]
            require(fmt.upper() in book["formats"], "format_not_found")
            raw = client.download(p["book_id"], fmt.upper(), lib.limit)
            if fmt == "epub":
                cleaned, quality = prepare_edition(raw, {}, lib.limit)
                return {
                    "format": fmt,
                    "sha256": digest(raw),
                    "size": len(raw),
                    "needs_normalization": cleaned != raw,
                    "quality": quality,
                }
            validate(raw, fmt, lib.limit)
            return {"format": fmt, "sha256": digest(raw), "size": len(raw)}
        case "library_find_duplicates":
            return client.find_duplicates(**p)
        case "library_list_devices" | "library_get_device":
            devices = [
                d for d in lib.devices(owner) if grant.devices is None or d["id"] in grant.devices
            ]
            if name == "library_get_device":
                selected = next((d for d in devices if d["id"] == p["device_id"]), None)
                require(selected, "not_found")
                return selected
            return {"devices": devices}
        case "kindle_sync_status":
            direct = (
                lib.kindle_direct.status(owner)
                if grant.devices is None and not grant.legacy
                else {"state": "not_available"}
            )
            return {
                "marketplace": "amazon.es",
                "smtp": "enabled" if lib.mailer.enabled else "disabled",
                "send_to_kindle_web": web_delivery(),
                "send_to_kindle_direct": direct,
                "cloud_session": "configured"
                if direct["state"] == "configured"
                else "not_connected",
                "capabilities": {
                    name: "manual_action"
                    for name in (
                        "list_purchases",
                        "list_documents",
                        "list_devices",
                        "list_collections",
                        "create_collection",
                        "rename_collection",
                        "read_memberships",
                        "update_memberships",
                        "delete_personal_document",
                    )
                }
                | {
                    "rename_personal_document_in_place": "unverified",
                    "permanently_delete_purchase": "separate_confirmation_required",
                    "read_progress_annotations": "unverified",
                },
            }
        case "kindle_list_inventory":
            return inventory(lib, owner, **p)
        case "kindle_record_observation":
            if p.get("book_id") is not None:
                require("library:edit" in grant.permissions)
            return record(lib, owner, key, p)
        case "library_list_delivery_rules":
            with lib.ledger.tx() as db:
                return {
                    "rules": [
                        dict(row)
                        for row in db.execute(
                            """SELECT id,device,library,language,source,shelf,priority,active
                    FROM rules WHERE owner=? ORDER BY priority,id""",
                            (owner,),
                        )
                        if (grant.libraries is None or row["library"] in grant.libraries)
                        and (grant.devices is None or row["device"] in grant.devices)
                    ]
                }
        case "library_manage_delivery_rules":
            return manage_rule(lib, grant, key, p)
        case "library_find_external":
            provider = p.pop("provider", None)
            return lib.manager.start(
                lib.catalog(owner), names=[provider] if provider else (), **p
            ).result(block=True)
        case "library_get_external_result":
            return lib.catalog(owner).resolve(**p)
        case "library_list_providers":
            return {"providers": lib.catalog(owner).capabilities() if owner in lib.catalogs else {}}
        case "library_set_provider_enabled":
            return lib.set_provider_enabled(owner, key, p["provider"], p["enabled"])
        case "library_job_status":
            scoped_job(lib, grant, p["job_id"])
            return lib.status(owner, p["job_id"])
        case "library_list_jobs":
            with lib.ledger.tx() as db:
                rows = db.execute(
                    """SELECT id FROM jobs WHERE owner=? AND kind!='job_action' AND (? IS NULL OR kind=?)
                    AND (?=0 OR error IS NOT NULL) ORDER BY created DESC,rowid DESC LIMIT ? OFFSET ?""",
                    (
                        owner,
                        p.get("kind"),
                        p.get("kind"),
                        p["errors_only"],
                        p["per_page"],
                        (p["page"] - 1) * p["per_page"],
                    ),
                ).fetchall()
            jobs = []
            for row in rows:
                try:
                    jobs.append(public(scoped_job(lib, grant, row["id"])))
                except Problem, CWAError:
                    continue
            return {
                "jobs": jobs,
                "next_page": p["page"] + 1 if len(rows) == p["per_page"] else None,
            }
        case "library_manage_job":
            scoped_job(lib, grant, p["job_id"], effect=True)
            with lib.ledger.tx() as db:
                action, fresh = reserve(db, owner, "job_action", key, p, "ready")
                if fresh:
                    j = job(db, owner, p["job_id"])
                    require(j["state"] not in {"uncertain", "submitting", "sending", "mutating"})
                    if p["action"] == "retry":
                        require(
                            j["kind"] == "send"
                            and j["state"] == "failed"
                            and j["error"] == "smtp_transient",
                            "retry_not_safe",
                        )
                    action["data"]["job_result"] = lib.decide(
                        owner,
                        p["job_id"],
                        p["action"],
                        p.get("reason", ""),
                        confirm_kindle=p.get("confirm_kindle", False),
                    )
                    transition(db, action, "ready")
            return action["data"]["job_result"]
        case "library_request_book":
            delivery = p.pop("delivery")
            device_id = p.pop("device_id", None)
            require((delivery == "device") == bool(device_id), "device_required")
            if device_id:
                require("kindle:send" in grant.permissions)
            if p["result_id"].startswith("shelfmark:"):
                require(delivery == "rules", "provider_acquisition_denied")
            if not grant.legacy:
                result = lib.catalog(owner).resolve(p["result_id"])
                require(result["action"] in {"acquire", "request"}, "provider_acquisition_denied")
            destinations = [device_id] if device_id else [] if delivery == "none" else None
            return lib.start_import(owner, key, destinations=destinations, **p)
        case "library_import":
            return lib.start_import(owner, key, **p)
        case "library_import_file":
            return import_ref(lib, grant, key, trace, **p)
        case "library_update_cover":
            return lib.transfers.cover(grant, key, book, p["file"], trace)
        case "library_import_from_url":
            file = dict(
                file_id=p.pop("reference_id"),
                file_name=p.pop("filename"),
                mime_type=p.pop("mime_type"),
                download_url=p.pop("download_url"),
            )
            return import_ref(lib, grant, key, trace, file=file, **p)
        case "library_import_batch":
            files = p.pop("files")
            results = []
            for i, file in enumerate(files):
                item_trace = replace(trace, fields=trace.fields["files"][i])
                item = attempt(
                    lambda: import_ref(lib, grant, f"{key}/{i}", item_trace, file=file, **p)
                )
                item_trace.diagnostic = item.get("diagnostic")
                item_trace.record(item.get("error"), item.get("job_id"))
                if "error" in item:
                    item.update(phase=item_trace.phase, correlation_id=trace.correlation_id)
                results.append(item)
            return {"items": results}
        case "library_upload_begin":
            transfer = dict(
                mode="binary",
                name=filename(p.pop("filename"), p.pop("mime_type")),
                size=p.pop("size"),
                sha256=p.pop("sha256"),
            )
            result = lib.transfers.begin(grant, key, transfer=transfer, **p)
            return dict(
                result,
                transfer_path=f"/transfers/{result['job_id']}",
                max_chunk_bytes=CHUNK_LIMIT,
                max_file_bytes=lib.limit,
                expires=result["created"] + TTL,
            )
        case "library_send_to_kindle":
            if p.get("delivery_method") == "direct":
                require(not grant.legacy and grant.devices is None)
            return lib.send(owner, key, **p)
        case "library_resend_to_kindle":
            previous = scoped_job(lib, grant, p["delivery_id"], effect=True)
            return lib.resend(owner, key, previous, p["reason"])
        case "library_send_batch_to_kindle":

            def send(book_id):
                grant.book(client.get_book(book_id))
                return lib.send(owner, f"{key}/{book_id}", book_id, p["device_id"])

            return {
                "items": [
                    {"book_id": ident, **attempt(lambda: send(ident))}
                    for ident in dict.fromkeys(p["book_ids"])
                ]
            }
        case "library_manage_shelves":
            action = p["action"]
            fields = {
                "create": {"name"},
                "rename": {"name", "shelf_id"},
                "add": {"book_id", "shelf_id"},
                "remove": {"book_id", "shelf_id"},
            }
            require(set(p) == fields[action] | {"action"}, "invalid_input")
            require(not grant.legacy or action in {"create", "add", "remove"}, "denied")
            return lib.propose(owner, key, "shelf", p, approval=bool(grant.legacy))
        case "library_delete_shelf":
            return lib.propose(owner, key, "shelf", dict(p, action="delete"))
        case "library_update_metadata":
            require(p["changes"], "invalid_input")
            return lib.metadata_update(
                owner, key, p, approval=bool(grant.legacy), correlation_id=correlation_id
            )
        case "library_preview_metadata":
            require(not p["read_epub"] or "library:download" in grant.permissions)

            def preview(book_id):
                current = client.get_book(book_id)
                grant.book(current, edit=True)
                if grant.libraries is not None:
                    current.pop("shelf_ids", None)
                return lib.metadata_preview(owner, current, read_epub=p["read_epub"])

            return {
                "items": [
                    {"book_id": ident, **attempt(lambda: preview(ident))}
                    for ident in dict.fromkeys(p["book_ids"])
                ]
            }
        case "library_update_metadata_batch":
            require(
                len({item["book_id"] for item in p["items"]}) == len(p["items"]), "duplicate_book"
            )

            def update(item):
                ident = item["book_id"]
                grant.book(client.get_book(ident), edit=True)
                require(item["changes"], "invalid_input")
                return lib.metadata_update(
                    owner, f"{key}/{ident}", item, correlation_id=correlation_id
                )

            return {
                "items": [
                    {"book_id": item["book_id"], **attempt(lambda: update(item))}
                    for item in p["items"]
                ]
            }
        case "library_delete_book":
            return lib.propose(owner, key, "delete", p, correlation_id=correlation_id)
        case "library_admin_health":
            result = dict(ledger="ok", jobs=lib.ledger.metrics())
            if lib.owner_library_id is not None:
                result["owner_preflight"] = client.owner_preflight()
            return result


def input_schema(model, name, limit):
    schema = model.model_json_schema()
    limit = min(COVER_LIMIT, limit) if name == "library_update_cover" else limit
    for fields in (schema, *schema.get("$defs", {}).values()):
        if size := fields.get("properties", {}).get("size"):
            for entry in size.get("anyOf", [size]):
                if entry.get("type") == "integer":
                    entry["maximum"] = limit
    return schema


def application(lib, hosts, routes):
    async def listing(context, params):
        grant = context.request.scope["library_identity"]
        tools = []
        for name, (model, description) in TOOLS.items():
            read = not issubclass(model, Write)
            if allowed(lib, grant, name) and (
                name not in REFERENCE_TOOLS or lib.transfers.policy.enabled
            ):
                field = {
                    "library_import_file": "file",
                    "library_import_batch": "files",
                    "library_update_cover": "file",
                }.get(name)
                tools.append(
                    types.Tool(
                        name=name,
                        description=description,
                        inputSchema=input_schema(model, name, lib.limit),
                        meta={"openai/fileParams": [field]} if field else None,
                        annotations=types.ToolAnnotations(
                            readOnlyHint=read,
                            idempotentHint=True,
                            destructiveHint=name
                            in {
                                "library_delete_book",
                                "library_remove_format",
                                "library_delete_shelf",
                                "library_manage_job",
                            },
                            openWorldHint=name
                            in (
                                "library_request_book",
                                "library_find_external",
                                "library_send_to_kindle",
                                "library_send_batch_to_kindle",
                                "library_resend_to_kindle",
                                "library_import_file",
                                "library_import_batch",
                                "library_import_from_url",
                                "library_update_cover",
                            ),
                        ),
                    )
                )
        return types.ListToolsResult(tools=tools)

    async def call(context, params):
        payload = {"correlation_id": uid()}
        try:
            identity = context.request.scope["library_identity"]
            payload["result"] = await run_in_threadpool(
                execute,
                lib,
                identity,
                params.name,
                params.arguments or {},
                payload["correlation_id"],
            )
        except ValidationError:
            payload["error"] = "invalid_input"
            if params.name in REFERENCE_TOOLS:
                payload["phase"] = "input"
        except (Problem, CWAError, ProviderError, InvalidBook) as exc:
            payload["error"] = exc.code
            if isinstance(exc, IntakeProblem):
                payload["diagnostic"] = exc.diagnostic
            if phase := getattr(exc, "phase", None):
                payload["phase"] = phase
        except Exception:
            payload["error"] = "internal_error"
        if params.name in TOOLS and issubclass(TOOLS[params.name][0], Write):

            def audit():
                with lib.ledger.tx() as db:
                    event(
                        db,
                        identity.owner,
                        payload["correlation_id"],
                        f"mcp/{identity.kind}/{identity.id}/{params.name}/"
                        + ("error" if "error" in payload else "accepted"),
                    )

            await run_in_threadpool(audit)
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
            structuredContent=payload,
            isError="error" in payload,
        )

    sdk = Server("books-hub", version="0.1.0", on_list_tools=listing, on_call_tool=call)
    return sdk.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=hosts),
        custom_starlette_routes=routes,
        max_request_body_size=65536,
    )
