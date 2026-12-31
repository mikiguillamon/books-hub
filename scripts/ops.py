"""Host-side operations. Never mount the Docker socket or backup keys into the stack."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# Only top-level bind mounts under the dedicated data root are eligible.
MOUNTS = {
    "shelfmark": ("shelfmark-config", "providers/pending"),
    "bridge": ("state", "providers/approved"),
    "cwa": ("library", "ingest", "cwa-config", "cwa-originals"),
}
FOLDERS = tuple(sorted({name.split("/")[0] for paths in MOUNTS.values() for name in paths}))
OP_ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, sqlite3.Error)
TAG = "personal-library-v1"
MANIFEST = ".library-manifest-v1"
STAMP = ".library-backup-ok"


class OpsError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise OpsError(message)


def command(*args, cwd=None, timeout=30):
    # Neither file names, Docker output, credentials nor repository URLs reach cron logs.
    try:
        return subprocess.run(
            args,
            cwd=cwd,
            timeout=timeout,
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise OpsError(f"{args[0]} {args[1]} failed") from error


def restic(*args, cwd=None):
    return command("restic", *args, cwd=cwd, timeout=int(os.getenv("BACKUP_TIMEOUT", "7200")))


def repo_check(root):
    key = Path(os.environ["RESTIC_PASSWORD_FILE"])
    repo = os.environ["RESTIC_REPOSITORY"]
    require(
        key.is_absolute() and key.is_file() and not key.resolve().is_relative_to(root),
        "Use an absolute password file outside the dataset",
    )
    require(key.stat().st_mode & 0o077 == 0, "Restic key permissions must be private")
    require(not os.getenv("RESTIC_PASSWORD"), "Use only RESTIC_PASSWORD_FILE")
    require(
        repo.startswith(("s3:", "sftp:", "rest:https://", "b2:", "azure:", "gs:"))
        or (Path(repo).is_absolute() and not Path(repo).resolve().is_relative_to(root)),
        "Use a separate restic repository",
    )


def inspect(container, template):
    return command("docker", "inspect", "--format", template, container)


def containers(root, *, include_edge=False):
    project = os.environ["COMPOSE_PROJECT_NAME"]
    require(re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project), "Invalid project")
    selected = {}
    services = {**MOUNTS, "edge": ()} if include_edge else MOUNTS
    for service, folders in services.items():
        ids = command(
            "docker",
            "ps",
            "-aq",
            "--no-trunc",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--filter",
            f"label=com.docker.compose.service={service}",
        ).splitlines()
        require(len(ids) == 1, f"Expected exactly one {service}")
        mounts = json.loads(inspect(ids[0], "{{json .Mounts}}"))
        paths = {Path(m["Source"]) for m in mounts if m["Type"] == "bind"}
        for path in (root / name for name in folders):
            require(
                path in paths and path.is_dir() and path.resolve() == path,
                f"Unexpected {service} bind mount",
            )
        selected[service] = ids[0]
    return selected


def inventory(root):
    """Fingerprint path + bytes, including WAL files, without opening live SQLite databases."""
    digest = hashlib.sha256()
    for folder in FOLDERS:
        base = root / folder
        require(base.is_dir() and not base.is_symlink(), "Missing directory")
        for path in sorted(base.rglob("*")):
            mode = path.lstat().st_mode
            if stat.S_ISREG(mode):
                with path.open("rb") as stream:
                    checksum = hashlib.file_digest(stream, "sha256").hexdigest()
            elif stat.S_ISLNK(mode):
                checksum = "link:" + os.readlink(path)
            else:
                continue
            digest.update(json.dumps([str(path.relative_to(root)), checksum]).encode())
    return digest.hexdigest()


def write_private(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as handle:
        handle.write(value)
    os.replace(handle.name, path)


def backup(root, retain):
    repo_check(root)
    restic("cat", "config")
    selected = containers(root)
    running = []
    for container in selected.values():
        status = inspect(container, "{{.State.Status}}")
        require(status in ("running", "exited"), "Wait for stable containers")
        if status == "running":
            running.append(container)
    stopped = []
    try:
        for container in running:
            stopped.append(container)
            command("docker", "stop", "-t", "90", container, timeout=110)
        for container in selected.values():
            require(inspect(container, "{{.State.Status}}") == "exited", "Writer still online")
        # RPO starts when writes stop, even if the transfer or prune takes hours.
        cutoff = int(time.time())
        require((root / "state/library.db").is_file(), "Missing ledger")
        require(any((root / "library").rglob("metadata.db")), "Missing Calibre catalogue")
        write_private(root / MANIFEST, inventory(root))
        report = restic("backup", "--json", "--tag", TAG, *FOLDERS, MANIFEST, cwd=root)
        snapshot = json.loads(report.splitlines()[-1])["snapshot_id"]
        require(re.fullmatch(r"[0-9a-f]{64}", snapshot), "Missing restic snapshot")
    finally:
        errors = []
        for container in reversed(stopped):
            try:
                command("docker", "start", container, timeout=90)
            except OpsError as error:
                errors.append(error)
        if errors:
            raise OpsError("Restart failed, inspect the stack immediately")
    if retain:
        restic(
            "forget",
            "--tag",
            TAG,
            "--keep-daily",
            "7",
            "--keep-weekly",
            "4",
            "--keep-monthly",
            "3",
            "--prune",
        )
    restic("check")
    write_private(root / STAMP, json.dumps({"snapshot": snapshot, "time": cutoff}))
    print(f"backup verified snapshot={snapshot}")


def verify_sqlite(root, path):
    # Isolate side effects of SQLite recovery (WAL/SHM) from the restored originals.
    with tempfile.TemporaryDirectory(dir=root) as work:
        copy = Path(work) / "copy.db"
        for suffix in ("", "-wal", "-journal"):
            src = Path(str(path) + suffix)
            require(not src.is_symlink(), "Invalid database link")
            if src.is_file():
                shutil.copyfile(src, str(copy) + suffix)
        require(copy.is_file(), "Missing database")
        conn = sqlite3.connect(copy)
        try:
            conn.execute("PRAGMA trusted_schema = OFF")
            require(conn.execute("PRAGMA quick_check").fetchall() == [("ok",)], "SQLite damaged")
            if path.name == "metadata.db":
                return conn.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        finally:
            conn.close()


def restore(snapshot, target):
    require(re.fullmatch(r"[0-9a-f]{8,64}", snapshot), "Use an explicit snapshot ID")
    require(
        target.is_absolute() and not target.exists() and target.resolve() == target,
        "Use a new absolute destination without symbolic links",
    )
    repo_check(target)
    live = Path(os.environ["DATA_ROOT"])
    require(
        live.is_absolute() and not target.is_relative_to(live.resolve()),
        "Keep restores outside DATA_ROOT",
    )
    target.mkdir(mode=0o700)
    restic("restore", snapshot, "--target", str(target), "--verify")
    manifest = target / MANIFEST
    require(
        not manifest.is_symlink() and manifest.read_text() == inventory(target),
        "Incomplete or incompatible snapshot",
    )
    verify_sqlite(target, target / "state/library.db")
    catalogs = list((target / "library").rglob("metadata.db"))
    require(catalogs, "Missing Calibre catalogue")
    books = sum(verify_sqlite(target, path) for path in catalogs)
    print(f"offline restore verified catalogs={len(catalogs)} books={books}")


def monitor(root):
    selected = containers(root, include_edge=True)
    for service, container in selected.items():
        require(inspect(container, "{{.State.Health.Status}}") == "healthy", f"{service} unhealthy")
    metrics = json.loads(
        command(
            "docker",
            "exec",
            selected["bridge"],
            "python",
            "-c",
            "import urllib.request as u;print(u.urlopen('http://127.0.0.1:8000/metrics',timeout=5).read().decode())",
        )
    )
    summary = {}
    for key in ("queued", "failed", "uncertain", "oldest_queued_seconds"):
        value = metrics[key]
        require(type(value) in (int, float) and 0 <= value < float("inf"), "Invalid metric")
        summary[key] = value
    disks = [shutil.disk_usage(root / folder) for folder in FOLDERS]
    summary["disk_percent"] = max(round(100 * d.used / d.total, 2) for d in disks)
    stamp = root / STAMP
    require(stamp.is_file() and not stamp.is_symlink(), "No successful backup")
    summary["backup_age_seconds"] = int(time.time()) - json.loads(stamp.read_text())["time"]
    print(json.dumps(summary))
    require(summary["disk_percent"] < int(os.getenv("DISK_LIMIT", "80")), "Disk threshold")
    require(0 <= summary["backup_age_seconds"] <= 86400, "Stale backup")
    require(not (summary["uncertain"] or summary["failed"]), "Review failed or uncertain jobs")
    require(
        summary["oldest_queued_seconds"] <= int(os.getenv("QUEUE_LIMIT", "1800")), "Queue delayed"
    )


def interrupted(*_):
    raise OpsError("Interrupted")


def main():
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("backup").add_argument("--retain", action="store_true")
    commands.add_parser("monitor")
    recovery = commands.add_parser("restore")
    recovery.add_argument("snapshot")
    recovery.add_argument("target", type=Path)
    args = parser.parse_args()
    if args.action == "restore":
        restore(args.snapshot, args.target)
        return
    root = Path(os.environ["DATA_ROOT"])
    require(
        root.is_absolute() and root.resolve() == root and root != Path("/"), "Invalid DATA_ROOT"
    )
    lock = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "backup":
            backup(root, args.retain)
        else:
            monitor(root)
    finally:
        os.close(lock)


if __name__ == "__main__":
    try:
        main()
    except OpsError as error:
        sys.exit(f"ops: {error}")
    except OP_ERRORS:
        sys.exit("ops: verify environment, lock, storage, health and data integrity")
