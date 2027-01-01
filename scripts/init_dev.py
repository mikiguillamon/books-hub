"""Generate disposable identities. Never provision production users here."""

import json
import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet


def secret():
    return secrets.token_urlsafe(36)


def main():
    base = Path(".data").resolve()
    users = [
        dict(
            name=f"reader{i}",
            cwa_id=i + 2,
            password=secret() + "aB2!",
            panel=secret(),
            read=secret(),
            write=secret(),
            providers=True,
            provider_admin=i == 1,
        )
        for i in (1, 2)
    ]
    settings = {
        "COMPOSE_PROJECT_NAME": "personal-library-dev",
        "CWA_DEV_PASSWORD": secret() + "aB2!",
        "LIBRARY_USERS": "'" + json.dumps(users, separators=(",", ":")) + "'",
        "DATA_ROOT": str(base),
        "PANEL_URL": "http://127.0.0.1:18080",
        "SHELFMARK_API_KEY": secret(),
        "PROVIDER_KEY": Fernet.generate_key().decode(),
        "APPROVED_FOLDER": "true",
        "DELIVERY_ENABLED": "false",
    }
    os.umask(0o077)
    with Path(".env").open("x") as f:
        for key, value in settings.items():
            f.write(f"{key}={value}\n")
    for d in (
        "cwa-config",
        "ingest",
        "library",
        "cwa-originals",
        "state",
        "providers/approved",
        "providers/pending",
        "shelfmark-config",
    ):
        path = base / d
        path.mkdir(parents=True, exist_ok=True)
        if os.getuid() == 0:
            os.chown(path, 1000, 1000)
    print("Configuración local creada. Credenciales solo en .env")


if __name__ == "__main__":
    main()
