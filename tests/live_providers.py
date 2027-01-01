"""Prueba manual optativa. Ejecutar «uv run --frozen python -m tests.live_providers --online».

Consulta pública de Alice a Open Library e Internet Archive. Adquiere una muestra de
epub.js con el OPF «Public domain in the USA.» y un commit fijo. No usar en CI
ni como monitor. Revisa antes el permiso aplicable en tu territorio.
"""

import argparse
import re
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from src.library.ledger import Ledger, job, uid
from src.library.service import Library
from src.library.worker import Worker
from src.providers import Catalog, archive
from src.providers.registry import Config

LIMIT = 1_000_000
ALICE = (
    "https://raw.githubusercontent.com/futurepress/epub.js/"
    "eee359d0790002115a1156a9833c54f4bcd44c1d/test/fixtures/alice.epub"
)
HASH = "deeca92b3705f7a23dad92f2d59d37369450a4336d7931aa5a28d5641f5f4f3c"


class TestReader:
    """Solo simula los permisos de CWA. No hay métodos de escritura."""

    def libraries(self):
        return [dict(id=1, kind="own", is_private=True, can_upload=True)]


def check(lib, include_gutendex):
    sources = [
        Config(name="openlibrary", kind="openlibrary", timeout=20),
        Config(name="archive", kind="archive", endpoint=archive.ENDPOINT, timeout=20),
    ]
    if include_gutendex:
        sources.append(
            Config(
                name="gutendex", kind="gutendex", endpoint="https://gutendex.com/books/", timeout=30
            )
        )
    edition = Config(
        name="alice",
        kind="direct",
        endpoint=ALICE,
        title="Alice's Adventures in Wonderland",
        author="Lewis Carroll",
        languages="en",
        license="Public domain in the USA.",
        acquire=True,
        timeout=20,
    )
    for config in [*sources, edition]:
        lib.manager.registry.save(1, config, {})

    response = lib.catalog(1).search("Alice Wonderland")
    missing = []
    for source in sources:
        provider = source.name
        rows = [item for item in response["items"] if item["result_id"].startswith(provider + ":")]
        assert all(item["action"] in {"metadata", "visit"} for item in rows)
        if not rows:
            missing.append(provider)
        print(
            provider,
            len(rows),
            "resultados",
            lib.manager.metrics()
            .get(provider, {})
            .get("last_error", "sin respuesta" if provider in response["unavailable"] else ""),
        )

    [ticket] = [
        item["result_id"]
        for item in response["items"]
        if item["action"] == "acquire" and item["result_id"].startswith("alice:")
    ]
    task = lib.start_import(1, uid(), 1, ticket, destinations=[])
    # Esta vía termina antes de cualquier envío a CWA o SMTP.
    worker = Worker(lib)
    assert worker.tick("download")
    with lib.ledger.tx() as db:
        current = job(db, 1, task["job_id"])
    data = current["data"]
    assert current["state"] == "queued" and "remote" not in data, current["error"]
    assert data["sha256"] == HASH and data["format"] == "epub"
    for folder, expected in [("originals", HASH), ("staging", data["staged"])]:
        path = lib.ledger.root / folder / (expected + ".epub")
        assert sha256(path.read_bytes()).hexdigest() == expected
    quality = data["quality"]
    assert quality["language"] == "en" and quality["chapters"] == 13 and quality["toc"]
    print("EPUB original y copia de trabajo verificados. Avisos", quality["warnings"])
    if missing or response["unavailable"]:
        raise SystemExit(
            "Búsqueda incompleta. Revisa la conectividad y la disponibilidad de los catálogos."
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--online",
        action="store_true",
        required=True,
        help="Autoriza la consulta y la descarga de prueba por HTTPS.",
    )
    parser.add_argument("--gutendex", action="store_true", help="Incluye también Gutendex.")
    parser.add_argument(
        "--agent",
        help="Modelo si un agente de IA ejecuta la prueba, según la política de Internet Archive.",
    )
    args = parser.parse_args()
    if args.agent:
        if not re.fullmatch(r"[a-zA-Z0-9._-]{1,60}", args.agent):
            parser.error("Modelo no válido.")
        archive.USER_AGENT += f" ({args.agent})"
    if not __debug__:
        parser.error("Ejecuta Python sin optimización para comprobar todas las verificaciones.")
    Path(".audit").mkdir(mode=0o700, exist_ok=True)
    with TemporaryDirectory(dir=".audit") as tmp, closing(Ledger(Path(tmp))) as ledger:
        lib = Library(
            ledger,
            {1: TestReader()},
            {1: Catalog(None, None, LIMIT, scope="1")},
            None,
            "https://library.example.invalid",
            limit=LIMIT,
        )
        with closing(lib.manager):
            check(lib, args.gutendex)


if __name__ == "__main__":
    main()
