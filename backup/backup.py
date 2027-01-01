"""Read-only live backup. Only isolated SQLite snapshots are staged, always in tmpfs."""

import fcntl
import hashlib
import io
import json
import os
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

FOLDERS = (
    "cwa-config",
    "cwa-originals",
    "ingest",
    "library",
    "providers",
    "shelfmark-config",
    "state",
)
MANIFEST = ".library-manifest-v1"
TAG = "personal-library-online-v1"
MAGIC = b"SQLite format 3\x00"
DATA, VAULT = Path("/data"), Path("/vault")


class BackupError(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise BackupError(reason)


def is_sqlite(path):
    with path.open("rb") as src:
        return src.read(16) == MAGIC


def sidecar(path):
    """Reserve sidecar names only for actual SQLite databases."""
    if path.name.endswith(("-shm", "-wal", "-journal")):
        base = path.with_name(path.name.rsplit("-", 1)[0]) if path.name.rsplit("-", 1)[0] else None
        if base and base.is_file() and not base.is_symlink() and is_sqlite(base):
            return path.name.rsplit("-", 1)[1]
    return None


def files(root):
    # Reject symlinks, device files, FIFOs and unreadable trees. Path.rglob suppresses errors.
    entries = {}

    def visit(path):
        st = path.lstat()
        require(stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode), "unsupported file")
        if stat.S_ISDIR(st.st_mode) or sidecar(path) != "shm":
            entries[path] = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        if stat.S_ISDIR(st.st_mode):
            for child in path.iterdir():
                visit(child)

    for folder in FOLDERS:
        base = root / folder
        require(base.is_dir(), "missing data directory")
        visit(base)
    return entries


def snapshot(source, target):
    # SQLite cannot create sidecars on our read-only mount. An inactive WAL-mode
    # DB may be opened immutable only when it has no WAL. Check for changes below.
    wal = Path(str(source) + "-wal")
    require(not Path(str(source) + "-journal").exists(), "journal active")
    uri = source.as_uri() + ("?mode=ro" if wal.exists() else "?mode=ro&immutable=1")
    with closing(sqlite3.connect(uri, uri=True)) as live, closing(sqlite3.connect(target)) as clean:
        live.execute("PRAGMA trusted_schema=OFF")
        live.backup(clean, pages=128)
        clean.execute("PRAGMA journal_mode=DELETE")


def update(digest, name, checksum):
    # Match scripts/ops.py's manifest after extraction.
    digest.update(json.dumps([name, checksum]).encode())


def prefix_digest(src, size):
    digest = hashlib.sha256()
    while size:
        block = src.read(min(size, 1024 * 1024))
        require(block, "file truncated")
        digest.update(block)
        size -= len(block)
    return digest.hexdigest()


def archive(root, output):
    before = files(root)
    logs = {}
    captured_wals = set()
    with tempfile.TemporaryDirectory() as work, tarfile.open(fileobj=output, mode="w|") as tar:
        manifest = hashlib.sha256()
        for path in sorted(before):
            name = str(path.relative_to(root))
            info = tar.gettarinfo(str(path), arcname=name)
            if info.isdir():
                tar.addfile(info)
                continue
            require(info.isreg(), "unexpected file type")
            if sidecar(path):
                continue
            is_db = is_sqlite(path)
            if is_db:
                target = Path(work) / "snapshot.db"
                wal = Path(str(path) + "-wal")
                config_wal = name.startswith("cwa-config/") and wal in before
                if config_wal:
                    prior = wal.lstat()
                    require(
                        stat.S_ISREG(prior.st_mode) and prior.st_ino == before[wal][0],
                        "configuration WAL replaced",
                    )
                snapshot(path, target)
                if config_wal:
                    current = wal.lstat()
                    require(
                        (prior.st_ino, prior.st_size, prior.st_mtime_ns, prior.st_ctime_ns)
                        == (
                            current.st_ino,
                            current.st_size,
                            current.st_mtime_ns,
                            current.st_ctime_ns,
                        ),
                        "configuration changed during snapshot",
                    )
                    captured_wals.add(wal)
            else:
                target = path
            with target.open("rb") as src:
                info.size = os.fstat(src.fileno()).st_size if is_db else before[path][1]
                checksum = prefix_digest(src, info.size)
                if (
                    not is_db
                    and name.startswith(("cwa-config/", "shelfmark-config/"))
                    and name.endswith(".log")
                ):
                    logs[path] = checksum
                update(manifest, name, checksum)
                src.seek(0)
                tar.addfile(info, src)
            if is_db:
                target.unlink()
        # Health probes may append log records. Only a strictly appended suffix is
        # tolerated. Rewrites, truncations and rotations invalidate the capture.
        after = files(root)
        # A configuration DB is captured as a standalone SQLite snapshot. Later
        # transactions in its existing WAL are outside that point in time.
        # Keep checking replacement, removal, checkpoints and all catalog/ledger files.
        for wal in captured_wals:
            if wal in after and before[wal][0] == after[wal][0]:
                after[wal] = before[wal]
        for path, checksum in logs.items():
            inode, size, *_ = before[path]
            if path in after and after[path][0] == inode and after[path][1] > size:
                with path.open("rb") as src:
                    require(prefix_digest(src, size) == checksum, "log rewritten")
                after[path] = before[path]
        require(before == after, "data changed during backup")
        marker = tarfile.TarInfo(MANIFEST)
        marker.size = 64
        tar.addfile(marker, io.BytesIO(manifest.hexdigest().encode()))


def verify(stream):
    digest = hashlib.sha256()
    marker = None
    catalog = ledger = False
    with tempfile.TemporaryDirectory() as work, tarfile.open(fileobj=stream, mode="r|") as tar:
        for item in tar:
            require(marker is None, "unexpected trailing entry")
            if item.isdir():
                continue
            require(item.isreg(), "unexpected member")
            src = tar.extractfile(item)
            if item.name == MANIFEST:
                require(item.size == 64, "invalid manifest")
                marker = src.read()
                continue
            header = src.read(16)
            checksum = hashlib.sha256(header)
            if header == MAGIC:
                # Restore one database at a time to a fixed private file. Never
                # interpret paths from the archive as filesystem destinations.
                db = Path(work) / "restored.db"
                with db.open("xb") as out:
                    out.write(header)
                    shutil.copyfileobj(src, out)
                with db.open("rb") as restored:
                    checksum = hashlib.file_digest(restored, "sha256")
                with closing(sqlite3.connect(db.as_uri() + "?immutable=1", uri=True)) as conn:
                    conn.execute("PRAGMA trusted_schema=OFF")
                    require(
                        conn.execute("PRAGMA quick_check").fetchall() == [("ok",)], "SQLite damaged"
                    )
                    if item.name == "state/library.db":
                        conn.execute("SELECT 1 FROM jobs LIMIT 1")
                        ledger = True
                    if item.name.startswith("library/") and item.name.endswith("/metadata.db"):
                        conn.execute("SELECT 1 FROM books LIMIT 1")
                        catalog = True
                db.unlink()
            else:
                while block := src.read(1024 * 1024):
                    checksum.update(block)
            update(digest, item.name, checksum.hexdigest())
    require(catalog and ledger and marker == digest.hexdigest().encode(), "incomplete snapshot")
    # Consume final tar padding before checking restic's return code.
    while stream.read(65536):
        pass


def restic(env, *args):
    return subprocess.run(
        ["restic", "--no-cache", *args],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=7200,
    ).stdout


def verify_snapshot(env, revision):
    require(re.fullmatch("[0-9a-f]{64}", revision), "expected full snapshot id")
    restic(env, "check")
    with subprocess.Popen(
        ["restic", "--no-cache", "dump", revision, "/library.tar"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    ) as reader:
        verify(reader.stdout)
        require(reader.wait(timeout=60) == 0, "restic dump failed")


def replicate(env, revision):
    repository, user, key, region = (
        os.getenv("BACKUP_S3_" + k, "") for k in ("REPOSITORY", "KEY_ID", "ACCESS_KEY", "REGION")
    )
    if not any((repository, user, key, region)):
        return False
    parsed = urlsplit(repository.removeprefix("s3:"))
    require(
        repository.startswith("s3:https://")
        and parsed.hostname
        and not parsed.username
        and not parsed.password
        and not parsed.query
        and not parsed.fragment
        and re.fullmatch(r"/[A-Za-z0-9.-]+/[A-Za-z0-9_./-]+", parsed.path)
        and not {"..", "."}.intersection(parsed.path.split("/"))
        and user
        and key,
        "invalid S3 settings",
    )
    remote = dict(
        env,
        RESTIC_REPOSITORY=repository,
        AWS_ACCESS_KEY_ID=user,
        AWS_SECRET_ACCESS_KEY=key,
        RESTIC_FROM_REPOSITORY=env["RESTIC_REPOSITORY"],
        RESTIC_FROM_PASSWORD=env["RESTIC_PASSWORD"],
    )
    if region:
        remote["AWS_DEFAULT_REGION"] = region
    # Use only a pre-initialized repository. No bucket creation or pruning.
    restic(remote, "copy", revision)
    restic(remote, "check")
    return True


def backup(root, vault):
    password = os.environ["RESTIC_PASSWORD"]
    require(len(password) >= 32, "invalid passphrase")
    repo = vault / "repository"
    require(not repo.is_symlink(), "invalid repository")
    env = {
        k: os.environ[k] for k in ("PATH", "TMPDIR", "GOMEMLIMIT", "GOMAXPROCS") if k in os.environ
    }
    env.update(RESTIC_PASSWORD=password, RESTIC_REPOSITORY=str(repo))
    usage = shutil.disk_usage(vault)
    size = sum(meta[1] for meta in files(root).values())
    require(usage.free > size + max(256 * 1024**2, usage.total // 10), "insufficient disk headroom")
    if not repo.exists():
        require(not any(vault.iterdir()), "expected dedicated empty backup directory")
        restic(env, "init")
    # Restic commits only if the archive process exits successfully. Its output
    # goes straight to the encrypted repository, never a plaintext staging file.
    report = restic(
        env,
        "backup",
        "--json",
        "--host",
        "library",
        "--tag",
        TAG,
        "--stdin-filename",
        "library.tar",
        "--stdin-from-command",
        "--",
        sys.executable,
        __file__,
        "_archive",
        str(root),
    )
    revision = json.loads(report.splitlines()[-1])["snapshot_id"]
    verify_snapshot(env, revision)
    copied = replicate(env, revision)
    stamp = vault / ".backup-ok"
    with tempfile.NamedTemporaryFile(dir=vault, delete=False) as tmp:
        tmp.write(
            json.dumps({"snapshot": revision, "time": int(time.time()), "remote": copied}).encode()
        )
    os.replace(tmp.name, stamp)
    print(f"verified snapshot={revision} remote={copied}")


def main():
    os.umask(0o077)
    if sys.argv[1:2] == ["_archive"]:
        require(not sys.stdout.isatty(), "use restic")
        archive(Path(sys.argv[2]), sys.stdout.buffer)
        return
    root = Path(os.environ["DATA_ROOT"])
    vault = Path(os.getenv("BACKUP_ROOT", str(VAULT)))
    require(
        root.is_absolute()
        and vault.is_absolute()
        and ".." not in root.parts + vault.parts
        and not root.is_relative_to(vault)
        and not vault.is_relative_to(root),
        "separate paths required",
    )
    require(
        os.statvfs(DATA).f_flag & os.ST_RDONLY
        and not os.statvfs(VAULT).f_flag & os.ST_RDONLY
        and not DATA.samefile(VAULT)
        and os.access(VAULT, os.W_OK),
        "check mounts",
    )
    if sys.argv[1:] == ["health"]:
        stamp = VAULT / ".backup-ok"
        last = stamp.stat().st_mtime if stamp.exists() else Path("/proc/1").stat().st_mtime
        require(time.time() - last < 26 * 3600, "backup overdue")
        return
    require(len(sys.argv) == 1, "unknown command")
    lock = os.open(VAULT, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        backup(DATA, VAULT)
    finally:
        os.close(lock)


if __name__ == "__main__":
    try:
        signal.alarm(7200)
        main()
    except BackupError as exc:
        sys.exit(f"backup failed: {exc}")
    except Exception as exc:
        sys.exit(f"backup failed: {type(exc).__name__}")
