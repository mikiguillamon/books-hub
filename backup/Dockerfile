FROM golang:1.27.5-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS build
ENV CGO_ENABLED=0 GOTOOLCHAIN=local GOSUMDB=sum.golang.org GOPROXY=https://proxy.golang.org
WORKDIR /src
# Stable restic v0.20.0 plus the patched Go toolchain and x/net dependency set.
RUN go mod download -json github.com/restic/restic@v0.20.0 > /tmp/release.json \
    && grep -F '"Sum": "h1:/we4oKsRB6mK5+0dfyjTFEWIYBIXvV1bvuR4dVPXN5w="' /tmp/release.json \
    && grep -F '"GoModSum": "h1:gHW8cCQls7HSmR/fbz+iBgayZQaGs9Csq6Cyzj/NpnU="' /tmp/release.json \
    && cp -R /go/pkg/mod/github.com/restic/restic@v0.20.0/. . \
    && chmod u+w go.mod go.sum
RUN <<'END'
set -eu
go mod edit -require=golang.org/x/net@v0.64.0 -require=golang.org/x/crypto@v0.60.0 -require=golang.org/x/sys@v0.50.0 -require=golang.org/x/term@v0.48.0 -require=golang.org/x/text@v0.44.0
cat >>go.sum <<'SUMS'
golang.org/x/net v0.64.0 h1:53ifrhEzp+ONK30skBCpjs0ucZyn/eIpWUhqQQjrFNM=
golang.org/x/net v0.64.0/go.mod h1:gOcQcV4PHo2QhD63hJ2d6hB5KrznRWNqYXmFsfIVSWc=
golang.org/x/crypto v0.60.0 h1:ZZMKc4TJTB73XU6H3cfAlI5bOWTnn47DUwAop52Vv/I=
golang.org/x/crypto v0.60.0/go.mod h1:NhOHI5RBk/SM9yMD4GtHS6kNo+dnvAWYDXffMinM6+U=
golang.org/x/sys v0.50.0 h1:dkKZEFTEKaLr1sjhs0WiKqoi8Jj5nHbS3Njmx1UoMJs=
golang.org/x/sys v0.50.0/go.mod h1:hNLxWAXmnKAxqDtdwIYC4bM9oQPEecfsnNMuSxOs3og=
golang.org/x/term v0.48.0 h1:G6UU1eiSB8nl3DzeUGt7Mg+2SctI8tPS6Z5/mBt6cOk=
golang.org/x/term v0.48.0/go.mod h1:BRDLHCZr2SUjIeBHHpRyQeC9xzSAVbzY2rvKgafnHf4=
golang.org/x/text v0.44.0 h1:YItdp/mQNGnsmrgpcdA5yQ3bnRxCfo/Tj/iByGW9GGo=
golang.org/x/text v0.44.0/go.mod h1:S4FR1waQ9LbjQTls97SyRjDaUUVkaM+cXwwuG/G+MwY=
SUMS
go build -p 2 -mod=readonly -trimpath -ldflags "-s -w -X main.version=0.20.0" -o /restic ./cmd/restic
go mod verify
END

FROM python:3.14-alpine@sha256:9d944bbbe74e157fd2489f44c5217fdf29c5edde90a11f1a99626570ae0ce193
WORKDIR /app
COPY --from=build /restic /usr/local/bin/restic
COPY --from=build /src/LICENSE /usr/local/share/licenses/restic/LICENSE
RUN apk add --no-cache --upgrade 'busybox>=1.38.0-r13' 'busybox-binsh>=1.38.0-r13' 'ssl_client>=1.38.0-r13' 'sqlite-libs>=3.54.1-r2' \
    && python -m pip uninstall -y pip \
    && python -c "import shutil,ensurepip,pathlib; shutil.rmtree(pathlib.Path(ensurepip.__file__).parent)" \
    && restic version
COPY backup.py /app/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 GOMAXPROCS=2 GOMEMLIMIT=200MiB
CMD ["python", "-c", "import signal; signal.pause()"]
