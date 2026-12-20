"""Input validation and canonicalisation: inputs that used to return a
confident empty result (data-quality review 2026-12-14, F2 and F3).

F2  company_filing_history passed `category` straight to Companies House,
    which answers an unknown category with HTTP 200 and total_count 0. The
    existence probe then confirmed the company, so the empty page looked
    authoritative. Live on staging (v1.10.1, 2026-12-20): Carillion
    03782379 gave total_count 61 for "insolvency" and 0 for "insolvencies".

F3  land_title_search kept the postcode's spacing as typed. The SPARQL
    query matches the exact string, so "E149GE" returned 0 transactions
    while "E14 9GE" returned 10 (live on staging, 2026-12-20).

Every test drives the real tool through the MCP client against a mocked
transport, so it checks what an agent would receive.
"""

from __future__ import annotations

import urllib.parse

import httpx
import pytest
import pytest_asyncio
from fastmcp import Client
from fastmcp.exceptions import ToolError

import companies_house
import http_client
from mcpfleet_obs import parse_error_payload
from server import mcp


@pytest_asyncio.fixture
async def client():
    async with Client(mcp) as c:
        yield c


def _ch_factory(handler):
    def factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=http_client.CH_BASE, transport=httpx.MockTransport(handler))

    return factory


def _recording_ch_factory(requests: list[httpx.Request]):
    """A Companies House stand-in that records every request and answers the
    way the real API answers an unknown category: 200 with nothing in it."""

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/filing-history"):
            return httpx.Response(200, json={"total_count": 0, "items": []})
        return httpx.Response(200, json={"company_number": "03782379"})

    return _ch_factory(handler)


def _validation_payload(exc: ToolError):
    payload = parse_error_payload(str(exc))
    assert payload is not None, f"not a structured error: {exc}"
    return payload


# --------------------------------------------------------------------------
# F2: company_filing_history category
# --------------------------------------------------------------------------


class TestFilingCategory:
    @pytest.mark.asyncio
    async def test_unknown_category_is_validation_with_no_request(self, client, monkeypatch):
        """The original failure: "insolvencies" reached Companies House and
        came back as a clean total_count 0 for a company in liquidation."""
        requests: list[httpx.Request] = []
        monkeypatch.setattr(companies_house, "companies_house_client", _recording_ch_factory(requests))
        with pytest.raises(ToolError) as exc_info:
            await client.call_tool(
                "company_filing_history", {"company_number": "03782379", "category": "insolvencies"}
            )

        payload = _validation_payload(exc_info.value)
        assert payload.error_category == "validation"
        assert payload.is_retryable is False
        assert "insolvencies" in payload.description
        assert "insolvency" in payload.description  # the likely intended value is suggested
        assert requests == [], "an unknown category must be rejected before any upstream call"

    @pytest.mark.asyncio
    async def test_one_bad_value_in_a_list_rejects_the_call(self, client, monkeypatch):
        requests: list[httpx.Request] = []
        monkeypatch.setattr(companies_house, "companies_house_client", _recording_ch_factory(requests))
        with pytest.raises(ToolError) as exc_info:
            await client.call_tool(
                "company_filing_history", {"company_number": "03782379", "category": "mortgage,charges"}
            )
        assert _validation_payload(exc_info.value).error_category == "validation"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("category", [",", " , ", ""])
    async def test_empty_category_list_is_validation(self, client, monkeypatch, category):
        requests: list[httpx.Request] = []
        monkeypatch.setattr(companies_house, "companies_house_client", _recording_ch_factory(requests))
        with pytest.raises(ToolError) as exc_info:
            await client.call_tool(
                "company_filing_history", {"company_number": "03782379", "category": category}
            )
        assert _validation_payload(exc_info.value).error_category == "validation"
        assert requests == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("given", "sent"),
        [
            ("insolvency", "insolvency"),
            ("mortgage,officers", "mortgage,officers"),
            (" Insolvency , MORTGAGE ", "insolvency,mortgage"),
            ("insolvency,insolvency", "insolvency"),
            ("persons-with-significant-control", "persons-with-significant-control"),
        ],
    )
    async def test_known_categories_are_canonicalised_and_sent(self, client, monkeypatch, given, sent):
        seen: dict[str, str | None] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["category"] = request.url.params.get("category")
            return httpx.Response(
                200,
                json={"total_count": 1, "items": [{"transaction_id": "T1", "type": "LIQ02", "category": "insolvency"}]},
            )

        monkeypatch.setattr(companies_house, "companies_house_client", _ch_factory(handler))
        result = await client.call_tool(
            "company_filing_history", {"company_number": "03782379", "category": given}
        )
        assert seen["category"] == sent
        assert result.structured_content["category"] == sent

    @pytest.mark.asyncio
    async def test_liquidation_category_carries_a_note(self, client, monkeypatch):
        """'liquidation' is in Companies House's published enum, but
        liquidation filings are categorised 'insolvency' (live: Carillion
        gave 0 for 'liquidation' and 61 for 'insolvency'). Accept it, but say
        so, so a zero is not read as 'no liquidation filings'."""

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/filing-history"):
                return httpx.Response(200, json={"total_count": 0, "items": []})
            return httpx.Response(200, json={"company_number": "03782379"})

        monkeypatch.setattr(companies_house, "companies_house_client", _ch_factory(handler))
        result = await client.call_tool(
            "company_filing_history", {"company_number": "03782379", "category": "liquidation"}
        )
        note = result.structured_content["note"] or ""
        assert "insolvency" in note

    @pytest.mark.asyncio
    async def test_omitted_category_is_unchanged(self, client, monkeypatch):
        seen: dict[str, bool] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["has_category"] = "category" in request.url.params
            return httpx.Response(200, json={"total_count": 1, "items": [{"transaction_id": "T1", "type": "AA"}]})

        monkeypatch.setattr(companies_house, "companies_house_client", _ch_factory(handler))
        await client.call_tool("company_filing_history", {"company_number": "03782379"})
        assert seen["has_category"] is False


# --------------------------------------------------------------------------
# F3: land_title_search postcode canonical form
# --------------------------------------------------------------------------


def _land_factory(seen: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        query = urllib.parse.parse_qs(request.content.decode())["query"][0]
        seen.append(query)
        return httpx.Response(200, json={"results": {"bindings": []}})

    def factory() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    return factory


class TestPostcodeCanonicalForm:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "given",
        [
            "E14 9GE",
            "E149GE",
            "e14 9ge",
            "e149ge",
            "E14  9GE",
            "E14\t9GE",
            "1 Canada Square, London E149GE",
            "1 Canada Square, London, e14 9ge, United Kingdom",
        ],
    )
    async def test_every_spelling_queries_the_spaced_form(self, client, monkeypatch, given):
        """The original failure: "E149GE" was sent to HMLR unspaced and
        matched nothing, giving 'no recorded sales' for a postcode with sales."""
        seen: list[str] = []
        monkeypatch.setattr(http_client, "land_registry_client", _land_factory(seen))
        result = await client.call_tool("land_title_search", {"address_or_postcode": given})

        assert result.structured_content["postcode"] == "E14 9GE"
        assert '"E14 9GE"^^xsd:string' in seen[0]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("given", "canonical"),
        [("NG11AB", "NG1 1AB"), ("sw1a1aa", "SW1A 1AA"), ("M11AE", "M1 1AE"), ("CR2 6XH", "CR2 6XH")],
    )
    async def test_outward_code_shapes(self, client, monkeypatch, given, canonical):
        seen: list[str] = []
        monkeypatch.setattr(http_client, "land_registry_client", _land_factory(seen))
        result = await client.call_tool("land_title_search", {"address_or_postcode": given})
        assert result.structured_content["postcode"] == canonical

    @pytest.mark.asyncio
    @pytest.mark.parametrize("given", ["NG1", "London", "12345", "E14 9G"])
    async def test_no_full_postcode_is_validation(self, client, monkeypatch, given):
        seen: list[str] = []
        monkeypatch.setattr(http_client, "land_registry_client", _land_factory(seen))
        with pytest.raises(ToolError) as exc_info:
            await client.call_tool("land_title_search", {"address_or_postcode": given})
        assert _validation_payload(exc_info.value).error_category == "validation"
        assert seen == []
