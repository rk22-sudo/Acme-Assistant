"""Password hashing for local account authentication."""

import base64
import hashlib
import hmac
import secrets

N = 2**14
R = 8
P = 1
DKLEN = 32
MAXMEM = 64 * 1024 * 1024
SALT_BYTES = 16
MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 128


def _derive(password: str, salt: bytes, n: int = N, r: int = R, p: int = P) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=DKLEN, maxmem=MAXMEM)


def hash_password(password: str) -> str:
    if not isinstance(password, str) or not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise ValueError("Password must be between 10 and 128 characters")
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _derive(password, salt)
    enc = lambda value: base64.urlsafe_b64encode(value).decode("ascii")
    return f"scrypt${N}${R}${P}${enc(salt)}${enc(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    """Verify a stored hash; malformed hashes are treated as an ordinary mismatch."""
    if not isinstance(password, str) or not isinstance(encoded, str):
        return False
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        return False
    try:
        algorithm, n_text, r_text, p_text, salt_text, digest_text = encoded.split("$")
        if algorithm != "scrypt":
            return False
        n, r, p = int(n_text), int(r_text), int(p_text)
        # Bound parameters before deriving a key from untrusted database content.
        if n < 2 or n > 2**17 or n & (n - 1) or not 1 <= r <= 32 or not 1 <= p <= 4:
            return False
        salt = base64.b64decode(salt_text, altchars=b"-_", validate=True)
        expected = base64.b64decode(digest_text, altchars=b"-_", validate=True)
        if len(salt) != SALT_BYTES or len(expected) != DKLEN:
            return False
        actual = _derive(password, salt, n=n, r=r, p=p)
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError, OverflowError, MemoryError):
        return False


# A fixed-in-process hash lets login perform a scrypt operation for unknown emails.
DUMMY_HASH = hash_password("dummy-password-for-timing-only")
