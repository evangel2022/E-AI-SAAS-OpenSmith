#!/usr/bin/env python3
"""Export final release image tars and generate CycloneDX SBOMs with Trivy.

What it does
------------
1. `docker save` the three final release images into
   artifacts/public-release-hardening/signing/images/ (read-only on Docker; no
   tag/build/stack changes) and the base images into an ephemeral .tmp dir.
2. Generate CycloneDX SBOMs from those tars with the local `aquasec/trivy:latest`
   container and an *offline* copy of the local Trivy vulnerability DB
   (--skip-db-update; fresh DB downloads fail from this network).  Two
   independent generations are produced for each release image (final +
   repro/) to test reproducibility; base images get one generation.
3. Compare the two generations (raw SHA-256, canonical SHA-256, component-set
   equality) and write sbom/sbom-generation-info.json for the manifest builder.

Run after the release lead declares the images FINAL.  Never retags or builds.
"""
from __future__ import annotations

import argparse
import datetime
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import release_lib as rl  # noqa: E402

TRIVY_IMAGE = "aquasec/trivy:latest"


def run(cmd, timeout=1800, text=False):
    t0 = time.time()
    proc = subprocess.run(cmd, capture_output=True, text=not text, timeout=timeout)
    return proc, time.time() - t0


def docker_out(args, timeout=120):
    p = subprocess.run(["docker"] + args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(f"docker {' '.join(args)} failed: {p.stderr.strip()[-500:]}")
    return p.stdout.strip()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo-root", default=str(HERE.parents[2]))
    ap.add_argument("--roles", default="api,web,postgres", help="comma-separated release image roles (empty = none)")
    ap.add_argument("--base-slugs", default="all", help="'all', 'none', or comma-separated base slugs")
    ap.add_argument("--generations", type=int, default=2, choices=[1, 2])
    ap.add_argument("--skip-export", action="store_true", help="reuse existing tars in images/ and .tmp base-tars/")
    ap.add_argument("--skip-existing", action="store_true", help="skip a trivy generation when its output file already exists")
    ap.add_argument("--trivy-image", default=TRIVY_IMAGE)
    ap.add_argument("--workers", type=int, default=1, help="parallel trivy runs (default 1; keep 1 for low memory)")
    ap.add_argument("--timestamp", default=None)
    args = ap.parse_args()

    root = Path(args.repo_root).resolve()
    art = root / rl.ARTIFACT_REL
    images_dir = art / "images"
    sbom_dir = art / "sbom"
    final_dir = sbom_dir / "final"
    repro_dir = sbom_dir / "repro"
    logs_dir = sbom_dir / "logs"
    tool_dir = root / ".tmp/public-release-tools"
    base_tar_dir = tool_dir / "base-tars"
    cache_dir = tool_dir / "trivy-cache"
    for d in (images_dir, final_dir, repro_dir, logs_dir, base_tar_dir, cache_dir):
        d.mkdir(parents=True, exist_ok=True)

    roles = [r.strip() for r in args.roles.split(",") if r.strip()]
    spec_by_role = {s["role"]: s for s in rl.RELEASE_IMAGES}
    for r in roles:
        if r not in spec_by_role:
            print(f"ERROR: unknown role {r}", file=sys.stderr)
            return 2

    started = args.timestamp or datetime.datetime.now().astimezone().isoformat(timespec="seconds")

    # ---- trivy version / DB info -------------------------------------------
    ver_out = docker_out([ "run", "--rm", args.trivy_image, "--version" ], timeout=120)
    trivy_version = None
    for line in ver_out.splitlines():
        if line.startswith("Version:"):
            trivy_version = line.split(":", 1)[1].strip()
    src_db = root / ".tmp/trivy-cache/db"
    if not (src_db / "trivy.db").is_file():
        print(f"ERROR: local Trivy DB not found at {src_db}/trivy.db; cannot run offline with --skip-db-update", file=sys.stderr)
        return 2
    dst_db = cache_dir / "db"
    if not (dst_db / "trivy.db").is_file() or (dst_db / "trivy.db").stat().st_size != (src_db / "trivy.db").stat().st_size:
        print("copying local Trivy DB into private signing cache (offline use, no DB update)…", flush=True)
        if dst_db.exists():
            shutil.rmtree(dst_db)
        dst_db.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_db / "trivy.db", dst_db / "trivy.db")
        if (src_db / "metadata.json").is_file():
            shutil.copy2(src_db / "metadata.json", dst_db / "metadata.json")
    db_meta = rl.load_json(dst_db / "metadata.json") if (dst_db / "metadata.json").is_file() else {}
    db_info = {
        "version": db_meta.get("Version"),
        "updated_at": db_meta.get("UpdatedAt"),
        "next_update": db_meta.get("NextUpdate"),
        "downloaded_at": db_meta.get("DownloadedAt"),
        "trivy_db_sha256": rl.sha256_file(dst_db / "trivy.db"),
        "metadata_sha256": rl.sha256_file(dst_db / "metadata.json") if (dst_db / "metadata.json").is_file() else None,
        "source": "local cache .tmp/trivy-cache/db copied to .tmp/public-release-tools/trivy-cache/db; used offline with --skip-db-update because fresh OCI DB downloads from ghcr/ECR/mirror failed from this network (see artifacts/public-release-hardening/trivy-db-update.log from the lead run)",
    }
    print(f"trivy {trivy_version}; DB UpdatedAt={db_info['updated_at']} sha256={db_info['trivy_db_sha256'][:16]}…", flush=True)

    targets = []  # (kind, key, tag, tar_path, out_paths[list])

    # ---- export release tars -------------------------------------------------
    if not args.skip_export:
        for role in roles:
            spec = spec_by_role[role]
            tag = spec["tag"]
            tar = images_dir / spec["tar_name"]
            img_id = docker_out(["image", "inspect", tag, "--format", "{{.Id}}"])
            print(f"docker save {tag} (id {img_id[:19]}…) -> {tar.name}", flush=True)
            docker_out(["save", "-o", str(tar), tag], timeout=600)
            chk = docker_out(["image", "inspect", tag, "--format", "{{.Id}}"])
            if chk != img_id:
                print(f"ERROR: image {tag} changed while exporting ({img_id} -> {chk}); images are not frozen", file=sys.stderr)
                return 3
    for role in roles:
        spec = spec_by_role[role]
        tar = images_dir / spec["tar_name"]
        if not tar.is_file():
            print(f"ERROR: missing tar {tar}", file=sys.stderr)
            return 2
        outs = [final_dir / spec["sbom_name"]]
        if args.generations == 2:
            outs.append(repro_dir / f"container-{role}.gen2.cdx.json")
        targets.append(("release", role, spec["tag"], tar, outs))

    # ---- base images ---------------------------------------------------------
    base_slugs = []
    if args.base_slugs != "none":
        discovered = rl.discover_base_images(root)
        if args.base_slugs == "all":
            base_slugs = [b["slug"] for b in discovered]
        else:
            wanted = {s.strip() for s in args.base_slugs.split(",") if s.strip()}
            base_slugs = [b["slug"] for b in discovered if b["slug"] in wanted]
            missing = wanted - set(base_slugs)
            if missing:
                print(f"ERROR: unknown base slugs: {sorted(missing)}; known: {[b['slug'] for b in discovered]}", file=sys.stderr)
                return 2
        by_slug = {b["slug"]: b for b in discovered}
        for slug in base_slugs:
            b = by_slug[slug]
            btar = base_tar_dir / f"{slug}.tar"
            if not args.skip_export or not btar.is_file():
                img_id = docker_out(["image", "inspect", b["ref"], "--format", "{{.Id}}"])
                print(f"docker save base {b['ref']} (id {img_id[:19]}…) -> {btar.name}", flush=True)
                docker_out(["save", "-o", str(btar), b["ref"]], timeout=600)
            if not btar.is_file():
                print(f"ERROR: missing base tar {btar}", file=sys.stderr)
                return 2
            targets.append(("base", slug, b["ref"], btar, [final_dir / f"container-base-{slug}.cdx.json"]))

    # ---- trivy SBOM generation ----------------------------------------------
    def trivy_one(kind, key, tag, tar: Path, out: Path):
        out.parent.mkdir(parents=True, exist_ok=True)
        log = logs_dir / f"{out.stem}.stderr.txt"
        if args.skip_existing and out.is_file() and out.stat().st_size > 100:
            print(f"skip existing {out.name}", flush=True)
            return {"target": key, "output": str(out.relative_to(root)).replace("\\", "/"), "skipped": True, "sha256": rl.sha256_file(out), "bytes": out.stat().st_size}
        cmd = [
            "docker", "run", "--rm",
            "-v", f"{images_dir.as_posix()}:/images:ro" if kind == "release" else f"{base_tar_dir.as_posix()}:/images:ro",
            "-v", f"{cache_dir.as_posix()}:/cache",
            args.trivy_image,
            "image", "--cache-dir", "/cache", "--input", f"/images/{tar.name}",
            "--scanners", "vuln,license", "--format", "cyclonedx", "--output", "/dev/stdout",
            "--no-progress", "--skip-db-update", "--skip-java-db-update", "--timeout", "20m",
        ]
        t0 = time.time()
        proc = subprocess.run(cmd, capture_output=True, timeout=1800)
        dur = time.time() - t0
        log.write_bytes(proc.stderr or b"")
        if proc.returncode != 0 or not proc.stdout or len(proc.stdout) < 100:
            raise RuntimeError(f"trivy failed for {key} (rc={proc.returncode}, stdout={len(proc.stdout or b'')}B): {(proc.stderr or b'').decode('utf-8','replace')[-800:]}")
        out.write_bytes(proc.stdout)
        print(f"  trivy {key}: {len(proc.stdout)} bytes in {dur:.0f}s -> {out.name}", flush=True)
        return {
            "target": key,
            "tag": tag,
            "tar": str(tar.relative_to(root)).replace("\\", "/") if tar.is_relative_to(root) else tar.name,
            "tar_sha256": rl.sha256_file(tar),
            "output": str(out.relative_to(root)).replace("\\", "/"),
            "sha256": rl.sha256_bytes(proc.stdout),
            "bytes": len(proc.stdout),
            "duration_seconds": round(dur, 1),
            "finished_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "command": " ".join(cmd),
            "stderr_tail": (proc.stderr or b"").decode("utf-8", "replace")[-500:],
        }

    runs = {"release": {}, "base": {}}
    for kind, key, tag, tar, outs in targets:
        entries = []
        for i, out in enumerate(outs, start=1):
            print(f"generating {kind} {key} generation {i}/{len(outs)}…", flush=True)
            entries.append(trivy_one(kind, key, tag, tar, out))
        runs[kind][key] = entries

    # ---- reproducibility comparison -----------------------------------------
    generations = {}
    for role, entries in runs["release"].items():
        info = {"generations": len(entries)}
        if len(entries) >= 2:
            g1p = root / entries[0]["output"]
            g2p = root / entries[1]["output"]
            d1 = rl.load_json(g1p)
            d2 = rl.load_json(g2p)
            k1 = rl.cdx_component_keys(d1)
            k2 = rl.cdx_component_keys(d2)
            c1 = rl.cdx_canonical_sha256(d1)
            c2 = rl.cdx_canonical_sha256(d2)
            info.update(
                {
                    "gen1": {"output": entries[0]["output"], "raw_sha256": entries[0]["sha256"], "bytes": entries[0]["bytes"], "serial_number": d1.get("serialNumber"), "metadata_timestamp": (d1.get("metadata") or {}).get("timestamp"), "component_count": len(k1)},
                    "gen2": {"output": entries[1]["output"], "raw_sha256": entries[1]["sha256"], "bytes": entries[1]["bytes"], "serial_number": d2.get("serialNumber"), "metadata_timestamp": (d2.get("metadata") or {}).get("timestamp"), "component_count": len(k2)},
                    "raw_bytes_identical": entries[0]["sha256"] == entries[1]["sha256"],
                    "canonical_sha256_gen1": c1,
                    "canonical_sha256_gen2": c2,
                    "canonical_equal": c1 == c2,
                    "component_sets_equal": k1 == k2,
                    "only_in_gen1": sorted(set(k1) - set(k2)),
                    "only_in_gen2": sorted(set(k2) - set(k1)),
                }
            )
        else:
            g1p = root / entries[0]["output"]
            d1 = rl.load_json(g1p)
            info.update(
                {
                    "gen1": {"output": entries[0]["output"], "raw_sha256": entries[0]["sha256"], "bytes": entries[0]["bytes"], "serial_number": d1.get("serialNumber"), "metadata_timestamp": (d1.get("metadata") or {}).get("timestamp"), "component_count": len(d1.get("components") or [])},
                    "gen2": None,
                    "canonical_sha256_gen1": rl.cdx_canonical_sha256(d1),
                    "canonical_equal": None,
                    "component_sets_equal": None,
                }
            )
        generations[role] = info
    for slug, entries in runs["base"].items():
        g1p = root / entries[0]["output"]
        d1 = rl.load_json(g1p)
        generations[f"base:{slug}"] = {
            "generations": 1,
            "gen1": {"output": entries[0]["output"], "raw_sha256": entries[0]["sha256"], "bytes": entries[0]["bytes"], "serial_number": d1.get("serialNumber"), "metadata_timestamp": (d1.get("metadata") or {}).get("timestamp"), "component_count": len(d1.get("components") or [])},
            "gen2": None,
            "canonical_sha256_gen1": rl.cdx_canonical_sha256(d1),
        }

    info_path = sbom_dir / "sbom-generation-info.json"
    prior = {}
    if info_path.is_file():
        try:
            prior = rl.load_json(info_path)
        except Exception:
            prior = {}
    # Merge generations so a base-only pre-run and a release-only final run can
    # coexist; keep the most recent run metadata.
    merged_generations = dict(prior.get("generations") or {})
    merged_generations.update(generations)
    info = {
        "schema": "opensmith-sbom-generation/1",
        "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "started_at": started,
        "tool": "trivy",
        "version": trivy_version,
        "trivy_image": args.trivy_image,
        "scanners": "vuln,license",
        "format": "cyclonedx",
        "db_updated_at": db_info.get("updated_at"),
        "db_schema_version": db_info.get("version"),
        "db_sha256": db_info.get("trivy_db_sha256"),
        "db_metadata_sha256": db_info.get("metadata_sha256"),
        "db_source": db_info.get("source"),
        "command_template": "docker run --rm -v <images>:/images:ro -v <private-trivy-cache>:/cache aquasec/trivy:latest image --cache-dir /cache --input /images/<tar> --scanners vuln,license --format cyclonedx --output /dev/stdout --no-progress --skip-db-update --skip-java-db-update --timeout 20m",
        "canonicalization": "drop serialNumber + metadata.timestamp + random component bom-ref; rewrite dependencies refs/dependsOn to stable component identities; sort properties/externalReferences/components/dependencies; compact sorted-key JSON; sha256",
        "notes": "Two independent generations per release image; raw CycloneDX bytes differ only in serialNumber and metadata.timestamp; canonical view and component set must be equal. Base images: one generation. DB is the frozen local cache at UpdatedAt 2026-12-24T07:22:07Z; fresh DB downloads were not possible from this network.",
        "db": db_info,
        "runs": runs,
        "generations": merged_generations,
    }
    rl.write_json(info_path, info)
    print(f"wrote {info_path.relative_to(root)}")
    for role in roles:
        g = generations[role]
        print(f"repro {role}: raw_identical={g.get('raw_bytes_identical')} canonical_equal={g.get('canonical_equal')} component_sets_equal={g.get('component_sets_equal')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
