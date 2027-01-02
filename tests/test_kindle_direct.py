import json
import re
from contextlib import closing
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

import pytest
from cryptography.fernet import Fernet
from starlette.testclient import TestClient
from stkclient import OAuth2, api

from src.app import Identity, build
from src.library.kindle_direct import KindleDirect, _process, _signin_error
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


RETURN_TO = "https://www.amazon.com/gp/sendtokindle"
CALLBACK = (
    RETURN_TO
    + "?openid.assoc_handle=amzn_device_na&openid.mode=id_res"
    + "&openid.oa2.authorization_code=synthetic-return"
)


def test_finish_accepts_the_return_url_and_custodies_a_successful_session(library):
    lib, invoke = library
    process = Mock(returncode=0)
    process.poll.return_value = None
    process.communicate.return_value = (json.dumps({"session": json.dumps(SESSION)}), None)
    lib.kindle_direct.pending[1] = ("same-browser", process, urlsplit(RETURN_TO))
    lib.kindle_direct.finish_signin(1, "same-browser", " " + CALLBACK + " ")
    process.communicate.assert_called_once_with(json.dumps(CALLBACK) + "\n", timeout=40)
    assert lib.kindle_direct.status(1)["state"] == "configured"
    assert 1 not in lib.kindle_direct.pending
    invoke.assert_called_once_with("check", {"session": SESSION}, 30)


def test_finish_reports_expired_process_without_submitting_the_code(library):
    lib, invoke = library
    process = Mock(returncode=0)
    process.poll.return_value = 0
    lib.kindle_direct.pending[1] = ("same-browser", process, urlsplit(RETURN_TO))
    with pytest.raises(Problem, match="kindle_direct_signin_expired"):
        lib.kindle_direct.finish_signin(1, "same-browser", CALLBACK)
    process.communicate.assert_called_once_with()
    assert not invoke.called and 1 not in lib.kindle_direct.pending
    status = lib.kindle_direct.status(1)
    assert status["last_signin_error"] == "kindle_direct_signin_expired"
    assert "synthetic-return" not in repr(status)


def test_panel_renders_amazon_link_after_authenticated_post(library, monkeypatch):
    lib, _ = library
    panel = "https://books.example.invalid"
    identity = Identity(
        name="reader", cwa_id=1, password="synthetic", panel="p" * 32, read="r" * 32
    )
    app = build(lib, [identity], ["books.example.invalid"], run_worker=False)
    link = "https://www.amazon.com/ap/signin?synthetic=1&test=2"
    begin = Mock(return_value=link)
    monkeypatch.setattr(lib.kindle_direct, "begin_signin", begin)
    with TestClient(app, base_url=panel, headers={"Origin": panel}) as client:
        page = client.post("/control", data={"action": "login", "key": identity.panel})
        csrf = re.search(r'name="csrf" value="([a-f0-9]+)"', page.text)[1]
        data = {"action": "kindle_direct_begin", "csrf": csrf}
        assert link.split("?")[0] not in page.text
        denied = client.post("/control", data=data | {"csrf": "wrong"})
        assert denied.status_code == 400
        begin.assert_not_called()
        result = client.post("/control", data=data, follow_redirects=False)
        assert result.status_code == 200 and "location" not in result.headers
        assert result.headers["cache-control"] == "no-store"
        assert "form-action 'self'" in result.headers["content-security-policy"]
        assert '<details id="kindle" open' in result.text
        assert (
            'href="https://www.amazon.com/ap/signin?synthetic=1&amp;test=2" '
            'target="_blank" rel="noopener noreferrer"'
        ) in result.text
        assert 'name="redirect" type="password"' in result.text
        begin.assert_called_once_with(1, csrf)
        assert "www.amazon.com/ap/signin" not in client.get("/control").text


@pytest.mark.parametrize(
    ("responses", "code"),
    [
        ([b'{"error":"synthetic private detail"}'], "kindle_direct_exchange_response"),
        (
            [b'{"access_token":"synthetic-token"}', b"<response><error /> </response>"],
            "kindle_direct_registration_response",
        ),
    ],
)
def test_signin_sdk_incomplete_success_response_identifies_stage(monkeypatch, responses, code):
    monkeypatch.setattr(
        "stkclient.api.urllib.request.urlopen",
        Mock(side_effect=[BytesIO(response) for response in responses]),
    )
    with pytest.raises((KeyError, TypeError)) as raised:
        OAuth2().create_client(CALLBACK)
    assert _signin_error(raised.value) == code


def test_worker_failure_does_not_log_its_output(library, caplog):
    lib, invoke = library
    process = Mock(returncode=1)
    process.poll.return_value = None
    process.communicate.return_value = ("synthetic-private-output", None)
    lib.kindle_direct.pending[1] = ("same-browser", process, urlsplit(RETURN_TO))
    with pytest.raises(Problem, match="kindle_direct_worker_failed"):
        lib.kindle_direct.finish_signin(1, "same-browser", CALLBACK)
    assert not invoke.called
    assert "kindle_direct_worker_failed" in caplog.text
    assert "synthetic-private-output" not in caplog.text
    assert "synthetic-return" not in caplog.text


@pytest.mark.parametrize(
    ("operation", "status", "code"),
    [
        ("token_exchange", 400, "kindle_direct_exchange_rejected"),
        ("register_device_with_token", 403, "kindle_direct_registration_rejected"),
        ("token_exchange", 503, "kindle_direct_amazon_unavailable"),
        ("token_exchange", None, "kindle_direct_amazon_unavailable"),
    ],
)
def test_signin_sdk_failures_are_distinguished_without_the_response(
    monkeypatch, operation, status, code
):
    def reject(request):
        if status is None:
            raise URLError("synthetic network response with private detail")
        raise HTTPError(
            request.full_url, status, "synthetic private detail", {}, BytesIO(b"private")
        )

    monkeypatch.setattr("stkclient.api.urllib.request.urlopen", reject)
    arguments = ("synthetic", "synthetic") if operation == "token_exchange" else ("synthetic",)
    with pytest.raises((api.APIError, URLError)) as raised:
        getattr(api, operation)(*arguments)
    assert _signin_error(raised.value) == code
