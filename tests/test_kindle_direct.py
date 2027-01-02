import json
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
from cryptography.fernet import Fernet

from src.library.kindle_direct import KindleDirect, _process
from src.library.ledger import Ledger, Problem, job, transition
from src.library.service import Library
from src.mcp.auth import Grant, check_job
from tests.test_library import Reader, advance

SESSION = {"version": 1, "device_info": {"token": "synthetic-session-only"}}


@pytest.fixture
def library(tmp_path, monkeypatch):
    with closing(Ledger(tmp_path)) as ledger:
        mailer = Mock(enabled=False)
        lib = Library(
            ledger,
            {1: Reader(1)},
            {},
            mailer,
            "https://books.example.invalid",
            owner_library_id=1,
            provider_key=Fernet.generate_key().decode(),
            kindle_direct_enabled=True,
        )
        lib.configure(1, "account", {"label": "Synthetic"})
        invoke = Mock(return_value={"state": "available"})
        monkeypatch.setattr(lib.kindle_direct, "_invoke", invoke)
        yield lib, invoke


def test_direct_send_stores_one_job_and_a_private_receipt(library):
    lib, invoke = library
    with pytest.raises(Problem, match="kindle_direct_session_required"):
        lib.send(1, "without-session", 1, delivery_method="direct")
    lib.kindle_direct.connect(1, json.dumps(SESSION).encode())
    with lib.ledger.tx() as db:
        value = db.execute(
            "SELECT value FROM bridge_settings WHERE name='kindle_direct:1'"
        ).fetchone()[0]
        assert "synthetic-session-only" not in value
    assert lib.kindle_direct.status(2)["state"] == "needs_session"

    invoke.return_value = {"state": "direct_accepted", "reference": "synthetic-receipt"}
    first = lib.send(1, "direct-send", 1, delivery_method="direct")
    assert first["job_id"] == lib.send(1, "direct-send", 1, delivery_method="direct")["job_id"]
    advance(lib)
    status = lib.status(1, first["job_id"])
    assert status["state"] == "direct_accepted" and status["delivery_method"] == "direct"
    assert "synthetic-receipt" not in str(status)
    assert Path(invoke.call_args.args[1]["path"]).suffix == ".epub"
    assert invoke.call_args.args[0] == "send" and invoke.call_count == 2
    assert not lib.mailer.send.called

    other = lib.send(1, "same-book-again", 1, delivery_method="direct")
    advance(lib)
    assert lib.status(1, other["job_id"])["duplicate_of"] == first["job_id"]
    assert invoke.call_count == 2


def test_scope_and_changed_session_block_queued_delivery(library):
    lib, invoke = library
    lib.kindle_direct.connect(1, json.dumps(SESSION).encode())
    queued = lib.send(1, "direct-before-reconnect", 2, delivery_method="direct")
    restricted = Grant(1, "reader", "individual", frozenset({"kindle:send"}), devices=frozenset())
    with lib.ledger.tx() as db, pytest.raises(Problem, match="not_found"):
        check_job(lib, restricted, job(db, 1, queued["job_id"]), effect=True)

    lib.kindle_direct.connect(1, json.dumps(SESSION).encode())
    advance(lib)
    assert lib.status(1, queued["job_id"])["error"] == "kindle_direct_session_changed"
    assert invoke.call_count == 2
    lib.kindle_direct.disconnect(1)
    assert lib.kindle_direct.status(1)["state"] == "needs_session"


def test_definitive_preflight_failure_and_ambiguous_submission(library):
    lib, invoke = library
    lib.kindle_direct.connect(1, json.dumps(SESSION).encode())
    invoke.return_value = {"state": "unavailable"}
    first = lib.send(1, "device-list-failed", 1, delivery_method="direct")
    advance(lib)
    assert lib.status(1, first["job_id"])["error"] == "kindle_direct_unavailable"
    invoke.return_value = {"state": "uncertain"}
    second = lib.send(1, "lost-receipt", 1, delivery_method="direct")
    advance(lib)
    assert lib.status(1, second["job_id"])["state"] == "uncertain"
    retry = lib.send(1, "fresh-idempotency-key", 1, delivery_method="direct")
    advance(lib)
    assert lib.status(1, retry["job_id"])["duplicate_of"] == second["job_id"]
    assert invoke.call_count == 3


def test_interrupted_direct_job_stays_uncertain(tmp_path):
    ledger = Ledger(tmp_path)
    lib = Library(
        ledger,
        {1: Reader(1)},
        {},
        Mock(),
        "https://books.example.invalid",
        owner_library_id=1,
        provider_key=Fernet.generate_key().decode(),
        kindle_direct_enabled=True,
    )
    lib.configure(1, "account", {"label": "Synthetic"})
    lib.kindle_direct._invoke = Mock(return_value={"state": "available"})
    lib.kindle_direct.connect(1, json.dumps(SESSION).encode())
    ticket = lib.send(1, "worker-stopped", 1, delivery_method="direct")
    with ledger.tx() as db:
        transition(db, job(db, 1, ticket["job_id"]), "sending")
    ledger.close()
    with closing(Ledger(tmp_path)) as restarted, restarted.tx() as db:
        restarted_job = job(db, 1, ticket["job_id"])
        assert (restarted_job["state"], restarted_job["error"]) == ("uncertain", "interrupted")


def test_stkclient_adapter_submits_once_to_distinct_devices(tmp_path, monkeypatch):
    client = Mock()
    client.get_owned_devices.return_value = [
        SimpleNamespace(device_serial_number=value)
        for value in ("synthetic-a", "synthetic-a", "synthetic-b")
    ]
    client.send_file.return_value = "synthetic-receipt"
    monkeypatch.setattr("stkclient.Client.loads", Mock(return_value=client))
    path = tmp_path / "synthetic.pdf"
    path.write_bytes(b"%PDF-1.4\n%%EOF\n")
    response = _process(
        "send",
        {
            "session": SESSION,
            "path": str(path),
            "title": "Synthetic",
            "author": "Books Hub",
            "format": "pdf",
        },
    )
    assert response == {"state": "direct_accepted", "reference": "synthetic-receipt"}
    client.send_file.assert_called_once_with(
        path, ["synthetic-a", "synthetic-b"], title="Synthetic", author="Books Hub", format="pdf"
    )


def test_signin_binds_browser_and_rejects_non_amazon_redirect(library):
    lib, invoke = library
    sign_in = urlsplit(lib.kindle_direct.begin_signin(1, "same-browser"))
    assert sign_in.scheme == "https"
    assert sign_in.netloc in ("www.amazon.es", "www.amazon.com")
    try:
        with pytest.raises(Problem, match="kindle_direct_signin_required"):
            lib.kindle_direct.finish_signin(1, "other-browser", "https://example.invalid/")
        with pytest.raises(Problem, match="kindle_direct_invalid_redirect"):
            lib.kindle_direct.finish_signin(1, "same-browser", "https://example.invalid/")
        assert not invoke.called
    finally:
        lib.kindle_direct.disconnect(1)


def test_generated_seed_enables_direct_without_a_provider_key(library, monkeypatch):
    lib, _ = library
    seed = "SyntheticSeed9AB" * 4
    assert len(seed) == 64
    direct = KindleDirect(lib.ledger, enabled=True, seed=seed)
    monkeypatch.setattr(direct, "_invoke", Mock(return_value={"state": "available"}))
    direct.connect(1, json.dumps(SESSION).encode())
    restarted = KindleDirect(lib.ledger, enabled=True, seed=seed)
    assert restarted.status(1)["state"] == "configured"
    assert (
        KindleDirect(lib.ledger, enabled=True, seed="Z" * 64).status(1)["state"] == "needs_session"
    )
