"""land_title_search completeness, category and coverage (data-quality
review 2026-12-14, F4).

The SPARQL query hard-coded LIMIT 10 and `total` was the returned count, so
an agent could not tell "these are all the sales" from "the first 10". The
transaction category (standard vs additional price paid, which covers
repossessions and transfers that are not open-market sales) was not
returned, so £3,000 and £24.2m sales sat side by side unexplained.
propertyType "otherPropertyType" came out as "Otherpropertytype". Nothing
said results are postcode-level or what an empty result means.

Live probe (HMLR SPARQL, 2026-12-20, codes and counts only): E14 9GE has
exactly 10 Price Paid rows, all additionalPricePaidTransaction /
otherPropertyType; SE1 7PB has both standardPricePaidTransaction and
additionalPricePaidTransaction.
"""

from __future__ import annotations

import urllib.parse

import httpx
import pytest
import pytest_asyncio
from fastmcp import Client

import http_client
from server import mcp

PPI = "http://landregistry.data.gov.uk/def/ppi/"
COMMON = "http://landregistry.data.gov.uk/def/common/"


@pytest_asyncio.fixture
async def client():
    async with Client(mcp) as c:
        yield c


def _binding(i: int, *, category: str | None = "standardPricePaidTransaction", ptype: str = "terraced") -> dict:
    b = {
        "pricePaid": {"value": str(100000 + i)},
        "transactionDate": {"value": f"2020-01-{i + 1:02d}"},
        "postcode": {"value": "E14 9GE"},
        "propertyType": {"value": f"{COMMON}{ptype}"},
        "estateType": {"value": f"{COMMON}leasehold"},
    }
    if category:
        b["cat"] = {"value": f"{PPI}{category}"}
    return b


def _install(monkeypatch, bindings: list[dict], seen: list[str] | None = None) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        query = urllib.parse.parse_qs(request.content.decode())["query"][0]
        if seen is not None:
            seen.append(query)
        # Honour the query's LIMIT, as the real endpoint does.
        limit = int(query.rsplit("LIMIT", 1)[1].split()[0])
        return httpx.Response(200, json={"results": {"bindings": bindings[:limit]}})

    monkeypatch.setattr(
        http_client, "land_registry_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )


async def _search(client, pc="E14 9GE"):
    return (await client.call_tool("land_title_search", {"address_or_postcode": pc})).structured_content


@pytest.mark.asyncio
async def test_more_than_the_cap_is_reported_partial(client, monkeypatch):
    """The original failure: 11+ sales came back as 10 with nothing saying more exist."""
    _install(monkeypatch, [_binding(i) for i in range(15)])
    out = await _search(client)
    assert out["total"] == 10
    assert len(out["transactions"]) == 10
    assert out["is_partial"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("n", [0, 1, 10])
async def test_at_or_below_the_cap_is_complete(client, monkeypatch, n):
    _install(monkeypatch, [_binding(i) for i in range(n)])
    out = await _search(client)
    assert out["total"] == n
    assert out["is_partial"] is False


@pytest.mark.asyncio
async def test_query_asks_for_one_more_than_the_cap(client, monkeypatch):
    seen: list[str] = []
    _install(monkeypatch, [], seen)
    await _search(client)
    assert "LIMIT 11" in seen[0]
    assert "transactionCategory" in seen[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("category", "label"),
    [("standardPricePaidTransaction", "Standard"), ("additionalPricePaidTransaction", "Additional"), (None, None), ("somethingNew", None)],
)
async def test_transaction_category_is_returned(client, monkeypatch, category, label):
    _install(monkeypatch, [_binding(0, category=category)])
    out = await _search(client)
    assert out["transactions"][0]["transaction_category"] == label


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ptype", "label"),
    [("otherPropertyType", "Other"), ("terraced", "Terraced"), ("semi-detached", "Semi Detached"), ("flat-maisonette", "Flat Maisonette"), ("detached", "Detached")],
)
async def test_property_type_labels(client, monkeypatch, ptype, label):
    _install(monkeypatch, [_binding(0, ptype=ptype)])
    out = await _search(client)
    assert out["transactions"][0]["property_type"] == label


@pytest.mark.asyncio
async def test_coverage_note_states_scope_and_empty_meaning(client, monkeypatch):
    _install(monkeypatch, [])
    out = await _search(client)
    note = out["coverage_note"]
    assert "England and Wales" in note
    assert "postcode" in note.lower()
    assert "not that the property has never sold" in note
    assert "Open Government Licence" in note
