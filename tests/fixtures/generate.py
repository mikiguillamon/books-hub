# /// script
# requires-python = ">=3.14"
# dependencies = ["reportlab==4.4.10"]
# ///
"""uv run --no-project tests/fixtures/generate.py

Synthetic originals. XML and ZIP contents use fixed dates. Never extract malicious.epub.
To generate MOBI separately with Calibre:
ebook-convert valid.epub example.mobi --title "El faro de invierno" --mobi-file-type old
"""

from pathlib import Path
from zipfile import ZipFile, ZipInfo

from reportlab.lib.colors import HexColor
from reportlab.pdfgen.canvas import Canvas

HERE = Path(__file__).parent
AUTHOR = "Taller Sintético"
TEXT = "La brújula señaló el norte. ¿Cuándo volverían las aves a la isla?"


def archive(name, entries):
    with ZipFile(HERE / name, "w") as out:
        for path, data in entries.items():
            entry = ZipInfo(path, date_time=(2026, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            out.writestr(entry, data)


def epub(name, title):
    entries = {}
    if name != "repair":
        entries["mimetype"] = "application/epub+zip"
    entries["META-INF/container.xml"] = """<container version="1.0"
 xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
 <rootfiles><rootfile full-path="Book/package.opf" media-type="application/oebps-package+xml"/>
 </rootfiles></container>"""
    entries["Book/package.opf"] = f"""<package xmlns="http://www.idpf.org/2007/opf"
 version="3.0" unique-identifier="uid">
 <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
  <dc:identifier id="uid">urn:example:library:{name}</dc:identifier>
  <dc:title>{title}</dc:title><dc:language>es</dc:language><dc:creator>{AUTHOR}</dc:creator>
  <meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>
 </metadata>
 <manifest>
  <item id="toc" href="toc.xhtml" media-type="application/xhtml+xml" properties="nav"/>
  <item id="text" href="text.xhtml" media-type="application/xhtml+xml"/>
 </manifest><spine><itemref idref="text"/></spine></package>"""
    entries["Book/toc.xhtml"] = f"""<html xmlns="http://www.w3.org/1999/xhtml"
 xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="es">
 <head><title>Índice</title></head><body><nav epub:type="toc"><h1>Índice</h1>
 <ol><li><a href="text.xhtml">{title}</a></li></ol></nav></body></html>"""
    entries["Book/text.xhtml"] = f"""<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="es">
 <head><title>{title}</title></head><body><h1>{title}</h1><p>{TEXT}</p></body></html>"""
    if name == "malicious":
        entries["../synthetic-marker.txt"] = "Inert marker"
    archive(name + ".epub", entries)


def docx():
    title = "El atlas de las mareas"
    rel = "http://schemas.openxmlformats.org/package/2006/relationships"
    word = "application/vnd.openxmlformats-officedocument.wordprocessingml"
    archive(
        "example.docx",
        {
            "[Content_Types].xml": f"""<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="xml" ContentType="application/xml"/>
 <Override PartName="/word/document.xml" ContentType="{word}.document.main+xml"/>
 <Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
</Types>""",
            "_rels/.rels": f"""<Relationships xmlns="{rel}">
 <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
 Target="word/document.xml"/>
 <Relationship Id="rId2" Type="{rel}/metadata/core-properties" Target="docProps/core.xml"/>
</Relationships>""",
            "word/document.xml": f"""<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
 <w:body><w:p><w:r><w:rPr><w:b/></w:rPr><w:t>{title}</w:t></w:r></w:p>
 <w:p><w:r><w:t>{TEXT}</w:t></w:r></w:p><w:sectPr/></w:body></w:document>""",
            "docProps/core.xml": f"""<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
 xmlns:dc="http://purl.org/dc/elements/1.1/">
 <dc:title>{title}</dc:title><dc:creator>{AUTHOR}</dc:creator><dc:language>es</dc:language>
 </cp:coreProperties>""",
        },
    )


def fb2():
    title = "La ruta del albatros"
    (HERE / "example.fb2").write_text(
        f"""<?xml version="1.0" encoding="UTF-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
 <description><title-info><genre>adventure</genre>
 <author><first-name>Taller</first-name><last-name>Sintético</last-name></author>
 <book-title>{title}</book-title><lang>es</lang></title-info>
 <document-info><author><nickname>{AUTHOR}</nickname></author>
 <date value="2026-01-01">2026</date><id>synthetic-fb2</id><version>1.0</version></document-info>
 </description>
 <body><section><title><p>{title}</p></title><p>{TEXT}</p></section></body>
</FictionBook>""",
        encoding="utf-8",
    )


def pdf():
    title = "Cuaderno del estuario"
    canvas = Canvas(str(HERE / "complex.pdf"), pagesize=(512, 640), invariant=1, lang="es")
    canvas.setAuthor(AUTHOR)
    canvas.setTitle(title)
    ink, sea, mist = map(HexColor, ("#14304b", "#147269", "#e0f0eb"))

    def text(x, y, value, size=11, font="Helvetica", color=ink):
        canvas.setFillColor(color)
        canvas.setFont(font, size)
        canvas.drawString(x, y, value)

    levels = (12, 24, 35, 40, 35, 21, 12, 5)
    for page, section in enumerate(("Marea matinal", "Marea vespertina"), 1):
        canvas.bookmarkPage(f"page{page}")
        canvas.addOutlineEntry(section, f"page{page}")
        text(38, 588, "OBSERVATORIO   /   DATOS SINTÉTICOS", 10, "Helvetica-Bold", sea)
        text(38, 527, title, 36, "Times-Bold")
        text(38, 487, section, 20, "Times-Italic", sea)
        canvas.setFillColor(mist)
        canvas.roundRect(38, 254, 436, 200, 8, fill=1, stroke=0)
        text(58, 419, "Nivel del agua en centímetros", 12, "Helvetica-Bold")
        for i, level in enumerate(levels if page == 1 else reversed(levels)):
            x = 64 + i * 49
            height = level * 2.4
            canvas.setFillColor(sea)
            canvas.rect(x, 292, 34, height, fill=1, stroke=0)
            text(x + 11, 298 + height, str(level), 10)
            text(x + 3, 274, f"{i + 5 + 9 * (page - 1):02d}:00", 10)
        text(38, 210, "Punto de lectura", 14, "Helvetica-Bold")
        text(267, 210, "Método", 14, "Helvetica-Bold")
        for i, (left, right) in enumerate(
            (
                ("En el embarcadero, la escala marca", "Cada barra representa la distancia"),
                ("el paso del agua bajo el muelle.", "entre la superficie y el cero local."),
                ("La corriente cambia de dirección", "Las alturas permiten comparar los"),
                ("cuando termina la subida.", "dos tramos de la jornada."),
            )
        ):
            text(38, 180 - i * 17, left)
            text(267, 180 - i * 17, right)
        canvas.setStrokeColor(sea)
        canvas.line(38, 83, 474, 83)
        text(38, 54, AUTHOR, 10)
        text(443, 54, f"0{page} / 02", 10)
        canvas.showPage()
    canvas.save()


if __name__ == "__main__":
    epub("valid", "El viaje de la brújula")
    epub("repair", "El viento de poniente")
    epub("malicious", "La senda imposible")
    docx()
    fb2()
    pdf()
