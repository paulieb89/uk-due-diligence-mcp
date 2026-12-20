"""company_psc overseas_corporate_psc_flag (data-quality review 2026-12-14, F5).

The flag is described to agents as a sign of an offshore beneficial
ownership chain. It used to:

- fall back to identification.legal_authority when country_registered was
  missing, but legal_authority is a statute ("Companies Act 2006"), not a
  place, so every UK parent filed that way counted as offshore;
- recognise only 7 exact spellings of the UK, so "Great Britain", "UK" or
  "England, United Kingdom" counted as offshore;
- count ceased PSCs, so a parent that left in 2015 still flagged today.

The review's synthetic fixture (one of each) gave 3 where the answer is 0.
These tests build that fixture and its controls and drive the real tool
through the MCP client against a mocked Companies House.
"""

from __future__ import annotations

import httpx
import pytest
import pytest_asyncio
from fastmcp import Client

import companies_house
import http_client
from server import mcp


@pytest_asyncio.fixture
async def client():
    async with Client(mcp) as c:
        yield c


def _corporate(name: str, *, ceased_on: str | None = None, **identification) -> dict:
    item = {
        "kind": "corporate-entity-person-with-significant-control",
        "name": name,
        "notified_on": "2016-04-06",
        "natures_of_control": ["ownership-of-shares-75-to-100-percent"],
        "identification": identification,
    }
    if ceased_on:
        item["ceased_on"] = ceased_on
        item["ceased"] = True
    return item


def _individual(name: str) -> dict:
    return {
        "kind": "individual-person-with-significant-control",
        "name": name,
        "notified_on": "2016-04-06",
        "nationality": "British",
        "country_of_residence": "England",
        "natures_of_control": ["ownership-of-shares-25-to-50-percent"],
    }


def _install(monkeypatch, items: list[dict]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/persons-with-significant-control"):
            return httpx.Response(200, json={"items": items, "total_results": len(items)})
        return httpx.Response(200, json={"company_number": "01234567", "type": "ltd"})

    def factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=http_client.CH_BASE, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(companies_house, "companies_house_client", factory)


async def _psc(client, monkeypatch, items):
    _install(monkeypatch, items)
    result = await client.call_tool("company_psc", {"company_number": "01234567"})
    return result.structured_content


@pytest.mark.asyncio
async def test_review_fixture_is_zero(client, monkeypatch):
    """The original failure: 3 for a fixture where the right answer is 0."""
    out = await _psc(
        client,
        monkeypatch,
        [
            _corporate("UK PARENT A LIMITED", legal_authority="Companies Act 2006", legal_form="Private Limited Company"),
            _corporate("UK PARENT B LIMITED", country_registered="Great Britain", legal_authority="Companies Act 2006"),
            _corporate("BVI HOLDINGS LTD", ceased_on="2015-03-01", country_registered="British Virgin Islands"),
        ],
    )
    assert out["overseas_corporate_psc_flag"] == 0
    # The UK parent with no country_registered is not called UK either: it
    # is reported as unplaced, so the agent knows the flag could not see it.
    assert out["corporate_psc_jurisdiction_unknown"] == 1


@pytest.mark.asyncio
async def test_active_offshore_parent_counts(client, monkeypatch):
    out = await _psc(
        client,
        monkeypatch,
        [_corporate("BVI HOLDINGS LTD", country_registered="British Virgin Islands", legal_authority="BVI Business Companies Act 2004")],
    )
    assert out["overseas_corporate_psc_flag"] == 1
    assert out["corporate_psc_jurisdiction_unknown"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "country",
    [
        "England And Wales",
        "England & Wales",
        "ENGLAND",
        "Wales",
        "Scotland",
        "Northern Ireland",
        "United Kingdom",
        "UK",
        "U.K.",
        "Great Britain",
        "GB",
        "England, United Kingdom",
        "United Kingdom (England And Wales)",
        "Companies House",
        "Registrar Of Companies For England And Wales",
        "  united   kingdom ",
    ],
)
async def test_uk_spellings_are_not_overseas(client, monkeypatch, country):
    out = await _psc(client, monkeypatch, [_corporate("PARENT LIMITED", country_registered=country)])
    assert out["overseas_corporate_psc_flag"] == 0
    assert out["corporate_psc_jurisdiction_unknown"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "country",
    [
        "Jersey",
        "Guernsey",
        "Isle Of Man",
        "Ireland",
        "Republic Of Ireland",
        "New South Wales",
        "United States",
        "Delaware, USA",
        "Cayman Islands",
        "Registrar Of Companies, Jersey",
        "Netherlands",
    ],
)
async def test_non_uk_places_are_overseas(client, monkeypatch, country):
    """Crown Dependencies and look-alikes (Ireland, New South Wales, United
    States) must not be swallowed by the wider UK alias set."""
    out = await _psc(client, monkeypatch, [_corporate("PARENT", country_registered=country)])
    assert out["overseas_corporate_psc_flag"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("identification", [{}, {"legal_authority": "Cayman Companies Law"}, {"country_registered": "  "}, {"country_registered": "Register Of Companies"}])
async def test_missing_or_unplaceable_country_is_unknown_not_offshore(client, monkeypatch, identification):
    """legal_authority names a statute, not a place; a missing or placeless
    country is unknown, never a positive and never a clean negative."""
    out = await _psc(client, monkeypatch, [_corporate("PARENT", **identification)])
    assert out["overseas_corporate_psc_flag"] == 0
    assert out["corporate_psc_jurisdiction_unknown"] == 1


@pytest.mark.asyncio
async def test_ceased_and_individual_pscs_are_ignored(client, monkeypatch):
    out = await _psc(
        client,
        monkeypatch,
        [
            _corporate("OLD CAYMAN PARENT", ceased_on="2019-01-01", country_registered="Cayman Islands"),
            _corporate("OLD UNKNOWN PARENT", ceased_on="2019-01-01"),
            _individual("A PERSON"),
        ],
    )
    assert out["overseas_corporate_psc_flag"] == 0
    assert out["corporate_psc_jurisdiction_unknown"] == 0
    assert out["total"] == 3  # entries are still all returned


@pytest.mark.asyncio
async def test_legal_person_kind_counts_too(client, monkeypatch):
    item = _corporate("STATE BODY", country_registered="France")
    item["kind"] = "legal-person-person-with-significant-control"
    out = await _psc(client, monkeypatch, [item])
    assert out["overseas_corporate_psc_flag"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("place", "overseas", "unknown"),
    [("Companies House", 0, 0), ("England & Wales", 0, 0), ("Cayman Islands Registrar", 1, 0), ("", 0, 1)],
)
async def test_place_registered_is_the_fallback_place(client, monkeypatch, place, overseas, unknown):
    """Live records carry place_registered ("Companies House", "England &
    Wales"); it is a place, so it is read when country_registered is absent."""
    out = await _psc(
        client,
        monkeypatch,
        [_corporate("PARENT", legal_authority="Companies Act 2006", place_registered=place)],
    )
    assert out["overseas_corporate_psc_flag"] == overseas
    assert out["corporate_psc_jurisdiction_unknown"] == unknown
