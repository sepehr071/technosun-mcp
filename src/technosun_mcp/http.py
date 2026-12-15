"""Read public catalog pages from a single HTTPS origin."""

from __future__ import annotations

import asyncio
import math
import os
import random
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import unquote

import httpx
from curl_cffi import CurlError
from curl_cffi.const import CurlOpt
from httpx_curl_cffi import AsyncCurlTransport
from mcp.server.mcpserver.exceptions import ToolError

BASE = "https://api.technosun.ir"
JITTER = (0.15, 0.4)
RETRY_DELAY = 0.5
MAX_RETRY_WAIT = 10
_retry_until = 0.0
MAX_BODY = 5_000_000
_transport: httpx.AsyncBaseTransport | None = None
_client: httpx.AsyncClient | None = None
_limit: asyncio.Semaphore | None = None
_cache: dict[httpx.URL, tuple[float, httpx.Response]] = {}


class ApiError(ToolError):
    """The store did not provide a valid public response."""


def set_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    """Replace the transport for a test and discard loop-bound state."""
    global _transport, _client, _limit, _retry_until
    _retry_until = 0.0
    _transport, _client, _limit = transport, None, None
    _cache.clear()


def _retry_after(response: httpx.Response) -> float:
    """Parse both forms of HTTP Retry-After without shortening a requested wait."""
    value = response.headers.get("retry-after", "").strip()
    if not value:
        return 0
    if value.isascii() and value.isdigit():
        value = value.lstrip("0") or "0"
        # A delay of 10^12 seconds cannot expire during this process's lifetime.
        return int(value) if len(value) <= 12 else math.inf
    try:
        until = parsedate_to_datetime(value)
        if until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
        return max(0, math.ceil(until.timestamp() - time.time()))
    except (ValueError, TypeError, OverflowError, OSError):
        return 0


def _check_wait() -> None:
    if math.isinf(_retry_until):
        raise ApiError("The store requested a Retry-After beyond this process's lifetime.")
    remaining = math.ceil(_retry_until - time.monotonic())
    if remaining > 0:
        raise ApiError(f"The store requested Retry-After. Wait {remaining} seconds before retrying.")


def _record_wait(response: httpx.Response) -> float:
    global _retry_until
    seconds = _retry_after(response)
    if seconds:
        _retry_until = max(_retry_until, time.monotonic() + seconds)
        if math.isinf(seconds):
            _check_wait()
    return seconds


def _connection() -> tuple[httpx.AsyncClient, asyncio.Semaphore]:
    global _client, _limit
    if _client is None:
        proxy = os.getenv("TECHNOSUN_MCP_PROXY") or None
        _client = httpx.AsyncClient(
            transport=_transport
            or AsyncCurlTransport(
                impersonate="chrome",
                default_headers=True,
                proxy=proxy,
                curl_options={CurlOpt.NOPROXY: "" if proxy else "*"},
                max_connections=4,
            ),
            headers={"Accept-Language": "fa-IR,fa;q=0.9,en;q=0.8", "Referer": BASE + "/"},
            timeout=25,
            follow_redirects=False,
            trust_env=False,
        )
        _limit = asyncio.Semaphore(2)
    assert _limit is not None
    return _client, _limit


async def _read(client: httpx.AsyncClient, url: httpx.URL) -> httpx.Response:
    """Bound the decoded payload before parsing or caching it."""
    async with client.stream("GET", url) as response:
        if response.status_code != 200:
            return response
        body = bytearray()
        async for chunk in response.aiter_bytes():
            if len(body) + len(chunk) > MAX_BODY:
                raise ApiError("Catalog response is too large. Request fewer results.")
            body.extend(chunk)
        # httpx already decompressed the stream. Preserve only the headers used by parsers.
        headers = {k: v for k, v in response.headers.items() if k in {"content-type", "x-wp-total", "x-wp-totalpages"}}
        return httpx.Response(200, headers=headers, content=bytes(body), request=response.request)


async def get(path: str, params: dict[str, Any] | None = None) -> httpx.Response:
    """Fetch one public path, retrying only transient failures."""
    plain = unquote(path)
    if not plain.startswith("/") or "//" in plain or any(c in plain for c in "\\?#") or ".." in plain.split("/"):
        raise ApiError("Invalid catalog path.")
    url = httpx.URL(BASE + path, params=params)
    hit = _cache.get(url)
    if hit and time.monotonic() - hit[0] < 45:
        return hit[1]
    client, limit = _connection()
    for attempt in range(3):
        delay = RETRY_DELAY * 2**attempt
        try:
            async with limit:
                _check_wait()
                await asyncio.sleep(random.uniform(*JITTER))
                _check_wait()
                response = await _read(client, url)
        except (httpx.RequestError, CurlError, asyncio.TimeoutError) as exc:
            if attempt == 2:
                raise ApiError(
                    f"Could not reach api.technosun.ir ({type(exc).__name__}). Check connectivity or TECHNOSUN_MCP_PROXY."
                ) from exc
        else:
            code = response.status_code
            if code == 200:
                if len(_cache) >= 16:
                    _cache.pop(next(iter(_cache)))
                _cache[url] = (time.monotonic(), response)
                return response
            if code == 429 or code >= 500:
                requested = _record_wait(response)
                if requested and (requested > MAX_RETRY_WAIT or code == 429 or attempt == 2):
                    raise ApiError(f"HTTP {code}. Retry-After requested a {requested} second wait.")
                delay = max(delay, requested)
            if code < 500 or attempt == 2:
                hint = "Wait before retrying." if code == 429 else "Check the query or product identifier."
                raise ApiError(f"api.technosun.ir returned HTTP {code}. {hint}")
        await asyncio.sleep(delay)
    raise ApiError("The store did not respond.")


async def api(path: str, params: dict[str, Any] | None = None) -> Any:
    response = await get(path, params)
    try:
        return response.json()
    except ValueError as exc:
        raise ApiError("Expected JSON from api.technosun.ir. Try again later.") from exc
