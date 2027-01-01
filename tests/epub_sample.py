"""Small synthetic EPUB with a declared PNG cover for delivery tests."""

import base64
import io
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def synthetic(title="Ensayo de biblioteca MCP con portada", identifier="smoke", cover=PNG):
    out = io.BytesIO()
    fixture = Path(__file__).parent / "fixtures" / "valid.epub"
    with zipfile.ZipFile(fixture) as src, zipfile.ZipFile(out, "w") as archive:
        for entry in src.namelist():
            content = src.read(entry).replace(
                "El viaje de la brújula".encode(), escape(title).encode()
            )
            content = content.replace(b"library:valid", f"library:{identifier}".encode())
            if entry.endswith(".opf"):
                content = content.replace(
                    b"<manifest>",
                    b'<manifest><item id="cover" href="cover.png" media-type="image/png" properties="cover-image"/>',
                )
            archive.writestr(zipfile.ZipInfo(entry), content)
        if cover is not None:
            archive.writestr(zipfile.ZipInfo("Book/cover.png"), cover)
    return out.getvalue()
