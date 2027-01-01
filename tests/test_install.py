import json
import os
import secrets
import subprocess

import pytest

from src.prepare import prepare
from src.provision import credentials


def settings():
    reader = dict(
        name="lector",
        password=secrets.token_hex(),
        panel=secrets.token_hex(),
        read=secrets.token_hex(),
        cwa_id=3,
    )
    return {
        "LIBRARY_USERS": json.dumps([reader]),
        "INITIAL_CWA_PASSWORD": secrets.token_hex(),
        "INITIAL_SHELF_PASSWORD": secrets.token_hex(),
        "SHELFMARK_API_KEY": secrets.token_hex(),
    }


def test_installer_credentials():
    env = settings()
    assert credentials(env)[0].name == "lector"
    with pytest.raises(SystemExit):
        credentials(dict(env, INITIAL_CWA_PASSWORD=env["SHELFMARK_API_KEY"]))
    (reader,) = json.loads(env["LIBRARY_USERS"])
    for update in ({"providers": True}, {"name": "admin"}, {"cwa_id": 1}, {"password": "short"}):
        with pytest.raises(SystemExit):
            credentials(dict(env, LIBRARY_USERS=json.dumps([reader | update])))


def test_prepare_refuses_incomplete_or_existing_storage(tmp_path, monkeypatch):
    paths = [
        tmp_path / name
        for name in (
            "config",
            "state",
            "approved",
            "pending",
            "cwa",
            "library",
            "ingest",
            "originals",
        )
    ]
    for path in paths:
        path.mkdir()
    changed = []
    monkeypatch.setattr(os, "chown", lambda *args, **kwargs: changed.append(args))
    with pytest.raises(SystemExit):
        prepare(tmp_path, set())
    (paths[-1] / "saved").touch()
    with pytest.raises(SystemExit):
        prepare(tmp_path, set(map(str, paths)))
    assert not changed


def test_first_boot_is_separate_and_private():
    synthetic = settings()

    def compose(file):
        return json.loads(
            subprocess.check_output(
                [
                    "docker",
                    "compose",
                    "--env-file",
                    ".env.example",
                    "-f",
                    file,
                    "config",
                    "--format",
                    "json",
                ],
                env={
                    "PATH": os.environ["PATH"],
                    "HOME": os.environ["HOME"],
                    "LIBRARY_ROUTE": "books-test",
                    "LIBRARY_DOMAIN": "books.example.org",
                    "LIBRARY_MCP_DOMAIN": "mcp-books.example.org",
                    "BACKUP_PASSPHRASE": "synthetic" * 5,
                    "PANEL_TUNNEL_TOKEN": "synthetic-token",
                    **synthetic,
                },
            )
        )["services"]

    regular = compose("compose.yaml")
    public = compose("compose.coolify.yaml")
    panel = compose("compose.panel.yaml")
    assert set(panel) - set(public) == {"panel-tunnel"}
    assert "books-mcp-read" not in panel
    operations = compose("compose.operations.yaml")
    https = compose("compose.https.yaml")
    migrating = compose("compose.operations-https.yaml")
    backup = compose("compose.backup.yaml")
    assert set(backup) == {"backup"}
    assert set(operations) - set(public) == {"panel-tunnel", "books-mcp-read"}
    assert set(https) == set(public)
    assert set(migrating) == set(operations)
    for service in operations.keys() - {"edge"}:
        assert migrating[service] == operations[service]
    for service in public.keys() - {"edge"}:
        assert https[service] == public[service]
    assert not migrating["edge"].get("ports")
    assert migrating["edge"]["networks"] == operations["edge"]["networks"]
    new_labels = https["edge"]["labels"]
    assert new_labels["traefik.http.routers.books-test-mcp.rule"] == "Host(`mcp-books.example.org`)"
    assert new_labels["traefik.http.routers.books-test-mcp.tls"] == "true"
    assert new_labels["traefik.http.services.books-test-mcp.loadbalancer.server.port"] == "8081"
    for service, config in (operations | backup).items():
        assert not config.get("ports") and not config.get("env_file")
        assert ("proxy" in config["networks"]) == (service == "edge")
        assert "intelligence" not in config["networks"]
        assert ("TUNNEL_TOKEN" in config.get("environment", {})) == (service == "panel-tunnel")
        assert ("RESTIC_PASSWORD" in config.get("environment", {})) == (service == "backup")
    assert set(backup["backup"]["networks"]) == {"recovery"}
    relay = operations["books-mcp-read"]
    assert set(relay["networks"]) == {"panel"}
    assert not relay.get("environment") and not relay.get("volumes")
    assert set(operations["panel-tunnel"]["networks"]) == {"panel", "tunnel-egress"}
    assert backup["backup"]["volumes"][0]["read_only"]
    assert set(public) == set(regular)
    assert set(public["edge"]["networks"]) == {"proxy", "catalog", "ingress"}
    labels = public["edge"]["labels"]
    assert labels["traefik.http.routers.books-test.rule"] == "Host(`books.example.org`)"
    assert labels["traefik.http.routers.books-test.tls"] == "true"
    assert labels["traefik.http.services.books-test.loadbalancer.server.port"] == "8080"
    for service in ("bridge", "cwa", "shelfmark"):
        assert public[service] == regular[service]
    assert all(
        not service.get("ports") and not service.get("env_file") for service in public.values()
    )
    first = compose("compose.install.yaml")
    assert set(first) - set(regular) == {"prepare", "provision"}
    assert not any(s.get("ports") for s in first.values())
    assert first["prepare"]["network_mode"] == "none"
    assert first["prepare"]["cap_add"] == ["CHOWN"]
    assert not first["prepare"].get("environment")
    assert not first["provision"].get("volumes")
    assert set(first["provision"]["networks"]) == {"catalog", "sources"}
    assert first["edge"]["depends_on"]["provision"]["condition"] == "service_completed_successfully"
    for service in regular:
        for definition in (regular, first):
            assert not any(
                k.startswith("INITIAL_") for k in definition[service].get("environment", {})
            )


@pytest.mark.parametrize(
    ("file", "count"),
    [
        ("compose.install.yaml", 16),
        ("compose.coolify.yaml", 8),
        ("compose.operations.yaml", 8),
        ("compose.https.yaml", 8),
        ("compose.operations-https.yaml", 8),
        ("compose.panel.yaml", 8),
        ("compose.backup.yaml", 2),
    ],
)
def test_coolify_expansion_preserves_bind_mounts(file, count):
    # Same options as Coolify ComposeIncludeFlattener, before runtime env resolution.
    raw = subprocess.check_output(
        [
            "docker",
            "compose",
            "--env-file",
            os.devnull,
            "-f",
            file,
            "config",
            "--no-interpolate",
            "--no-path-resolution",
            "--no-normalize",
            "--format",
            "json",
        ],
        env={"PATH": os.environ["PATH"], "HOME": os.environ["HOME"]},
    )
    mounts = [v for s in json.loads(raw)["services"].values() for v in s.get("volumes", [])]
    assert len(mounts) == count
    if file == "compose.backup.yaml":
        by_target = {v["target"]: v for v in mounts}
        assert by_target["/vault"]["type"] == "volume"
        assert by_target["/vault"]["source"] == "vault"
        assert by_target["/data"]["source"] == "${DATA_ROOT}"
        assert by_target["/data"]["read_only"]
        assert not by_target["/data"]["bind"].get("create_host_path", False)
    else:
        assert all(v["type"] == "bind" and v["source"].startswith("${DATA_ROOT}/") for v in mounts)


def test_missing_storage_root_fails_before_container_creation():
    result = subprocess.run(
        ["docker", "compose", "--env-file", os.devnull, "config", "-q"],
        env={
            "PATH": os.environ["PATH"],
            "HOME": os.environ["HOME"],
            "PANEL_URL": "https://panel.example.org",
            **settings(),
        },
        capture_output=True,
    )
    assert result.returncode != 0 and b"DATA_ROOT" in result.stderr
