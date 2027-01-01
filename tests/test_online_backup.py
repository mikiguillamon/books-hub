"""Private online captures over synthetic inputs only."""

import io
import json
import os
import secrets
import shutil
import sqlite3
import tarfile
from contextlib import closing

import pytest

from backup import backup as online
from scripts import ops


@pytest.fixture
def data(tmp_path):
    root = tmp_path / "source"
    for folder in online.FOLDERS:
        (root / folder).mkdir(parents=True)
    (root / "cwa-originals" / "doc.epub").write_bytes(b"synthetic")
    (root / "cwa-config" / "app.log").write_bytes(b"start")
    for database, table in [("library/metadata.db", "books"), ("state/library.db", "jobs")]:
        with closing(sqlite3.connect(root / database)) as db:
            db.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY)")
    return root


def capture(data):
    stream = io.BytesIO()
    online.archive(data, stream)
    stream.seek(0)
    return stream


def test_wal_restore_and_legacy_manifest(data, tmp_path):
    for suffix in ("-wal", "-shm", "-journal"):
        (data / "ingest" / ("ordinary" + suffix)).write_bytes(b"keep")
    (data / "ingest" / "ordinary").write_bytes(b"not a database")
    with closing(sqlite3.connect(data / "library/metadata.db")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("INSERT INTO books VALUES(1)")
        db.commit()
        assert (data / "library/metadata.db-wal").stat().st_size
        before = online.files(data)
        stream = capture(data)
        assert before == online.files(data)
        online.verify(stream)
        dest = tmp_path / "restored"
        stream.seek(0)
        with tarfile.open(fileobj=stream) as tar:
            tar.extractall(dest, filter="data")
        assert not list((dest / "library").glob("metadata.db-*"))
        for suffix in ("-wal", "-shm", "-journal"):
            assert (dest / "ingest" / ("ordinary" + suffix)).read_bytes() == b"keep"
        assert ops.inventory(dest) == (dest / ops.MANIFEST).read_text()
        assert ops.verify_sqlite(dest, dest / "library/metadata.db") == 1


def test_change_detection_and_log_growth(data, monkeypatch):
    original = online.files
    target = data / "cwa-config/app.log"
    calls = 0

    def append(root):
        nonlocal calls
        calls += 1
        if calls % 2 == 0:
            with target.open("ab") as stream:
                stream.write(b"more records")
        return original(root)

    monkeypatch.setattr(online, "files", append)
    stream = capture(data)
    online.verify(stream)
    stream.seek(0)
    with tarfile.open(fileobj=stream) as tar:
        assert tar.extractfile("cwa-config/app.log").read() == b"start"
    target = data / "cwa-originals/doc.epub"
    with pytest.raises(online.BackupError, match="data changed"):
        capture(data)


def test_refuse_links_and_corrupt_archives(data):
    stream = capture(data)
    corrupted = stream.getvalue().replace(b"synthetic", b"SYNTHETIC")
    with pytest.raises(online.BackupError):
        online.verify(io.BytesIO(corrupted))
    (data / "library" / "loop").symlink_to(data)
    with pytest.raises(online.BackupError):
        capture(data)


def test_refuse_unknown_repo_and_incomplete_s3(data, tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "other").touch()
    monkeypatch.setenv("RESTIC_PASSWORD", secrets.token_hex())
    with pytest.raises(online.BackupError, match="dedicated"):
        online.backup(data, vault)
    monkeypatch.setenv("BACKUP_S3_REPOSITORY", "s3:http://example.org/bucket/books")
    with pytest.raises(online.BackupError, match="invalid S3"):
        online.replicate({}, "x")


@pytest.mark.skipif(not shutil.which("restic"), reason="requires restic")
def test_online_encrypted_recovery(data, tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("BACKUP_S3_"):
            monkeypatch.delenv(key)
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("RESTIC_PASSWORD", secrets.token_hex())
    online.backup(data, vault)
    before = json.loads((vault / ".backup-ok").read_text())
    assert len(before["snapshot"]) == 64 and not before["remote"]
    assert {p.name for p in vault.iterdir()} == {"repository", ".backup-ok"}
    monkeypatch.setenv("RESTIC_PASSWORD", secrets.token_hex())
    with pytest.raises(online.subprocess.CalledProcessError):
        online.backup(data, vault)
    assert json.loads((vault / ".backup-ok").read_text()) == before


@pytest.mark.parametrize(
    "folder,during",
    [("cwa-config", False), ("cwa-config", True), ("state", False), ("library", False)],
)
def test_configuration_snapshot_boundary(data, monkeypatch, folder, during):
    path = data / folder / "probe.db"
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE sample(id INTEGER)")
        writer.commit()
        snapshot = online.snapshot
        files = online.files

        def change():
            writer.execute("INSERT INTO sample VALUES(42)")
            writer.commit()

        def copy(source, target):
            snapshot(source, target)
            if during and source == path:
                change()

        calls = 0

        def inspect(root):
            nonlocal calls
            calls += 1
            if calls == 2 and not during:
                change()
            return files(root)

        monkeypatch.setattr(online, "snapshot", copy)
        monkeypatch.setattr(online, "files", inspect)
        if folder == "cwa-config" and not during:
            stream = capture(data)
            online.verify(stream)
            stream.seek(0)
            with (
                tarfile.open(fileobj=stream) as tar,
                closing(sqlite3.connect(":memory:")) as restored,
            ):
                restored.deserialize(tar.extractfile("cwa-config/probe.db").read())
                assert restored.execute("SELECT COUNT(*) FROM sample").fetchone() == (0,)
        else:
            with pytest.raises(online.BackupError, match="changed during"):
                capture(data)


def test_federated_ledger_snapshot_requires_separate_key(tmp_path):
    from cryptography.fernet import Fernet

    from src.library.ledger import Ledger
    from src.providers import ProviderError
    from src.providers.registry import Config, Registry

    root = tmp_path / "federated"
    for folder in online.FOLDERS:
        (root / folder).mkdir(parents=True)
    with closing(sqlite3.connect(root / "library/metadata.db")) as db:
        db.execute("CREATE TABLE books(id INTEGER PRIMARY KEY)")
    key = Fernet.generate_key()
    config = Config(
        name="backupdemo",
        kind="json",
        auth="bearer",
        endpoint="https://catalog.example.invalid/books",
    )
    secret = "demo-" + secrets.token_hex()
    with closing(Ledger(root / "state")) as ledger:
        revision = Registry(ledger, key).save(1, config, {}, secret)
        with ledger.tx() as db:
            db.execute("INSERT INTO preferences VALUES(1,'ca,es')")
            db.execute("INSERT INTO wishes VALUES('demo',1,'{}',0,'paused',NULL,NULL)")
        stream = capture(root)
        assert secret.encode() not in stream.getvalue() and key not in stream.getvalue()
        online.verify(stream)
    dest = tmp_path / "recovered"
    stream.seek(0)
    with tarfile.open(fileobj=stream) as tar:
        tar.extractall(dest, filter="data")
    with closing(Ledger(dest / "state")) as copy:
        assert Registry(copy, key).check_revision(config, revision) == secret
        with pytest.raises(ProviderError, match="credential_required"):
            Registry(copy, Fernet.generate_key()).check_revision(config, revision)
        with copy.tx() as db:
            assert (
                db.execute("SELECT languages FROM preferences WHERE owner=1").fetchone()[0]
                == "ca,es"
            )
            assert db.execute("SELECT state FROM wishes WHERE owner=1").fetchone()[0] == "paused"
