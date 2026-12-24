"""Cryptography, password hashing, API key / session token helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import unicodedata
import uuid

# -- Password hashing (stdlib scrypt) ---------------------------------------

SCRYPT_N = 2**15  # 32768
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SCRYPT_SALT_BYTES = 16
SCRYPT_MAXMEM = 128 * 1024 * 1024


def _b64e(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def hash_password(password: str) -> str:
    """Hash a password with salted scrypt.  Format: scrypt$N$r$p$salt$hash."""

    salt = secrets.token_bytes(SCRYPT_SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
        maxmem=SCRYPT_MAXMEM,
    )
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64e(salt)}${_b64e(digest)}"


def verify_password(password: str, stored: str | None) -> bool:
    """Constant-time verification of a password against a stored scrypt hash."""

    if not stored:
        return False
    try:
        scheme, n_s, r_s, p_s, salt_s, hash_s = stored.split("$")
        if scheme != "scrypt":
            return False
        n, r, p = int(n_s), int(r_s), int(p_s)
        salt = _b64d(salt_s)
        expected = _b64d(hash_s)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
            maxmem=SCRYPT_MAXMEM,
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


#: A valid hash used to burn comparable CPU when the account does not exist.
DUMMY_PASSWORD_HASH = hash_password("opensmith-dummy-password-not-a-real-account")


# -- Comparisons / randomness ----------------------------------------------


def const_eq(a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return False
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def random_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def session_token_hash(token: str, secret_key: str) -> str:
    """HMAC-SHA256 of a session token (peppered with OPENSMITH_SECRET_KEY)."""

    return hmac.new(
        secret_key.encode("utf-8"), token.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def csrf_token_hash(token: str) -> str:
    return sha256_hex(token)


# -- API keys ---------------------------------------------------------------

API_KEY_PREFIX = "osm_live_"


def generate_api_key() -> tuple[str, str, str, str]:
    """Return ``(full_key, prefix, last4, sha256_hash)``.

    The full key has 256 bits of entropy; only its SHA-256 is persisted.
    """

    token = random_token(32)
    full_key = f"{API_KEY_PREFIX}{token}"
    prefix = f"{API_KEY_PREFIX}{token[:8]}"
    last4 = token[-4:]
    return full_key, prefix, last4, sha256_hex(full_key)


def hash_api_key(full_key: str) -> str:
    """Contract: API keys are stored as SHA-256 of the high-entropy key."""

    return sha256_hex(full_key)


# -- Validation helpers ------------------------------------------------------

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
TRACE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
THREAD_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def normalise_email(email: str) -> str:
    return email.strip().lower()


def is_valid_email(email: str) -> bool:
    return bool(email) and len(email) <= 320 and bool(EMAIL_RE.match(email))


#: Password policy (v0.1.1): scrypt storage + a deliberately conservative,
#: dependency-free minimum.  See docs/API.md §1 (Passwords) for the rationale and the
#: residual limitations (no breach-list check, no MFA, no composition rules).
PASSWORD_MIN_LENGTH = 10
PASSWORD_MAX_LENGTH = 200


def password_policy_error(password: str, *, email: str | None = None) -> str | None:
    """Return a human-readable policy violation, or ``None`` when acceptable.

    Rules (kept compatible with existing accounts and test fixtures such as
    ``admin-password-123``):

    * 10-200 characters (no silent trimming/stripping of the password);
    * must contain at least one non-whitespace character;
    * must not equal the account email (case-insensitive) when known.

    Existing stored scrypt hashes are never invalidated: this only applies to
    new passwords (bootstrap, admin-create-user, change-password).
    """

    value = password or ""
    if len(value) < PASSWORD_MIN_LENGTH:
        return "must be at least 10 characters"
    if len(value) > PASSWORD_MAX_LENGTH:
        return "must be at most 200 characters"
    if not value.strip():
        return "must not be only whitespace"
    if email and normalise_email(value) == normalise_email(email):
        return "must not be the same as the account email"
    return None


def slugify(value: str, *, max_len: int = 60, fallback: str = "item") -> str:
    text = unicodedata.normalize("NFKD", value or "")
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    text = re.sub(r"-{2,}", "-", text)
    if not text:
        text = fallback
    if len(text) > max_len:
        text = text[:max_len].rstrip("-")
    return text or fallback


def new_uuid() -> uuid.UUID:
    return uuid.uuid4()


def new_hex_id() -> str:
    return uuid.uuid4().hex
