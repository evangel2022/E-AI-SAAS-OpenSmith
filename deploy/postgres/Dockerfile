# OpenSmith v0.1.1 Public Release Hardening — PostgreSQL runtime image.
#
# Base: postgres:16-alpine (Alpine 3.25.1, pinned to the locally verified
# linux/amd64 digest).  Two supply-chain remediations are applied:
#   1. Offline-upgrade the busybox packages to the patched Alpine 3.25 build
#      (pinned APKs + SHA-256 checksums; no network needed during build).
#   2. Remove the upstream gosu binary (Go 1.24.6, Critical/High stdlib CVEs)
#      and replace it with a tiny shim over Alpine's existing su-exec.  The
#      official entrypoint only invokes `gosu postgres <cmd...>`; su-exec
#      drops privileges and execs identically for that usage.
#
# Build context: deploy/  (dockerfile postgres/Dockerfile)
FROM postgres:16-alpine@sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93

# Patched busybox / busybox-binsh / ssl_client APKs (Alpine 3.25, 1.38.0-r13).
COPY base-patches/alpine-v3.25/busybox-1.38.0-r13.apk \
     base-patches/alpine-v3.25/busybox-binsh-1.38.0-r13.apk \
     base-patches/alpine-v3.25/ssl_client-1.38.0-r13.apk \
     base-patches/alpine-v3.25/sqlite-libs-3.54.1-r1.apk \
     base-patches/alpine-v3.25/SHA256SUMS \
     /tmp/apks/
RUN cd /tmp/apks \
    && sha256sum -c SHA256SUMS \
    && apk add --allow-untrusted --no-network --upgrade \
         ./busybox-1.38.0-r13.apk ./busybox-binsh-1.38.0-r13.apk ./ssl_client-1.38.0-r13.apk \
         ./sqlite-libs-3.54.1-r1.apk \
    && rm -rf /tmp/apks

# gosu-compatible shim backed by the real Alpine su-exec binary (extracted from
# su-exec-0.3-r0.apk). The upstream `su-exec` entry is a symlink to gosu, so it
# must be replaced (not left pointing at the shim) to avoid an exec loop.
COPY postgres/su-exec-amd64 /usr/local/bin/su-exec-real
RUN rm -f /usr/local/bin/gosu /usr/local/bin/su-exec \
    && mv /usr/local/bin/su-exec-real /usr/local/bin/su-exec \
    && chmod 0755 /usr/local/bin/su-exec
COPY postgres/gosu-shim /usr/local/bin/gosu
RUN chmod 0755 /usr/local/bin/gosu \
    && /usr/local/bin/gosu postgres id \
    && ! grep -q '^go1\.' /usr/local/bin/gosu
