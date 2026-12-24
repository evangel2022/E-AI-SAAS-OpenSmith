#!/usr/bin/env python3
"""OpenSmith backup payload / manifest helper (Python 3 standard library only).

Used by scripts/backup.sh and scripts/restore.sh (Linux/WSL). Windows
PowerShell builds the same structures natively; the formats are defined here:

  payload   := "OPENSMITH-BACKUP-PAYLOAD-V1\n" + <manifest JSON one line> + "\n" + <pg_dump custom bytes>
  manifest  := JSON object with format/manifest_version/created_utc/app_version/tool/
               source/dump{format,bytes,sha256}/tables{name:count}/total_rows
  header    := compact JSON authenticated (as AAD) by the envelope HMAC; see scripts/backup-crypto.mjs

Exit codes: 0 ok, 2 usage, 4 malformed/tampered payload or header, 5 row-count mismatch.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys

PAYLOAD_MAGIC = "OPENSMITH-BACKUP-PAYLOAD-V1"
MANIFEST_FORMAT = "opensmith-backup-manifest"
# Ephemeral runtime tables that are part of the dump (and TOC) but are NOT part
# of manifest row-count verification: the restarted worker writes a fresh
# heartbeat row before the post-restore count check, so its count legitimately
# changes during a restore. They are still restored and still TOC-checked.
EXCLUDED_TABLES = ["worker_heartbeats"]
EXCLUDED_REASON = (
    "ephemeral worker liveness rows: the restarted worker registers a new heartbeat row "
    "before post-restore count verification, so the count is not stable across restore"
)
ENVELOPE_MAGIC = "OPENSMITH-BACKUP-ENC-V1"
HEADER_FORMAT = "opensmith-encrypted-backup"
ENVELOPE_VERSION = 1
ENC = "openssl-salted-v1"
ITERATIONS = 600000


def fail(message, code=4):
    sys.stderr.write("ERROR: %s\n" % message)
    sys.exit(code)


def read_bytes(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError as exc:
        fail("cannot read %s: %s" % (path, exc), 2)


def write_bytes(path, data, mode=0o600):
    try:
        with open(path, "wb") as fh:
            fh.write(data)
    except OSError as exc:
        fail("cannot write %s: %s" % (path, exc), 2)


def read_json(path):
    try:
        return json.loads(read_bytes(path).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        fail("%s is not valid JSON: %s" % (path, exc), 4)


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def read_counts(path):
    counts = {}
    for raw in read_bytes(path).decode("utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        if "|" not in line:
            fail("malformed row-count line: %r" % line, 2)
        name, value = line.rsplit("|", 1)
        try:
            counts[name] = int(value)
        except ValueError:
            fail("malformed row count for %r: %r" % (name, value), 2)
    if not counts:
        fail("row-count file is empty", 2)
    return counts


def cmd_manifest(args):
    counts = read_counts(args.counts)
    for excluded in EXCLUDED_TABLES:
        counts.pop(excluded, None)
    dump = read_bytes(args.dump)
    if not dump.startswith(b"PGDMP"):
        fail("dump is not a PostgreSQL custom-format archive (missing PGDMP magic)", 4)
    manifest = {
        "format": MANIFEST_FORMAT,
        "manifest_version": 1,
        "created_utc": args.created,
        "app_version": args.app_version,
        "tool": args.tool,
        "source": {
            "compose_project": args.project,
            "database": args.database,
            "migration": args.migration,
        },
        "dump": {
            "format": "pg_dump-custom",
            "bytes": len(dump),
            "sha256": sha256_hex(dump),
        },
        "row_counts_scope": "all base tables in PostgreSQL schema public except excluded_tables",
        "tables": {name: counts[name] for name in sorted(counts)},
        "excluded_tables": list(EXCLUDED_TABLES),
        "excluded_reason": EXCLUDED_REASON,
        "total_rows": sum(counts.values()),
    }
    write_bytes(args.out, (json.dumps(manifest, separators=(",", ":")) + "\n").encode("utf-8"))


def cmd_header(args):
    header = {
        "format": HEADER_FORMAT,
        "version": ENVELOPE_VERSION,
        "cipher": "aes-256-cbc",
        "mac": "hmac-sha256",
        "kdf": "pbkdf2-hmac-sha256",
        "iterations": ITERATIONS,
        "digest": "sha256",
        "key_id": args.key_id,
        "created_utc": args.created,
        "app_version": args.app_version,
        "payload_format": "opensmith-backup-payload-v1",
        "enc": ENC,
    }
    write_bytes(args.out, (json.dumps(header, separators=(",", ":")) + "\n").encode("utf-8"))


def cmd_header_field(args):
    header = read_json(args.file)
    if not isinstance(header, dict) or args.field not in header:
        fail("header field %r is missing" % args.field, 4)
    value = header[args.field]
    if isinstance(value, (dict, list)):
        sys.stdout.write(json.dumps(value, separators=(",", ":")))
    else:
        sys.stdout.write(str(value))


def cmd_header_validate(args):
    header = read_json(args.file)
    if not isinstance(header, dict):
        fail("header is not a JSON object", 4)
    expected = {
        "format": HEADER_FORMAT,
        "version": ENVELOPE_VERSION,
        "cipher": "aes-256-cbc",
        "mac": "hmac-sha256",
        "kdf": "pbkdf2-hmac-sha256",
        "iterations": ITERATIONS,
        "digest": "sha256",
        "payload_format": "opensmith-backup-payload-v1",
        "enc": ENC,
    }
    for key, want in expected.items():
        if header.get(key) != want:
            fail("unsupported backup header: %s=%r (expected %r)" % (key, header.get(key), want), 4)
    key_id = header.get("key_id")
    if not isinstance(key_id, str) or len(key_id) != 16 or any(c not in "0123456789abcdef" for c in key_id):
        fail("backup header key_id is malformed", 4)


def cmd_pack(args):
    manifest_raw = read_bytes(args.manifest).strip()
    if b"\n" in manifest_raw or b"\r" in manifest_raw:
        fail("manifest must be a single line", 2)
    try:
        manifest = json.loads(manifest_raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        fail("manifest is not valid JSON: %s" % exc, 2)
    dump = read_bytes(args.dump)
    dump_meta = manifest.get("dump") or {}
    if dump_meta.get("bytes") != len(dump):
        fail("manifest dump.bytes does not match the dump file", 4)
    if dump_meta.get("sha256") != sha256_hex(dump):
        fail("manifest dump.sha256 does not match the dump file", 4)
    payload = PAYLOAD_MAGIC.encode("ascii") + b"\n" + manifest_raw + b"\n" + dump
    write_bytes(args.out, payload)


def cmd_unpack(args):
    payload = read_bytes(args.payload)
    first_nl = payload.find(b"\n")
    if first_nl < 0 or payload[:first_nl].decode("ascii", "replace") != PAYLOAD_MAGIC:
        fail("decrypted payload has an unexpected format (bad magic)", 4)
    second_nl = payload.find(b"\n", first_nl + 1)
    if second_nl < 0:
        fail("decrypted payload manifest line is not terminated", 4)
    try:
        manifest_raw = payload[first_nl + 1:second_nl].decode("utf-8")
        manifest = json.loads(manifest_raw)
    except (ValueError, UnicodeDecodeError) as exc:
        fail("decrypted manifest is not valid JSON: %s" % exc, 4)
    if not isinstance(manifest, dict) or manifest.get("format") != MANIFEST_FORMAT:
        fail("decrypted payload does not contain an OpenSmith backup manifest", 4)
    if manifest.get("manifest_version") != 1:
        fail("unsupported backup manifest version: %r" % manifest.get("manifest_version"), 4)
    dump = payload[second_nl + 1:]
    dump_meta = manifest.get("dump") or {}
    if not isinstance(dump_meta, dict):
        fail("manifest dump metadata is malformed", 4)
    if dump_meta.get("bytes") != len(dump):
        fail("dump size mismatch: manifest says %r bytes, payload has %d" % (dump_meta.get("bytes"), len(dump)), 4)
    actual = sha256_hex(dump)
    if dump_meta.get("sha256") != actual:
        fail("dump SHA-256 mismatch: manifest says %r, payload has %s" % (dump_meta.get("sha256"), actual), 4)
    if not dump.startswith(b"PGDMP"):
        fail("restored payload is not a PostgreSQL custom-format dump", 4)
    tables = manifest.get("tables")
    if not isinstance(tables, dict) or not tables:
        fail("manifest contains no table row counts", 4)
    for name, count in tables.items():
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            fail("manifest row count for %r is invalid" % name, 4)
    write_bytes(args.dump, dump)
    write_bytes(args.manifest_out, (json.dumps(manifest, separators=(",", ":")) + "\n").encode("utf-8"))


def _toc_table_names(toc_text):
    """Extract base-table names in schema public from `pg_restore --list` output.

    TOC lines look like:
      215; 1259 16385 TABLE public alembic_version opensmith
      3669; 0 16385 TABLE DATA public alembic_version opensmith
    Only the TABLE (definition) entries are returned, not TABLE DATA / indexes.
    """
    names = set()
    for raw in toc_text.splitlines():
        line = raw.strip()
        if not line or ";" not in line:
            continue
        fields = line.split()
        # ["215;", "1259", "16385", "TABLE", "public", "alembic_version", "opensmith"]
        if len(fields) >= 6 and fields[3] == "TABLE" and fields[4] == "public":
            name = fields[5].strip('"')
            if name:
                names.add(name)
    return names


def cmd_toc_tables(args):
    toc = read_bytes(args.toc).decode("utf-8", "replace")
    names = _toc_table_names(toc)
    if not names:
        fail("could not find any TABLE entries for schema public in the pg_restore TOC", 4)
    for name in sorted(names):
        sys.stdout.write(name + "\n")


def cmd_manifest_tables(args):
    """Tables that must be present in the dump TOC: manifest tables + excluded tables."""
    manifest = read_json(args.manifest)
    tables = manifest.get("tables") if isinstance(manifest, dict) else None
    if not isinstance(tables, dict) or not tables:
        fail("manifest has no tables map", 4)
    excluded = manifest.get("excluded_tables") or []
    for name in sorted(set(tables) | set(excluded)):
        sys.stdout.write(name + "\n")


def cmd_extra_tables(args):
    """Print actual tables that are NOT part of the backup (to be dropped)."""
    expected = _toc_table_names(read_bytes(args.toc).decode("utf-8", "replace"))
    if not expected:
        fail("could not find any TABLE entries for schema public in the pg_restore TOC", 4)
    actual = read_counts(args.actual)
    for name in sorted(actual):
        if name not in expected:
            sys.stdout.write(name + "\n")


def cmd_compare(args):
    manifest = read_json(args.manifest)
    expected = manifest.get("tables") if isinstance(manifest, dict) else None
    if not isinstance(expected, dict):
        fail("manifest has no tables map", 4)
    actual = read_counts(args.counts)
    excluded = set(manifest.get("excluded_tables") or [])
    problems = []
    for name in sorted(expected):
        if name not in actual:
            problems.append("missing table %r: expected %s rows, table not found" % (name, expected[name]))
        elif actual[name] != expected[name]:
            problems.append("table %r: expected %s rows, found %s" % (name, expected[name], actual[name]))
    for name in sorted(actual):
        if name not in expected and name not in excluded:
            problems.append("unexpected extra table %r with %s rows (not in backup manifest)" % (name, actual[name]))
    if problems:
        for problem in problems:
            sys.stderr.write("COUNT_MISMATCH: %s\n" % problem)
        sys.stderr.write(
            "ERROR: post-restore row-count verification failed: %d difference(s) from the backup manifest\n"
            % len(problems)
        )
        sys.exit(5)
    total = sum(expected.values())
    sys.stdout.write(
        "Row-count verification passed: %d tables, %d rows match the backup manifest.\n"
        % (len(expected), total)
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("manifest")
    p.add_argument("--counts", required=True)
    p.add_argument("--dump", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--created", required=True)
    p.add_argument("--app-version", required=True)
    p.add_argument("--migration", required=True)
    p.add_argument("--project", required=True)
    p.add_argument("--database", required=True)
    p.add_argument("--tool", required=True)
    p.set_defaults(func=cmd_manifest)

    p = sub.add_parser("header")
    p.add_argument("--key-id", required=True)
    p.add_argument("--created", required=True)
    p.add_argument("--app-version", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_header)

    p = sub.add_parser("header-field")
    p.add_argument("--file", required=True)
    p.add_argument("--field", required=True)
    p.set_defaults(func=cmd_header_field)

    p = sub.add_parser("header-validate")
    p.add_argument("--file", required=True)
    p.set_defaults(func=cmd_header_validate)

    p = sub.add_parser("pack")
    p.add_argument("--manifest", required=True)
    p.add_argument("--dump", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_pack)

    p = sub.add_parser("unpack")
    p.add_argument("--payload", required=True)
    p.add_argument("--dump", required=True)
    p.add_argument("--manifest-out", required=True)
    p.set_defaults(func=cmd_unpack)

    p = sub.add_parser("compare")
    p.add_argument("--manifest", required=True)
    p.add_argument("--counts", required=True)
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("toc-tables")
    p.add_argument("--toc", required=True)
    p.set_defaults(func=cmd_toc_tables)

    p = sub.add_parser("manifest-tables")
    p.add_argument("--manifest", required=True)
    p.set_defaults(func=cmd_manifest_tables)

    p = sub.add_parser("extra-tables")
    p.add_argument("--toc", required=True)
    p.add_argument("--actual", required=True)
    p.set_defaults(func=cmd_extra_tables)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
