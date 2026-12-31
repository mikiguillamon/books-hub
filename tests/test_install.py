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
                env={"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], **settings()},
            )
        )["services"]

    regular = compose("compose.yaml")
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
