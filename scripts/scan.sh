#!/bin/sh
# Export the exact running images. Never give the scanner a Docker socket.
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
for service in bridge edge cwa shelfmark; do
    container=$(docker compose ps -q "$service")
    image=$(docker inspect -f '{{.Image}}' "$container")
    engine docker save -o "$work/image.tar" "$image"
    scan_image --format cyclonedx > ".audit/reports/$service.cdx.json"
    scan_image --scanners vuln --format json > ".audit/reports/$service.vuln.json"
done
python3 scripts/check_scan.py .audit/reports
