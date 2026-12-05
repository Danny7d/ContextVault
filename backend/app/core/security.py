import asyncio
import hashlib
import hmac
import re
import secrets

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_PASSWORD_HASHER = PasswordHasher(type=Type.ID)

# Precomputed Argon2id hash used when an account does not exist to equalize login timing.
_DUMMY_ARGON2ID_HASH = (
    "$argon2id$v=19$m=65536,t=3,p=4$"
    "NOfWexXKVJaU+1Is7taj/Q$k0Z547554jhIIUmfy65W5Bi0p+vQZqT7hCLcSpdnk0c"
)

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_API_KEY_RE = re.compile(r"^(cv_live_[0-9a-f]{8})_([A-Za-z0-9_-]{32,})$")
_DUMMY_HMAC_DIGEST = "0" * 64


def normalize_email(email: str) -> str:
    """Normalize an email address by trimming whitespace and lowercasing."""
    return email.strip().lower()


def slugify_name(value: str) -> str:
    """Convert an application name into a URL-safe lowercase slug."""
    cleaned = _NON_ALNUM_RE.sub("-", value.strip().lower()).strip("-")
    return cleaned[:120].strip("-")


def generate_opaque_token() -> str:
    """Generate a cryptographically random 256-bit URL-safe opaque token."""
    return secrets.token_urlsafe(32)


def hash_token(raw_token: str) -> str:
    """Compute a deterministic SHA-256 hex digest for server-side token storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def constant_time_equals(expected: str, provided: str) -> bool:
    """Compare two strings using constant-time comparison."""
    return secrets.compare_digest(expected.encode("utf-8"), provided.encode("utf-8"))


async def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id without blocking the event loop."""
    return await asyncio.to_thread(_PASSWORD_HASHER.hash, password)


def _verify_password_sync(password: str, password_hash: str) -> tuple[bool, bool]:
    try:
        verified = _PASSWORD_HASHER.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False, False

    if not verified:
        return False, False
    return True, _PASSWORD_HASHER.check_needs_rehash(password_hash)


async def verify_password(password: str, password_hash: str) -> tuple[bool, bool]:
    """Verify a password against an Argon2id hash and report whether rehash is needed."""
    return await asyncio.to_thread(_verify_password_sync, password, password_hash)


async def verify_dummy_password(password: str) -> None:
    """Perform dummy Argon2id verification to mitigate account-existence timing leaks."""
    await asyncio.to_thread(_verify_password_sync, password, _DUMMY_ARGON2ID_HASH)


def generate_api_key_parts() -> tuple[str, str]:
    """Generate `(raw_api_key, key_prefix)` with 256-bit secret randomness."""
    key_id = secrets.token_hex(4)
    key_prefix = f"cv_live_{key_id}"
    secret_part = secrets.token_urlsafe(32)
    return f"{key_prefix}_{secret_part}", key_prefix


def parse_api_key_prefix(raw_api_key: str) -> str | None:
    """Validate API key format and extract its non-secret prefix, or return None."""
    match = _API_KEY_RE.match(raw_api_key)
    if match is None:
        return None
    return match.group(1)


def hmac_hash_api_key(raw_api_key: str, *, pepper: str) -> str:
    """Compute an HMAC-SHA256 hex digest of an API key using `API_KEY_PEPPER`."""
    return hmac.new(
        pepper.encode("utf-8"),
        raw_api_key.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify_api_key_digest(raw_api_key: str, *, expected_digest: str, pepper: str) -> bool:
    """Verify an API key against a stored HMAC-SHA256 digest in constant time."""
    candidate_digest = hmac_hash_api_key(raw_api_key, pepper=pepper)
    return hmac.compare_digest(candidate_digest, expected_digest)


def perform_dummy_api_key_check(raw_api_key: str, *, pepper: str) -> None:
    """Run HMAC computation + compare_digest when no prefix matches to equalize timing."""
    candidate_digest = hmac_hash_api_key(raw_api_key, pepper=pepper)
    hmac.compare_digest(candidate_digest, _DUMMY_HMAC_DIGEST)
