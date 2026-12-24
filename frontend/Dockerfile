# OpenSmith web console — multi-stage image.
#   Stage 1: build the Vite/React bundle with Node 22 (Alpine).
#   Stage 2: serve the static bundle with nginx 1.30 (Alpine 3.24), proxying
#            /api/ to the API service at http://api:8000 on the Compose network.
#            Patched busybox APKs are applied offline (see deploy/base-patches).
#
# Build context: frontend/
#   docker build -t opensmith-web:0.1.0 frontend/
# The image only serves the SPA; it contains no API keys, credentials or data.

# ---------------------------------------------------------------------------
# Stage 1 — dependency install + production build
# ---------------------------------------------------------------------------
FROM node:26-alpine AS build

WORKDIR /app

# Install from the lockfile first so dependency layers are cached across source edits.
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund

# Copy the rest of the frontend and build the production bundle (tsc --noEmit + vite build).
COPY . .
RUN npm run build

# ---------------------------------------------------------------------------
# Stage 2 — nginx runtime (no Node.js, no toolchain, no dev dependencies)
# ---------------------------------------------------------------------------
FROM public.ecr.aws/docker/library/nginx:1.30-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce AS runtime

# Offline-upgrade busybox / busybox-binsh / ssl_client to the fixed Alpine 3.24
# build (1.37.0-r35). Pinned APKs + SHA-256 checksums are in the build context;
# no network is required during the image build and no scanner is disabled.
COPY apks/busybox-1.37.0-r35.apk \
     apks/busybox-binsh-1.37.0-r35.apk \
     apks/ssl_client-1.37.0-r35.apk \
     apks/SHA256SUMS \
     /tmp/apks/
RUN cd /tmp/apks \
    && sha256sum -c SHA256SUMS \
    && apk add --allow-untrusted --no-network --upgrade \
         ./busybox-1.37.0-r35.apk ./busybox-binsh-1.37.0-r35.apk ./ssl_client-1.37.0-r35.apk \
    && rm -rf /tmp/apks

LABEL org.opencontainers.image.title="OpenSmith Web Console" \
      org.opencontainers.image.description="Self-hosted LLM observability web console (static SPA + /api reverse proxy)" \
      org.opencontainers.image.version="0.1.1" \
      org.opencontainers.image.licenses="Apache-2.0"

# Replace the stock server block with the OpenSmith one (SPA fallback, security
# headers, gzip, immutable asset caching, /api proxy with a 5 MiB request cap).
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY nginx-security-headers.conf /etc/nginx/snippets/opensmith-security-headers.conf

# Built static assets (index.html, theme-init.js, favicon.svg, hashed assets/, fonts).
COPY --from=build /app/dist /usr/share/nginx/html

# Third-party notice bundle + project license (compliance for binary/image
# distribution; the full SBOM is published alongside the release evidence).
COPY LICENSE THIRD_PARTY_LICENSES.md /usr/share/nginx/html/legal/

EXPOSE 80

# Health probe against the local static server (does not touch the API).
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1/healthz || exit 1

# nginx:alpine ships a default entrypoint that runs /docker-entrypoint.d/*.sh
# (envsubst templates, permission fixups) before exec'ing this command.
STOPSIGNAL SIGQUIT
CMD ["nginx", "-g", "daemon off;"]
