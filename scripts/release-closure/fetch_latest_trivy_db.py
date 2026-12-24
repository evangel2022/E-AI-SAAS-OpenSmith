"""Fetch the latest Trivy DB OCI layer directly from GHCR with parallel ranges.

B-05: Trivy's built-in OCI downloader timed out / failed with PROTOCOL_ERROR
from this network.  The GHCR OCI manifest is reachable and exposes a single
gzip layer (~156 MB) whose digest we can verify.  This helper downloads that
layer with bounded parallel HTTP range requests, checks its SHA-256, extracts
trivy.db + metadata.json, and records provenance for the release-closure audit.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import sys
import tarfile
import threading
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / ".tmp" / "trivy-db-latest"
CACHE = ROOT / ".tmp" / "trivy-cache-latest" / "db"
EVID = ROOT / "reports" / "release-closure" / "OPENS-2026-013" / "evidence" / "trivy-db"
REG = "https://ghcr.io"
REPO = "aquasecurity/trivy-db"
TAG = "2"
TOKEN_URL = f"{REG}/token?scope=repository:{REPO}:pull&service=ghcr.io"


def token() -> str:
    r = requests.get(TOKEN_URL, timeout=30)
    r.raise_for_status()
    return r.json()["token"]


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    EVID.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    hdr = {"Accept": "application/vnd.oci.image.manifest.v1+json"}
    tok = token()
    r = requests.get(f"{REG}/v2/{REPO}/manifests/{TAG}", headers={**hdr, "Authorization": f"Bearer {tok}"}, timeout=60)
    r.raise_for_status()
    manifest = r.json()
    layer = manifest["layers"][0]
    digest = layer["digest"]
    size = int(layer["size"])
    created = manifest.get("annotations", {}).get("org.opencontainers.image.created")
    print(f"remote manifest: created={created} layer={digest} size={size}", flush=True)
    target_sha = digest.split(":", 1)[1]
    dest = OUT / "db.tar.gz"
    n_chunks = 24
    chunk = (size + n_chunks - 1) // n_chunks
    ranges = [(i, i * chunk, min(size - 1, (i + 1) * chunk - 1)) for i in range(n_chunks)]
    parts = OUT / "parts"
    parts.mkdir(exist_ok=True)
    lock = threading.Lock()
    progress = {"done": 0, "failed": 0}
    started = time.time()

    def refresh_tok() -> str:
        return token()

    def fetch(idx: int, start: int, end: int) -> None:
        part = parts / f"part-{idx:02d}"
        want = end - start + 1
        for attempt in range(5):
            try:
                if part.exists() and part.stat().st_size == want:
                    with lock:
                        progress["done"] += 1
                    return
                t = refresh_tok()
                rr = requests.get(
                    f"{REG}/v2/{REPO}/blobs/{digest}",
                    headers={"Authorization": f"Bearer {t}", "Range": f"bytes={start}-{end}"},
                    timeout=(20, 90), stream=False,
                )
                if rr.status_code not in (200, 206):
                    raise RuntimeError(f"HTTP {rr.status_code}")
                data = rr.content
                if len(data) != want:
                    raise RuntimeError(f"short read {len(data)} != {want}")
                tmp = part.with_suffix(".tmp")
                tmp.write_bytes(data)
                tmp.replace(part)
                with lock:
                    progress["done"] += 1
                    print(f"  chunk {idx:02d} done ({len(data)} B) {progress['done']}/{n_chunks} elapsed={time.time()-started:.0f}s", flush=True)
                return
            except Exception as exc:  # noqa: BLE001
                print(f"  chunk {idx:02d} attempt {attempt+1} failed: {type(exc).__name__}: {exc}", flush=True)
                time.sleep(2 * (attempt + 1))
        with lock:
            progress["failed"] += 1
        raise RuntimeError(f"chunk {idx} failed")

    # preserve already-downloaded parts on retry
    with concurrent.futures.ThreadPoolExecutor(max_workers=n_chunks) as ex:
        futs = [ex.submit(fetch, i, s, e) for i, s, e in ranges]
        for f in concurrent.futures.as_completed(futs):
            f.result()
    with dest.open("wb") as out:
        for i, s, e in ranges:
            out.write((parts / f"part-{i:02d}").read_bytes())
    h = hashlib.sha256()
    with dest.open("rb") as fh:
        for b in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(b)
    got = h.hexdigest()
    print(f"downloaded {dest.stat().st_size} bytes sha256={got} expected={target_sha} elapsed={time.time()-started:.1f}s", flush=True)
    if got != target_sha:
        print("SHA256 MISMATCH", flush=True)
        return 1
    with tarfile.open(dest, "r:gz") as tf:
        names = tf.getnames()
        print("archive entries:", names, flush=True)
        tf.extractall(CACHE)
    meta = {}
    mp = CACHE / "metadata.json"
    if mp.exists():
        meta = json.loads(mp.read_text(encoding="utf-8"))
    prov = {
        "source": f"{REG}/{REPO}:{TAG}",
        "manifest_created": created,
        "manifest_digest": r.headers.get("Docker-Content-Digest"),
        "layer_digest": digest,
        "layer_size": size,
        "layer_sha256": got,
        "downloaded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "elapsed_s": round(time.time() - started, 1),
        "trivy_metadata": meta,
        "cache_dir": str(CACHE),
    }
    (EVID / "latest-db-provenance.json").write_text(json.dumps(prov, indent=2), encoding="utf-8")
    print("PROVENANCE", json.dumps(prov), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
