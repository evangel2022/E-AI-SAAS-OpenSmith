"""Capture the QA execution environment (host, Docker, containers, Postgres, images)."""
from __future__ import annotations

import json
import platform
import subprocess
import sys

from common import ARTIFACTS, PG_DB, PG_USER, ROOT, compose, psql, utcnow, write_artifact


def run(cmd: list[str], timeout: float = 60) -> str:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return (p.stdout or "").strip() + (("\n" + p.stderr.strip()) if p.stderr.strip() and p.returncode != 0 else "")
    except Exception as e:  # noqa: BLE001
        return f"<error: {e}>"


def main() -> None:
    env: dict = {"captured_at": utcnow().isoformat(), "host": {}, "docker": {}, "postgres": {}, "images": {}, "compose": {}}
    env["host"]["platform"] = platform.platform()
    env["host"]["python"] = sys.version
    env["host"]["machine"] = platform.machine()
    env["host"]["processor"] = platform.processor()
    ps = run([
        "powershell", "-NoProfile", "-Command",
        "$os=Get-CimInstance Win32_OperatingSystem; $cpu=Get-CimInstance Win32_Processor; "
        "@{logical_cpus=$env:NUMBER_OF_PROCESSORS; os=$os.Caption; os_version=$os.Version; "
        "total_memory_gb=[math]::Round($os.TotalVisibleMemorySize/1MB,2); free_memory_gb=[math]::Round($os.FreePhysicalMemory/1MB,2); "
        "cpu=($cpu | Select-Object -First 1 -ExpandProperty Name)} | ConvertTo-Json -Compress",
    ])
    try:
        env["host"].update(json.loads(ps.strip().splitlines()[-1]))
    except Exception:
        env["host"]["raw"] = ps

    env["docker"]["version"] = run(["docker", "version", "--format", "{{.Server.Version}}"])
    env["docker"]["compose"] = run(["docker", "compose", "version"])
    env["docker"]["info"] = run(["docker", "info", "--format", "CPUs={{.NCPU}} Memory={{.MemTotal}} Driver={{.Driver}} Server={{.ServerVersion}}"])
    env["host"]["node"] = run(["node", "--version"])
    env["host"]["npm"] = run(["npm", "--version"])

    rc, out, _ = compose("ps", "-a", "--format", "json")
    services = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
            services.append({k: d.get(k) for k in ("Name", "Service", "State", "Health", "Status", "Publishers", "Image")})
        except Exception:
            pass
    env["compose"]["services"] = services

    for svc in ("postgres", "api", "worker", "web"):
        rc, out, err = compose("stats", "--no-stream", "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}|{{.MemPerc}}|{{.NetIO}}", svc)
        env["compose"].setdefault("stats", {})[svc] = (out.strip() or err.strip())[:300]

    # container limits & image sizes
    rc, out, _ = compose("images", "--format", "json")
    imgs = []
    for line in out.splitlines():
        try:
            d = json.loads(line)
            imgs.append({"repository": d.get("Repository"), "tag": d.get("Tag"), "size": d.get("Size"), "id": d.get("ID")})
        except Exception:
            pass
    env["images"]["compose"] = imgs
    for c in ("opensmith-api-1", "opensmith-worker-1", "opensmith-web-1", "opensmith-postgres-1"):
        env["docker"].setdefault("inspect", {})[c] = run([
            "docker", "inspect", c, "--format",
            "{{.Name}} cpus={{.HostConfig.NanoCpus}} mem={{.HostConfig.Memory}} cpuquota={{.HostConfig.CpuQuota}} cpuperiod={{.HostConfig.CpuPeriod}} pids={{.HostConfig.PidsLimit}}",
        ])

    try:
        env["postgres"]["version"] = psql("SELECT version();")
        env["postgres"]["settings"] = psql(
            "SELECT name||'='||setting||coalesce(unit,'') FROM pg_settings WHERE name IN "
            "('max_connections','shared_buffers','work_mem','effective_cache_size','maintenance_work_mem','wal_level','synchronous_commit','max_parallel_workers') ORDER BY name;"
        )
        env["postgres"]["alembic_version"] = psql("SELECT version_num FROM alembic_version;")
        env["postgres"]["size"] = psql(f"SELECT pg_size_pretty(pg_database_size('{PG_DB}'));")
        env["postgres"]["table_counts"] = psql(
            "SELECT relname||'='||n_live_tup FROM pg_stat_user_tables WHERE schemaname='public' ORDER BY relname;"
        )
    except Exception as e:  # noqa: BLE001
        env["postgres"]["error"] = repr(e)

    path = write_artifact("environment.json", env)
    print(json.dumps(env, indent=2)[:4000])
    print(f"\nwrote {path}")


if __name__ == "__main__":
    main()
