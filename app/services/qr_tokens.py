"""
services/qr_tokens.py – Deterministic QR tokens and human-readable fallback codes.

Tokens and fallback codes are derived via HMAC-SHA256 from SECRET_KEY + station name
+ level number, so printed QR cards survive database resets and reseeds.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import urllib.parse
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.models import StationLevel

# Unambiguous uppercase alphanumeric alphabet (excludes 0, O, 1, I, L)
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
_TOKEN_RE = re.compile(r"^st_[0-9a-fA-F]{10}$")


def _get_secret_key(secret_key: str | None) -> str:
    if secret_key is not None:
        return secret_key
    from app.config import settings

    return settings.SECRET_KEY


def make_station_token(
    station_name: str,
    level_number: int,
    secret_key: str | None = None,
) -> str:
    """Return a deterministic deep-link token (st_<10 hex chars>) for a station level."""
    key = _get_secret_key(secret_key)
    msg = f"station:{station_name}:{level_number}".encode("utf-8")
    digest = hmac.new(key.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:10]
    return f"st_{digest}"


def make_short_code(
    station_name: str,
    level_number: int,
    secret_key: str | None = None,
) -> str:
    """Return a deterministic 6-character fallback code formatted as XXX-XXX."""
    key = _get_secret_key(secret_key)
    msg = f"code:{station_name}:{level_number}".encode("utf-8")
    digest = hmac.new(key.encode("utf-8"), msg, hashlib.sha256).digest()
    chars = "".join(CODE_ALPHABET[b % len(CODE_ALPHABET)] for b in digest[:6])
    return f"{chars[:3]}-{chars[3:6]}"


def make_qr_payload(
    station_name: str,
    level_number: int,
    bot_username: str = "",
    secret_key: str | None = None,
) -> str:
    """Return the string encoded in the QR code (Telegram deep link if username set)."""
    token = make_station_token(station_name, level_number, secret_key=secret_key)
    clean_username = bot_username.strip().lstrip("@")
    if clean_username:
        return f"https://t.me/{clean_username}?start={token}"
    return token


def extract_token_or_code(raw: str) -> tuple[str | None, str | None]:
    """
    Parse raw QR payload, deep-link URL, or typed short code.

    Returns (token, normalized_short_code) where at most one is non-None.
    """
    text = (raw or "").strip()
    if not text:
        return (None, None)

    lowered = text.lower()
    if lowered.startswith("t.me/"):
        text = f"https://{text}"
        lowered = text.lower()

    if lowered.startswith(("http://", "https://", "tg://")):
        parsed = urllib.parse.urlparse(text)
        qs = urllib.parse.parse_qs(parsed.query)
        start_vals = qs.get("start")
        if start_vals and start_vals[0].strip():
            text = start_vals[0].strip()

    if _TOKEN_RE.fullmatch(text):
        return (text.lower(), None)

    normalized = re.sub(r"[^A-Z0-9]", "", text.upper())
    if len(normalized) == 6 and all(ch in CODE_ALPHABET for ch in normalized):
        return (None, normalized)

    return (None, None)


async def resolve_station_level(
    db: AsyncSession,
    raw_input: str,
    secret_key: str | None = None,
) -> StationLevel | None:
    """Resolve a scanned QR payload, token, or short code to a StationLevel."""
    token, short_code = extract_token_or_code(raw_input)
    if token is None and short_code is None:
        return None

    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from app.models import StationLevel

    result = await db.execute(
        select(StationLevel).options(selectinload(StationLevel.station))
    )
    levels = result.scalars().all()

    for lv in levels:
        if lv.station is None:
            continue
        if token is not None:
            if make_station_token(lv.station.name, lv.level_number, secret_key=secret_key) == token:
                return lv
        if short_code is not None:
            expected_code = make_short_code(
                lv.station.name, lv.level_number, secret_key=secret_key
            ).replace("-", "")
            if expected_code == short_code:
                return lv

    return None
