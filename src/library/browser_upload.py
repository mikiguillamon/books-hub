"""Adapt CWA's upload screen to the existing, per-reader import ledger."""

import json
import re
from pathlib import PurePath

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse

from src.providers.base import FORMATS

from .cwa import CWAError
from .ledger import Problem, now, require, uid

UPLOAD = "/api/v1/upload"
UPLOADS = "/api/v1/uploads"
MAX_BATCH = 50
PENDING = {
    "awaiting_upload": "queued",
    "receiving": "importing",
    "queued": "queued",
    "submitting": "importing",
    "processing": "importing",
}


def response(data, status=200):
    return JSONResponse(data, status, headers={"Cache-Control": "no-store"})


def error(code, message, status, **partial):
    return response({"error": {"code": code, "message": message}, **partial}, status)


class BrowserUpload:
    def __init__(self, library, catalog, slots):
        self.library, self.catalog, self.slots = library, catalog, slots

    def libraries(self, owner):
        return [row for row in self.library.clients[owner].libraries() if row["can_upload"]]

    def history(self, owner):
        with self.library.ledger.tx() as db:
            rows = db.execute(
                """SELECT id,state,error,data FROM jobs
                WHERE owner=? AND kind='import' AND created>=?
                AND json_extract(data,'$.browser_name') IS NOT NULL
                ORDER BY created DESC,rowid DESC LIMIT 500""",
                (owner, now() - 86400),
            ).fetchall()
        visible = {row["id"] for row in self.libraries(owner)}
        items = []
        for row in rows:
            data = json.loads(row["data"])
            if data["library_id"] not in visible:
                continue
            book = None
            reason = None
            state = PENDING.get(row["state"], "failed")
            if row["state"] == "ready" and data.get("book_id"):
                state = "done"
                book = {
                    "id": data["book_id"],
                    "title": data.get("browser_title") or PurePath(data["browser_name"]).stem,
                }
            elif row["error"] in ("duplicate", "cwa_duplicate"):
                state = "duplicate"
            elif row["state"] == "review":
                state = "held"
            elif state == "failed":
                reason = "cancelled" if row["state"] == "cancelled" else "error"
            items.append(
                dict(id=row["id"], name=data["browser_name"], state=state, reason=reason, book=book)
            )
        return items

    def target(self, owner, selected):
        options = self.libraries(owner)
        if selected is not None:
            require(
                isinstance(selected, str) and re.fullmatch(r"[1-9][0-9]{0,9}", selected),
                "invalid_library",
            )
            require(int(selected) in {x["id"] for x in options}, "denied")
            return int(selected)
        owned = [x["id"] for x in options if x["kind"] == "own"]
        require(len(owned) == 1 or len(options) == 1, "invalid_library")
        return owned[0] if owned else options[0]["id"]

    def receive(self, owner, library_id, name, data):
        job = self.library.start_import(owner, uid(), library_id, browser_name=name)
        self.library.receive(owner, job["job_id"], name, data)
        return job["job_id"]

    async def handle(self, request):
        headers = request.headers
        upload = request.method == "POST"
        if (
            self.catalog is None
            or headers.getlist("x-books-catalog") != ["1"]
            or headers.getlist("host") != [self.catalog.host]
            or (upload and headers.getlist("origin") != [self.catalog.origin])
        ):
            return error("denied", "Acceso restringido.", 403)
        session = await self.catalog.resolve(request, upload=upload)
        if not session:
            return error("denied", "Vuelve a iniciar sesión con tu cuenta de lector.", 403)
        owner = session[0]
        queued, ids = [], []
        try:
            if not upload:
                return response({"items": await run_in_threadpool(self.history, owner)})
            require(
                headers.get("content-type", "").startswith("multipart/form-data;"),
                "invalid_request",
            )
            async with self.slots, request.form(max_files=MAX_BATCH, max_fields=1) as form:
                files = form.getlist("file")
                require(files and all(isinstance(f, UploadFile) for f in files), "invalid_request")
                require(len(form.getlist("libraries")) <= 1, "invalid_library")
                target = await run_in_threadpool(self.target, owner, form.get("libraries"))
                for file in files:
                    name = file.filename or ""
                    if (
                        not 0 < len(name) <= 255
                        or not name.isprintable()
                        or any(c in name for c in "/\\")
                        or PurePath(name).suffix[1:].lower() not in FORMATS
                    ):
                        return error(
                            "invalid_file",
                            "Formatos admitidos: EPUB, PDF, MOBI, DOCX, FB2 y CBZ.",
                            400,
                            queued=queued,
                            ids=ids,
                        )
                    data = await file.read(self.library.limit + 1)
                    if not 0 < len(data) <= self.library.limit:
                        return error(
                            "file_size",
                            "El archivo supera el límite de subida o está vacío.",
                            413,
                            queued=queued,
                            ids=ids,
                        )
                    ident = await run_in_threadpool(self.receive, owner, target, name, data)
                    queued.append(name)
                    ids.append(ident)
            return response(
                dict(status="queued_for_ingest", queued=queued, ids=ids, held_for_review=False), 202
            )
        except CWAError:
            return error(
                "catalog_unavailable",
                "No se pudo comprobar el catálogo.",
                503,
                queued=queued,
                ids=ids,
            )
        except Problem as exc:
            messages = {
                "denied": ("Tu cuenta no puede subir a esa biblioteca.", 403),
                "invalid_library": ("Selecciona una sola biblioteca para este lote.", 400),
                "invalid_request": ("Selecciona los archivos que quieres subir.", 400),
                "storage_failure": ("No se pudo guardar el archivo.", 503),
            }
            message, status = messages.get(exc.code, ("No se completó la subida.", 400))
            return error(exc.code, message, status, queued=queued, ids=ids)
        except HTTPException, ClientDisconnect, ValueError:
            return error(
                "invalid_request",
                "No se recibió el lote completo. Consulta tus subidas.",
                400,
                queued=queued,
                ids=ids,
            )
