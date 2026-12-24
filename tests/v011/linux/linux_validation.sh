#!/usr/bin/env bash
# OpenSmith v0.1.1 — Linux/WSL Ubuntu-20.04 deployment validation.
#
# Runs INSIDE WSL (Ubuntu-20.04) against the isolated Compose project
# `opensmith-v011-linux`:
#   web 127.0.0.1:29180 / api 127.0.0.1:29100 / postgres 127.0.0.1:55436
#   volume opensmith_v011_linux_pg / network opensmith_v011_linux_net
# Main stack (18080/18000/55433, volume opensmith_pgdata) is only observed.
#
# Steps: preflight (tools, .env, CRLF, shell syntax, default compose exposure,
# main guard) -> quickstart.sh (build + up + health + migration 0002) -> real
# HTTP/OTLP ingestion -> encrypted .sh backup -> API mutation -> .sh encrypted
# restore (manifest counts, /ready, data, API key) -> full down/up persistence
# -> clean stop -> main stack guard.
#
# Invoked from Windows:
#   wsl -d Ubuntu-20.04 -- bash /mnt/e/AI-SAAS/OpenSmith/tests/v011/linux/linux_validation.sh
set -Eeuo pipefail

ROOT="/mnt/e/AI-SAAS/OpenSmith"
cd "$ROOT"
EVID="$ROOT/artifacts/v0.1.1/linux"
LOG="$EVID/logs"
mkdir -p "$EVID"

# Fresh evidence + fresh isolated project state for this run.
# Keep logs/ (the outer redirection writes linux-validation.log there); clean the rest.
rm -rf "$EVID/backups" "$EVID"/*.json "$EVID"/*.txt "$EVID"/*.tsv 2>/dev/null || true
mkdir -p "$LOG" "$EVID/backups"
rm -f "$ROOT/.tmp/v011-linux-admin.json" "$ROOT/.tmp/v011-linux-runtime.json" "$HOME/.opensmith-v011-linux-backup-key"

export COMPOSE_PROJECT_NAME=opensmith-v011-linux
export OPENSMITH_PG_VOLUME=opensmith_v011_linux_pg
export OPENSMITH_NETWORK=opensmith_v011_linux_net
export OPENSMITH_WEB_PORT=29180
export OPENSMITH_API_PORT=29100
export OPENSMITH_POSTGRES_PORT=55436
export OPENSMITH_WEB_BIND=127.0.0.1
export OPENSMITH_COOKIE_SECURE=false
export OPENSMITH_ENV=production

# This WSL Ubuntu-20.04 image ships /tmp as root:root 0700-ish (mode 770), so
# the non-root user cannot write there. Docker's build needs a writable temp
# dir (it failed with "can't access os.tempDir /tmp: permission denied");
# point TMPDIR at a user-owned directory. (Not an OpenSmith requirement.)
mkdir -p "$HOME/tmp"
export TMPDIR="$HOME/tmp" TMP="$HOME/tmp" TEMP="$HOME/tmp"

STEPS_FILE="$EVID/steps.tsv"
: > "$STEPS_FILE"
CURRENT=""
T0=0
STARTED_UTC="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
MAIN_BEFORE=""

on_err() {
  local rc=$?
  printf 'FAIL\t%s\t%ss\n' "${CURRENT:-setup}" "$(( $(date +%s) - T0 ))" >> "$STEPS_FILE"
  echo
  echo "!!!! STEP FAILED: ${CURRENT:-setup} (rc=$rc) !!!!"
  exit "$rc"
}
trap on_err ERR

step() {
  CURRENT="$1"
  T0="$(date +%s)"
  echo
  echo "=============================================================================="
  echo "STEP: $CURRENT"
  echo "=============================================================================="
}
pass() {
  printf 'PASS\t%s\t%ss\n' "$CURRENT" "$(( $(date +%s) - T0 ))" >> "$STEPS_FILE"
  echo "---- PASS: $CURRENT ($(( $(date +%s) - T0 ))s) ----"
}
ok() { echo "OK: $*"; }

COUNT_SQL=$(cat <<'SQL'
SELECT c.relname || '|' || (xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM %I.%I', n.nspname, c.relname), false, true, '')))[1]::text::int FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind = 'r' ORDER BY c.relname
SQL
)
counts() {
  docker compose exec -T postgres psql -U opensmith -d opensmith -At -v ON_ERROR_STOP=1 -c "$COUNT_SQL"
}
stable_only() {
  grep -E '^(organizations|users|memberships|workspaces|projects|api_keys|threads|traces|runs|feedback|ingestion_jobs|ingestion_batches)\|' "$1" | sort
}
wait_ready() {
  local i
  for i in $(seq 1 90); do
    if curl -fsS --max-time 4 http://127.0.0.1:29100/api/v1/ready > "$EVID/ready-last.json" 2>/dev/null; then
      if python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); sys.exit(0 if d.get("status")=="ok" else 1)' "$EVID/ready-last.json"; then return 0; fi
    fi
    sleep 2
  done
  return 1
}

# --------------------------------------------------------------------------- #
# 1. preflight
# --------------------------------------------------------------------------- #
step "01-preflight"
echo "--- OS / tools (inside WSL)"
grep -E '^(PRETTY_NAME|VERSION_ID)=' /etc/os-release || true
uname -a
bash --version | head -1
docker --version
docker compose version
openssl version
python3 --version
echo "--- shell scripts syntax + line endings (must be LF, no CRLF)"
sh_files="scripts/backup.sh scripts/restore.sh scripts/backup-lib.sh scripts/generate-backup-key.sh scripts/quickstart.sh deploy/tls/generate-cert.sh tests/v011/linux/linux_validation.sh"
for f in $sh_files; do
  bash -n "$f"
  echo "syntax ok: $f (mode $(stat -c '%a' "$f"), $(wc -l < "$f" | tr -d ' ') lines)"
done
crlf_files="$(grep -l $'\r' $sh_files scripts/*.ps1 scripts/*.mjs scripts/*.py deploy/tls/nginx-tls.conf.template deploy/tls/docker-compose.tls.yml 2>/dev/null || true)"
if [ -n "$crlf_files" ]; then echo "CRLF found in: $crlf_files"; exit 1; fi
ok "no CRLF in shell/PowerShell/helper/TLS files checked"
echo "--- .env (values never printed)"
test -f .env
echo ".env exists: $(stat -c '%a %s' .env) bytes"
for k in POSTGRES_USER POSTGRES_PASSWORD POSTGRES_DB OPENSMITH_SECRET_KEY OPENSMITH_COOKIE_SECURE OPENSMITH_WEB_PORT OPENSMITH_API_PORT OPENSMITH_POSTGRES_PORT; do
  grep -q "^${k}=" .env || { echo ".env missing key: $k"; exit 1; }
done
echo ".env has required keys (POSTGRES_USER/PASSWORD/DB, OPENSMITH_SECRET_KEY, ports, COOKIE_SECURE)"
ENV_SHA_BEFORE="$(sha256sum .env | cut -d' ' -f1)"
ENV_MTIME_BEFORE="$(stat -c '%Y' .env)"
echo "--- main stack guard (before)"
MAIN_WEB="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 http://127.0.0.1:18080/api/v1/health)"
MAIN_API="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 http://127.0.0.1:18000/api/v1/health)"
MAIN_PG_ID="$(docker ps -q --filter 'name=^/opensmith-postgres-1$')"
MAIN_PG_STARTED="$(docker inspect --format '{{.State.StartedAt}}' "$MAIN_PG_ID")"
MAIN_PG_VOL="$(docker volume inspect opensmith_pgdata --format '{{.CreatedAt}}')"
MAIN_API_IMAGE="$(docker inspect --format '{{.Config.Image}}' "$(docker ps -q --filter 'name=^/opensmith-api-1$')")"
echo "main web=$MAIN_WEB api=$MAIN_API pg_container=$MAIN_PG_ID pg_started=$MAIN_PG_STARTED api_image=$MAIN_API_IMAGE"
[ "$MAIN_WEB" = "200" ] && [ "$MAIN_API" = "200" ] && [ -n "$MAIN_PG_ID" ]
python3 - "$EVID/main-before.json" "$MAIN_WEB" "$MAIN_API" "$MAIN_PG_ID" "$MAIN_PG_STARTED" "$MAIN_PG_VOL" "$MAIN_API_IMAGE" <<'PY'
import json, sys
out = {"web_18080": int(sys.argv[2]), "api_18000": int(sys.argv[3]), "pg_container_id": sys.argv[4],
       "pg_started_at": sys.argv[5], "pg_volume_created_at": sys.argv[6], "api_image": sys.argv[7]}
open(sys.argv[1], "w").write(json.dumps(out, indent=2))
PY
echo "--- compose default exposure (from .env, no shell overrides; ports only)"
env -u COMPOSE_PROJECT_NAME -u OPENSMITH_PG_VOLUME -u OPENSMITH_NETWORK -u OPENSMITH_WEB_PORT -u OPENSMITH_API_PORT -u OPENSMITH_POSTGRES_PORT -u OPENSMITH_WEB_BIND -u OPENSMITH_COOKIE_SECURE \
  docker compose config --format json | python3 -c 'import json,sys; c=json.load(sys.stdin); print(json.dumps({"name": c.get("name"), "ports": {s: c["services"][s].get("ports", []) for s in c["services"]}}, indent=2))' > "$EVID/ports-default.json"
cat "$EVID/ports-default.json"
echo "--- compose isolated exposure (this validation run)"
docker compose config --format json | python3 -c 'import json,sys; c=json.load(sys.stdin); print(json.dumps({"name": c.get("name"), "ports": {s: c["services"][s].get("ports", []) for s in c["services"]}}, indent=2))' > "$EVID/ports-isolated.json"
cat "$EVID/ports-isolated.json"
python3 - "$EVID/ports-default.json" "$EVID/ports-isolated.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1])); i = json.load(open(sys.argv[2]))
def host(p): return p.get("host_ip")
def pub(p): return str(p.get("published"))
web = next(p for p in d["ports"]["web"] if p.get("target") == 80)
api = next(p for p in d["ports"]["api"] if p.get("target") == 8000)
pg = next(p for p in d["ports"]["postgres"] if p.get("target") == 5432)
assert host(web) == "0.0.0.0" and pub(web) == "18080", ("default web exposure unexpected", web)
assert host(api) == "127.0.0.1" and pub(api) == "18000", ("default api exposure unexpected", api)
assert host(pg) == "127.0.0.1" and pub(pg) == "55433", ("default pg exposure unexpected", pg)
assert i["name"] == "opensmith-v011-linux", i["name"]
assert host(next(p for p in i["ports"]["web"] if p.get("target") == 80)) == "127.0.0.1"
assert pub(next(p for p in i["ports"]["web"] if p.get("target") == 80)) == "29180"
assert pub(next(p for p in i["ports"]["api"] if p.get("target") == 8000)) == "29100"
assert pub(next(p for p in i["ports"]["postgres"] if p.get("target") == 5432)) == "55436"
print("EXPOSURE_OK: default web binds 0.0.0.0:18080 (public); api 127.0.0.1:18000; postgres 127.0.0.1:55433. Isolated test stack uses 127.0.0.1:29180/29100/55436.")
PY
echo "--- clean any previous isolated linux stack (this project only)"
docker compose down -v --remove-orphans >/dev/null 2>&1 || true
pass

# --------------------------------------------------------------------------- #
# 2. quickstart.sh (build + up + health)
# --------------------------------------------------------------------------- #
step "02-quickstart-sh"
QS_T0=$(date +%s)
bash scripts/quickstart.sh
QS_ELAPSED=$(( $(date +%s) - QS_T0 ))
echo "quickstart.sh elapsed: ${QS_ELAPSED}s"
echo "--- compose ps"
docker compose ps --format '{{.Name}} | {{.Service}} | {{.State}} | {{.Health}} | {{.Image}}' | tee "$EVID/compose-ps.txt"
for svc in postgres api worker web; do
  state="$(docker compose ps --format '{{.Service}}={{.State}}/{{.Health}}' | grep "^${svc}=" || true)"
  echo "$svc -> $state"
  echo "$state" | grep -qE '^[a-z]+=running/healthy$' || { echo "service $svc not running/healthy: $state"; exit 1; }
done
echo "--- /ready (through isolated API 29100)"
wait_ready
cat "$EVID/ready-last.json"; echo
python3 - "$EVID/ready-last.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
assert d["status"] == "ok" and d["version"] == "0.1.1", d
assert d["checks"]["database"] == "ok" and d["checks"]["migrations"] == "ok" and d["checks"]["worker"]["status"] == "ok", d
print("READY_OK")
PY
echo "--- migration head & tables (PostgreSQL 16)"
MIG="$(docker compose exec -T postgres psql -U opensmith -d opensmith -At -c 'SELECT version_num FROM alembic_version')"
echo "alembic_version=$MIG"
[ "$MIG" = "0002_security_hardening" ]
docker compose exec -T postgres psql -U opensmith -d opensmith -At -c "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename" | tee "$EVID/tables.txt"
grep -qx 'audit_events' "$EVID/tables.txt"
grep -qx 'rate_limit_buckets' "$EVID/tables.txt"
echo "--- web + API health over the Linux stack"
curl -fsS -o "$EVID/index.html" -w 'web_http=%{http_code} bytes=%{size_download}\n' http://127.0.0.1:29180/
grep -q 'OpenSmith' "$EVID/index.html"
curl -fsS http://127.0.0.1:29180/api/v1/health; echo
curl -fsS http://127.0.0.1:29100/api/v1/health; echo
curl -fsS http://127.0.0.1:29180/api/v1/meta | python3 -c 'import json,sys; d=json.load(sys.stdin); print("meta:", {k:d.get(k) for k in ("version","data_format_version","bootstrap_required")}); assert d["version"]=="0.1.1"'
echo "--- image IDs on the isolated stack"
docker image inspect opensmith-api:0.1.1 --format 'api_image={{.Id}} created={{.Created}}' | tee "$EVID/images.txt"
docker image inspect opensmith-web:0.1.1 --format 'web_image={{.Id}} created={{.Created}}' | tee -a "$EVID/images.txt"
pass

# --------------------------------------------------------------------------- #
# 3. real data via HTTP batch ingestion + OTLP/HTTP JSON, feedback
# --------------------------------------------------------------------------- #
step "03-api-data-ingestion"
python3 tests/v011/linux/api_checks.py create > "$EVID/create.json"
cat "$EVID/create.json"
python3 - "$EVID/create.json" "$EVID/state.json" <<'PY'
import json, sys, urllib.request
c = json.load(open(sys.argv[1])); s = json.load(open(sys.argv[2]))
assert c["event"] == "create" and len(c["runs"]) == 2, c
assert s["trace_id"] and s["project_id"] and s["feedback_id"], s
assert s["otlp"].get("attempted") is True, s["otlp"]
print("INGEST_OK: batch trace with 2 runs persisted via API; feedback id=%s; otlp=%s" % (s["feedback_id"], s["otlp"].get("persisted")))
PY
echo "--- waiting for feedback row (worker/synchronous) and collecting row counts"
for i in $(seq 1 30); do
  if counts > "$EVID/counts-baseline.txt" && grep -q '^feedback|' "$EVID/counts-baseline.txt"; then break; fi
  sleep 1
done
cat "$EVID/counts-baseline.txt"
stable_only "$EVID/counts-baseline.txt" > "$EVID/counts-baseline-stable.txt"
grep -q '^runs|' "$EVID/counts-baseline-stable.txt"
echo "--- stable baseline counts"; cat "$EVID/counts-baseline-stable.txt"
pass

# --------------------------------------------------------------------------- #
# 4. encrypted .sh backup
# --------------------------------------------------------------------------- #
step "04-backup-sh-encrypted"
KEY="$HOME/.opensmith-v011-linux-backup-key"
bash scripts/generate-backup-key.sh --out "$KEY" | tee "$EVID/keygen.txt"
echo "key file mode: $(stat -c '%a' "$KEY")"
[ "$(stat -c '%a' "$KEY")" = "600" ]
bash scripts/backup.sh "$EVID/backups" --key-file "$KEY" | tee "$EVID/backup-output.txt"
grep -q 'Encrypted backup created and verified' "$EVID/backup-output.txt"
grep -q 'Row-count verification' "$EVID/backup-output.txt" 2>/dev/null || true
BACKUP="$(find "$EVID/backups" -maxdepth 1 -name '*.osmbackup' -type f | head -n 1)"
[ -n "$BACKUP" ] && [ -s "$BACKUP" ]
echo "$BACKUP" > "$EVID/backup-path.txt"
echo "backup=$BACKUP ($(wc -c < "$BACKUP" | tr -d ' ') bytes)"
python3 - "$BACKUP" "$EVID/state.json" "$KEY" "$EVID/backup-inspect.json" <<'PY'
import hashlib, json, re, sys
path, state_path, key_path, out_path = sys.argv[1:5]
state = json.load(open(state_path))
key_hex = open(key_path).read().strip()
data = open(path, "rb").read()
magic = b"OPENSMITH-BACKUP-ENC-V1\n"
assert data.startswith(magic), "bad magic"
nl = data.index(b"\n", len(magic))
header = json.loads(data[len(magic):nl])
for label, needle in (("PGDMP", b"PGDMP"), ("payload_magic", b"OPENSMITH-BACKUP-PAYLOAD-V1"),
                      ("project_name", state["project_name"].encode()), ("admin_email", state["admin_email"].encode()),
                      ("CREATE TABLE", b"CREATE TABLE"), ("manifest", b"opensmith-backup-manifest"),
                      ("key_material", key_hex.encode()), ("scrypt", b"scrypt")):
    assert needle not in data, "ciphertext exposes %s" % label
kid = hashlib.sha256(bytes.fromhex(key_hex)).hexdigest()[:16]
assert header["key_id"] == kid, (header["key_id"], kid)
assert header["cipher"] == "aes-256-cbc" and header["mac"] == "hmac-sha256" and header["kdf"] == "pbkdf2-hmac-sha256" and header["iterations"] == 600000, header
res = {"file": path, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "header": header,
       "plaintext_markers_found": [], "checks": {"starts_with_encrypted_magic": True, "no_PGDMP": True,
       "no_payload_or_manifest": True, "no_project_name_or_admin_email": True, "no_key_material": True,
       "header_key_id_matches_key": True}}
open(out_path, "w").write(json.dumps(res, indent=2))
print("BACKUP_INSPECT_OK: ciphertext %d bytes, key_id=%s, no plaintext markers" % (len(data), kid))
PY
pass

# --------------------------------------------------------------------------- #
# 5. mutate the database (API), prove state differs from backup
# --------------------------------------------------------------------------- #
step "05-mutate"
python3 tests/v011/linux/api_checks.py mutate | tee "$EVID/mutate.json"
counts > "$EVID/counts-after-mutation.txt"
stable_only "$EVID/counts-after-mutation.txt" > "$EVID/counts-after-mutation-stable.txt"
echo "--- diff baseline vs mutated (expected non-empty)"
if diff -u "$EVID/counts-baseline-stable.txt" "$EVID/counts-after-mutation-stable.txt" > "$EVID/counts-diff-mutation.txt"; then
  echo "ERROR: mutation did not change stable counts"; exit 1
else
  cat "$EVID/counts-diff-mutation.txt"; ok "state differs from backup (as intended)"
fi
pass

# --------------------------------------------------------------------------- #
# 6. encrypted .sh restore + verification
# --------------------------------------------------------------------------- #
step "06-restore-sh-encrypted"
RESTORE_T0=$(date +%s)
bash scripts/restore.sh "$BACKUP" --force --key-file "$KEY" | tee "$EVID/restore-output.txt"
echo "restore elapsed: $(( $(date +%s) - RESTORE_T0 ))s"
grep -q 'Row-count verification passed' "$EVID/restore-output.txt"
grep -q 'Restore complete; API /ready is ok.' "$EVID/restore-output.txt"
python3 tests/v011/linux/api_checks.py verify --label restored > "$EVID/verify-restored.json"
cat "$EVID/verify-restored.json"
python3 - "$EVID/verify-restored.json" <<'PY'
import json, sys
v = json.load(open(sys.argv[1]))
assert v["admin_login_ok"] and v["project_restored"] and v["intruder_project_absent"], v
assert v["api_key_replay_http"] == 202 and v["api_key_replay_replayed"] is True, v
assert v["child_status"] == "succeeded" and len(v["runs_restored"]) == 2, v
assert v["web_http"] == 200, v
assert v["ready"]["status"] == "ok", v
print("RESTORE_VERIFY_OK: data, manifest counts, /ready, API key replay")
PY
counts > "$EVID/counts-after-restore.txt"
stable_only "$EVID/counts-after-restore.txt" > "$EVID/counts-after-restore-stable.txt"
diff -u "$EVID/counts-baseline-stable.txt" "$EVID/counts-after-restore-stable.txt" | tee "$EVID/counts-diff-restore.txt"
echo "stable counts after restore == baseline (empty diff above)"
pass

# --------------------------------------------------------------------------- #
# 7. restart persistence: full stack stop (volume kept) + up
# --------------------------------------------------------------------------- #
step "07-restart-persistence"
echo "--- docker compose down (no -v: named volume retained)"
docker compose down --remove-orphans
docker volume inspect opensmith_v011_linux_pg --format 'volume={{.Name}} created={{.CreatedAt}} mountpoint={{.Mountpoint}}' | tee "$EVID/volume.txt"
[ "$(docker ps -q --filter 'label=com.docker.compose.project=opensmith-v011-linux')" = "" ] && echo "all isolated containers stopped/removed"
echo "--- docker compose up -d (no rebuild; same images + volume)"
docker compose up -d
wait_ready
cat "$EVID/ready-last.json"; echo
python3 tests/v011/linux/api_checks.py verify --label persistence > "$EVID/verify-persistence.json"
cat "$EVID/verify-persistence.json"
python3 - "$EVID/verify-persistence.json" <<'PY'
import json, sys
v = json.load(open(sys.argv[1]))
assert v["admin_login_ok"] and v["project_restored"] and v["intruder_project_absent"], v
assert v["api_key_replay_http"] == 202 and v["api_key_replay_replayed"] is True, v
assert v["child_status"] == "succeeded" and len(v["runs_restored"]) == 2 and v["web_http"] == 200, v
print("PERSISTENCE_OK: data, API key and admin session survive full stack stop/start")
PY
counts > "$EVID/counts-after-restart.txt"
stable_only "$EVID/counts-after-restart.txt" > "$EVID/counts-after-restart-stable.txt"
diff -u "$EVID/counts-baseline-stable.txt" "$EVID/counts-after-restart-stable.txt" | tee "$EVID/counts-diff-restart.txt"
docker compose ps --format '{{.Name}} | {{.Service}} | {{.State}} | {{.Health}}' | tee "$EVID/compose-ps-after-restart.txt"
pass

# --------------------------------------------------------------------------- #
# 8. clean stop
# --------------------------------------------------------------------------- #
step "08-clean-stop"
docker compose down --remove-orphans
if [ -n "$(docker ps -aq --filter 'label=com.docker.compose.project=opensmith-v011-linux')" ]; then echo "isolated containers still present"; docker ps -a --filter 'label=com.docker.compose.project=opensmith-v011-linux'; exit 1; fi
echo "isolated stack stopped cleanly (containers + network removed; named volume opensmith_v011_linux_pg retained for inspection)"
docker volume inspect opensmith_v011_linux_pg --format 'retained_volume={{.Name}}' | tee -a "$EVID/volume.txt"
cur="$(sha256sum .env | cut -d' ' -f1)"; cur_mtime="$(stat -c '%Y' .env)"
[ "$cur" = "$ENV_SHA_BEFORE" ] && [ "$cur_mtime" = "$ENV_MTIME_BEFORE" ]
echo ".env unchanged (sha256 match, mtime match)"
pass

# --------------------------------------------------------------------------- #
# 9. final main-stack guard
# --------------------------------------------------------------------------- #
step "09-main-stack-untouched"
MAIN_WEB2="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 http://127.0.0.1:18080/api/v1/health)"
MAIN_API2="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 http://127.0.0.1:18000/api/v1/health)"
MAIN_PG_ID2="$(docker ps -q --filter 'name=^/opensmith-postgres-1$')"
MAIN_PG_STARTED2="$(docker inspect --format '{{.State.StartedAt}}' "$MAIN_PG_ID2")"
MAIN_PG_VOL2="$(docker volume inspect opensmith_pgdata --format '{{.CreatedAt}}')"
MAIN_API_IMAGE2="$(docker inspect --format '{{.Config.Image}}' "$(docker ps -q --filter 'name=^/opensmith-api-1$')")"
echo "main web=$MAIN_WEB2 api=$MAIN_API2 pg_container=$MAIN_PG_ID2 pg_started=$MAIN_PG_STARTED2 api_image=$MAIN_API_IMAGE2"
[ "$MAIN_WEB2" = "200" ] && [ "$MAIN_API2" = "200" ]
[ "$MAIN_PG_ID2" = "$MAIN_PG_ID" ] && [ "$MAIN_PG_STARTED2" = "$MAIN_PG_STARTED" ] && [ "$MAIN_PG_VOL2" = "$MAIN_PG_VOL" ] && [ "$MAIN_API_IMAGE2" = "$MAIN_API_IMAGE" ]
python3 - "$EVID/main-before.json" "$EVID/main-after.json" "$MAIN_WEB2" "$MAIN_API2" "$MAIN_PG_ID2" "$MAIN_PG_STARTED2" "$MAIN_PG_VOL2" "$MAIN_API_IMAGE2" <<'PY'
import json, sys
before = json.load(open(sys.argv[1]))
after = {"web_18080": int(sys.argv[3]), "api_18000": int(sys.argv[4]), "pg_container_id": sys.argv[5],
         "pg_started_at": sys.argv[6], "pg_volume_created_at": sys.argv[7], "api_image": sys.argv[8]}
assert before == after, (before, after)
open(sys.argv[2], "w").write(json.dumps({"before": before, "after": after, "main_stack_untouched": True}, indent=2))
print("MAIN_STACK_UNTOUCHED: 18080/18000 healthy, postgres container/start time and volume creation time unchanged")
PY
pass

# --------------------------------------------------------------------------- #
# summary
# --------------------------------------------------------------------------- #
trap - ERR
FINISHED_UTC="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
python3 - "$STEPS_FILE" "$EVID/results.json" "$STARTED_UTC" "$FINISHED_UTC" <<'PY'
import json, sys
steps = []
for line in open(sys.argv[1]):
    parts = line.rstrip("\n").split("\t")
    if len(parts) == 3:
        steps.append({"status": parts[0], "name": parts[1], "duration": parts[2]})
out = {"scope": "Linux/WSL Ubuntu-20.04 isolated Compose project opensmith-v011-linux",
       "started_utc": sys.argv[3], "finished_utc": sys.argv[4], "steps": steps,
       "passed": sum(1 for s in steps if s["status"] == "PASS"),
       "failed": sum(1 for s in steps if s["status"] == "FAIL")}
open(sys.argv[2], "w").write(json.dumps(out, indent=2))
print("SUMMARY: %d passed, %d failed" % (out["passed"], out["failed"]))
sys.exit(0 if out["failed"] == 0 else 1)
PY
echo "LINUX VALIDATION COMPLETE"
