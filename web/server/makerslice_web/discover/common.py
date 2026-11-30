"""Lenient JSON helpers (like `Lenient` in MakerWorld.swift), proxied image URLs and the portal error."""
from __future__ import annotations

import math
from urllib.parse import quote

from ..errors import ApiError
from ..outbound import Outbound, OutboundError, Reply

SOURCE_NAMES = {"makerWorld": "MakerWorld", "printables": "Printables"}


class PortalFailed(Exception):
    """German text for `502 portal_failed` (API.md 1.2)."""

    def api(self) -> ApiError:
        return ApiError(502, "portal_failed", str(self))


def l_str(v) -> str | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, str):
        return v or None
    if isinstance(v, (int, float)) and math.isfinite(v):
        return str(int(v)) if float(v).is_integer() else str(v)
    return None


def l_int(v) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and math.isfinite(v):
        return int(v)
    if isinstance(v, str):
        try:
            return int(float(v.strip()))
        except ValueError:
            return None
    return None


def l_float(v) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)) and math.isfinite(v):
        return float(v)
    if isinstance(v, str):
        try:
            f = float(v.strip())
        except ValueError:
            return None
        return f if math.isfinite(f) else None
    return None


def l_bool(v) -> bool | None:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return v in ("true", "1")
    return None


def l_url(v) -> str | None:
    s = l_str(v)
    return s if s and s.startswith("https://") else None


def d(v) -> dict:
    return v if isinstance(v, dict) else {}


def lst(v) -> list:
    return v if isinstance(v, list) else []


def img(url: str | None, w: int) -> str | None:
    return f"/api/img?src={quote(url, safe='')}&w={w}" if url else None


async def call_json(ob: Outbound, name: str, method: str, url: str, **kw) -> object:
    """A portal call that must answer 200 with JSON; anything else is PortalFailed with the contract's texts."""
    try:
        reply: Reply = await ob.request(method, url, **kw)
    except OutboundError as e:
        raise PortalFailed(f"{name} ist nicht erreichbar: {e}") from None
    if reply.status != 200:
        raise PortalFailed(f"{name} antwortet nicht wie erwartet (HTTP {reply.status}).")
    data = reply.json()
    if data is None:
        raise PortalFailed(f"{name} antwortet nicht wie erwartet (HTTP {reply.status}).")
    return data
