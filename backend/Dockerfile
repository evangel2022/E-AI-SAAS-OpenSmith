# OpenSmith backend image (API + worker share this image).
#   API:    default command -> entrypoint waits for PostgreSQL, runs
#           `alembic upgrade head`, then execs uvicorn on 0.0.0.0:8000.
#   Worker: compose overrides entrypoint to `python -m app.worker`; the worker
#           waits for the database/schema itself and does not run migrations.
# Public Release Hardening: fresh python:3.12-alpine (Dec 2026) instead of the
# 8-week-old Debian slim base, pinned by digest. Patched busybox + sqlite-libs
# APKs are applied offline (pinned files + SHA-256; no scanner disabled).
FROM public.ecr.aws/docker/library/python:3.12-alpine@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app

WORKDIR /app

# Offline OS package patches (Alpine 3.25): busybox/busybox-binsh/ssl_client
# 1.38.0-r13 and sqlite-libs 3.54.1-r1. See deploy/base-patches/alpine-v3.25.
COPY apks/ /tmp/apks/
RUN cd /tmp/apks \
    && sha256sum -c SHA256SUMS \
    && apk add --allow-untrusted --no-network --upgrade \
         ./busybox-1.38.0-r13.apk ./busybox-binsh-1.38.0-r13.apk \
         ./ssl_client-1.38.0-r13.apk ./sqlite-libs-3.54.1-r1.apk \
    && rm -rf /tmp/apks

# Non-root runtime user (fixed uid/gid for predictable volume permissions).
RUN addgroup -S -g 10001 opensmith \
    && adduser -S -D -H -u 10001 -G opensmith -h /app -s /sbin/nologin opensmith

# Install pinned production dependencies first for layer caching. No build
# toolchain is required: dependencies ship manylinux/musllinux wheels for 3.12
# (verified: psycopg 3.3.11 imports on Alpine before this Dockerfile change).
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# The Python 3.12 Alpine base ships setuptools 70.3.0 (CVE-2025-47273, HIGH);
# upgrade it to a fixed release (the app does not need setuptools at runtime,
# but it remains installed in the interpreter's site-packages and is shipped).
# Remove the old copy in a separate layer first so container/image scanners see
# a proper whiteout instead of both the old and new dist-info across layers.
RUN rm -rf /usr/local/lib/python3.12/site-packages/setuptools \
           /usr/local/lib/python3.12/site-packages/setuptools-*.dist-info \
           /usr/local/lib/python3.12/site-packages/pkg_resources
RUN python -m pip install --no-cache-dir --upgrade "setuptools>=78.1.1"

# Application code, migrations, and entrypoint.
COPY alembic.ini ./
COPY entrypoint.sh ./
COPY alembic ./alembic
COPY app ./app
COPY LICENSE THIRD_PARTY_LICENSES.md ./

RUN sed -i 's/\r$//' /app/entrypoint.sh \
    && chmod 0755 /app/entrypoint.sh \
    && chown -R opensmith:opensmith /app

USER opensmith

EXPOSE 8000

# No HEALTHCHECK here on purpose: the worker uses the same image and its
# healthcheck is `python -m app.worker --check` (defined in compose), while the
# API uses /api/v1/health (defined in compose).

ENTRYPOINT ["/app/entrypoint.sh"]
# --no-access-log: uvicorn's default access log includes query strings; the app
# emits its own structured access log (method, path only, status, duration,
# request id) with no headers/bodies/query strings.  Startup/error logs remain.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
