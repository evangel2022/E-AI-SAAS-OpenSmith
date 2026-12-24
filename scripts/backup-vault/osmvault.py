#!/usr/bin/env python3
"""OpenSmith local backup key vault, key rotation and transport-neutral offsite tooling.

This is a LOCAL, single-operator vault for the OpenSmith encrypted backup key
file (32 random bytes, 64 hex chars, see scripts/generate-backup-key.sh).  It is
deliberately NOT an enterprise KMS/HSM: there is no network service, no HSM,
no hardware-backed key, no multi-person approval, no external KMS / Secret
Manager integration and no cloud upload.  See scripts/backup-vault/README.md.

What it does provide (stdlib + OpenSSL CLI, runs on Linux/WSL and - for key
generation/listing/checking - on Windows Python):

  generate / import-key / list / check / fingerprint / retire-key
  backup-key / recover-key / new-passphrase
  verify-backup
  rotate
  offsite-push / offsite-verify / offsite-list / offsite-select / offsite-prune

Security notes:
  * key material is never printed: only the non-secret key_id (= first 16 hex
    chars of SHA-256(raw 32-byte key), identical to the key id used by the
    existing backup/restore scripts) and file paths are shown;
  * key files and the passphrase-encrypted key backup are owner-only (POSIX
    0600, parent dir 0700; Windows icacls restricted to the current user);
  * the passphrase is only read from an owner-only file or the environment -
    never from argv, and it is never written to metadata, logs or output;
  * rotation stages plaintext briefly in a private 0700/0600 temp directory on
    the vault host (see rotate --help and the README for the caveat);
  * the offsite simulation is a separate local directory (manifest + versioned
    encrypted objects).  It is NOT a cloud/remote copy.

Exit codes: 0 ok; 1 general; 2 usage/config/precondition; 3 wrong passphrase
or wrong key; 4 tampered/corrupt/unsupported data; 5 verification mismatch.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

VAULT_FORMAT = "opensmith-local-key-vault"
VAULT_VERSION = 1
KEY_BACKUP_MAGIC = "OPENSMITH-KEY-BACKUP-V1"
ENVELOPE_MAGIC = "OPENSMITH-BACKUP-ENC-V1"
PAYLOAD_MAGIC = "OPENSMITH-BACKUP-PAYLOAD-V1"
MANIFEST_FORMAT = "opensmith-backup-manifest"
HEADER_FORMAT = "opensmith-encrypted-backup"
OFFSITE_FORMAT = "opensmith-offsite-manifest"
OFFSITE_VERSION = 1
PBKDF2_ITERATIONS = 600000
KEY_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
KEY_ID_RE = re.compile(r"^[0-9a-f]{16}$")
MIN_PASSPHRASE_LEN = 12
TOOL = "opensmith-backup-vault/1.0.0"
DEFAULT_KEEP = 3
GENERIC_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class VaultError(Exception):
    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utcstamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def default_vault() -> Path:
    env = os.environ.get("OPENSMITH_VAULT_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".opensmith-backup-vault"


def check_safe_path(path: Path, what: str = "path", allow_repo_tmp: bool = True) -> Path:
    """Refuse key material / key backups / evidence inside backups, artifacts, .git.

    Inside the repository only the git-ignored .tmp/ directory is allowed (and
    only if allow_repo_tmp); prefer a path outside the repository, e.g. under
    the user's home directory on a native POSIX filesystem.
    """
    p = Path(path).expanduser().resolve()
    repo = repo_root().resolve()
    for forbidden in (repo / ".git", repo / "artifacts", repo / "backups"):
        if p == forbidden or forbidden in p.parents:
            raise VaultError(
                "refusing to use %s inside %s: %s (keys/key backups/offsite copies must "
                "not be stored in git, backups/ or evidence artifacts)" % (what, forbidden, p),
                2,
            )
    if p == repo or repo in p.parents:
        tmp = repo / ".tmp"
        if not (allow_repo_tmp and (p == tmp or tmp in p.parents)):
            raise VaultError(
                "refusing to use %s inside the git working tree at a non-ignored path: %s; "
                "use a path outside the repository or the ignored .tmp/ directory" % (what, p),
                2,
            )
    return p


def ensure_private_dir(path: Path, what: str = "directory") -> Path:
    path = check_safe_path(path, what)
    if not path.exists():
        path.mkdir(parents=True, mode=0o700)
    if not path.is_dir():
        raise VaultError("%s exists but is not a directory: %s" % (what, path), 2)
    if os.name == "nt":
        _win_restrict(path, is_dir=True)
    else:
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
        issues = _posix_perm_issues(path)
        if issues:
            raise VaultError("insecure %s %s: %s" % (what, path, "; ".join(issues)), 1)
    return path


def _posix_perm_issues(path: Path) -> list:
    issues = []
    st = os.stat(path)
    mode = stat.S_IMODE(st.st_mode)
    if hasattr(os, "geteuid") and st.st_uid != os.geteuid():
        issues.append("owner uid %d is not the current user %d" % (st.st_uid, os.geteuid()))
    if mode & 0o077:
        issues.append("mode %04o grants group/other access (expected owner-only, e.g. 600/700)" % mode)
    return issues


# -- Windows ACL checks (best effort; the tested drill path is POSIX/WSL) ---- #
def _win_principals() -> list:
    allowed = []
    user = os.environ.get("USERNAME", "")
    domain = os.environ.get("USERDOMAIN", "")
    if user:
        allowed.append(user)
        if domain:
            allowed.append(domain + "\\" + user)
    # "OWNER RIGHTS" is a pseudo-principal icacls adds when inheritance is
    # removed; it only grants the owner, so it is acceptable.
    allowed += ["SYSTEM", "NT AUTHORITY\\SYSTEM", "Administrators", "BUILTIN\\Administrators", "OWNER RIGHTS"]
    return allowed


_WIN_BROAD = (
    "everyone", "builtin\\users", "nt authority\\authenticated users",
    "authenticated users", "nt authority\\users", "builtin\\guests", "guest",
)


def _win_acl_issues(path: Path) -> list:
    if os.name != "nt":
        return []
    try:
        res = subprocess.run(["icacls", str(path)], capture_output=True, text=True, timeout=30)
    except Exception as exc:  # noqa: BLE001
        return ["could not run icacls: %s" % exc]
    if res.returncode != 0:
        return ["icacls failed: %s" % (res.stderr or "").strip()[:200]]
    allowed = [a.lower() for a in _win_principals()]
    issues = []
    seen = 0
    for line in (res.stdout or "").splitlines():
        # The first icacls line is "<path> <principal>:(perms)"; strip the path.
        if line and not line[0].isspace():
            for prefix in (str(path), '"' + str(path) + '"'):
                if line.startswith(prefix):
                    line = line[len(prefix):]
                    break
        m = re.match(r"^\s*(.+?):((?:\([^)]*\))+)\s*$", line)
        if not m:
            continue
        principal = m.group(1).strip()
        low = principal.lower()
        if low in ("successfully processed",):
            continue
        seen += 1
        if low in _WIN_BROAD:
            issues.append("ACL grants access to broad principal %r" % principal)
        elif low not in allowed:
            issues.append("ACL grants access to unexpected principal %r" % principal)
    if seen == 0:
        issues.append("could not parse icacls output for %s" % path)
    return issues


def _win_restrict(path: Path, is_dir: bool = False) -> None:
    if os.name != "nt":
        return
    user = os.environ.get("USERNAME", "")
    if not user:
        raise VaultError("cannot determine current Windows user for icacls", 1)
    grant = "%s:(OI)(CI)F" % user if is_dir else "%s:F" % user
    res = subprocess.run(
        ["icacls", str(path), "/inheritance:r", "/grant:r", grant],
        capture_output=True, text=True, timeout=30,
    )
    if res.returncode != 0:
        raise VaultError("icacls failed for %s: %s" % (path, (res.stderr or "").strip()[:200]), 1)


def path_perm_issues(path: Path) -> list:
    if os.name == "nt":
        issues = _win_acl_issues(path)
        # icacls reports inheritance flags too; restrict-to-user output is the
        # documented Windows path.  Only flag broad/unexpected principals.
        return issues
    return _posix_perm_issues(path)


# --------------------------------------------------------------------------- #
# key material
# --------------------------------------------------------------------------- #
def key_id_of(key_hex: str) -> str:
    return hashlib.sha256(bytes.fromhex(key_hex)).hexdigest()[:16]


def read_key_file(path: Path) -> tuple:
    p = Path(path).expanduser()
    if not p.is_file():
        raise VaultError("key file not found: %s" % p, 2)
    try:
        raw = p.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise VaultError("cannot read key file %s: %s" % (p, exc), 2)
    key_hex = raw.lower()
    if not KEY_HEX_RE.match(key_hex):
        raise VaultError(
            "invalid key file %s: expected 32 random bytes as 64 lowercase hex characters" % p, 2
        )
    return key_hex, key_id_of(key_hex)


def write_private_file(path: Path, data: bytes, force: bool = False) -> Path:
    """Atomically write an owner-only (0600) file; never overwrites unless force."""
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not force:
        raise VaultError("refusing to overwrite existing file: %s (use --force only if intended)" % path, 1)
    if path.is_dir():
        raise VaultError("target is a directory: %s" % path, 2)
    fd, tmp_name = tempfile.mkstemp(prefix=".osmvault-", dir=str(path.parent))
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, str(path))
    finally:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass
    if os.name == "nt":
        _win_restrict(path, is_dir=False)
    return path


def _writable_tmp_base() -> Path:
    """Pick a writable temp base; some WSL images have a root-owned 0770 /tmp."""
    candidates = [Path(tempfile.gettempdir()), Path("/var/tmp"), Path.home() / ".cache" / "opensmith-vault-tmp"]
    for cand in candidates:
        try:
            cand.mkdir(parents=True, exist_ok=True)
            probe = cand / (".osmprobe-%s" % secrets.token_hex(6))
            probe.write_text("x", encoding="utf-8")
            probe.unlink()
            return cand
        except OSError:
            continue
    raise VaultError("no writable temp directory found (tried tempfile.gettempdir(), /var/tmp, ~/.cache)", 2)


def _new_tmpdir(base: Path = None, prefix: str = "osmvault-") -> Path:
    base = Path(base) if base is not None else _writable_tmp_base()
    base.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(base, 0o700)
    except OSError:
        pass
    d = Path(tempfile.mkdtemp(prefix=prefix, dir=str(base)))
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


# --------------------------------------------------------------------------- #
# vault metadata
# --------------------------------------------------------------------------- #
def _keys_dir(vault: Path) -> Path:
    return vault / "keys"


def _meta_path(vault: Path) -> Path:
    return vault / "vault.json"


def load_meta(vault: Path) -> dict:
    p = _meta_path(vault)
    if not p.exists():
        raise VaultError(
            "vault metadata not found at %s; run 'osmvault.py generate --vault %s' first" % (p, vault), 2
        )
    try:
        meta = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise VaultError("vault metadata is unreadable or corrupt: %s" % exc, 4)
    if not isinstance(meta, dict) or meta.get("format") != VAULT_FORMAT:
        raise VaultError("not an OpenSmith local key vault: %s" % p, 4)
    if not isinstance(meta.get("keys"), list):
        raise VaultError("vault metadata has no key list: %s" % p, 4)
    return meta


def save_meta(vault: Path, meta: dict) -> None:
    meta["updated_utc"] = utcnow()
    data = (json.dumps(meta, indent=2, sort_keys=True) + "\n").encode("utf-8")
    write_private_file(_meta_path(vault), data, force=True)


def vault_key_entry(meta: dict, key_id: str) -> dict:
    for entry in meta.get("keys", []):
        if entry.get("key_id") == key_id:
            return entry
    raise VaultError("key_id %r is not present in the vault" % key_id, 2)


def vault_key_file(vault: Path, key_id: str, meta: dict = None) -> Path:
    meta = meta if meta is not None else load_meta(vault)
    entry = vault_key_entry(meta, key_id)
    f = vault / entry.get("file", "keys/%s.key" % key_id)
    if not f.is_file():
        raise VaultError(
            "key file for %s is missing (%s). The key may have been destroyed or the vault "
            "is incomplete; restore it from the passphrase-encrypted key backup first." % (key_id, f),
            2,
        )
    return f


def _validate_key_entry(vault: Path, entry: dict) -> list:
    issues = []
    kid = entry.get("key_id", "")
    if not KEY_ID_RE.match(kid):
        issues.append("malformed key_id in metadata")
        return issues
    f = vault / entry.get("file", "keys/%s.key" % kid)
    if not f.is_file():
        issues.append("key %s: key file missing at %s" % (kid, f))
        return issues
    try:
        khex, actual = read_key_file(f)
    except VaultError as exc:
        issues.append("key %s: %s" % (kid, exc))
        return issues
    if actual != kid:
        issues.append("key %s: key file fingerprint mismatch (file is %s)" % (kid, actual))
    for issue in path_perm_issues(f):
        issues.append("key %s (%s): %s" % (kid, f, issue))
    return issues


def open_vault(path: Path) -> tuple:
    v = check_safe_path(path, "vault directory")
    if not v.is_dir():
        raise VaultError("vault directory not found: %s" % v, 2)
    return v, load_meta(v)


# --------------------------------------------------------------------------- #
# OpenSSL passphrase helpers / key backup envelope
# --------------------------------------------------------------------------- #
def _require_openssl() -> str:
    exe = shutil.which("openssl")
    if not exe:
        raise VaultError(
            "OpenSSL CLI not found on PATH. It is required for passphrase-encrypted key backups, "
            "envelope verification and rotation (on Windows run these via WSL Ubuntu or install OpenSSL).",
            2,
        )
    return exe


def _openssl_pass_encrypt(passphrase: str, src: Path, dst: Path, tmpdir: Path) -> None:
    openssl = _require_openssl()
    passfile = tmpdir / ("pass-%s" % secrets.token_hex(6))
    try:
        fd = os.open(str(passfile), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, (passphrase + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        res = subprocess.run(
            [openssl, "enc", "-aes-256-cbc", "-pbkdf2", "-iter", str(PBKDF2_ITERATIONS), "-md", "sha256",
             "-salt", "-pass", "file:" + str(passfile), "-in", str(src), "-out", str(dst)],
            capture_output=True, text=True, timeout=300,
        )
        if res.returncode != 0:
            raise VaultError("OpenSSL encryption failed: %s" % (res.stderr or "").strip()[:300], 1)
    finally:
        try:
            passfile.unlink()
        except OSError:
            pass


def _openssl_pass_decrypt(passphrase: str, src: Path, dst: Path, tmpdir: Path) -> None:
    openssl = _require_openssl()
    passfile = tmpdir / ("pass-%s" % secrets.token_hex(6))
    try:
        fd = os.open(str(passfile), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, (passphrase + "\n").encode("utf-8"))
        os.close(fd)
        res = subprocess.run(
            [openssl, "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", str(PBKDF2_ITERATIONS), "-md", "sha256",
             "-pass", "file:" + str(passfile), "-in", str(src), "-out", str(dst)],
            capture_output=True, text=True, timeout=300,
        )
        if res.returncode != 0:
            raise VaultError("OpenSSL decryption failed (wrong passphrase or tampered ciphertext)", 3)
    finally:
        try:
            passfile.unlink()
        except OSError:
            pass


def _keywrap_mac_key(passphrase: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256", passphrase.encode("utf-8"), salt + b"opensmith-key-backup-hmac-v1",
        PBKDF2_ITERATIONS, dklen=32,
    )


def _keybackup_header(key_id: str) -> bytes:
    header = {
        "format": "opensmith-key-backup",
        "version": 1,
        "cipher": "aes-256-cbc",
        "mac": "hmac-sha256",
        "kdf": "pbkdf2-hmac-sha256",
        "iterations": PBKDF2_ITERATIONS,
        "digest": "sha256",
        "hmac_kdf": "pbkdf2-hmac-sha256",
        "hmac_domain": "opensmith-key-backup-hmac-v1",
        "key_id": key_id,
        "created_utc": utcnow(),
        "payload": "opensmith-backup-key-32-bytes",
        "tool": TOOL,
    }
    return (json.dumps(header, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")


def encrypt_key_backup(key_hex: str, passphrase: str, tmpdir: Path) -> bytes:
    key_id = key_id_of(key_hex)
    keyfile = tmpdir / ("key-%s" % secrets.token_hex(6))
    bodyfile = tmpdir / ("keybody-%s" % secrets.token_hex(6))
    try:
        fd = os.open(str(keyfile), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, (key_hex + "\n").encode("ascii"))
        os.close(fd)
        _openssl_pass_encrypt(passphrase, keyfile, bodyfile, tmpdir)
        body = bodyfile.read_bytes()
        if not body.startswith(b"Salted__") or len(body) <= 16:
            raise VaultError("OpenSSL produced an unexpected key-backup ciphertext", 1)
        salt = body[8:16]
        mac_key = _keywrap_mac_key(passphrase, salt)
        line1 = (KEY_BACKUP_MAGIC + "\n").encode("ascii")
        header_line = _keybackup_header(key_id)
        hmac_input = line1 + header_line + body
        tag = hmac.new(mac_key, hmac_input, hashlib.sha256).digest()
        return hmac_input + tag
    finally:
        for f in (keyfile, bodyfile):
            try:
                f.unlink()
            except OSError:
                pass


def parse_key_backup(data: bytes) -> tuple:
    """Parse and structure-check a key backup; returns (header, body, tag, hmac_input, prefix_len)."""
    line1 = (KEY_BACKUP_MAGIC + "\n").encode("ascii")
    if not data.startswith(line1):
        raise VaultError("not an OpenSmith encrypted key backup (bad magic)", 4)
    p1 = len(line1)
    p2 = data.find(b"\n", p1)
    if p2 < 0:
        raise VaultError("key backup header is missing or malformed", 4)
    try:
        header = json.loads(data[p1:p2].decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise VaultError("key backup header is not valid JSON", 4)
    if not isinstance(header, dict):
        raise VaultError("key backup header is not an object", 4)
    expected = {
        "format": "opensmith-key-backup", "version": 1, "cipher": "aes-256-cbc",
        "mac": "hmac-sha256", "kdf": "pbkdf2-hmac-sha256",
        "iterations": PBKDF2_ITERATIONS, "digest": "sha256",
        "hmac_domain": "opensmith-key-backup-hmac-v1",
    }
    for k, want in expected.items():
        if header.get(k) != want:
            raise VaultError("unsupported key backup header: %s=%r" % (k, header.get(k)), 4)
    kid = header.get("key_id")
    if not isinstance(kid, str) or not KEY_ID_RE.match(kid):
        raise VaultError("key backup header key_id is malformed", 4)
    body_full = data[p1:p2 + 1]
    rest = data[p2 + 1:]
    if len(rest) <= 32 + 16:
        raise VaultError("key backup is truncated", 4)
    body = rest[:-32]
    tag = rest[-32:]
    if not body.startswith(b"Salted__"):
        raise VaultError("key backup ciphertext body is malformed", 4)
    hmac_input = data[:len(data) - 32]
    return header, body, tag, hmac_input, p1 + len(body_full)


def decrypt_key_backup(data: bytes, passphrase: str, tmpdir: Path) -> tuple:
    header, body, tag, hmac_input, prefix_len = parse_key_backup(data)
    salt = body[8:16]
    mac_key = _keywrap_mac_key(passphrase, salt)
    calc = hmac.new(mac_key, hmac_input, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, calc):
        raise VaultError(
            "key backup authentication failed: wrong passphrase, or the key backup file was "
            "tampered with / corrupted", 3,
        )
    encbody = tmpdir / ("kb-enc-%s" % secrets.token_hex(6))
    keyout = tmpdir / ("kb-key-%s" % secrets.token_hex(6))
    try:
        encbody.write_bytes(body)
        _openssl_pass_decrypt(passphrase, encbody, keyout, tmpdir)
        key_hex = keyout.read_text(encoding="utf-8").strip().lower()
    finally:
        for f in (encbody, keyout):
            try:
                f.unlink()
            except OSError:
                pass
    if not KEY_HEX_RE.match(key_hex):
        raise VaultError("decrypted key backup does not contain a 32-byte key", 4)
    if key_id_of(key_hex) != header["key_id"]:
        raise VaultError("key backup integrity check failed: recovered key fingerprint does not match header", 4)
    return key_hex, header


def get_passphrase(args) -> str:
    env = os.environ.get("OPENSMITH_VAULT_PASSPHRASE")
    path = getattr(args, "passphrase_file", None)
    if path:
        p = Path(path).expanduser()
        if not p.is_file():
            raise VaultError("passphrase file not found: %s" % p, 2)
        problems = [x for x in path_perm_issues(p) if "owner" in x or "group/other" in x]
        if problems and os.name != "nt":
            raise VaultError(
                "refusing to read passphrase from a file that is not owner-only: %s (%s); chmod 600 it"
                % (p, "; ".join(problems)), 2,
            )
        text = p.read_text(encoding="utf-8").strip()
    elif env:
        text = env.strip()
    else:
        raise VaultError(
            "a passphrase is required: pass --passphrase-file PATH (owner-only file) or set "
            "OPENSMITH_VAULT_PASSPHRASE. The passphrase is never accepted on the command line.",
            2,
        )
    if len(text) < MIN_PASSPHRASE_LEN:
        raise VaultError("passphrase is too short (minimum %d characters)" % MIN_PASSPHRASE_LEN, 2)
    return text


# --------------------------------------------------------------------------- #
# backup envelope (OPENSMITH-BACKUP-ENC-V1) primitives
# --------------------------------------------------------------------------- #
def parse_envelope(data: bytes) -> dict:
    magic = (ENVELOPE_MAGIC + "\n").encode("ascii")
    if not data.startswith(magic):
        if data.startswith(b"PGDMP"):
            raise VaultError("refusing plaintext pg_dump data: not an encrypted .osmbackup envelope", 4)
        raise VaultError("not an encrypted OpenSmith backup (bad magic)", 4)
    p1 = len(magic)
    p2 = data.find(b"\n", p1)
    if p2 < 0:
        raise VaultError("backup envelope header is missing", 4)
    try:
        header = json.loads(data[p1:p2].decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise VaultError("backup envelope header is not valid JSON", 4)
    if not isinstance(header, dict):
        raise VaultError("backup envelope header is not an object", 4)
    expected = {
        "format": HEADER_FORMAT, "version": 1, "cipher": "aes-256-cbc", "mac": "hmac-sha256",
        "kdf": "pbkdf2-hmac-sha256", "iterations": PBKDF2_ITERATIONS, "digest": "sha256",
        "payload_format": "opensmith-backup-payload-v1", "enc": "openssl-salted-v1",
    }
    for k, want in expected.items():
        if header.get(k) != want:
            raise VaultError("unsupported backup header: %s=%r (expected %r)" % (k, header.get(k), want), 4)
    kid = header.get("key_id")
    if not isinstance(kid, str) or not KEY_ID_RE.match(kid):
        raise VaultError("backup envelope key_id is malformed", 4)
    if len(data) <= p2 + 1 + 32 + 16:
        raise VaultError("backup envelope is truncated", 4)
    hmac_input = data[:-32]
    tag = data[-32:]
    encbody = data[p2 + 1:-32]
    if not encbody.startswith(b"Salted__"):
        raise VaultError("backup envelope ciphertext body is malformed", 4)
    return {"header": header, "p1": p1, "p2": p2, "hmac_input": hmac_input, "tag": tag, "encbody": encbody}


def validate_payload(payload: bytes) -> tuple:
    """Validate a decrypted OPENSMITH-BACKUP-PAYLOAD-V1; returns (manifest, dump_bytes)."""
    magic = (PAYLOAD_MAGIC + "\n").encode("ascii")
    if not payload.startswith(magic):
        raise VaultError("decrypted payload has an unexpected format (bad magic)", 4)
    first = len(magic) - 1
    second = payload.find(b"\n", first + 1)
    if second < 0:
        raise VaultError("decrypted payload manifest line is not terminated", 4)
    try:
        manifest = json.loads(payload[first + 1:second].decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise VaultError("decrypted manifest is not valid JSON", 4)
    if not isinstance(manifest, dict) or manifest.get("format") != MANIFEST_FORMAT:
        raise VaultError("decrypted payload is not an OpenSmith backup manifest", 4)
    if manifest.get("manifest_version") != 1:
        raise VaultError("unsupported backup manifest version", 4)
    dump = payload[second + 1:]
    meta = manifest.get("dump") or {}
    if not isinstance(meta, dict):
        raise VaultError("manifest dump metadata is malformed", 4)
    if meta.get("bytes") != len(dump):
        raise VaultError("manifest dump size mismatch", 4)
    if meta.get("sha256") != sha256_bytes(dump):
        raise VaultError("manifest dump SHA-256 mismatch", 4)
    if not dump.startswith(b"PGDMP"):
        raise VaultError("decrypted payload is not a PostgreSQL custom-format dump", 4)
    tables = manifest.get("tables")
    if not isinstance(tables, dict) or not tables:
        raise VaultError("manifest contains no table counts", 4)
    return manifest, dump


def _prepare_key_file(key_hex: str, tmpdir: Path) -> Path:
    if not KEY_HEX_RE.match(key_hex):
        raise VaultError("invalid key material", 2)
    f = tmpdir / ("enc-key-%s" % secrets.token_hex(6))
    fd = os.open(str(f), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.write(fd, (key_hex + "\n").encode("ascii"))
    os.close(fd)
    return f


def decrypt_envelope(data: bytes, key_hex: str, tmpdir: Path, expected_key_id: str = None) -> tuple:
    """Verify HMAC + decrypt an envelope; returns (header, payload_bytes). Raises VaultError(3/4)."""
    env = parse_envelope(data)
    header = env["header"]
    kid = key_id_of(key_hex)
    if expected_key_id is not None and header["key_id"] != expected_key_id:
        raise VaultError("expected key_id %s but backup header says %s" % (expected_key_id, header["key_id"]), 3)
    if header["key_id"] != kid:
        raise VaultError(
            "wrong backup key for this encrypted backup (file key_id %s, supplied key %s)"
            % (header["key_id"], kid), 3,
        )
    calc = hmac.new(bytes.fromhex(key_hex), env["hmac_input"], hashlib.sha256).digest()
    if not hmac.compare_digest(env["tag"], calc):
        raise VaultError(
            "backup integrity check failed: HMAC-SHA256 mismatch (file was tampered with or corrupted)", 4
        )
    encfile = tmpdir / ("env-enc-%s" % secrets.token_hex(6))
    payloadfile = tmpdir / ("env-payload-%s" % secrets.token_hex(6))
    try:
        encfile.write_bytes(env["encbody"])
        passfile = tmpdir / ("env-pass-%s" % secrets.token_hex(6))
        try:
            fd = os.open(str(passfile), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.write(fd, (key_hex + "\n").encode("ascii"))
            os.close(fd)
            openssl = _require_openssl()
            res = subprocess.run(
                [openssl, "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", str(PBKDF2_ITERATIONS),
                 "-md", "sha256", "-pass", "file:" + str(passfile), "-in", str(encfile), "-out", str(payloadfile)],
                capture_output=True, text=True, timeout=600,
            )
            if res.returncode != 0:
                raise VaultError("decryption failed after successful integrity check", 4)
        finally:
            try:
                passfile.unlink()
            except OSError:
                pass
        payload = payloadfile.read_bytes()
    finally:
        for f in (encfile, payloadfile):
            try:
                f.unlink()
            except OSError:
                pass
    validate_payload(payload)
    return header, payload


def build_envelope(payload: bytes, key_hex: str, app_version: str, created_utc: str, extra_header: dict = None) -> tuple:
    """Encrypt payload into a valid OPENSMITH-BACKUP-ENC-V1 envelope; returns (bytes, header)."""
    key_id = key_id_of(key_hex)
    header = {
        "format": HEADER_FORMAT,
        "version": 1,
        "cipher": "aes-256-cbc",
        "mac": "hmac-sha256",
        "kdf": "pbkdf2-hmac-sha256",
        "iterations": PBKDF2_ITERATIONS,
        "digest": "sha256",
        "key_id": key_id,
        "created_utc": created_utc,
        "app_version": app_version,
        "payload_format": "opensmith-backup-payload-v1",
        "enc": "openssl-salted-v1",
    }
    if extra_header:
        for k, v in extra_header.items():
            if k not in header:
                header[k] = v
    header_line = (json.dumps(header, separators=(",", ":")) + "\n").encode("utf-8")
    tmpdir = _new_tmpdir(None, "osmrot-")
    try:
        payloadfile = tmpdir / "payload.bin"
        payloadfile.write_bytes(payload)
        keyfile = _prepare_key_file(key_hex, tmpdir)
        encbody = tmpdir / "encbody.bin"
        openssl = _require_openssl()
        res = subprocess.run(
            [openssl, "enc", "-aes-256-cbc", "-pbkdf2", "-iter", str(PBKDF2_ITERATIONS), "-md", "sha256",
             "-salt", "-pass", "file:" + str(keyfile), "-in", str(payloadfile), "-out", str(encbody)],
            capture_output=True, text=True, timeout=600,
        )
        if res.returncode != 0:
            raise VaultError("OpenSSL encryption failed: %s" % (res.stderr or "").strip()[:200], 1)
        body = (ENVELOPE_MAGIC + "\n").encode("ascii") + header_line + encbody.read_bytes()
        tag = hmac.new(bytes.fromhex(key_hex), body, hashlib.sha256).digest()
        return body + tag, header
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# --------------------------------------------------------------------------- #
# commands: vault lifecycle
# --------------------------------------------------------------------------- #
def _emit(args, data: dict, text: list) -> None:
    if getattr(args, "json", False):
        sys.stdout.write(json.dumps(data, indent=2, sort_keys=True) + "\n")
    else:
        for line in text:
            sys.stdout.write(line + "\n")


def cmd_generate(args) -> int:
    vault = check_safe_path(args.vault or default_vault(), "vault directory")
    vault = ensure_private_dir(vault, "vault directory")
    meta = None
    if _meta_path(vault).exists():
        meta = load_meta(vault)
    else:
        meta = {"format": VAULT_FORMAT, "version": VAULT_VERSION, "created_utc": utcnow(), "active_key_id": None, "keys": []}
    # Generate a fresh 32-byte key; never print it.
    for _ in range(10):
        key_hex = secrets.token_hex(32)
        kid = key_id_of(key_hex)
        kf = _keys_dir(vault) / ("%s.key" % kid)
        if not kf.exists():
            break
    else:
        raise VaultError("could not allocate a unique key id", 1)
    _keys_dir(vault).mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(_keys_dir(vault), 0o700)
    fd = os.open(str(kf), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, (key_hex + "\n").encode("ascii"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(kf, 0o600)
    if os.name == "nt":
        _win_restrict(kf, is_dir=False)
    # Retire the previous active key (kept for old backups) and activate the new one.
    for entry in meta["keys"]:
        if entry.get("state") == "active":
            entry["state"] = "retired"
            entry["retired_utc"] = utcnow()
    meta["keys"].append({
        "key_id": kid, "fingerprint": kid, "label": args.label or "backup",
        "created_utc": utcnow(), "state": "active", "file": "keys/%s.key" % kid,
        "algorithm": "32 random bytes (AES-256/HMAC-SHA256 backup key, 64 hex chars)",
    })
    meta["active_key_id"] = kid
    meta.setdefault("created_utc", utcnow())
    save_meta(vault, meta)
    data = {"key_id": kid, "fingerprint": kid, "key_file": str(kf), "vault": str(vault),
            "state": "active", "created_utc": utcnow(), "permissions": "owner-only"}
    _emit(args, data, [
        "Backup key generated (key material is NOT displayed).",
        "  key_id (non-secret fingerprint): %s" % kid,
        "  key_file: %s" % kf,
        "  vault: %s" % vault,
        "  state: active",
        "  permissions: owner-only (POSIX 600 / Windows ACL current user)",
        "Store the vault separately from backups. Back up the key with 'backup-key' (passphrase-encrypted).",
    ])
    return 0


def cmd_import_key(args) -> int:
    vault = check_safe_path(args.vault or default_vault(), "vault directory")
    vault = ensure_private_dir(vault, "vault directory")
    if _meta_path(vault).exists():
        meta = load_meta(vault)
    else:
        meta = {"format": VAULT_FORMAT, "version": VAULT_VERSION, "created_utc": utcnow(), "active_key_id": None, "keys": []}
    key_hex, kid = read_key_file(Path(args.key_file))
    if any(e.get("key_id") == kid for e in meta["keys"]):
        raise VaultError("key_id %s is already present in the vault" % kid, 1)
    _keys_dir(vault).mkdir(mode=0o700, parents=True, exist_ok=True)
    kf = _keys_dir(vault) / ("%s.key" % kid)
    if kf.exists():
        raise VaultError("key file already exists: %s" % kf, 1)
    fd = os.open(str(kf), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, (key_hex + "\n").encode("ascii"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(kf, 0o600)
    if os.name == "nt":
        _win_restrict(kf, is_dir=False)
    state = "active" if not meta.get("active_key_id") else "retired"
    if state == "active":
        meta["active_key_id"] = kid
    meta["keys"].append({
        "key_id": kid, "fingerprint": kid, "label": args.label or "imported",
        "created_utc": utcnow(), "state": state, "file": "keys/%s.key" % kid,
        "imported": True,
    })
    save_meta(vault, meta)
    data = {"key_id": kid, "fingerprint": kid, "key_file": str(kf), "vault": str(vault), "state": state}
    _emit(args, data, ["Key imported into vault (key material is NOT displayed).",
                       "  key_id: %s" % kid, "  key_file: %s" % kf, "  state: %s" % state])
    return 0


def cmd_list(args) -> int:
    vault, meta = open_vault(args.vault or default_vault())
    keys = []
    for entry in meta.get("keys", []):
        kid = entry.get("key_id", "")
        f = vault / entry.get("file", "keys/%s.key" % kid)
        keys.append({
            "key_id": kid, "label": entry.get("label"), "state": entry.get("state"),
            "created_utc": entry.get("created_utc"), "retired_utc": entry.get("retired_utc"),
            "rotated_utc": entry.get("rotated_utc"), "key_file": str(f), "exists": f.is_file(),
            "active": meta.get("active_key_id") == kid,
        })
    data = {"vault": str(vault), "active_key_id": meta.get("active_key_id"), "keys": keys}
    if args.json:
        _emit(args, data, [])
    else:
        print("Vault: %s (active: %s)" % (vault, meta.get("active_key_id")))
        for k in keys:
            print("  %-16s state=%-7s active=%-5s created=%s file=%s" % (
                k["key_id"], k["state"], str(k["active"]).lower(), k["created_utc"], k["key_file"]))
    return 0


def cmd_check(args) -> int:
    issues = []
    data = {}
    if args.key_file:
        kf = Path(args.key_file).expanduser()
        info = {"key_file": str(kf), "exists": kf.is_file()}
        if not kf.is_file():
            issues.append("key file not found: %s" % kf)
        else:
            try:
                khex, kid = read_key_file(kf)
                info["key_id"] = kid
                info["fingerprint"] = kid
            except VaultError as exc:
                issues.append(str(exc))
            issues += path_perm_issues(kf)
        data = {"mode": "key-file", "key": info, "issues": issues, "ok": not issues}
    else:
        vault = check_safe_path(args.vault or default_vault(), "vault directory")
        if not vault.is_dir():
            issues.append("vault directory not found: %s" % vault)
            data = {"mode": "vault", "vault": str(vault), "issues": issues, "ok": False}
        else:
            issues += path_perm_issues(vault)
            meta = None
            try:
                meta = load_meta(vault)
            except VaultError as exc:
                issues.append(str(exc))
            keys = []
            if meta is not None:
                if not meta.get("keys"):
                    issues.append("vault contains no keys")
                active = meta.get("active_key_id")
                if not active or not any(e.get("key_id") == active for e in meta.get("keys", [])):
                    issues.append("vault has no valid active key")
                for entry in meta.get("keys", []):
                    issues += _validate_key_entry(vault, entry)
                    keys.append({"key_id": entry.get("key_id"), "state": entry.get("state"),
                                 "key_file": str(vault / entry.get("file", ""))})
            data = {"mode": "vault", "vault": str(vault), "active_key_id": (meta or {}).get("active_key_id"),
                    "keys": keys, "issues": issues, "ok": not issues}
    if args.json:
        _emit(args, data, [])
    else:
        if data["ok"]:
            print("PASS key management permissions/format checks (%s)" % data["mode"])
            if data.get("key"):
                print("  key_id: %s" % data["key"].get("key_id"))
                print("  key_file: %s" % data["key"].get("key_file"))
        else:
            print("FAIL key management checks (%s)" % data["mode"])
            for issue in issues:
                print("  - %s" % issue)
    return 0 if data["ok"] else 1


def cmd_fingerprint(args) -> int:
    khex, kid = read_key_file(Path(args.key_file))
    if getattr(args, "json", False):
        print(json.dumps({"key_id": kid, "fingerprint": kid}, sort_keys=True))
    else:
        print("key_id: %s" % kid)
    return 0


def cmd_new_passphrase(args) -> int:
    out = check_safe_path(Path(args.out), "passphrase file")
    out.parent.mkdir(parents=True, exist_ok=True)
    text = secrets.token_urlsafe(32)
    write_private_file(out, (text + "\n").encode("utf-8"), force=args.force)
    if os.name == "nt":
        _win_restrict(out, is_dir=False)
    data = {"passphrase_file": str(out), "length": len(text), "created_utc": utcnow(),
            "note": "value is not displayed; store this file separately from the key backup (e.g. password manager / offline medium)"}
    _emit(args, data, [
        "Recovery passphrase generated (value NOT displayed).",
        "  passphrase_file: %s" % out,
        "  permissions: owner-only",
        "Store it separately from the key backup (different custodian / password manager / offline medium).",
        "Without the passphrase the encrypted key backup cannot be recovered.",
    ])
    return 0


def cmd_backup_key(args) -> int:
    vault, meta = open_vault(args.vault or default_vault())
    kid = args.key_id or meta.get("active_key_id")
    if not kid:
        raise VaultError("vault has no active key; pass --key-id", 2)
    kf = vault_key_file(vault, kid, meta)
    key_hex, actual = read_key_file(kf)
    if actual != kid:
        raise VaultError("key file fingerprint mismatch", 4)
    out = check_safe_path(Path(args.out), "encrypted key backup")
    if out.exists() and not args.force:
        raise VaultError("refusing to overwrite existing key backup: %s (use --force if intended)" % out, 1)
    passphrase = get_passphrase(args)
    tmpdir = _new_tmpdir(vault / "tmp", "keybackup-")
    try:
        blob = encrypt_key_backup(key_hex, passphrase, tmpdir)
        # Round-trip self-check with the same passphrase before writing.
        back, hdr = decrypt_key_backup(blob, passphrase, tmpdir)
        if back != key_hex or hdr["key_id"] != kid:
            raise VaultError("key backup round-trip self-check failed; nothing written", 1)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    write_private_file(out, blob, force=args.force)
    data = {"key_id": kid, "fingerprint": kid, "key_backup_file": str(out), "bytes": len(blob),
            "sha256": sha256_bytes(blob), "created_utc": utcnow(),
            "cipher": "aes-256-cbc", "kdf": "pbkdf2-hmac-sha256", "iterations": PBKDF2_ITERATIONS,
            "mac": "hmac-sha256", "passphrase_required": True}
    _emit(args, data, [
        "Passphrase-encrypted key backup created (key material is NOT displayed).",
        "  key_id: %s" % kid,
        "  key_backup_file: %s" % out,
        "  bytes: %d; sha256: %s" % (len(blob), data["sha256"]),
        "  cipher: aes-256-cbc; kdf: pbkdf2-hmac-sha256 (%d iters); mac: hmac-sha256" % PBKDF2_ITERATIONS,
        "Keep this file and the passphrase in SEPARATE custodian locations; without either the key cannot be recovered.",
    ])
    return 0


def cmd_recover_key(args) -> int:
    src = Path(args.infile).expanduser()
    if not src.is_file():
        raise VaultError("key backup file not found: %s" % src, 2)
    out = check_safe_path(Path(args.out), "recovered key file")
    if out.exists() and not args.force:
        raise VaultError("refusing to overwrite existing key file: %s (use --force if intended)" % out, 1)
    passphrase = get_passphrase(args)
    try:
        data = src.read_bytes()
    except OSError as exc:
        raise VaultError("cannot read key backup: %s" % exc, 2)
    try:
        header, _body, _tag, _h, _p = parse_key_backup(data)
    except VaultError:
        raise
    if args.expect_key_id and header["key_id"] != args.expect_key_id:
        raise VaultError(
            "key backup key_id %s does not match --expect-key-id %s" % (header["key_id"], args.expect_key_id), 3
        )
    tmpdir = _new_tmpdir(None, "osmrecover-")
    try:
        key_hex, header = decrypt_key_backup(data, passphrase, tmpdir)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists() and not args.force:
        raise VaultError("refusing to overwrite existing key file: %s (use --force if intended)" % out, 1)
    write_private_file(out, (key_hex + "\n").encode("ascii"), force=True)
    data_out = {"key_id": header["key_id"], "fingerprint": header["key_id"], "key_file": str(out),
                "key_backup_file": str(src), "created_utc": header.get("created_utc"), "recovered_utc": utcnow(),
                "permissions": "owner-only"}
    _emit(args, data_out, [
        "Backup key recovered from passphrase-encrypted key backup (key material is NOT displayed).",
        "  key_id: %s" % header["key_id"],
        "  key_file: %s" % out,
        "  permissions: owner-only (POSIX 600 / Windows ACL current user)",
        "The recovered key file decrypts backups with key_id %s." % header["key_id"],
    ])
    return 0


def cmd_retire_key(args) -> int:
    vault, meta = open_vault(args.vault or default_vault())
    entry = vault_key_entry(meta, args.key_id)
    if args.destroy:
        if meta.get("active_key_id") == args.key_id and not args.force_active:
            raise VaultError(
                "refusing to destroy the ACTIVE key %s; rotate to a new key first (or pass --force-active only "
                "if you accept that new backups lose their key)" % args.key_id, 2,
            )
        if not args.confirm:
            raise VaultError(
                "destroying key %s is irreversible: any backup encrypted only with this key becomes permanently "
                "unrecoverable. Re-run with --destroy --confirm to proceed." % args.key_id, 2,
            )
        kf = vault / entry.get("file", "keys/%s.key" % args.key_id)
        if kf.exists():
            kf.unlink()
        entry["state"] = "destroyed"
        entry["destroyed_utc"] = utcnow()
        meta["keys"] = [e for e in meta["keys"] if e.get("key_id") != args.key_id] + [entry]
        if meta.get("active_key_id") == args.key_id:
            meta["active_key_id"] = None
        save_meta(vault, meta)
        data = {"key_id": args.key_id, "state": "destroyed", "key_file": str(kf),
                "warning": "backups encrypted with this key are now permanently unrecoverable unless another copy of the key exists"}
        _emit(args, data, ["WARNING: key %s DESTROYED; key material removed from the vault." % args.key_id,
                           "  Backups encrypted only with this key are now permanently unrecoverable."])
        return 0
    entry["state"] = "retired"
    entry["retired_utc"] = utcnow()
    if meta.get("active_key_id") == args.key_id:
        meta["active_key_id"] = None
    save_meta(vault, meta)
    data = {"key_id": args.key_id, "state": "retired", "key_file": str(vault / entry.get("file", ""))}
    _emit(args, data, ["Key %s marked retired (still present; old backups remain decryptable)." % args.key_id,
                       "Destroy it only after every backup encrypted with it has been rotated or expired."])
    return 0


def cmd_verify_backup(args) -> int:
    src = Path(args.file).expanduser()
    if not src.is_file():
        raise VaultError("backup file not found: %s" % src, 2)
    key_hex, kid = read_key_file(Path(args.key_file))
    data = src.read_bytes()
    tmpdir = _new_tmpdir(None, "osmverify-")
    try:
        header, payload = decrypt_envelope(data, key_hex, tmpdir)
        manifest, dump = validate_payload(payload)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    result = {
        "file": str(src), "sha256": sha256_bytes(data), "bytes": len(data),
        "key_id": header["key_id"], "key_fingerprint": kid,
        "header_created_utc": header.get("created_utc"), "header_app_version": header.get("app_version"),
        "reencrypted_from_key_id": header.get("reencrypted_from_key_id"),
        "reencrypted_utc": header.get("reencrypted_utc"),
        "manifest_created_utc": manifest.get("created_utc"),
        "app_version": manifest.get("app_version"), "migration": (manifest.get("source") or {}).get("migration"),
        "tables": manifest.get("tables"), "total_rows": manifest.get("total_rows"),
        "dump_bytes": len(dump), "dump_sha256": sha256_bytes(dump),
        "verified": True,
    }
    if args.json:
        sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    else:
        print("PASS backup envelope verified and decrypted (key_id %s)" % header["key_id"])
        print("  file: %s (%d bytes, sha256 %s)" % (src, len(data), result["sha256"]))
        print("  app_version=%s migration=%s tables=%d total_rows=%s created_utc=%s" % (
            result["app_version"], result["migration"], len(result["tables"]), result["total_rows"],
            result["manifest_created_utc"]))
    return 0


def _rotate_one(src: Path, dst: Path, old_hex: str, old_id: str, new_hex: str, new_id: str,
                tmpdir: Path, keep_original: bool = False) -> dict:
    raw = src.read_bytes()
    try:
        env = parse_envelope(raw)
    except VaultError as exc:
        raise VaultError("%s: %s" % (src.name, exc), exc.code)
    if env["header"]["key_id"] != old_id:
        raise VaultError(
            "%s is encrypted with key %s, not the requested old key %s" % (src.name, env["header"]["key_id"], old_id), 3
        )
    before_sha = sha256_bytes(raw)
    old_header = env["header"]
    _h, payload = decrypt_envelope(raw, old_hex, tmpdir)
    manifest, _dump = validate_payload(payload)
    payload_sha = sha256_bytes(payload)
    created = utcnow()
    extra = {
        "reencrypted_from_key_id": old_id,
        "reencrypted_utc": created,
        "reencryption_tool": TOOL,
        "reencrypted_original_created_utc": old_header.get("created_utc"),
    }
    new_blob, new_header = build_envelope(payload, new_hex, old_header.get("app_version", "unknown"), created, extra)
    # Verify the new envelope: decrypt with new key and compare payload hash; old key must be rejected.
    h2, payload2 = decrypt_envelope(new_blob, new_hex, tmpdir)
    if sha256_bytes(payload2) != payload_sha:
        raise VaultError("rotation verification failed: re-encrypted payload differs; %s left untouched" % src, 5)
    try:
        decrypt_envelope(new_blob, old_hex, tmpdir)
        raise VaultError("rotation verification failed: old key still decrypts the new envelope", 5)
    except VaultError as exc:
        if exc.code != 3:
            raise
    after_sha = sha256_bytes(new_blob)
    dst = Path(dst).expanduser()
    dst.parent.mkdir(parents=True, exist_ok=True)
    same = dst.resolve() == src.resolve()
    if same and keep_original:
        stem = src.name[:-len(".osmbackup")] if src.name.endswith(".osmbackup") else src.name
        bak = src.with_name(stem + ".old-key-%s.osmbackup" % old_id)
        if not bak.exists():
            shutil.copy2(src, bak)
            os.chmod(bak, 0o600)
    tmp = dst.parent / (".rotate-%s-%s.tmp" % (dst.name, secrets.token_hex(4)))
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, new_blob)
        os.fsync(fd)
        os.close(fd)
        os.chmod(tmp, 0o600)
        os.replace(str(tmp), str(dst))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return {
        "source": str(src), "output": str(dst), "source_name": src.name,
        "old_key_id": old_id, "new_key_id": new_id,
        "before_sha256": before_sha, "after_sha256": after_sha,
        "before_bytes": len(raw), "after_bytes": len(new_blob),
        "payload_sha256": payload_sha, "manifest_created_utc": manifest.get("created_utc"),
        "old_key_rejected_on_new_envelope": True,
        "new_envelope_verified": True, "created_utc": created,
    }


def cmd_rotate(args) -> int:
    vault = check_safe_path(args.vault or default_vault(), "vault directory")
    meta = load_meta(vault)
    old_id, new_id = args.from_key_id, args.to_key_id
    if not old_id or not new_id:
        raise VaultError("--from-key-id and --to-key-id are required", 2)
    if old_id == new_id:
        raise VaultError("old and new key ids are identical; nothing to rotate", 2)
    if not KEY_ID_RE.match(old_id) or not KEY_ID_RE.match(new_id):
        raise VaultError("key ids must be 16 lowercase hex characters", 2)
    # Both keys must exist BEFORE anything is touched (key-loss: fail closed).
    old_file = vault_key_file(vault, old_id, meta)
    new_file = vault_key_file(vault, new_id, meta)
    old_hex, a_old = read_key_file(old_file)
    new_hex, a_new = read_key_file(new_file)
    if a_old != old_id or a_new != new_id:
        raise VaultError("key file fingerprint mismatch; refusing to rotate", 4)

    tmpbase = vault / "tmp"
    tmpdir = _new_tmpdir(tmpbase, "rotate-")
    results = []
    try:
        if args.file:
            src = Path(args.file).expanduser()
            if not src.is_file():
                raise VaultError("backup file not found: %s" % src, 2)
            if not args.out and not args.in_place:
                raise VaultError("single-file rotation needs --out PATH (or --in-place)", 2)
            dst = src if args.in_place else Path(args.out).expanduser()
            if dst.exists() and dst.resolve() != src.resolve() and not args.force:
                raise VaultError("output already exists: %s (use --force)" % dst, 1)
            if dst.resolve() == src.resolve() and not (args.in_place or args.force):
                raise VaultError("use --in-place or --force to replace the source file", 2)
            results.append(_rotate_one(src, dst, old_hex, old_id, new_hex, new_id, tmpdir,
                                       keep_original=bool(args.keep_original)))
        elif args.backup_dir:
            bdir = Path(args.backup_dir).expanduser().resolve()
            if not bdir.is_dir():
                raise VaultError("backup directory not found: %s" % bdir, 2)
            if not args.apply:
                raise VaultError(
                    "directory rotation replaces the matching .osmbackup files in place; pass --apply to proceed",
                    2,
                )
            candidates = sorted(p for p in bdir.glob("*.osmbackup") if ".old-key-" not in p.name)
            if not candidates:
                raise VaultError("no .osmbackup files found in %s" % bdir, 2)
            matched = []
            skipped = []
            for p in candidates:
                try:
                    env = parse_envelope(p.read_bytes())
                except VaultError as exc:
                    skipped.append({"file": p.name, "reason": str(exc)})
                    continue
                if env["header"]["key_id"] == old_id:
                    matched.append(p)
                else:
                    skipped.append({"file": p.name, "reason": "encrypted with %s" % env["header"]["key_id"]})
            if not matched:
                raise VaultError("no backups in %s are encrypted with key %s; nothing changed" % (bdir, old_id), 2)
            for p in matched:
                results.append(_rotate_one(p, p, old_hex, old_id, new_hex, new_id, tmpdir,
                                           keep_original=bool(args.keep_original)))
        else:
            raise VaultError("provide --file PATH or --backup-dir DIR", 2)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    # Update metadata + append rotation log only after all files succeeded.
    now = utcnow()
    for entry in meta["keys"]:
        if entry.get("key_id") == old_id:
            entry["state"] = "retired"
            entry["retired_utc"] = now
            entry["rotated_utc"] = now
            entry["rotated_to_key_id"] = new_id
    meta["active_key_id"] = new_id
    for entry in meta["keys"]:
        if entry.get("key_id") == new_id:
            entry["state"] = "active"
    save_meta(vault, meta)
    log_path = vault / "rotation-log.jsonl"
    log_entries = []
    for r in results:
        rec = {"utc": now, "old_key_id": old_id, "new_key_id": new_id, **{k: r[k] for k in r if k not in ("old_key_id", "new_key_id")}}
        log_entries.append(rec)
    with open(log_path, "a", encoding="utf-8") as fh:
        for rec in log_entries:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")
    try:
        os.chmod(log_path, 0o600)
    except OSError:
        pass
    data = {"vault": str(vault), "from_key_id": old_id, "to_key_id": new_id,
            "rotated": results, "rotation_log": str(log_path),
            "note": "plaintext was transiently staged in a 0700/0600 temp dir on the vault host and removed; "
                    "the old key is retained (retired) so backups outside this run remain decryptable"}
    _emit(args, data, [
        "Key rotation complete: %s -> %s (%d file(s))" % (old_id, new_id, len(results)),
        "  old key: marked retired (key file retained; destroy after old backups expire)",
        "  new key: active",
        "  rotation log: %s" % log_path,
    ] + ["  re-encrypted: %s -> %s (sha256 %s -> %s)" % (
        r["source_name"], Path(r["output"]).name, r["before_sha256"][:16], r["after_sha256"][:16]) for r in results])
    return 0


# --------------------------------------------------------------------------- #
# offsite simulation (transport-neutral directory + manifest)
# --------------------------------------------------------------------------- #
def _offsite_dir(path, create: bool = False) -> Path:
    d = check_safe_path(Path(path), "offsite directory", allow_repo_tmp=False)
    if create:
        d = ensure_private_dir(d, "offsite directory")
        (d / "objects").mkdir(mode=0o700, exist_ok=True)
        try:
            os.chmod(d / "objects", 0o700)
        except OSError:
            pass
    elif not d.is_dir():
        raise VaultError("offsite directory not found: %s" % d, 2)
    return d


def _manifest_path(offsite: Path) -> Path:
    return offsite / "manifest.json"


def _load_offsite(offsite: Path, required: bool = True) -> dict:
    p = _manifest_path(offsite)
    if not p.exists():
        if required:
            raise VaultError("offsite manifest not found: %s" % p, 2)
        return {"format": OFFSITE_FORMAT, "version": OFFSITE_VERSION, "created_utc": utcnow(),
                "updated_utc": None, "retention_keep": DEFAULT_KEEP, "next_seq": 1,
                "versions": [], "pruned": []}
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise VaultError("offsite manifest is unreadable or corrupt: %s" % exc, 4)
    if not isinstance(m, dict) or m.get("format") != OFFSITE_FORMAT:
        raise VaultError("not an OpenSmith offsite manifest: %s" % p, 4)
    if not isinstance(m.get("versions"), list):
        raise VaultError("offsite manifest has no versions list", 4)
    return m


def _write_offsite_manifest(offsite: Path, manifest: dict) -> None:
    manifest["updated_utc"] = utcnow()
    tmp = offsite / (".manifest-%s.tmp" % secrets.token_hex(4))
    tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(str(tmp), str(_manifest_path(offsite)))
    # SHA256SUMS covers the object files referenced by the manifest.
    lines = []
    for v in manifest["versions"]:
        lines.append("%s  %s" % (v["sha256"], v["object"]))
    sums = offsite / "SHA256SUMS"
    st = offsite / (".SHA256SUMS-%s.tmp" % secrets.token_hex(4))
    st.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    os.chmod(st, 0o600)
    os.replace(str(st), str(sums))


def _verify_object(offsite: Path, version: dict) -> list:
    issues = []
    obj = version.get("object", "")
    if not obj or ".." in Path(obj).parts or Path(obj).is_absolute():
        return ["unsafe object path in manifest: %r" % obj]
    p = offsite / obj
    if not p.is_file():
        return ["object missing: %s" % p]
    size = p.stat().st_size
    if version.get("bytes") != size:
        issues.append("%s: size mismatch (manifest %r, actual %d)" % (obj, version.get("bytes"), size))
    actual = sha256_file(p)
    if version.get("sha256") != actual:
        issues.append("%s: SHA-256 mismatch (manifest %s, actual %s)" % (obj, version.get("sha256"), actual))
    try:
        env = parse_envelope(p.read_bytes())
        if env["header"]["key_id"] != version.get("key_id"):
            issues.append("%s: envelope key_id %s != manifest key_id %s" % (
                obj, env["header"]["key_id"], version.get("key_id")))
    except VaultError as exc:
        issues.append("%s: %s" % (obj, exc))
    return issues


def _gc_objects(offsite: Path, manifest: dict) -> list:
    referenced = {Path(v["object"]).name for v in manifest["versions"]}
    removed = []
    odir = offsite / "objects"
    if odir.is_dir():
        for p in sorted(odir.iterdir()):
            if p.is_file() and p.name not in referenced:
                try:
                    p.unlink()
                    removed.append(p.name)
                except OSError:
                    pass
    return removed


def _prune_versions(manifest: dict, keep: int, offsite: Path) -> list:
    if keep <= 0:
        return []
    versions = sorted(manifest["versions"], key=lambda v: v.get("seq", 0))
    if len(versions) <= keep:
        return []
    drop = versions[:len(versions) - keep]
    keep_set = {v["version"] for v in versions[len(versions) - keep:]}
    dropped = []
    for v in drop:
        dropped.append({"version": v["version"], "sha256": v.get("sha256"), "seq": v.get("seq")})
        manifest.setdefault("pruned", []).append({
            "version": v["version"], "sha256": v.get("sha256"), "pruned_utc": utcnow(),
            "reason": "retention keep=%d" % keep,
        })
    manifest["versions"] = [v for v in manifest["versions"] if v["version"] in keep_set]
    return dropped


def cmd_offsite_push(args) -> int:
    src = Path(args.backup).expanduser().resolve()
    if not src.is_file():
        raise VaultError("backup file not found: %s" % src, 2)
    offsite = _offsite_dir(args.offsite, create=True)
    if offsite == src.parent or offsite in src.parents:
        raise VaultError("offsite directory must be separate from the backup source directory", 2)
    raw = src.read_bytes()
    if raw.startswith(b"PGDMP"):
        raise VaultError("refusing to replicate a plaintext pg_dump; only encrypted .osmbackup envelopes may go offsite", 4)
    env = parse_envelope(raw)
    kid = env["header"]["key_id"]
    sha = sha256_bytes(raw)
    manifest = _load_offsite(offsite, required=False)
    manifest.setdefault("versions", [])
    manifest.setdefault("pruned", [])
    manifest["retention_keep"] = args.keep
    # Already replicated? Still record a new version pointing at the same object
    # (content-addressed), which is useful for version/retention testing.
    obj_rel = "objects/%s.osmbackup" % sha
    obj = offsite / obj_rel
    os.makedirs(offsite / "objects", mode=0o700, exist_ok=True)
    if obj.exists():
        if sha256_file(obj) != sha:
            raise VaultError("existing offsite object %s is corrupt (hash mismatch); refusing to overwrite" % obj, 4)
    else:
        tmp = obj.with_name(".upload-%s.tmp" % secrets.token_hex(4))
        try:
            shutil.copyfile(src, tmp)
            os.chmod(tmp, 0o600)
            if sha256_file(tmp) != sha:
                raise VaultError("copy verification failed while replicating to offsite", 1)
            os.replace(str(tmp), str(obj))
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
    seq = int(manifest.get("next_seq", 1))
    manifest["next_seq"] = seq + 1
    stamp = utcstamp()
    version = "v%04d-%s-%s" % (seq, stamp, sha[:8])
    rec = {
        "version": version, "seq": seq, "replicated_utc": utcnow(),
        "object": obj_rel, "sha256": sha, "bytes": len(raw),
        "key_id": kid, "envelope_created_utc": env["header"].get("created_utc"),
        "envelope_app_version": env["header"].get("app_version"),
        "source_name": src.name, "source_path": str(src),
        "encrypted": True, "envelope": "OPENSMITH-BACKUP-ENC-V1",
    }
    manifest["versions"].append(rec)
    dropped = _prune_versions(manifest, args.keep, offsite)
    manifest["retention_keep"] = args.keep
    gc_removed = _gc_objects(offsite, manifest) if dropped else []
    _write_offsite_manifest(offsite, manifest)
    # Read-back verification of the manifest + all retained objects.
    manifest2 = _load_offsite(offsite, required=True)
    issues = []
    for v in manifest2["versions"]:
        issues += _verify_object(offsite, v)
    if issues:
        raise VaultError("offsite post-push verification failed: %s" % "; ".join(issues), 5)
    data = {"offsite": str(offsite), "version": version, "object": obj_rel, "sha256": sha,
            "bytes": len(raw), "key_id": kid, "keep": args.keep, "pruned": dropped,
            "gc_removed": gc_removed, "manifest": str(_manifest_path(offsite)),
            "versions_retained": [v["version"] for v in manifest2["versions"]],
            "verified": True}
    _emit(args, data, [
        "Offsite copy replicated and verified (encrypted envelope; key material not present).",
        "  version: %s" % version,
        "  object: %s" % obj,
        "  sha256: %s; bytes: %d; key_id: %s" % (sha, len(raw), kid),
        "  retained versions (keep=%d): %s" % (args.keep, ", ".join(data["versions_retained"])),
    ] + (["  pruned: %s" % ", ".join(d["version"] for d in dropped)] if dropped else []))
    return 0


def _offsite_verify(offsite: Path, key_hex: str = None, key_id: str = None) -> dict:
    manifest = _load_offsite(offsite, required=True)
    issues = []
    checked = []
    for v in sorted(manifest["versions"], key=lambda x: x.get("seq", 0)):
        oi = _verify_object(offsite, v)
        issues += oi
        entry = {"version": v["version"], "sha256": v.get("sha256"), "bytes": v.get("bytes"),
                 "key_id": v.get("key_id"), "object": v.get("object"), "envelope_ok": not oi}
        if key_hex is not None and not oi:
            tmpdir = _new_tmpdir(None, "osmsite-")
            try:
                header, payload = decrypt_envelope((offsite / v["object"]).read_bytes(), key_hex, tmpdir)
                manifest_payload, _dump = validate_payload(payload)
                if header["key_id"] != v.get("key_id"):
                    issues.append("%s: decrypted key_id mismatch" % v["version"])
                entry["decrypt_ok"] = True
                entry["payload_tables"] = len(manifest_payload.get("tables") or {})
                entry["payload_total_rows"] = manifest_payload.get("total_rows")
                entry["manifest_created_utc"] = manifest_payload.get("created_utc")
            except VaultError as exc:
                issues.append("%s: decryption/verification failed: %s" % (v["version"], exc))
                entry["decrypt_ok"] = False
            finally:
                shutil.rmtree(tmpdir, ignore_errors=True)
        checked.append(entry)
    # SHA256SUMS cross-check
    sums = offsite / "SHA256SUMS"
    if not sums.is_file():
        issues.append("SHA256SUMS is missing")
    else:
        listed = {}
        for line in sums.read_text(encoding="utf-8").splitlines():
            parts = line.split(None, 1)
            if len(parts) == 2:
                listed[parts[1].strip()] = parts[0].strip()
        referenced = {v["object"]: v["sha256"] for v in manifest["versions"]}
        for obj, want in referenced.items():
            if listed.get(obj) != want:
                issues.append("SHA256SUMS does not match manifest for %s" % obj)
        for obj in listed:
            if obj not in referenced:
                issues.append("SHA256SUMS lists an object not referenced by the manifest: %s" % obj)
        if sums.read_text(encoding="utf-8").strip() and not listed:
            issues.append("SHA256SUMS is malformed")
    # unreferenced object check
    referenced_names = {Path(v["object"]).name for v in manifest["versions"]}
    odir = offsite / "objects"
    if odir.is_dir():
        for p in odir.iterdir():
            if p.is_file() and p.name not in referenced_names:
                issues.append("unreferenced object present in offsite/objects: %s" % p.name)
    return {"offsite": str(offsite), "manifest": str(_manifest_path(offsite)),
            "versions": checked, "issues": issues, "ok": not issues,
            "retention_keep": manifest.get("retention_keep"),
            "pruned_count": len(manifest.get("pruned") or [])}


def cmd_offsite_verify(args) -> int:
    offsite = _offsite_dir(args.offsite)
    key_hex = None
    if args.key_file:
        key_hex, _kid = read_key_file(Path(args.key_file))
    res = _offsite_verify(offsite, key_hex)
    if args.json:
        _emit(args, res, [])
    else:
        print("%s offsite verification: %d version(s), %d issue(s)" % (
            "PASS" if res["ok"] else "FAIL", len(res["versions"]), len(res["issues"])))
        for v in res["versions"]:
            print("  %s sha256=%s key_id=%s decrypt_ok=%s" % (
                v["version"], (v.get("sha256") or "")[:16], v.get("key_id"), v.get("decrypt_ok", "not-checked")))
        for issue in res["issues"]:
            print("  - %s" % issue)
    return 0 if res["ok"] else 4


def cmd_offsite_list(args) -> int:
    offsite = _offsite_dir(args.offsite)
    m = _load_offsite(offsite, required=True)
    out = []
    for v in sorted(m["versions"], key=lambda x: x.get("seq", 0)):
        out.append({k: v.get(k) for k in ("version", "seq", "replicated_utc", "sha256", "bytes", "key_id",
                                          "object", "source_name", "envelope_created_utc")})
    data = {"offsite": str(offsite), "retention_keep": m.get("retention_keep"), "versions": out,
            "pruned": m.get("pruned", [])}
    if args.json:
        _emit(args, data, [])
    else:
        print("Offsite: %s (keep=%s)" % (offsite, m.get("retention_keep")))
        for v in out:
            print("  %s seq=%s replicated=%s sha256=%s key_id=%s source=%s" % (
                v["version"], v["seq"], v["replicated_utc"], (v["sha256"] or "")[:16], v["key_id"], v["source_name"]))
    return 0


def cmd_offsite_select(args) -> int:
    offsite = _offsite_dir(args.offsite)
    m = _load_offsite(offsite, required=True)
    key_hex = None
    if args.key_file:
        key_hex, _kid = read_key_file(Path(args.key_file))
    res = _offsite_verify(offsite, key_hex)
    if not res["ok"]:
        raise VaultError("offsite verification failed; refusing to select: %s" % "; ".join(res["issues"]), 4)
    versions = sorted(m["versions"], key=lambda v: v.get("seq", 0))
    if args.version:
        pick = [v for v in versions if v["version"] == args.version]
        if not pick:
            raise VaultError("requested version %r not found in offsite manifest" % args.version, 2)
        chosen = pick[0]
    else:
        if not versions:
            raise VaultError("offsite manifest has no versions to select", 2)
        chosen = versions[-1]
    out = check_safe_path(Path(args.out), "restore staging copy")
    if out.exists() and not args.force:
        raise VaultError("refusing to overwrite existing file: %s (use --force)" % out, 1)
    out.parent.mkdir(parents=True, exist_ok=True)
    src = offsite / chosen["object"]
    if sha256_file(src) != chosen["sha256"]:
        raise VaultError("selected object hash mismatch", 4)
    tmp = out.parent / (".select-%s.tmp" % secrets.token_hex(4))
    try:
        shutil.copyfile(src, tmp)
        os.chmod(tmp, 0o600)
        if sha256_file(tmp) != chosen["sha256"]:
            raise VaultError("staging copy verification failed", 4)
        os.replace(str(tmp), str(out))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    data = {"offsite": str(offsite), "selected_version": chosen["version"], "seq": chosen["seq"],
            "sha256": chosen["sha256"], "bytes": chosen["bytes"], "key_id": chosen["key_id"],
            "envelope_created_utc": chosen.get("envelope_created_utc"),
            "replicated_utc": chosen.get("replicated_utc"),
            "staged_to": str(out), "staged_sha256": sha256_file(out),
            "source_object": str(src), "selection": "latest" if not args.version else "explicit"}
    _emit(args, data, [
        "Offsite version selected and staged for restore (encrypted copy; checksum verified).",
        "  version: %s (seq %s); key_id: %s" % (chosen["version"], chosen["seq"], chosen["key_id"]),
        "  sha256: %s; bytes: %d" % (chosen["sha256"], chosen["bytes"]),
        "  staged_to: %s" % out,
    ])
    return 0


def cmd_offsite_prune(args) -> int:
    offsite = _offsite_dir(args.offsite)
    if args.keep < 0:
        raise VaultError("--keep must be >= 0", 2)
    m = _load_offsite(offsite, required=True)
    dropped = _prune_versions(m, args.keep, offsite)
    m["retention_keep"] = args.keep
    removed = _gc_objects(offsite, m) if dropped else []
    _write_offsite_manifest(offsite, m)
    res = _offsite_verify(offsite)
    data = {"offsite": str(offsite), "keep": args.keep, "pruned": dropped, "gc_removed": removed,
            "versions_retained": [v["version"] for v in m["versions"]], "verify_ok": res["ok"]}
    _emit(args, data, [
        "Offsite retention prune complete (keep=%d)." % args.keep,
        "  pruned versions: %s" % (", ".join(d["version"] for d in dropped) or "(none)"),
        "  objects removed: %s" % (", ".join(removed) or "(none)"),
        "  retained: %s" % ", ".join(data["versions_retained"]),
    ])
    return 0 if res["ok"] else 4


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="osmvault.py",
        description="OpenSmith local backup key vault, rotation and transport-neutral offsite tooling "
                    "(NOT an enterprise KMS/HSM; no cloud upload).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="version", version=TOOL)
    sub = p.add_subparsers(dest="command", required=True)

    def vault_arg(sp):
        sp.add_argument("--vault", default=None,
                        help="vault directory (default: $OPENSMITH_VAULT_DIR or ~/.opensmith-backup-vault)")

    sp = sub.add_parser("generate", help="generate a new 256-bit backup key in the vault")
    vault_arg(sp); sp.add_argument("--label", default="backup"); sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_generate)

    sp = sub.add_parser("import-key", help="import an existing key file into a vault")
    vault_arg(sp); sp.add_argument("--key-file", required=True); sp.add_argument("--label", default="imported")
    sp.add_argument("--json", action="store_true"); sp.set_defaults(func=cmd_import_key)

    sp = sub.add_parser("list", help="list keys (fingerprints only)")
    vault_arg(sp); sp.add_argument("--json", action="store_true"); sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("check", help="check key/vault permissions and format (exit 1 on failure)")
    vault_arg(sp); sp.add_argument("--key-file", default=None); sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_check)

    sp = sub.add_parser("fingerprint", help="print the non-secret key_id of a key file")
    sp.add_argument("--key-file", required=True); sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_fingerprint)

    sp = sub.add_parser("new-passphrase", help="generate a recovery passphrase file (0600; value not displayed)")
    sp.add_argument("--out", required=True); sp.add_argument("--force", action="store_true"); sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_new_passphrase)

    sp = sub.add_parser("backup-key", help="write a passphrase-encrypted backup of a vault key")
    vault_arg(sp); sp.add_argument("--key-id", default=None); sp.add_argument("--out", required=True)
    sp.add_argument("--passphrase-file", default=None); sp.add_argument("--force", action="store_true")
    sp.add_argument("--json", action="store_true"); sp.set_defaults(func=cmd_backup_key)

    sp = sub.add_parser("recover-key", help="recover a key file from a passphrase-encrypted key backup")
    sp.add_argument("--in", dest="infile", required=True); sp.add_argument("--out", required=True)
    sp.add_argument("--passphrase-file", default=None); sp.add_argument("--expect-key-id", default=None)
    sp.add_argument("--force", action="store_true"); sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_recover_key)

    sp = sub.add_parser("retire-key", help="mark a key retired, optionally destroy it (irreversible)")
    vault_arg(sp); sp.add_argument("--key-id", required=True); sp.add_argument("--destroy", action="store_true")
    sp.add_argument("--confirm", action="store_true"); sp.add_argument("--force-active", action="store_true")
    sp.add_argument("--json", action="store_true"); sp.set_defaults(func=cmd_retire_key)

    sp = sub.add_parser("verify-backup", help="verify/decrypt a .osmbackup envelope and its manifest dump hash (no DB)")
    sp.add_argument("--file", required=True); sp.add_argument("--key-file", required=True)
    sp.add_argument("--json", action="store_true"); sp.set_defaults(func=cmd_verify_backup)

    sp = sub.add_parser("rotate", help="re-encrypt .osmbackup file(s) from old key to new key (decrypt+re-encrypt)")
    vault_arg(sp); sp.add_argument("--from-key-id", required=True); sp.add_argument("--to-key-id", required=True)
    sp.add_argument("--file", default=None); sp.add_argument("--out", default=None); sp.add_argument("--in-place", action="store_true")
    sp.add_argument("--backup-dir", default=None); sp.add_argument("--apply", action="store_true")
    sp.add_argument("--keep-original", action="store_true")
    sp.add_argument("--force", action="store_true"); sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_rotate)

    sp = sub.add_parser("offsite-push", help="replicate an encrypted backup into a transport-neutral offsite directory")
    sp.add_argument("--backup", required=True); sp.add_argument("--offsite", required=True)
    sp.add_argument("--keep", type=int, default=DEFAULT_KEEP); sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_offsite_push)

    sp = sub.add_parser("offsite-verify", help="verify offsite manifest, SHA256SUMS and encrypted objects")
    sp.add_argument("--offsite", required=True); sp.add_argument("--key-file", default=None)
    sp.add_argument("--json", action="store_true"); sp.set_defaults(func=cmd_offsite_verify)

    sp = sub.add_parser("offsite-list", help="list offsite versions")
    sp.add_argument("--offsite", required=True); sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_offsite_list)

    sp = sub.add_parser("offsite-select", help="verify and stage a selected (default latest) offsite version for restore")
    sp.add_argument("--offsite", required=True); sp.add_argument("--version", default=None)
    sp.add_argument("--out", required=True); sp.add_argument("--key-file", default=None)
    sp.add_argument("--force", action="store_true"); sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_offsite_select)

    sp = sub.add_parser("offsite-prune", help="apply retention (keep N newest versions) and garbage-collect objects")
    sp.add_argument("--offsite", required=True); sp.add_argument("--keep", type=int, required=True)
    sp.add_argument("--json", action="store_true"); sp.set_defaults(func=cmd_offsite_prune)
    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except VaultError as exc:
        sys.stderr.write("ERROR: %s\n" % exc)
        return exc.code
    except KeyboardInterrupt:
        sys.stderr.write("ERROR: interrupted\n")
        return 130


if __name__ == "__main__":
    sys.exit(main())
