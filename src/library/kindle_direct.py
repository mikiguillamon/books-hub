"""Use an existing Send to Kindle session with the pinned client in a bounded process."""

import json
import logging
import re
import select
import socket
import subprocess
import sys
from base64 import urlsafe_b64encode
from threading import Lock
from traceback import walk_tb
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .kindle_inventory import account_id
from .ledger import Problem, require, uid

SESSION_LIMIT = 24 * 1024
SEND_LIMIT = 100_000_000
TARGET_LIMIT = 50
SIGNIN_WINDOW = 600
LOGGER = logging.getLogger(__name__)
SIGNIN_ERRORS = frozenset(
    {
        "kindle_direct_exchange_rejected",
        "kindle_direct_registration_rejected",
        "kindle_direct_amazon_unavailable",
        "kindle_direct_exchange_response",
        "kindle_direct_registration_response",
        "kindle_direct_client_session_invalid",
        "kindle_direct_signin_failed",
    }
)


class KindleDirect:
    def __init__(self, ledger, key="", *, enabled=False, seed=""):
        self.ledger = ledger
        if enabled and re.fullmatch(r"[a-zA-Z0-9]{64}", seed):
            derived = HKDF(
                algorithm=SHA256(), length=32, salt=None, info=b"books-hub/kindle-direct"
            ).derive(seed.encode("ascii"))
            key = urlsafe_b64encode(derived)
        self.enabled = enabled and bool(key)
        self.cipher = Fernet(key) if self.enabled else None
        self.pending = {}
        self.last_signin_error = {}
        self.lock = Lock()

    def begin_signin(self, owner, browser_session):
        require(self.enabled, "kindle_direct_disabled")
        with self.ledger.tx() as db:
            require(account_id(db, owner), "kindle_account_required")
        with self.lock:
            if old := self.pending.pop(owner, None):
                old[1].kill()
                old[1].communicate()
            process = None
            try:
                process = subprocess.Popen(
                    [sys.executable, "-m", "src.library.kindle_direct", "signin"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    env={},
                )
                require(select.select([process.stdout], [], [], 5)[0], "kindle_direct_start_failed")
                url = json.loads(process.stdout.readline(8192))["url"]
                sign_in = urlsplit(url)
                require(
                    sign_in.scheme == "https"
                    and sign_in.netloc in ("www.amazon.com", "www.amazon.es")
                    and not sign_in.fragment,
                    "kindle_direct_start_failed",
                )
                return_to = parse_qs(sign_in.query)["openid.return_to"][0]
                expected_redirect = urlsplit(return_to)
                require(
                    expected_redirect.scheme == "https"
                    and expected_redirect.netloc in ("www.amazon.com", "www.amazon.es"),
                    "kindle_direct_start_failed",
                )
                self.pending[owner] = (browser_session, process, expected_redirect)
                self.last_signin_error.pop(owner, None)
                return url
            except ValueError, TypeError, KeyError, IndexError, OSError, Problem:
                if process is not None:
                    process.kill()
                    process.communicate()
                LOGGER.warning("kindle_direct_start_failed")
                raise Problem("kindle_direct_start_failed") from None

    def finish_signin(self, owner, browser_session, url):
        try:
            self._finish_signin(owner, browser_session, url)
        except Problem as exc:
            self.last_signin_error[owner] = exc.code
            LOGGER.warning("kindle_direct_signin_failed code=%s", exc.code)
            raise
        self.last_signin_error.pop(owner, None)

    def _finish_signin(self, owner, browser_session, url):
        require(self.enabled, "kindle_direct_disabled")
        with self.lock:
            pending = self.pending.get(owner)
            require(pending and pending[0] == browser_session, "kindle_direct_signin_required")
            _, process, expected = pending
            if process.poll() is not None:
                self.pending.pop(owner)
                process.communicate()
                raise Problem("kindle_direct_signin_expired")
            url = url.strip()
            try:
                actual = urlsplit(url)
                codes = parse_qs(actual.query).get("openid.oa2.authorization_code", ())
                require(
                    (actual.scheme, actual.netloc, actual.path)
                    == (expected.scheme, expected.netloc, expected.path)
                    and not actual.fragment
                    and len(codes) == 1
                    and codes[0],
                    "kindle_direct_invalid_redirect",
                )
            except ValueError:
                raise Problem("kindle_direct_invalid_redirect") from None
            self.pending.pop(owner)
        try:
            raw, _ = process.communicate(json.dumps(url) + "\n", timeout=40)
            require(process.returncode == 0, "kindle_direct_worker_failed")
            require(raw.strip(), "kindle_direct_signin_expired")
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise Problem("kindle_direct_amazon_unavailable") from None
        except OSError, subprocess.SubprocessError:
            process.kill()
            process.communicate()
            raise Problem("kindle_direct_worker_failed") from None
        try:
            response = json.loads(raw)
        except ValueError:
            raise Problem("kindle_direct_worker_failed") from None
        require(isinstance(response, dict), "kindle_direct_worker_failed")
        if error := response.get("error"):
            require(
                isinstance(error, str) and error in SIGNIN_ERRORS, "kindle_direct_worker_failed"
            )
            raise Problem(error)
        session = response.get("session")
        require(isinstance(session, str), "kindle_direct_worker_failed")
        self.connect(owner, session.encode())

    def _invoke(self, operation, info, timeout):
        result = subprocess.run(
            [sys.executable, "-m", "src.library.kindle_direct", operation],
            input=json.dumps(info),
            capture_output=True,
            text=True,
            timeout=timeout,
            env={},
            check=True,
        )
        return json.loads(result.stdout)

    def _read(self, owner, db):
        if not self.enabled:
            return None
        account = account_id(db, owner)
        if account is None:
            return None
        row = db.execute(
            "SELECT value FROM bridge_settings WHERE name=?", (f"kindle_direct:{owner}",)
        ).fetchone()
        if row is None:
            return None
        try:
            config = json.loads(self.cipher.decrypt(row["value"]))
        except InvalidToken, ValueError:
            return None
        return config if config["account"] == account else None

    def status(self, owner):
        with self.ledger.tx() as db:
            config = self._read(owner, db)
        if config is not None:
            return {"state": "configured", "max_file_bytes": SEND_LIMIT}
        result = {"state": "needs_session" if self.enabled else "disabled"}
        if self.enabled and (error := self.last_signin_error.get(owner)):
            result["last_signin_error"] = error
        return result

    def connect(self, owner, raw):
        require(self.enabled, "kindle_direct_disabled")
        require(0 < len(raw) <= SESSION_LIMIT, "kindle_direct_invalid_session")
        try:
            session = json.loads(raw)
            require(
                isinstance(session, dict)
                and session.get("version") == 1
                and isinstance(session.get("device_info"), dict),
                "kindle_direct_invalid_session",
            )
        except ValueError:
            raise Problem("kindle_direct_invalid_session") from None
        with self.ledger.tx() as db:
            account = account_id(db, owner)
        require(account, "kindle_account_required")
        try:
            result = self._invoke("check", {"session": session}, 30)
        except ValueError, OSError, subprocess.SubprocessError:
            raise Problem("kindle_direct_session_unavailable") from None
        require(result.get("state") == "available", "kindle_direct_session_unavailable")
        with self.ledger.tx() as db:
            require(account_id(db, owner) == account, "kindle_account_changed")
            value = self.cipher.encrypt(
                json.dumps({"account": account, "revision": uid(), "session": session}).encode()
            ).decode()
            db.execute(
                """INSERT INTO bridge_settings VALUES(?,?)
                ON CONFLICT(name) DO UPDATE SET value=excluded.value""",
                (f"kindle_direct:{owner}", value),
            )

    def disconnect(self, owner):
        with self.lock:
            if pending := self.pending.pop(owner, None):
                pending[1].kill()
                pending[1].communicate()
            self.last_signin_error.pop(owner, None)
        with self.ledger.tx() as db:
            db.execute("DELETE FROM bridge_settings WHERE name=?", (f"kindle_direct:{owner}",))

    def session(self, owner, db):
        config = self._read(owner, db)
        require(config, "kindle_direct_session_required")
        return config["account"], config["revision"], config["session"]

    def deliver(self, session, path, title, author, fmt):
        try:
            return self._invoke(
                "send",
                {
                    "session": session,
                    "path": str(path),
                    "title": title,
                    "author": author,
                    "format": fmt,
                },
                150,
            )
        except ValueError, OSError, subprocess.SubprocessError:
            return {"state": "uncertain"}


def _process(operation, payload):
    from pathlib import Path

    from stkclient import Client

    try:
        client = Client.loads(json.dumps(payload["session"]))
        targets = list(dict.fromkeys(x.device_serial_number for x in client.get_owned_devices()))
        if not 0 < len(targets) <= TARGET_LIMIT or not all(
            isinstance(target, str) and 1 <= len(target) <= 128 for target in targets
        ):
            return {"state": "no_devices"}
    except Exception:
        return {"state": "unavailable"}
    if operation == "check":
        return {"state": "available"}
    path = Path(payload["path"])
    try:
        if not 0 < path.stat().st_size <= SEND_LIMIT:
            return {"state": "too_large"}
        receipt = client.send_file(
            path,
            targets,
            title=payload["title"],
            author=payload["author"],
            format=payload["format"],
        )
    except Exception:
        return {"state": "uncertain"}
    if not isinstance(receipt, str) or not re.fullmatch(r"[a-zA-Z0-9._:-]{1,120}", receipt):
        return {"state": "uncertain"}
    return {"state": "direct_accepted", "reference": receipt}


def _signin_error(exc):
    cause = exc.__cause__ or exc
    stage = next(
        (
            frame.f_code.co_name
            for frame, _ in walk_tb(exc.__traceback__)
            if frame.f_globals.get("__name__") == "stkclient.api"
            and frame.f_code.co_name in ("token_exchange", "register_device_with_token")
        ),
        "",
    )
    if isinstance(cause, HTTPError):
        if cause.code == 429 or cause.code >= 500:
            return "kindle_direct_amazon_unavailable"
        if 400 <= cause.code < 500:
            if stage == "token_exchange":
                return "kindle_direct_exchange_rejected"
            if stage == "register_device_with_token":
                return "kindle_direct_registration_rejected"
    elif isinstance(cause, (URLError, TimeoutError, OSError)):
        return "kindle_direct_amazon_unavailable"
    if stage == "token_exchange":
        return "kindle_direct_exchange_response"
    if stage == "register_device_with_token":
        return "kindle_direct_registration_response"
    if any(
        frame.f_globals.get("__name__") == "stkclient.signer"
        and frame.f_code.co_name == "from_device_info"
        for frame, _ in walk_tb(exc.__traceback__)
    ):
        return "kindle_direct_client_session_invalid"
    return "kindle_direct_signin_failed"


def _signin():
    from stkclient import OAuth2

    flow = OAuth2()
    print(json.dumps({"url": flow.get_signin_url()}), flush=True)
    if select.select([sys.stdin], [], [], SIGNIN_WINDOW)[0]:
        try:
            response = json.loads(sys.stdin.readline(8192))
            socket.setdefaulttimeout(15)
            print(json.dumps({"session": flow.create_client(response).dumps()}))
        except Exception as exc:
            # Only an allowlisted error code travels back. Responses can contain credentials.
            print(json.dumps({"error": _signin_error(exc)}))


if __name__ == "__main__":
    if sys.argv[1] == "signin":
        _signin()
    else:
        print(json.dumps(_process(sys.argv[1], json.load(sys.stdin))))
