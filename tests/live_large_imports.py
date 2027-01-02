"""Opt-in development acceptance against real CWA. Uses synthetic files only."""

import asyncio
import hashlib
import io
import json
import os
import random
import struct
import tempfile
import time
import zlib
from pathlib import Path
from zipfile import ZipFile

import httpx

from src.library.intake import CHUNK_LIMIT, MAX_IMPORT_BYTES
from src.library.ledger import uid
from tests.epub_sample import synthetic
from tests.live_cwa import preflight, require
from tests.live_mcp import BASE, call, session


def write_epub(path, title, ident):
    def png_chunk(kind, contents):
        return (
            struct.pack(">I", len(contents))
            + kind
            + contents
            + struct.pack(">I", zlib.crc32(kind + contents))
        )

    with ZipFile(io.BytesIO(synthetic(title, ident))) as original, ZipFile(path, "w") as archive:
        for member in original.infolist():
            contents = original.read(member)
            if member.filename.endswith(".opf"):
                manifest = b"".join(
                    f'<item id="art{i}" href="art{i}.png" media-type="image/png"/>'.encode()
                    for i in range(5)
                )
                contents = contents.replace(b"</manifest>", manifest + b"</manifest>")
            if member.filename.endswith(".xhtml") and b"</body>" in contents:
                illustrations = b"".join(
                    f'<p><img src="art{i}.png" alt="Muestra {i}"/></p>'.encode() for i in range(5)
                )
                contents = contents.replace(b"</body>", illustrations + b"</body>")
            archive.writestr(member, contents)
        for i in range(5):
            pixels = random.Random(i)
            with archive.open(f"Book/art{i}.png", "w") as image:
                width, height = 2600, 2450
                image.write(b"\x89PNG\r\n\x1a\n")
                image.write(png_chunk(b"IHDR", struct.pack(">2I5B", width, height, 8, 2, 0, 0, 0)))
                codec = zlib.compressobj(0)
                for _ in range(height):
                    if chunk := codec.compress(b"\0" + pixels.randbytes(width * 3)):
                        image.write(png_chunk(b"IDAT", chunk))
                image.write(png_chunk(b"IDAT", codec.flush()))
                image.write(png_chunk(b"IEND", b""))


def write_pdf(path, title):
    with path.open("wb") as file:
        file.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0]

        def obj(value):
            offsets.append(file.tell())
            file.write(f"{len(offsets) - 1} 0 obj\n".encode())
            file.write(value + b"\nendobj\n")

        obj(b"<< /Type /Catalog /Pages 2 0 R >>")
        obj(b"<< /Type /Pages /Kids [3 0 R 4 0 R 5 0 R 6 0 R] /Count 4 >>")
        for i in range(4):
            obj(
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 7 0 R "
                f"/Resources << /XObject << /Im {8 + i} 0 R >> >> >>".encode()
            )
        stream = b"q 420 0 0 540 96 126 cm /Im Do Q"
        obj(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
        for i in range(4):
            offsets.append(file.tell())
            file.write(
                (
                    f"{8 + i} 0 obj\n<< /Type /XObject /Subtype /Image /ColorSpace /DeviceRGB "
                    "/Width 3000 /Height 2700 /BitsPerComponent 8 /Length 24300000 >>\nstream\n"
                ).encode()
            )
            for y in range(2700):
                file.write(bytes(((i * 50 + y) % 256, y % 256, (y + 40) % 256)) * 3000)
            file.write(b"\nendstream\nendobj\n")
        obj(f"<< /Title ({title}) /Author (Books Hub) >>".encode())

        def trailer(xref):
            rows = "".join(f"{offset:010d} 00000 n \n" for offset in offsets[1:])
            return (
                f"xref\n0 {len(offsets)}\n0000000000 65535 f \n{rows}"
                f"trailer\n<< /Size {len(offsets)} /Root 1 0 R /Info 12 0 R >>"
                f"\nstartxref\n{xref}\n%%EOF\n"
            ).encode()

        xref = MAX_IMPORT_BYTES - len(trailer(MAX_IMPORT_BYTES - 1))
        while (remaining := xref - file.tell()) > 1:
            file.write(b"%" + b" " * (min(remaining, 1024) - 2) + b"\n")
        if file.tell() < xref:
            file.write(b"\n")
        file.write(trailer(xref))


async def upload(writer, browser, library, path, title):
    start = time.monotonic()
    size = path.stat().st_size
    with path.open("rb") as file:
        checksum = hashlib.file_digest(file, "sha256").hexdigest()
        file.seek(0)
        args = dict(
            library_id=library,
            filename=path.name,
            size=size,
            sha256=checksum,
            delivery="none",
            idempotency_key=uid(),
        )
        ticket = await call(writer, "upload_begin", **args)
        require(ticket["max_file_bytes"] == MAX_IMPORT_BYTES, "effective input limit")
        offset = 0
        while payload := file.read(CHUNK_LIMIT):
            response = await browser.patch(
                ticket["transfer_path"],
                headers={"Content-Type": "application/octet-stream", "Upload-Offset": str(offset)},
                content=payload,
            )
            offset += len(payload)
            require(
                response.is_success and response.json().get("offset") == offset,
                f"binary transfer: HTTP {response.status_code}",
            )
    while time.monotonic() - start < 360:
        result = await call(writer, "job_status", job_id=ticket["job_id"])
        if result["state"] not in ("queued", "submitting", "processing"):
            break
        await asyncio.sleep(3)
    require(result["state"] == "ready", f"{path.suffix}: {result['state']} {result['error']}")
    found = await call(writer, "search", query=title)
    require(any(item["id"] == result["book_id"] for item in found["items"]), "CWA catalogue")
    require(not result.get("delivery_ids"), "unexpected delivery")
    file_format = path.suffix[1:]
    download = await call(writer, "download_book", book_id=result["book_id"], format=file_format)
    with tempfile.TemporaryFile() as output:
        async with browser.stream("GET", download["download_path"]) as response:
            require(response.is_success, "catalogue download")
            async for chunk in response.aiter_bytes():
                output.write(chunk)
        output.seek(0)
        if file_format == "pdf":
            require(hashlib.file_digest(output, "sha256").hexdigest() == checksum, "PDF integrity")
        else:
            with ZipFile(path) as original, ZipFile(output) as exported:
                for i in range(5):
                    member = f"Book/art{i}.png"
                    with original.open(member) as a, exported.open(member) as b:
                        require(
                            hashlib.file_digest(a, "sha256").digest()
                            == hashlib.file_digest(b, "sha256").digest(),
                            "EPUB illustration integrity",
                        )
    repeated = await call(writer, "upload_begin", **args)
    require(repeated["job_id"] == ticket["job_id"] and repeated["state"] == "ready", "idempotency")
    print(
        f"OK {path.suffix} {size} bytes, CWA catalogue, no delivery, {time.monotonic() - start:.1f} s"
    )


async def main():
    preflight()
    key = os.environ["BOOKS_TEST_WRITE"]
    profiles = json.loads(os.environ["LIBRARY_USERS"])
    require(
        len(profiles) == 2 and profiles[0]["name"] == "reader1",
        "development profiles required",
    )
    auth = {"Authorization": f"Bearer {key}"}
    async with (
        session(key) as writer,
        httpx.AsyncClient(base_url=BASE, headers=auth, trust_env=False, timeout=90) as browser,
    ):
        tools = {item.name: item.input_schema for item in (await writer.list_tools()).tools}
        require(
            tools["library_upload_begin"]["properties"]["size"]["maximum"] == MAX_IMPORT_BYTES,
            "published input limit",
        )
        library = next(
            lib["id"] for lib in (await call(writer, "list"))["libraries"] if lib["kind"] == "own"
        )
        with tempfile.TemporaryDirectory() as directory:
            for extension, generate in (("epub", write_epub), ("pdf", write_pdf)):
                suffix = uid()[:8]
                title = f"Ensayo de archivo {extension} {suffix}"
                path = Path(directory) / f"{title}.{extension}"
                if extension == "epub":
                    generate(path, title, suffix)
                else:
                    generate(path, title)
                    require(path.stat().st_size == MAX_IMPORT_BYTES, "PDF fixture size")
                await upload(writer, browser, library, path, title)
                path.unlink()


if __name__ == "__main__":
    asyncio.run(main())
