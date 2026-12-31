#!/bin/sh
# Real encrypted restic repository. The Docker executable sees only synthetic state.
set -eu
cd "$(dirname "$0")/.."
umask 077
mkdir -p .audit
work=$(mktemp -d "$PWD/.audit/ops-test.XXXXXXXX")
trap 'python3 -I -c "import shutil,sys;shutil.rmtree(sys.argv[1])" "$work"' EXIT
real_restic=$(command -v restic)
env -i PATH="$work:$PATH" HOME="$work" REAL_RESTIC="$real_restic" DATA_ROOT="$work/data" \
    RESTIC_REPOSITORY="$work/repo" RESTIC_PASSWORD_FILE="$work/key" RESTIC_CACHE_DIR="$work/cache" \
    COMPOSE_PROJECT_NAME=ops-test DISK_LIMIT=100 sh -eu <<'CASES'
export work="$HOME"
cat >"$work/docker" <<'PY'
#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

cmd, *args = sys.argv[1:]
service = args[-1].split("=")[-1]
root = Path(os.environ["DATA_ROOT"])
if cmd == "ps":
    assert "label=com.docker.compose.project=ops-test" in args
    print(service)
elif cmd == "inspect":
    if args[1] == "{{json .Mounts}}":
        mounts = [{"Type": "bind", "Source": str(path)} for path in root.rglob("*")
                  if path.is_dir() and not os.getenv("MISMATCH")]
        print(json.dumps(mounts))
    elif args[1] == "{{.State.Status}}":
        print((root.parent / service).read_text().strip())
    elif args[1] == "{{.State.Health.Status}}":
        print("healthy")
    else:
        raise ValueError(args)
elif cmd in ("stop", "start"):
    (root.parent / service).write_text("exited" if cmd == "stop" else "running")
    with (root.parent / "events").open("a") as log:
        print(cmd, service, file=log)
elif cmd == "exec":
    print(json.dumps(dict(queued=0, failed=0, uncertain=int(os.getenv("UNCERTAIN", 0)),
                          oldest_queued_seconds=0, secret="sensitive-value")))
else:
    raise ValueError(cmd)
PY
cat >"$work/restic" <<'RESTIC'
#!/bin/sh
if [ "$1" = backup ]; then
    for svc in bridge cwa shelfmark; do
        [ "$(cat "$work/$svc")" = exited ] || exit 4
    done
    if [ -n "${FAIL_BACKUP:-}" ]; then
        echo sensitive-value >&2
        exit 3
    fi
fi
exec "$REAL_RESTIC" "$@"
RESTIC
chmod +x "$work/docker" "$work/restic"
# Never fall through to a real Docker executable, even on a noexec checkout.
[ "$(command -v docker)" = "$work/docker" ]
printf 'running' >"$work/cwa"
printf 'running' >"$work/bridge"
printf 'exited' >"$work/shelfmark"
for dir in library ingest state providers cwa-config cwa-originals shelfmark-config; do
    mkdir -p "$DATA_ROOT/$dir"
    printf 'synthetic books %s' "$dir" > "$DATA_ROOT/$dir/fixture"
done
mkdir -p "$DATA_ROOT/providers/pending" "$DATA_ROOT/providers/approved"
python3 -I - <<'PY'
import os, secrets, sqlite3
from pathlib import Path
Path(os.environ["RESTIC_PASSWORD_FILE"]).write_text(secrets.token_hex())
for db in ["library/metadata.db", "state/library.db"]:
    con = sqlite3.connect(Path(os.environ["DATA_ROOT"]) / db)
    with con:
        con.execute("CREATE TABLE books(id INTEGER PRIMARY KEY)")
        con.execute("INSERT INTO books DEFAULT VALUES")
    con.close()
PY
restic init >/dev/null
if MISMATCH=1 scripts/backup.sh 2>"$work/error"; then exit 1; fi
[ ! -f "$work/events" ]
if FAIL_BACKUP=1 scripts/backup.sh 2>"$work/error"; then exit 1; fi
if grep -q sensitive-value "$work/error"; then exit 1; fi
[ "$(cat "$work/events")" = "$(printf 'stop bridge\nstop cwa\nstart cwa\nstart bridge')" ]
[ ! -f "$DATA_ROOT/.library-backup-ok" ]
scripts/backup.sh --retain
scripts/monitor.sh >"$work/out"
if grep -q sensitive-value "$work/out"; then exit 1; fi
if UNCERTAIN=1 scripts/monitor.sh >/dev/null 2>&1; then exit 1; fi
id=$(python3 -I -c 'import json,os;print(json.load(open(os.environ["DATA_ROOT"]+"/.library-backup-ok"))["snapshot"])')
if scripts/restore.sh "$id" "$DATA_ROOT/new" 2>/dev/null; then exit 1; fi
printf 'wrong password' >"$work/wrong"
if RESTIC_PASSWORD_FILE="$work/wrong" scripts/restore.sh "$id" "$work/refused" 2>/dev/null; then exit 1; fi
scripts/restore.sh "$id" "$work/restored" >"$work/report"
grep -q 'catalogs=1 books=1' "$work/report"
if scripts/restore.sh "$id" "$work/restored" 2>/dev/null; then exit 1; fi
for dir in library ingest state providers cwa-config cwa-originals shelfmark-config; do
    diff -r "$DATA_ROOT/$dir" "$work/restored/$dir"
done
# A structurally valid but partial snapshot must fail our application-level digest.
partial=$(cd "$DATA_ROOT" && "$REAL_RESTIC" backup --json library state .library-manifest-v1 |
    tail -1 | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["snapshot_id"])')
if scripts/restore.sh "$partial" "$work/incomplete" 2>/dev/null; then exit 1; fi
printf '{"time":1}' >"$DATA_ROOT/.library-backup-ok"
if scripts/monitor.sh >/dev/null 2>&1; then exit 1; fi
[ "$(cat "$work/shelfmark")" = exited ]
[ "$(wc -l < "$work/events")" -eq 8 ]
echo 'ok: encrypted round-trip, isolated SQLite, restart, redaction, alert and refusal paths'
CASES
