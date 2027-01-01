"""Generate a fresh proof-of-access document without using a reader's books."""

import io
import secrets
from datetime import UTC, datetime
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from .ingest import digest


def challenge():
    code = secrets.token_hex(6).upper()
    out = io.BytesIO()
    with ZipFile(out, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr(
            "META-INF/container.xml",
            """<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="package.opf" media-type="application/oebps-package+xml"/></rootfiles></container>""",
        )
        archive.writestr(
            "package.opf",
            f"""<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
          <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
            <dc:identifier id="id">{uuid4().urn}</dc:identifier>
            <dc:title>Verificación de biblioteca</dc:title><dc:language>es</dc:language>
            <dc:creator>Biblioteca personal</dc:creator>
            <meta property="dcterms:modified">{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}</meta>
          </metadata>
          <manifest><item id="page" href="code.xhtml" media-type="application/xhtml+xml" properties="nav"/></manifest>
          <spine><itemref idref="page"/></spine></package>""",
        )
        archive.writestr(
            "code.xhtml",
            f"""<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="es">
         <head><title>Mi biblioteca</title></head>
         <body><h1 id="verification">Verificación de Kindle</h1>
         <p>Escribe este código en el panel de tu biblioteca durante las próximas 24 horas.</p>
         <p><strong>{code}</strong></p><p>Si no pediste esta prueba, ignora el documento. No compartas el código.</p>
         <nav epub:type="toc" hidden="hidden"><ol><li><a href="#verification">Verificación</a></li></ol></nav></body></html>""",
            compress_type=ZIP_DEFLATED,
        )
    return digest(code.encode()), out.getvalue()
