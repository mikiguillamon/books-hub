"""Model the GitHub CLI locally. No token, checkout writes or live API calls."""

import os
import subprocess

import pytest


@pytest.mark.parametrize(
    ("event", "ref", "head", "prior", "target", "expected"),
    [
        ("push", "main", "new", "", "staging", "POST"),
        ("push", "main", "new", "old", "production", "PATCH"),
        ("push", "main", "new", "new", "production", "unchanged"),
        ("push", "main", "newer", "old", "production", "reject"),
        ("push", "topic", "new", "old", "staging", "reject"),
        ("pull_request", "main", "new", "old", "production", "reject"),
        ("push", "main", "new", "old", "unknown", "reject"),
    ],
)
def test_promotion(tmp_path, event, ref, head, prior, target, expected):
    gh = tmp_path / "gh"
    gh.write_text("""#!/bin/sh
set -eu
case "$*" in
    *commits/main*) echo "$HEAD_SHA" ;;
    *matching-refs/heads/deploy/"$TARGET"*) cat "$STATE" ;;
    *git/ref/heads/deploy/"$TARGET"*) cat "$STATE" ;;
    "api -X POST "*ref=refs/heads/deploy/"$TARGET"*sha=new*) echo POST > "$CALL"; echo new > "$STATE" ;;
    "api -X PATCH "*git/refs/heads/deploy/"$TARGET"*sha=new*"force=false"*)
        echo PATCH > "$CALL"; echo new > "$STATE" ;;
    *) exit 2 ;;
esac
""")
    gh.chmod(0o700)
    state, call = tmp_path / "state", tmp_path / "call"
    state.write_text(prior)
    result = subprocess.run(
        ["scripts/promote.sh", target],
        env={
            "PATH": f"{tmp_path}:{os.defpath}",
            "STATE": str(state),
            "CALL": str(call),
            "HEAD_SHA": head,
            "TARGET": target,
            "GITHUB_EVENT_NAME": event,
            "GITHUB_REF": "refs/heads/" + ref,
            "GITHUB_REPOSITORY": "example/library",
            "GITHUB_SHA": "new",
        },
    )
    assert (result.returncode != 0) == (expected == "reject")
    if expected in ("POST", "PATCH"):
        assert call.read_text().strip() == expected
    else:
        assert not call.exists()


def test_deployment_defaults():
    import json

    compose = json.loads(
        subprocess.check_output(
            ["docker", "compose", "--env-file", ".env.example", "config", "--format", "json"],
            env={
                "PATH": os.environ["PATH"],
                "HOME": os.environ["HOME"],
                "PANEL_URL": "https://panel.example.org",
                "LIBRARY_USERS": "[]",
                "SHELFMARK_API_KEY": "fixture",
            },
        )
    )
    services = compose["services"]
    assert all(not service.get("ports") for service in services.values())
    for name in ("catalog", "sources"):
        assert compose["networks"][name]["internal"] is True
    assert set(services["cwa"]["networks"]) == {"catalog"}
    assert set(services["shelfmark"]["networks"]) == {"sources"}
    for service in services.values():
        assert service["cap_drop"] == ["ALL"]
        assert not service.get("privileged")
        assert "no-new-privileges:true" in service["security_opt"]
    assert set(services["cwa"]["cap_add"]) == {
        "CHOWN",
        "DAC_OVERRIDE",
        "FOWNER",
        "KILL",
        "SETGID",
        "SETUID",
    }
