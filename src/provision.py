"""One-shot setup for a fresh, isolated installation. No administrator in the bridge."""

import os
import re
from contextlib import closing

import httpx
from pydantic import TypeAdapter

from .app import Identity
from .library.cwa import CWA

URL = "http://cwa:8083"


def check(ok, reason):
    if not ok:
        raise SystemExit(reason)


def credentials(env):
    (reader,) = TypeAdapter(list[Identity]).validate_json(env["LIBRARY_USERS"])
    admin = env["INITIAL_CWA_PASSWORD"]
    shelf = env["INITIAL_SHELF_PASSWORD"]
    key = env["SHELFMARK_API_KEY"]
    values = [admin, shelf, key, reader.password, reader.panel, reader.read]
    if reader.write:
        values.append(reader.write)
    check(
        len(set(values)) == len(values) and min(map(len, values)) >= 32, "Use independent secrets"
    )
    check(
        re.fullmatch("[a-z][a-z0-9_]{2,30}", reader.name)
        and reader.name not in {"guest", "admin"}
        and reader.cwa_id == 3
        and not reader.providers
        and not reader.provider_admin
        and not reader.shared_delivery,
        "Expected one private reader",
    )
    return reader, admin, shelf, key


def api(client, method, path, **kwargs):
    with client._session():
        return client._json(method, path, **kwargs)


def configure_conversion(admin):
    """Apply via CWA only. Retain the source on the same book after conversion."""
    path = "/cwa/settings"
    settings = api(admin, "GET", path)["settings"]
    inputs = {"pdf", "cbz", "fb2", "docx", "mobi"}
    changes = {
        "auto_convert": True,
        "auto_convert_target_format": "epub",
        "auto_convert_ignored_formats": sorted(
            set(settings["auto_convert_ignored_formats"]) - inputs
        ),
        "auto_convert_retained_formats": sorted(
            set(settings["auto_convert_retained_formats"]) | {"epub", "pdf", "cbz"}
        ),
    }
    if any(settings[k] != v for k, v in changes.items()):
        settings = api(admin, "PATCH", path, json=changes)["settings"]
    check(
        settings["auto_convert"]
        and settings["auto_convert_target_format"] == "epub"
        and not inputs.intersection(settings["auto_convert_ignored_formats"])
        and {"pdf", "cbz"} <= set(settings["auto_convert_retained_formats"]),
        "Conversion settings not applied",
    )


def install():
    reader, password, shelf_password, key = credentials(os.environ)
    with (
        httpx.Client(
            base_url="http://shelfmark:8084/api/",
            headers={"X-Api-Key": key},
            timeout=10,
            trust_env=False,
        ) as shelf,
        closing(CWA(URL, "admin", "admin123", expected_user_id=1)) as factory,
    ):
        check(shelf.get("admin/users").raise_for_status().json() == [], "Shelfmark already in use")
        setup = api(factory, "GET", "/admin/library/setup")
        # CWA may have finished creating its database at container startup.
        if not setup["configured"]:
            check(
                setup["suggested"] == "/calibre-library" and not setup["suggested_has_library"],
                "Unexpected catalog",
            )
            api(
                factory,
                "POST",
                "/admin/library/setup",
                json={"path": "/calibre-library", "create": True},
            )
            setup = api(factory, "GET", "/admin/library/setup")
        check(
            setup["configured"] and setup["previous"].rstrip("/") == "/calibre-library",
            "Wrong library",
        )
        check(
            api(factory, "GET", "/admin/users")["total"] == 1 and factory.search("")["total"] == 0,
            "Unexpected CWA data",
        )
        api(factory, "PATCH", "/admin/users/1", json={"password": password})
        shelf.post(
            "admin/users",
            json={"role": "admin", "username": "admin", "password": shelf_password},
        ).raise_for_status()
        check(
            len(shelf.get("admin/users").raise_for_status().json()) == 1, "Shelfmark setup failed"
        )
    with closing(CWA(URL, "admin", password, expected_user_id=1)) as admin:
        configure_conversion(admin)
        account = api(
            admin,
            "POST",
            "/admin/users",
            json={
                "name": reader.name,
                "email": reader.name + "@example.org",
                "password": reader.password,
                "roles": {
                    "admin": False,
                    "edit": False,
                    "delete_books": False,
                    "edit_shelfs": False,
                    "upload": False,
                    "download": True,
                    "viewer": True,
                },
            },
        )
        check(account["id"] == reader.cwa_id and not account["role"]["admin"], "Unexpected reader")
        config = api(
            admin,
            "PATCH",
            "/admin/libraries/settings",
            json={"personal": True, "loose_to_all": False},
        )
        check(config["personal"] and not config["loose_to_all"], "Unsafe catalog settings")
    with closing(CWA(URL, reader.name, reader.password, expected_user_id=reader.cwa_id)) as client:
        profile = api(client, "GET", "/auth/me/profile")["profile"]
        check(
            not profile["auto_send_enabled"] and not profile["kindle_mail"], "Unexpected delivery"
        )
        api(client, "PATCH", "/libraries/own", json={"is_private": True})
        check(
            any(lib["kind"] == "own" and lib["is_private"] for lib in client.libraries()),
            "Missing private library",
        )
    print("Private library initialized")


if __name__ == "__main__":
    try:
        install()
    except Exception as exc:
        raise SystemExit("Provisioning failed: " + type(exc).__name__) from None
