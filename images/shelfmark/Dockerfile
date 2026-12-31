FROM ghcr.io/calibrain/shelfmark-lite:1.9.1@sha256:3c48526d7db3e028130854b0d77fb16102e64afd873a90ce308c0319312c0701
USER root
RUN set -eu; export DEBIAN_FRONTEND=noninteractive; \
    apt-get update -o APT::Update::Error-Mode=any; \
    apt-get install -y --no-install-recommends --only-upgrade passwd login.defs; \
    for pkg in passwd login.defs; do \
      dpkg --compare-versions "$(dpkg-query -W "$pkg" | cut -f2)" ge '1:4.17.5-0+deb13u1'; \
    done; \
    rm -rf /var/lib/apt/lists/*
USER 1000:1000

# Only the built-in request flow is used. Drop optional tunnel, network
# administration, curl and Kerberos packages, with a Python loopback probe.
USER root
RUN set -eu; export DEBIAN_FRONTEND=noninteractive; \
    apt-get purge -y curl libcurl4t64 iproute2 iputils-ping wireguard-tools tor iptables \
      libtirpc3t64 libkrb5-3 libkrb5support0 libgssapi-krb5-2 libk5crypto3 mount; \
    apt-get check; \
    python -c "import requests, sqlite3, ssl"
USER 1000:1000
HEALTHCHECK --interval=30s --timeout=10s --retries=4 CMD ["python","-c","import http.client; c=http.client.HTTPConnection('127.0.0.1',8084,timeout=5); c.request('GET','/api/health'); raise SystemExit(c.getresponse().status!=200)"]
