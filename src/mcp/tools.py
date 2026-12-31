"""The same strict models generate discovery schemas and validate every call."""

import json
from typing import Annotated, Literal

from mcp.server import Server
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from mcp import types
from src.library.cwa import CWAError
from src.library.ledger import Problem, require, uid
from src.providers import ProviderError

Id = Annotated[int, Field(gt=0, le=2147483647)]
Token = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Text = Annotated[str, Field(min_length=1, max_length=160)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Page(Input):
    page: Id = 1
    per_page: int = Field(20, ge=1, le=50)


class Search(Page):
    query: str = Field(default="", max_length=160)
    library_id: Id | None = None


class Book(Input):
    book_id: Id


class Status(Input):
    job_id: Token


class External(Input):
    query: Text
    language: str | None = Field(default=None, pattern="^[a-z]{2,3}$")
    formats: list[Literal["epub", "mobi", "pdf", "docx", "cbz", "fb2"]] = Field(
        default_factory=list, max_length=6
    )
    cursor: int = Field(default=0, ge=0, le=499)


class Write(Input):
    idempotency_key: str = Field(pattern=r"^[a-zA-Z0-9_.-]{8,100}$")


class Import(Write):
    library_id: Id


class Request(Import):
    result_id: str = Field(
        pattern=r"^(folder:[a-f0-9]{64}|shelfmark:[A-Za-z0-9_-]{1,96}:[a-f0-9]{32})$"
    )


class Delivery(Write, Book):
    device_id: Token


class Shelf(Write):
    action: Literal["create", "add", "remove"]
    shelf_id: Id | None = None
    book_id: Id | None = None
    name: Text | None = None


class Changes(Input):
    title: Text | None = None
    authors: list[Text] | None = Field(default=None, min_length=1, max_length=20)
    languages: list[Text] | None = Field(default=None, max_length=10)
    tags: list[Text] | None = Field(default=None, max_length=30)
    publisher: Text | None = None
    pubdate: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class Delete(Write, Book):
    pass


class Metadata(Delete):
    changes: Changes


TOOLS = {
    "library_list": (Input, "Bibliotecas visibles y estanterías privadas del lector."),
    "library_search": (Search, "Buscar en el catálogo visible. Deja query vacía para navegar."),
    "library_get_book": (Book, "Ficha y formatos de un libro visible."),
    "library_find_external": (External, "Buscar metadatos o archivos de fuentes autorizadas."),
    "library_job_status": (Status, "Consultar una operación propia. SMTP no acredita recepción."),
    "library_list_devices": (Input, "Destinos propios sin direcciones de correo."),
    "library_find_duplicates": (Page, "Consultar candidatos de CWA sin fusionar ediciones."),
    "library_request_book": (
        Request,
        "Solicitar en Shelfmark o importar desde el directorio autorizado.",
    ),
    "library_import": (Import, "Crear enlace privado de un solo uso, válido durante 15 minutos."),
    "library_send_to_kindle": (Delivery, "Encolar una entrega a un destino propio ya verificado."),
    "library_manage_shelves": (
        Shelf,
        "Proponer un cambio de estantería privada. Requiere aprobación en el panel.",
    ),
    "library_update_metadata": (
        Metadata,
        "Proponer cambios en un libro privado. Requiere aprobación en el panel.",
    ),
    "library_delete_book": (
        Delete,
        "Proponer borrado de un libro privado. Requiere aprobación en el panel.",
    ),
}


def execute(lib, identity, name, args):
    owner, scope = identity
    require(name in TOOLS, "unknown_tool")
    model = TOOLS[name][0]
    require(not issubclass(model, Write) or scope == "write", "read_only")
    p = model.model_validate(args).model_dump(exclude_none=True)
    client = lib.clients[owner]
    key = p.pop("idempotency_key", None)
    match name:
        case "library_list":
            return dict(libraries=client.libraries(), shelves=client.shelves())
        case "library_search":
            return client.search(**p)
        case "library_get_book":
            return client.get_book(**p)
        case "library_find_duplicates":
            return client.find_duplicates(**p)
        case "library_list_devices":
            return {"devices": lib.devices(owner)}
        case "library_find_external":
            return lib.catalog(owner).search(**p)
        case "library_job_status":
            return lib.status(owner, p["job_id"])
        case "library_request_book" | "library_import":
            return lib.start_import(owner, key, **p)
        case "library_send_to_kindle":
            return lib.send(owner, key, **p)
        case "library_manage_shelves":
            require(
                set(p)
                == (
                    {"action", "name"}
                    if p["action"] == "create"
                    else {"action", "book_id", "shelf_id"}
                ),
                "invalid_input",
            )
            return lib.propose(owner, key, "shelf", p)
        case "library_update_metadata":
            require(p["changes"], "invalid_input")
            return lib.propose(owner, key, "metadata", p)
        case "library_delete_book":
            return lib.propose(owner, key, "delete", p)


def application(lib, hosts, routes):
    async def listing(context, params):
        scope = context.request.scope["library_identity"][1]
        tools = []
        for name, (model, description) in TOOLS.items():
            read = not issubclass(model, Write)
            if read or scope == "write":
                tools.append(
                    types.Tool(
                        name=name,
                        description=description,
                        inputSchema=model.model_json_schema(),
                        annotations=types.ToolAnnotations(
                            readOnlyHint=read,
                            idempotentHint=True,
                            destructiveHint=name == "library_delete_book",
                            openWorldHint=name
                            in (
                                "library_request_book",
                                "library_find_external",
                                "library_send_to_kindle",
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
                execute, lib, identity, params.name, params.arguments or {}
            )
        except ValidationError:
            payload["error"] = "invalid_input"
        except (Problem, CWAError, ProviderError) as exc:
            payload["error"] = exc.code
        except Exception:
            payload["error"] = "internal_error"
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
            structuredContent=payload,
            isError="error" in payload,
        )

    sdk = Server("personal-library", version="0.1.0", on_list_tools=listing, on_call_tool=call)
    return sdk.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=hosts),
        custom_starlette_routes=routes,
        max_request_body_size=65536,
    )
