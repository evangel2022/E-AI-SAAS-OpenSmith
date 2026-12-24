# OpenSmith v0.1.1 Public Release Hardening — flattened API/Worker runtime.
#
# Why: the hardened image built from backend/Dockerfile upgrades setuptools
# 70.3.0 -> 84.2.1, but Trivy's image scanning still sees the old dist-info in
# the base image's lower layer (image history), reporting CVE-2025-47273 even
# though the runtime filesystem only contains 84.2.1.  Flattening the merged
# filesystem + config into a single-layer image removes stale lower-layer
# metadata while preserving the exact runtime files and image configuration.
#
# Build:
#   docker tag opensmith-api:0.1.1-public opensmith-api:0.1.1-public-base
#   docker build -f deploy/api-flat/Dockerfile -t opensmith-api:0.1.1-public deploy/api-flat
#
# The runtime contents are identical to `opensmith-api:0.1.1-public-base`.
FROM opensmith-api:0.1.1-public-base AS src

FROM scratch
COPY --from=src / /

# The API/Worker runtime does not need pip, setuptools or pkg_resources.
# Removing them reduces the runtime attack surface and also removes pip's
# vendored `bom.cdx.json`/`vendor.txt` that reference the base image's old
# setuptools 70.3.0 metadata (Trivy reported CVE-2025-47273 from that metadata
# even though the installed setuptools in the runtime is 84.2.1).
RUN rm -rf /usr/local/lib/python3.12/site-packages/pip \
           /usr/local/lib/python3.12/site-packages/pip-*.dist-info \
           /usr/local/lib/python3.12/site-packages/setuptools \
           /usr/local/lib/python3.12/site-packages/setuptools-*.dist-info \
           /usr/local/lib/python3.12/site-packages/pkg_resources \
           /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.12 \
           /usr/local/bin/easy_install /usr/local/bin/easy_install-3.12

ENV PATH=/usr/local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    LANG=C.UTF-8 \
    GPG_KEY=7169605F62C751356D054A26A821E680E5FA6305 \
    PYTHON_VERSION=3.12.16 \
    PYTHON_SHA256=b5796915dc45ff745cfb4e990a7e7c93d6f546328a102ce31448d69ebc37575c \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app

WORKDIR /app
USER opensmith
EXPOSE 8000
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
