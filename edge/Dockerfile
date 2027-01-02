FROM ghcr.io/nginx/nginx-unprivileged:1.31.11-alpine@sha256:91ef99031c8597c197829080207d8c44cf057ec0f9bbd3b1bfe5824281b4900c AS base
USER root
RUN apk add --no-cache --upgrade 'busybox>=1.37.0-r35' 'busybox-binsh>=1.37.0-r35' 'ssl_client>=1.37.0-r35' 'zlib>=1.4-r0'
USER 101

FROM base AS mcp-read
COPY mcp.conf /etc/nginx/conf.d/default.conf

FROM base AS catalog
COPY catalog.inc /etc/nginx/catalog.inc
COPY proxy.conf /etc/nginx/conf.d/default.conf
