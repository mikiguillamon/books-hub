"""Crash one disposable, networkless CWA instance during actual Calibre conversion.

Run from the root with 'python -m tests.live_recovery'. Only the image ID is
taken from Compose. No host paths, credentials or existing volumes are attached.
"""

import base64
import hashlib
import io
import os
import re
import signal
import sys
import time
import zipfile
from pathlib import Path

CHAPTERS = 160
# Keep the converter observable beyond the CPU threshold on faster ARM hosts.
PARAGRAPHS = 200
API = "http://127.0.0.1:8083/api/v1"


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def book(fixture):
    # Unique markers from every chapter prevent a partial EPUB from passing.
    body = "".join(
        f"<section><title><p>Capítulo {i}</p></title><p>CHAPTER{i:04d}END</p>"
        + "<p>Desde el faro, la brújula marcaba el norte. ¿Cuándo volverían las aves?</p>"
        * PARAGRAPHS
        + "</section>"
        for i in range(CHAPTERS)
    )
    return fixture.replace(b"</body>", body.encode() + b"</body>")


def wait_for_converter():
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        for path in Path("/proc").glob("[0-9]*/cmdline"):
            try:
                cmd = path.read_bytes().split(b"\0")
                if not cmd[0].endswith(b"ebook-convert") or not any(
                    arg.endswith(b".fb2") for arg in cmd
                ):
                    continue
                # Wait until the converter has consumed CPU, then freeze it so
                # it cannot finish before Docker delivers the abrupt shutdown.
                fields = (path.parent / "stat").read_text().split()
                cpu = sum(map(int, fields[13:15])) / os.sysconf("SC_CLK_TCK")
                if cpu < 0.7:
                    continue
                os.kill(int(path.parent.name), signal.SIGSTOP)
                time.sleep(0.1)
                require(
                    (path.parent / "stat").read_text().split()[2] == "T", "Converter not stopped"
                )
                return
            except OSError:
                continue
        time.sleep(0.1)
    raise SystemExit("Never observed a long-running FB2 conversion")


def check_policy(pdf):
    """Check the actual s6-linked policy, not just its build-time XML."""
    from wand.exceptions import PolicyError
    from wand.image import Image
    from wand.version import configure_options

    require("xml" not in configure_options()["DELEGATES"].split(), "Unexpected XML delegate")
    for fmt in ("FITS", "MVG", "PS", "XPS"):
        try:
            with Image(filename=f"{fmt}:/dev/null"):
                pass
        except PolicyError:
            continue
        raise SystemExit(f"{fmt} was not blocked")
    source = Path("/tmp/synthetic.pdf")
    source.write_bytes(pdf)
    with Image(filename=f"{source}[0]", resolution=150) as page:
        require(min(page.size) > 500, "Invalid PDF preview")
        require(page.make_blob("jpeg").startswith(b"\xff\xd8"), "Missing JPEG preview")


def check_cover(client, post, ident):
    """Exercise CWA's upload, Wand conversion and thumbnail cache after recovery."""
    from wand.image import Image

    with Image(width=800, height=1200, background="#234e61") as original:
        jpeg = original.make_blob("jpeg")
    post(f"/books/{ident}/cover", files={"cover": ("cover.jpg", jpeg, "image/jpeg")})
    for _ in range(30):
        response = client.get(f"http://127.0.0.1:8083/cover/{ident}/sm", timeout=10)
        response.raise_for_status()
        # CWA serves the full JPEG while its worker builds thumbnails.
        if response.content[8:12] == b"WEBP":
            with Image(blob=response.content) as thumbnail:
                require(thumbnail.size == (170, 255), "Unexpected thumbnail dimensions")
            return
        time.sleep(1)
    raise SystemExit("CWA did not generate the WebP thumbnail")


def probe(upload_id, fixture, pdf):
    # This code runs only inside our disposable instance.
    require(
        sys.argv[0] == "-"
        and os.getenv("CWA_RECOVERY_PROBE") == "1"
        and {net.name for net in Path("/sys/class/net").iterdir()} == {"lo"},
        "This probe only runs in an isolated test container",
    )
    import requests

    client = requests.Session()
    client.trust_env = False
    for _ in range(120):
        try:
            if client.get(API + "/health", timeout=3).ok:
                break
        except requests.RequestException:
            pass
        time.sleep(1)
    else:
        raise SystemExit("Test CWA failed to start")

    def get(path):
        result = client.get(API + path, timeout=10)
        result.raise_for_status()
        return result.json()

    def post(path, **kwargs):
        token = get("/auth/csrf")["csrf_token"]
        result = client.post(API + path, headers={"X-CSRFToken": token}, timeout=30, **kwargs)
        result.raise_for_status()
        return result.json()

    # Factory credentials are confined to loopback in a fresh container.
    post("/auth/login", json={"username": "admin", "password": "admin123"})
    if not upload_id:
        setup = get("/admin/library/setup")
        if not setup["configured"]:
            post("/admin/library/setup", json={"path": "/calibre-library", "create": True})
        require(get("/books")["total"] == 0, "Nonempty test catalog")
        data = book(fixture)
        queued = post("/upload", files={"file": ("recovery.fb2", data)})
        ticket = queued["ids"][0]
        require(re.fullmatch(r"new_1_[0-9_]+recovery\.fb2", ticket), "Unexpected upload ID")
        wait_for_converter()
        source = Path("/cwa-book-ingest") / ticket
        require(source.read_bytes() == data, "Source changed before interruption")
        require(get("/uploads")["items"][0]["state"] == "importing", "Test missed active job")
        print(ticket)
        return

    for _ in range(180):
        rows = get("/uploads")["items"]
        require(
            len(rows) == 1 and rows[0]["id"] == upload_id, "Lost or repeated upload after restart"
        )
        row = rows[0]
        if row["state"] == "done":
            break
        require(
            row["state"] in {"queued", "importing"}, "Unexpected recovery state " + row["state"]
        )
        time.sleep(1)
    else:
        raise SystemExit("Timed out waiting for recovery")

    ident = row["book"]["id"]
    result = client.get(f"http://127.0.0.1:8083/download/{ident}/epub", timeout=20)
    result.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(result.content)) as epub:
        require(epub.testzip() is None, "Damaged EPUB")
        pages = b" ".join(
            epub.read(name) for name in epub.namelist() if name.endswith((".html", ".xhtml"))
        )
        require(
            all(f"CHAPTER{i:04d}END".encode() in pages for i in range(CHAPTERS)),
            "Incomplete EPUB after recovery",
        )
    time.sleep(3)
    catalog = get("/books")
    require(
        catalog["total"] == 1 and catalog["items"][0]["id"] == ident, "Duplicated or missing book"
    )
    require(catalog["items"][0]["title"] == "La ruta del albatros", "Metadata changed")
    check_policy(pdf)
    check_cover(client, post, ident)
    print(
        f"OK one upload, one book, {CHAPTERS} chapters, policy, PDF, JPEG to WebP 170x255, "
        f"EPUB SHA-256 {hashlib.sha256(result.content).hexdigest()}"
    )


def main():
    from tests.docker_dev import docker, running_image

    image = running_image("cwa")
    fixtures = Path(__file__).with_name("fixtures")
    fixture = base64.b64encode((fixtures / "example.fb2").read_bytes()).decode()
    pdf = base64.b64encode((fixtures / "complex.pdf").read_bytes()).decode()
    script = Path(__file__).read_bytes()
    container = docker(
        "create",
        "--network=none",
        "-e",
        "CWA_RECOVERY_PROBE=1",
        "--cpus=1",
        "--memory=2g",
        "--security-opt=no-new-privileges",
        "-e",
        "CWA_WEB_WORKERS=1",
        "-e",
        "CWA_CALIBRE_PLUGIN_UPLOAD=false",
        image,
    )
    require(re.fullmatch(r"[a-f0-9]{64}", container), "Expected fresh container ID")

    def run_probe(ticket):
        return docker(
            "exec",
            "-i",
            container,
            "/lsiopy/bin/python",
            "-",
            "--probe",
            ticket,
            fixture,
            pdf,
            body=script,
            timeout=360,
        )

    try:
        docker("start", container)
        ticket = run_probe("")
        require(re.fullmatch(r"new_1_[0-9_]+recovery\.fb2", ticket), "Failed to catch conversion")
        print("Calibre conversion active, interrupting disposable container", flush=True)
        docker("kill", "--signal=KILL", container)
        require(
            docker("inspect", "--format", "{{.State.ExitCode}}", container) == "137",
            "Expected SIGKILL",
        )
        start = time.monotonic()
        docker("start", container)
        summary = run_probe(ticket)
        require(summary.startswith("OK one upload"), "Missing recovery result")
        print(summary)
        print(f"Recovery verified in {time.monotonic() - start:.1f}s")
    finally:
        docker("rm", "-fv", container)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--probe":
        probe(sys.argv[2], base64.b64decode(sys.argv[3]), base64.b64decode(sys.argv[4]))
    elif len(sys.argv) == 1:
        main()
    else:
        raise SystemExit("Usage: python -m tests.live_recovery")
