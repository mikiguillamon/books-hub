import pytest

from scripts.check_scan import evaluate


@pytest.fixture
def evidence():
    ident = "sha256:" + "1" * 64
    report = {
        "ArtifactType": "container_image",
        "Metadata": {"ImageID": ident, "OS": {"Family": "debian"}},
        "CreatedAt": "2026-12-31T12:00:00Z",
        "Results": [{"Class": "os-pkgs", "Type": "debian"}, {"Type": "python-pkg"}],
    }
    sbom = {
        "bomFormat": "CycloneDX",
        "components": [{"name": "library-magickwand"}],
        "metadata": {
            "component": {"properties": [{"name": "aquasecurity:trivy:ImageID", "value": ident}]}
        },
    }
    return report, sbom


@pytest.mark.parametrize(
    ("severity", "fixed", "blocked"),
    [("CRITICAL", "", True), ("HIGH", "1.2", True), ("HIGH", "", False), ("MEDIUM", "1.2", False)],
)
def test_threshold(evidence, severity, fixed, blocked):
    data, sbom = evidence
    issue = {"Severity": severity, "FixedVersion": fixed, "VulnerabilityID": "fixture"}
    data["Results"][1]["Vulnerabilities"] = [issue]
    result = evaluate(data, sbom, "cwa")
    assert result["counts"] == {severity: 1}
    assert bool(result["blocking"]) == blocked


@pytest.mark.parametrize("missing", ["os", "python", "components", "identity"])
def test_missing_evidence(evidence, missing):
    data, sbom = evidence
    if missing == "os":
        data["Results"].pop(0)
    elif missing == "python":
        data["Results"].pop()
    elif missing == "components":
        sbom["components"].clear()
    else:
        data["Metadata"]["ImageID"] = "sha256:" + "2" * 64
    with pytest.raises(ValueError):
        evaluate(data, sbom, "shelfmark")


@pytest.mark.parametrize(("service", "family"), [("panel-tunnel", "debian"), ("backup", "alpine")])
def test_static_go_binaries_require_a_language_scan(evidence, service, family):
    data, sbom = evidence
    data["Metadata"]["OS"]["Family"] = data["Results"][0]["Type"] = family
    with pytest.raises(ValueError):
        evaluate(data, sbom, service)
    data["Results"][1]["Type"] = "gobinary"
    assert not evaluate(data, sbom, service)["blocking"]


def test_cwa_inventory_matches_security_delta():
    from pathlib import Path

    from scripts.check_scan import check_cwa_packages

    folder = Path(__file__).resolve().parents[1] / "images/cwa"
    pins = [spec for spec in (folder / "security.in").read_text().splitlines() if "==" in spec]
    lock = (folder / "security.txt").read_text().splitlines()
    assert sorted(pins) == sorted(line.split()[0] for line in lock if line and line[0].isalpha())
    packages = [
        {"name": name.replace("-", "_"), "version": version}
        for name, version in (spec.split("==") for spec in pins)
    ]
    source = {"name": "aquasecurity:trivy:SrcName", "value": "imagemagick"}
    packages.append({"name": "library-magickwand", "properties": [source]})
    check_cwa_packages(packages)
    with pytest.raises(ValueError, match="legacy"):
        check_cwa_packages(packages + [{"name": "libxml2"}])
    packages[0]["version"] = "0.0.0"
    with pytest.raises(ValueError, match="security pin"):
        check_cwa_packages(packages)
    source["value"] = "unknown"
    with pytest.raises(ValueError, match="attribution"):
        check_cwa_packages(packages)
