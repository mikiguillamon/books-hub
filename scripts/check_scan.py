"""Fail closed on incomplete evidence, critical findings or actionable highs."""

import collections
import json
import re
import sys
from pathlib import Path

SERVICES = ("bridge", "edge", "cwa", "shelfmark", "mcp-relay", "panel-tunnel", "backup")
FIELDS = ("Severity", "PkgName", "VulnerabilityID", "InstalledVersion", "FixedVersion")


def check_cwa_packages(components):
    """Verify the installed delta, including Debian's source attribution."""
    packages = {re.sub(r"[-_.]+", "-", c["name"].lower()): c for c in components}
    if "libxml2" in packages or "pydrive2" in packages:
        raise ValueError("Unexpected legacy CWA dependency")
    wand = packages["library-magickwand"]
    if not any(
        p["name"] == "aquasecurity:trivy:SrcName" and p["value"] == "imagemagick"
        for p in wand["properties"]
    ):
        raise ValueError("Missing ImageMagick source attribution")
    pins = Path(__file__).resolve().parents[1] / "images/cwa/security.in"
    for spec in pins.read_text().splitlines():
        if not spec or spec.startswith("#"):
            continue
        name, version = spec.split("==")
        if packages[name]["version"] != version:
            raise ValueError(f"{name}: security pin differs from SBOM")


def evaluate(data, sbom, service):
    metadata = data["Metadata"]
    image = metadata["ImageID"]
    results = data["Results"]
    family = metadata["OS"]["Family"]
    if (
        data["ArtifactType"] != "container_image"
        or not re.fullmatch("sha256:[0-9a-f]{64}", image)
        or family != ("debian" if service in {"cwa", "shelfmark", "panel-tunnel"} else "alpine")
        or not any(r.get("Class") == "os-pkgs" and r.get("Type") == family for r in results)
        or (
            service in {"cwa", "shelfmark", "bridge"}
            and not any(r.get("Type") == "python-pkg" for r in results)
        )
        or (
            service in {"backup", "panel-tunnel"}
            and not any(r.get("Type") == "gobinary" for r in results)
        )
    ):
        raise ValueError(f"{service}: missing OS or language scan")
    if (
        sbom["bomFormat"] != "CycloneDX"
        or not sbom["components"]
        or {"name": "aquasecurity:trivy:ImageID", "value": image}
        not in sbom["metadata"]["component"]["properties"]
    ):
        raise ValueError(f"{service}: empty or mismatched SBOM")
    issues = [v for result in results for v in result.get("Vulnerabilities", [])]
    blocking = [
        {k: v.get(k) for k in FIELDS}
        for v in issues
        if v["Severity"] == "CRITICAL" or (v["Severity"] == "HIGH" and v.get("FixedVersion"))
    ]
    return {
        "image_id": image,
        "scanned_at": data["CreatedAt"],
        "counts": dict(collections.Counter(v["Severity"] for v in issues)),
        "high_ids": sorted({v["VulnerabilityID"] for v in issues if v["Severity"] == "HIGH"}),
        "blocking": blocking,
    }


def check(directory):
    images = {}
    platforms, versions = set(), set()
    for service in SERVICES:
        data = json.loads((directory / f"{service}.vuln.json").read_text())
        sbom = json.loads((directory / f"{service}.cdx.json").read_text())
        config = data["Metadata"]["ImageConfig"]
        platforms.add(config["os"] + "/" + config["architecture"])
        versions.add(data["Trivy"]["Version"])
        record = images[service] = evaluate(data, sbom, service)
        if service == "cwa":
            check_cwa_packages(sbom["components"])
        print(service, record["counts"], "blocking", len(record["blocking"]))
    if len(platforms) != 1 or len(versions) != 1:
        raise ValueError("Mixed platforms or scanner versions")
    summary = {
        "scanner": "trivy " + versions.pop(),
        "platform": platforms.pop(),
        "images": images,
    }
    (directory / "scan-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return any(record["blocking"] for record in images.values())


if __name__ == "__main__":
    sys.exit(check(Path(sys.argv[1])))
