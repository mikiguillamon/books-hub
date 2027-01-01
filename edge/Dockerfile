FROM ghcr.io/nginx/nginx-unprivileged:1.30.9-alpine@sha256:b9d79d7aac95e04034fa9db151ec63d82bf3f9dd5fdeca24407901e1e9ff8509 AS base
USER root
RUN apk add --no-cache --upgrade 'busybox>=1.37.0-r35' 'busybox-binsh>=1.37.0-r35' 'ssl_client>=1.37.0-r35' 'zlib>=1.4-r0'
USER 101

FROM base AS mcp-read
COPY mcp.conf /etc/nginx/conf.d/default.conf

FROM base AS catalog
COPY catalog.inc /etc/nginx/catalog.inc
COPY proxy.conf /etc/nginx/conf.d/default.conf
