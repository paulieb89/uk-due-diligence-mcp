"""
Disqualified Directors tools.

Covers:
  - disqualified_search   (tool)     -> search disqualified officers by name
  - disqualified_profile  (tool + resource) -> full disqualification record by officer ID

Uses the same Companies House REST API and API key as companies_house.py.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import Field
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from http_client import _json_or_error, _request_with_retry, companies_house_client
from mcpfleet_obs import parse_error_payload, raise_http_tool_error, raise_tool_error
from models import (
    DisqualificationOrder,
    DisqualifiedProfile,
    DisqualifiedSearchItem,
    DisqualifiedSearchResult,
)


def _extract_officer_id(links: dict[str, Any]) -> str | None:
    self_link = (links or {}).get("self", "") if isinstance(links, dict) else ""
    if not self_link:
        return None
    tail = self_link.rstrip("/").rsplit("/", 1)[-1]
    return tail or None


# ---------------------------------------------------------------------------
# Tool registration
# ---------------------------------------------------------------------------

def register_tools(mcp: FastMCP) -> None:

    # ------------------------------------------------------------------ #
    # 1. disqualified_search
    # ------------------------------------------------------------------ #
    @mcp.tool(
        name="disqualified_search",
        annotations={
            "title": "Search Disqualified Directors",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    )
    async def disqualified_search(
        query: Annotated[str | None, Field(description="Person's name to search for, e.g. query='Richard Howson'. NOT a company name.", min_length=2, max_length=200)] = None,
        name: Annotated[str | None, Field(description="Alias for query — the person's name.", min_length=2, max_length=200)] = None,
        items_per_page: Annotated[int, Field(description="Results per page (max 100). Default 20.", ge=1, le=100)] = 20,
        start_index: Annotated[int, Field(description="Pagination offset (0-based). Default 0.", ge=0, le=10000)] = 0,
    ) -> DisqualifiedSearchResult:
        """Search the Companies House register of disqualified directors by a person's name.

        Use this tool when asked to check disqualified, banned, or barred directors.
        A match is by name only, so confirm identity with the date of birth on
        the result. No match is not evidence that the person was never
        disqualified: the register lists current orders and undertakings, and
        expired ones drop off it; a different spelling or a name change also
        misses.
        Query must be an individual's name (e.g. "Richard Howson") — NOT a company
        name, which always returns zero results.

        Returns names, dates of birth, match snippets (often empty), and officer
        IDs that can be used with disqualified_profile for full details. The
        disqualification periods come from disqualified_profile.
        """
        query = query or name
        if not query:
            raise_tool_error(
                "validation",
                is_retryable=False,
                attempted="disqualified_search(query=None)",
                description="Provide 'query' (or 'name') — the person's name to search for.",
            )
        try:
            async with companies_house_client() as client:
                resp = await _request_with_retry(
                    client, "GET", "/search/disqualified-officers",
                    params={
                        "q": query.strip(),
                        "items_per_page": items_per_page,
                        "start_index": start_index,
                    },
                )
                data = _json_or_error(resp)
        except ToolError:
            # Already a structured fleet error (e.g. missing CH_API_KEY,
            # persistent 429/503) — propagate as-is rather than masking it
            # as an empty, isError=False result.
            raise
        except Exception as exc:
            raise_http_tool_error(exc, attempted="GET /search/disqualified-officers")

        raw_items = data.get("items", []) or []
        total_results = int(data.get("total_results", 0) or 0)

        items = [
            DisqualifiedSearchItem(
                officer_id=_extract_officer_id(raw.get("links") or {}),
                title=raw.get("title"),
                date_of_birth=raw.get("date_of_birth"),
                snippet=raw.get("snippet"),
                address=raw.get("address") or {},
                links=raw.get("links") or {},
            )
            for raw in raw_items
        ]

        has_more = (start_index + len(items)) < total_results

        return DisqualifiedSearchResult(
            query=query,
            total_results=total_results,
            start_index=start_index,
            items_per_page=items_per_page,
            returned=len(items),
            has_more=has_more,
            items=items,
        )

    @mcp.tool(
        name="disqualified_profile",
        annotations={
            "title": "Get Disqualified Director Profile",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    )
    async def disqualified_profile(
        officer_id: Annotated[str, Field(description="Companies House officer ID. Returned by disqualified_search.", min_length=1, max_length=100)],
    ) -> DisqualifiedProfile:
        """Fetch the full disqualification record for a director by officer ID.

        Returns all disqualification orders: reason, Act/section cited,
        disqualification period, and associated company names. Use
        disqualified_search first to find the officer ID.
        """
        return await _fetch_disqualified_profile(officer_id)


# ---------------------------------------------------------------------------
# Shared fetch helper
# ---------------------------------------------------------------------------

async def _fetch_disqualified_profile(officer_id: str) -> DisqualifiedProfile:
    oid = officer_id.strip()
    data: dict[str, Any] | None = None
    officer_kind = "natural"

    for kind, endpoint in [
        ("natural", f"/disqualified-officers/natural/{oid}"),
        ("corporate", f"/disqualified-officers/corporate/{oid}"),
    ]:
        try:
            async with companies_house_client() as client:
                resp = await _request_with_retry(client, "GET", endpoint)
                data = _json_or_error(resp)
                officer_kind = kind
                break
        except ToolError as exc:
            # _request_with_retry already converts a 404 into a structured
            # ToolError (not the raw httpx.HTTPStatusError this used to
            # catch, which _request_with_retry never lets escape) — only
            # fall through to the next endpoint on a genuine not-found;
            # anything else (auth, transient, etc.) should still surface.
            payload = parse_error_payload(str(exc))
            if payload is not None and payload.error_category == "not_found":
                continue
            raise

    if data is None:
        raise_tool_error(
            "not_found",
            is_retryable=False,
            attempted=f"disqualified_profile('{oid}')",
            description=(
                f"No disqualification record found for officer ID {oid!r} as "
                "either a natural or corporate disqualified officer."
            ),
        )

    raw_orders = data.get("disqualifications", []) or []
    orders: list[DisqualificationOrder] = []
    for raw in raw_orders:
        company_names = list(raw.get("company_names") or [])
        total_companies = len(company_names)
        truncated = total_companies > 20
        if truncated:
            company_names = company_names[:20]

        orders.append(
            DisqualificationOrder(
                disqualified_from=raw.get("disqualified_from"),
                disqualified_until=raw.get("disqualified_until"),
                reason=raw.get("reason") or {},
                company_names=company_names,
                company_names_truncated=truncated,
                company_names_total=total_companies,
                address=raw.get("address") or {},
                case_identifier=raw.get("case_identifier"),
                heard_on=raw.get("heard_on"),
                last_variation=raw.get("last_variation") or {},
                undertaken_on=raw.get("undertaken_on"),
            )
        )

    forename = data.get("forename") or None
    surname = data.get("surname") or None
    composed = " ".join(p for p in [forename, surname] if p).strip() or None
    name = composed or data.get("name")

    return DisqualifiedProfile(
        officer_id=oid,
        officer_kind=officer_kind,
        name=name,
        forename=forename,
        surname=surname,
        date_of_birth=data.get("date_of_birth"),
        nationality=data.get("nationality"),
        disqualifications=orders,
    )


# ---------------------------------------------------------------------------
# Resource registration
# ---------------------------------------------------------------------------

def register_resources(mcp: FastMCP) -> None:

    @mcp.resource(
        "disqualification://{officer_id}",
        name="disqualified_profile",
        description=(
            "Full disqualification record for a director by officer ID. "
            "Returns all orders: reason, Act/section, period, and associated companies."
        ),
        mime_type="application/json",
    )
    async def disqualified_profile_resource(officer_id: str) -> str:
        result = await _fetch_disqualified_profile(officer_id)
        return result.model_dump_json()
