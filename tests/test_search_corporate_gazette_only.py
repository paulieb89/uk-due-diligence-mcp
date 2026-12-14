"""`search` must not surface personal-insolvency Gazette notices.

The Gazette leg of `search` used to query the insolvency feed with no category,
so a keyword such as "bankruptcy" returned category 25 notices (bankruptcy
orders of named individuals, some over a decade old). Personal insolvency is
reachable only through the opt-in tools in #84/#85, which apply a 15-month
window and a historical-record label (PRIVACY.md). `search` must ask the feed
for category 24 and drop any non-corporate code even if the feed ignores that.
Offline: the Gazette client is replaced with an httpx MockTransport.
"""

from __future__ import annotations

from collections import deque

import httpx
import pytest
import pytest_asyncio
from fastmcp import Client

import http_client
import search_fetch
from server import mcp

FEED_PATH = "/insolvency/notice/data.json"


@pytest_asyncio.fixture
async def mcp_client():
    async with Client(mcp) as c:
        yield c


@pytest.fixture(autouse=True)
def fresh_gazette_pacing(monkeypatch):
    monkeypatch.setattr(http_client, "_gazette_sent", deque())
    monkeypatch.setattr(http_client, "_gazette_blocked_until", 0.0)


def _entry(numeric_id: int, code: str) -> dict:
    return {
        "f:notice-code": code,
        "id": f"https://www.thegazette.co.uk/id/notice/{numeric_id}",
        "published": "2010-01-01T00:00:00Z",
        "title": "SYNTHETIC ENTRY",
        "content": "<p>synthetic</p>",
    }


def _use_feed(monkeypatch, body: dict) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == FEED_PATH
        return httpx.Response(200, json=body)

    def make() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=http_client.GAZETTE_BASE, transport=httpx.MockTransport(handler)
        )

    monkeypatch.setattr(search_fetch, "gazette_client", make)
    return requests


@pytest.mark.asyncio
async def test_gazette_ids_requests_corporate_category(monkeypatch):
    requests = _use_feed(monkeypatch, {"entry": [_entry(1, "2450")]})

    ids = await search_fetch._gazette_ids("acme")

    assert ids == ["notice:1"]
    assert len(requests) == 1
    assert requests[0].url.params.get("categorycode") == "24"


@pytest.mark.asyncio
async def test_gazette_ids_drops_personal_codes_even_if_feed_returns_them(monkeypatch):
    # A feed that ignores categorycode: personal (25xx) and unknown codes must
    # still never reach `ids`.
    _use_feed(
        monkeypatch,
        {
            "entry": [
                _entry(1, "2525"),
                _entry(2, "2503"),
                _entry(3, "2410"),
                _entry(4, "9999"),
                _entry(5, "2506"),
            ]
        },
    )

    ids = await search_fetch._gazette_ids("bankruptcy")

    assert ids == ["notice:3"]


@pytest.mark.asyncio
async def test_gazette_ids_lone_personal_entry_dict(monkeypatch):
    # The feed sends a single entry as a dict, not a list.
    _use_feed(monkeypatch, {"entry": _entry(7, "2525")})

    assert await search_fetch._gazette_ids("bankruptcy") == []


@pytest.mark.asyncio
async def test_search_tool_returns_no_personal_notice_ids(monkeypatch, mcp_client):
    _use_feed(monkeypatch, {"entry": [_entry(1, "2525"), _entry(2, "2452")]})

    async def _none(_query):
        return []

    monkeypatch.setattr(
        search_fetch,
        "_REGISTERS",
        (
            ("company", _none),
            ("charity", _none),
            ("disqualification", _none),
            ("notice", search_fetch._gazette_ids),
        ),
    )

    result = await mcp_client.call_tool("search", {"query": "bankruptcy"})
    data = result.structured_content

    assert data["ids"] == ["notice:2"]
    assert data["registers_searched"] == ["company", "charity", "disqualification", "notice"]
    assert data["is_partial"] is False
