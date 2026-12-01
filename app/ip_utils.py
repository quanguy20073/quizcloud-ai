from __future__ import annotations

import hashlib
import hmac
import secrets
import string
import unicodedata
from fastapi import Request


def get_client_ip(request: Request) -> str:
    """Extract the real client IP cleanly behind Render/Vercel/Cloudflare proxies."""
    for header in ("cf-connecting-ip", "x-real-ip", "x-forwarded-for"):
        val = request.headers.get(header)
        if val:
            first_ip = val.split(",")[0].strip()
            if first_ip:
                return first_ip
    if request.client and request.client.host:
        return request.client.host
    return "127.0.0.1"


def _ascii_prefix(name: str) -> str:
    """Take the last Vietnamese word of display_name and convert to 2-4 ASCII letters."""
    normalized = unicodedata.normalize("NFD", name.strip())
    # Handle Vietnamese đ/Đ explicitly before stripping diacritics
    normalized = normalized.replace("đ", "d").replace("Đ", "D")
    stripped = "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")
    words = [w for w in "".join(c if c.isalnum() or c.isspace() else " " for c in stripped).split() if w]
    base = words[-1] if words else "USER"
    letters = "".join(c for c in base.upper() if c in string.ascii_uppercase)
    if len(letters) < 2:
        letters = (letters + "QC")[:3]
    return letters[:4]


def generate_recovery_code(display_name: str) -> str:
    """Generate a friendly personal code like MAI-4821."""
    prefix = _ascii_prefix(display_name)
    digits = "".join(secrets.choice(string.digits) for _ in range(4))
    return f"{prefix}-{digits}"


def mask_recovery_code(code: str) -> str:
    """Mask digits for IP-suggestion display (e.g. MAI-****)."""
    if "-" in code:
        prefix, _ = code.split("-", 1)
        return f"{prefix}-****"
    return f"{code[:2]}****"


def generate_device_token(is_guest: bool = False) -> str:
    tok = secrets.token_urlsafe(30 if is_guest else 32)
    return f"gst_{tok}" if is_guest else tok


def is_guest_token(device_token: str) -> bool:
    return bool(device_token and device_token.startswith("gst_"))


def verify_owner_code(provided: str, expected: str) -> bool:
    if not expected:
        return True
    if not provided:
        return False
    return hmac.compare_digest(provided.strip(), expected.strip())


def generate_share_code() -> str:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def hash_share_password(password: str) -> str:
    """Create a salted SHA-256 password hash (format: salt$hex)."""
    salt = secrets.token_hex(12)
    digest = hashlib.sha256(f"{salt}:{password}".encode("utf-8")).hexdigest()
    return f"{salt}${digest}"


def verify_share_password(password: str, stored_hash: str) -> bool:
    """Constant-time verification against a stored salted SHA-256 hash."""
    if not stored_hash or "$" not in stored_hash:
        return False
    salt, expected = stored_hash.split("$", 1)
    actual = hashlib.sha256(f"{salt}:{password}".encode("utf-8")).hexdigest()
    return hmac.compare_digest(actual, expected)


def make_folder_access_token(folder_id: str, share_code: str, password_hash: str) -> str:
    """Derive a deterministic access token bound to folder_id, share_code, and current password_hash."""
    msg = f"qc-folder:{folder_id}:{share_code}".encode("utf-8")
    key = (password_hash or "public-no-password").encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def verify_folder_access_token(token: str, folder_id: str, share_code: str, password_hash: str) -> bool:
    if not token:
        return False
    expected = make_folder_access_token(folder_id, share_code, password_hash)
    return hmac.compare_digest(token.strip(), expected)
