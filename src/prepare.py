"""Own only empty Docker-created mount points. Never recurse into existing data."""

import os
from pathlib import Path


def prepare(root, mounts):
    paths = [root / name for name in ("config", "state", "approved", "pending")]
    for path in paths + [root / name for name in ("cwa", "library", "ingest", "originals")]:
        info = path.lstat()
        if (
            path.is_symlink()
            or str(path) not in mounts
            or (info.st_uid, info.st_gid) != (0, 0)
            or any(path.iterdir())
        ):
            raise SystemExit("Expected new empty volumes")
    for path in paths:
        path.chmod(0o700)
        os.chown(path, 1000, 1000, follow_symlinks=False)


if __name__ == "__main__":
    prepare(
        Path("/init"),
        {line.split()[4] for line in Path("/proc/self/mountinfo").read_text().splitlines()},
    )
