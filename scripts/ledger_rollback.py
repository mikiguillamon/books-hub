"""Generate a private compatible copy from an offline v2 ledger. Never overwrite."""

import argparse
import fcntl
import os
import sqlite3
from contextlib import closing
from pathlib import Path


def compatible_copy(state: Path, destination: Path):
    with (state / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(
            sqlite3.connect((state / "library.db").resolve().as_uri() + "?mode=ro", uri=True)
        ) as src:
            if src.execute("PRAGMA user_version").fetchone()[0] != 2 or src.execute(
                "PRAGMA integrity_check"
            ).fetchall() != [("ok",)]:
                raise ValueError("Se necesita un ledger v2 íntegro.")
            if src.execute("""SELECT 1 FROM jobs WHERE state NOT IN
                    ('cancelled','ready','failed','review','reconciled','smtp_accepted','quarantined')
                    LIMIT 1""").fetchone():
                raise ValueError("Hay trabajos en curso o sin conciliar.")
            fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
            with closing(sqlite3.connect(destination)) as dst:
                src.backup(dst)
                # Retain additive tables, but a future upgrade needs fresh opt-in.
                dst.executescript("""BEGIN IMMEDIATE;
                    DELETE FROM offers;
                    UPDATE wishes SET state='paused',notice=NULL WHERE state!='ordered';
                    UPDATE providers SET config=json_set(config,'$.enabled',json('false'));
                    PRAGMA user_version=1;
                    COMMIT;""")
                if (
                    dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                    or dst.execute("PRAGMA foreign_key_check").fetchall()
                ):
                    raise ValueError("No utilices la copia. Falló la comprobación.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    compatible_copy(args.state, args.destination)
    print("Copia compatible verificada. El original sigue intacto.")
