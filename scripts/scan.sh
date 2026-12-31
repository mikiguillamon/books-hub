#!/bin/sh
# Export the running stack and the three private images. Never mount the Docker socket.
set -eu
cd "$(dirname "$0")/.."
scanner='aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36'
umask 077
mkdir -p .audit/reports
engine() { "$@"; }
user="$(id -u):$(id -g)"
case "${1:-}" in
    --lima)
        test "$LIMA_HOME" = "$PWD/.audit/lima"
        test "$DOCKER_HOST" = "unix://$LIMA_HOME/lib/sock/docker.sock"
        test "$(docker info --format '{{.Name}}')" = lima-lib
        engine() { limactl shell --workdir / lib -- sudo -n "$@"; }
        user=0:0
        ;;
    '') ;;
    *) echo "Use scripts/scan.sh or scripts/lima-dev.sh scan" >&2; exit 2 ;;
esac
# The VM does not share directories with macOS. Keep the tar and cache on
# the engine side. Only JSON reports travel back to the checkout.
root="$PWD/.audit/scanning"
engine mkdir -p "$root/cache"
work=$(engine mktemp -d "$root/export.XXXXXXXX")
cleanup() {
    engine rm -f "$work/image.tar"
    engine rmdir "$work"
}
trap cleanup EXIT
scan_image() {
    docker run --rm --user "$user" -v "$work:/input:ro" -v "$root/cache:/cache" \
      "$scanner" image --no-progress --cache-dir /cache --input /input/image.tar "$@"
}
for service in bridge edge cwa shelfmark mcp-relay panel-tunnel backup; do
    case "$service" in
        mcp-relay) image=$(docker build -q --target mcp-read edge) ;;
        backup) image=$(docker build -q backup) ;;
        panel-tunnel)
            # Extract the pinned runtime reference without resolving any private variables.
            ref=$(docker compose --env-file /dev/null -f compose.operations.yaml config \
                --no-interpolate --no-normalize --no-path-resolution --format json |
                python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["panel-tunnel"]["image"])')
            echo "$ref" | grep -Eq '^cloudflare/cloudflared:[0-9.]+@sha256:[0-9a-f]{64}$'
            docker pull -q "$ref" >/dev/null
            image=$(docker image inspect -f '{{.Id}}' "$ref")
            ;;
        *)
            container=$(docker compose ps -q "$service")
            image=$(docker inspect -f '{{.Image}}' "$container")
            ;;
    esac
    engine docker save -o "$work/image.tar" "$image"
    scan_image --format cyclonedx > ".audit/reports/$service.cdx.json"
    scan_image --scanners vuln --format json > ".audit/reports/$service.vuln.json"
done
python3 scripts/check_scan.py .audit/reports
