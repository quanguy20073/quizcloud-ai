from __future__ import annotations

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


def generate_device_token() -> str:
    return secrets.token_urlsafe(32)


def generate_share_code() -> str:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))
