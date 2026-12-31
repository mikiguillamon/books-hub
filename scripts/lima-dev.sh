#!/bin/sh
# Optional scratch engine for macOS. No shared mounts or Docker context switches.
set -eu
cd "$(dirname "$0")/.."
export LIMA_HOME="$PWD/.audit/lima"
export DOCKER_HOST="unix://$LIMA_HOME/lib/sock/docker.sock"
export UV_CACHE_DIR="$PWD/.audit/uv"
unset DOCKER_CONTEXT
case "${1:-start}" in
  start)
    if [ ! -e .env ]; then make init; fi
    grep -Fxq 'COMPOSE_PROJECT_NAME=personal-library-dev' .env
    grep -Fxq "DATA_ROOT=$PWD/.data" .env
    if [ -f "$LIMA_HOME/lib/lima.yaml" ]; then
        limactl start -y lib
    else
        limactl start -y --name=lib --memory=6 --cpus=4 --disk=25 scripts/lima.yaml
        limactl stop lib
        limactl start -y lib
    fi
    test "$(docker info --format '{{.Name}}')" = lima-lib
    for d in state cwa-config ingest library cwa-originals providers/approved providers/pending shelfmark-config; do
        limactl shell --workdir / lib -- sudo install -d -o 1000 -g 1000 -m 700 "$PWD/.data/$d"
    done
    make dev
    ;;
  stop) limactl stop lib ;;
  test) make live ;;
  scan) scripts/scan.sh --lima ;;
  status) docker compose ps ;;
  *) echo 'Usage: scripts/lima-dev.sh [start|stop|test|status|scan]' >&2; exit 2 ;;
esac
