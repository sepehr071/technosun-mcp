from pathlib import Path

import httpx
import pytest

from technosun_mcp import http

pytestmark = pytest.mark.anyio


async def test_public_tools_match_readme(client):
    tools = (await client.list_tools()).tools
    readme = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    assert {t.name for t in tools} == {
        "tsn_search",
        "tsn_filters",
        "tsn_suggest",
        "tsn_product",
        "tsn_related",
        "tsn_compare",
    }
    for tool in tools:
        assert tool.annotations.read_only_hint and not tool.annotations.destructive_hint
        assert tool.title and tool.description
        assert f"| `{tool.name}` |" in readme


async def test_bad_arguments_are_rejected_before_io(client, api):
    for arguments in ({"query": "   "}, {"query": "abc", "limit": 0}, {"query": "a" * 130}):
        result = await client.call_tool("tsn_search", arguments)
        assert result.is_error
    assert not api.calls


async def test_uses_get_cache_and_retries_dropped_connections(api):
    def flaky(request):
        if len(api.calls) == 1:
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(200, json={"ok": True})

    api["/catalog"] = flaky
    assert (await http.get("/catalog", {"q": "کالا"})).json() == {"ok": True}
    await http.get("/catalog", {"q": "کالا"})
    assert len(api.calls) == 2
    await http.get("/catalog", {"q": "other"})
    assert len(api.calls) == 3
    assert all(r.url.host == "api.technosun.ir" and r.method == "GET" and r.url.scheme == "https" for r in api.calls)


@pytest.mark.parametrize(("code", "attempts"), [(302, 1), (403, 1), (404, 1), (429, 1), (503, 3)])
async def test_http_errors_do_not_follow_redirects(api, code, attempts):
    api["/catalog"] = lambda r: httpx.Response(code, headers={"location": "https://example.org/"})
    with pytest.raises(http.ApiError, match=f"HTTP {code}"):
        await http.get("/catalog")
    assert len(api.calls) == attempts


@pytest.mark.parametrize("path", ["https://example.org", "//example.org", "/../admin", "/shop?redirect=1"])
async def test_only_local_paths(api, path):
    with pytest.raises(http.ApiError):
        await http.get(path)
    assert not api.calls


@pytest.mark.parametrize("proxy", ["", "http://127.0.0.1:1"])
async def test_transport_controls_proxy_explicitly(monkeypatch, proxy):
    from curl_cffi.const import CurlOpt

    options = {}

    def capture(**kwargs):
        options.update(kwargs)
        return httpx.MockTransport(lambda r: httpx.Response(200, json={}))

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:2")
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("TECHNOSUN_MCP_PROXY", proxy)
    monkeypatch.setattr(http, "AsyncCurlTransport", capture)
    await http.get("/catalog")
    assert options["proxy"] == (proxy or None)
    assert options["curl_options"][CurlOpt.NOPROXY] == ("" if proxy else "*")


async def test_oversized_stream_stops_before_cache(api, monkeypatch):
    class Large(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"123"
            yield b"456"
            raise AssertionError("Oversized response was read to the end.")

    monkeypatch.setattr(http, "MAX_BODY", 5)
    api["/catalog"] = lambda r: httpx.Response(200, stream=Large())
    with pytest.raises(http.ApiError, match="too large"):
        await http.get("/catalog")
    assert len(api.calls) == 1
    api["/catalog"] = {"x": 1}
    monkeypatch.setattr(http, "MAX_BODY", 30)
    assert (await http.get("/catalog")).json() == {"x": 1}


async def test_decoded_response_preserves_type_and_catalog_totals(api):
    import gzip

    class Encoded(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield gzip.compress("کالا".encode())

    headers = {"content-encoding": "gzip", "content-type": "text/plain; charset=utf-8", "x-wp-total": "19"}
    api["/catalog"] = lambda r: httpx.Response(200, headers=headers, stream=Encoded())
    response = await http.get("/catalog")
    assert response.text == "کالا" and response.headers["x-wp-total"] == "19"
    assert "content-encoding" not in response.headers


async def test_curl_stream_timeout_returns_actionable_error(api):
    from curl_cffi.requests.exceptions import Timeout

    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"partial"
            raise Timeout("uncaught upstream detail")

    api["/catalog"] = lambda r: httpx.Response(200, stream=Interrupted())
    with pytest.raises(http.ApiError, match="Timeout") as error:
        await http.get("/catalog")
    assert len(api.calls) == 3 and "uncaught upstream detail" not in str(error.value)


@pytest.mark.parametrize(
    ("status", "header"), [(429, "120"), (503, "120"), (503, "Thu, 31 Dec 2099 23:59:59 GMT"), (503, "9" * 32)]
)
async def test_long_retry_after_defers_future_requests_without_sleeping(api, monkeypatch, status, header):
    delays = []

    async def record(delay):
        delays.append(delay)

    monkeypatch.setattr(http.asyncio, "sleep", record)
    api["/catalog"] = lambda r: httpx.Response(status, headers={"Retry-After": header})
    with pytest.raises(http.ApiError, match=r"Retry-After"):
        await http.get("/catalog")
    with pytest.raises(http.ApiError, match=r"Retry-After"):
        await http.get("/another")
    assert len(api.calls) == 1 and not any(delays)


@pytest.mark.parametrize("header", ["3", "00000000000003", "Thu, 01 Jan 1970 00:01:43 GMT"])
async def test_short_retry_after_is_respected_in_full(api, monkeypatch, header):
    from types import SimpleNamespace

    clock = [100.0]

    async def advance(delay):
        clock[0] += delay

    monkeypatch.setattr(http, "time", SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0]))
    monkeypatch.setattr(http.asyncio, "sleep", advance)

    def respond(request):
        if len(api.calls) == 1:
            return httpx.Response(503, headers={"retry-after": header})
        return httpx.Response(200, json={"ok": True})

    api["/catalog"] = respond
    assert (await http.get("/catalog")).json() == {"ok": True}
    assert len(api.calls) == 2 and clock[0] >= 103


async def test_invalid_retry_after_keeps_bounded_retries(api):
    api["/catalog"] = lambda r: httpx.Response(503, headers={"Retry-After": "unknown"})
    with pytest.raises(http.ApiError, match="HTTP 503"):
        await http.get("/catalog")
    assert len(api.calls) == 3


async def test_long_wait_expires_on_the_monotonic_clock(api, monkeypatch):
    from types import SimpleNamespace

    clock = [100.0]
    monkeypatch.setattr(http, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    api["/catalog"] = lambda r: httpx.Response(429, headers={"Retry-After": "120"})
    with pytest.raises(http.ApiError, match="120"):
        await http.get("/catalog")
    api["/catalog"] = {"ok": True}
    clock[0] += 119.9
    with pytest.raises(http.ApiError, match="Retry-After"):
        await http.get("/catalog")
    clock[0] += 0.1
    assert (await http.get("/catalog")).json() == {"ok": True}
    assert len(api.calls) == 2
