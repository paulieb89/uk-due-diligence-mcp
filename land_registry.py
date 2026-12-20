"""
HMLR Land Registry price paid search tool (1 tool).

Uses the Land Registry Linked Data SPARQL endpoint to query the
Price Paid Index (PPI) by postcode. Returns recent sale transactions
only — not title ownership or proprietor data.

Note: Covers England and Wales only.
Land Register of Scotland and Land & Property Services NI are separate.
"""

from __future__ import annotations

import urllib.parse
from typing import Annotated

from pydantic import Field
from fastmcp import FastMCP

from mcpfleet_obs import raise_tool_error
from models import LandTitleSearchResult, LandTitleTransaction

# ---------------------------------------------------------------------------
# SPARQL query helper for PPI (Price Paid Index) search
# ---------------------------------------------------------------------------

SPARQL_ENDPOINT = "https://landregistry.data.gov.uk/landregistry/sparql"

PPI_QUERY_TEMPLATE = """
PREFIX lrppi: <http://landregistry.data.gov.uk/def/ppi/>
PREFIX lrcommon: <http://landregistry.data.gov.uk/def/common/>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>

SELECT ?pricePaid ?transactionDate ?postcode ?propertyType ?estateType ?cat ?paon ?saon ?street ?town ?county
WHERE {{
  VALUES ?postcode {{"{postcode}"^^xsd:string}}

  ?transx lrppi:pricePaid ?pricePaid ;
          lrppi:transactionDate ?transactionDate ;
          lrppi:propertyAddress ?addr ;
          lrppi:propertyType ?propertyType ;
          lrppi:estateType ?estateType .

  ?addr lrcommon:postcode ?postcode .
  OPTIONAL {{ ?transx lrppi:transactionCategory ?cat }}
  OPTIONAL {{ ?addr lrcommon:paon ?paon }}
  OPTIONAL {{ ?addr lrcommon:saon ?saon }}
  OPTIONAL {{ ?addr lrcommon:street ?street }}
  OPTIONAL {{ ?addr lrcommon:town ?town }}
  OPTIONAL {{ ?addr lrcommon:county ?county }}
}}
ORDER BY DESC(?transactionDate)
LIMIT {limit}
"""

# Transactions returned per call. The query asks for one more, so a full
# page can say whether more sales exist (data-quality review 2026-12-14, F4).
PPI_RESULT_CAP = 10

# HMLR transactionCategory URI local names (observed live 2026-12-20).
# Category B ("additional price paid") covers repossessions, buy-to-let
# purchases where identified and transfers to non-private individuals:
# prices that are not open-market sales of a home.
TRANSACTION_CATEGORY_LABELS = {
    "standardPricePaidTransaction": "Standard",
    "additionalPricePaidTransaction": "Additional",
}

COVERAGE_NOTE = (
    "HM Land Registry Price Paid Data: sales of property in England and Wales "
    "lodged for registration, updated monthly, so recent sales may not appear yet. "
    "Results are postcode-level: every recorded sale at the postcode is listed, not "
    "only the address given. Price Paid is not title or ownership data. An empty "
    "result means no sale in this data for the postcode, not that the property has "
    "never sold. Contains HM Land Registry data (c) Crown copyright and database "
    "right, licensed under the Open Government Licence v3.0."
)


def _extract_postcode(text: str) -> str | None:
    """Try to extract a postcode from a free-text address."""
    import re
    # UK postcode regex
    pattern = r"\b[A-Z]{1,2}\d{1,2}[A-Z]?\s*\d[A-Z]{2}\b"
    match = re.search(pattern, text.upper())
    return match.group(0).replace(" ", " ").strip() if match else None


# ---------------------------------------------------------------------------
# Tool registration
# ---------------------------------------------------------------------------

def register_tools(mcp: FastMCP) -> None:

    @mcp.tool(
        name="land_title_search",
        annotations={
            "title": "Search Price Paid Transactions by Postcode",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    )
    async def land_title_search(
        address_or_postcode: Annotated[str, Field(description="UK property address or postcode. Postcode is most reliable: e.g. 'NG1 1AB'. Full address also accepted.", min_length=4, max_length=200)],
    ) -> LandTitleSearchResult:
        """Search HM Land Registry Price Paid Index by postcode or address.

        Returns up to 10 recent sale transactions for the postcode: price,
        date, address, property type, tenure (Freehold/Leasehold) and
        transaction category (Standard, or Additional for repossessions and
        other non-market transfers). Covers England and Wales only.
        Postcode gives the most reliable results — a full address is also
        accepted and the postcode is extracted automatically, but results
        are for the whole postcode, not the address. is_partial is true when
        the postcode has more than 10 sales; only the newest 10 are shown.
        An empty result means no sale in Price Paid Data, not that the
        property has never sold.
        """
        # Extract or use postcode
        text = address_or_postcode.strip().upper()
        postcode = _extract_postcode(text)

        if not postcode:
            raise_tool_error(
                "validation",
                is_retryable=False,
                attempted=f"land_title_search('{address_or_postcode}')",
                description=(
                    "Could not extract a valid UK postcode from the input. "
                    "Please include a postcode, e.g. 'NG1 1AB' or "
                    "'1 High Street, Nottingham, NG1 1AB'."
                ),
            )

        from http_client import _json_or_error, _request_with_retry, land_registry_client

        # Price Paid query via SPARQL — POST with form-encoded body
        # (the endpoint requires POST).
        sparql_query = PPI_QUERY_TEMPLATE.format(postcode=postcode, limit=PPI_RESULT_CAP + 1)
        body = urllib.parse.urlencode({"query": sparql_query}).encode()
        async with land_registry_client() as client:
            ppi_resp = await _request_with_retry(
                client,
                "POST",
                SPARQL_ENDPOINT,
                content=body,
                headers={
                    "Accept": "application/sparql-results+json",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            )
        ppi_data = _json_or_error(ppi_resp)

        def _val(b: dict, key: str) -> str:
            return b.get(key, {}).get("value", "") or ""

        def _uri_label(uri: str) -> str:
            """Extract readable label from HMLR URI, e.g. .../propertyType/terraced → Terraced."""
            if not uri:
                return ""
            local = uri.rstrip("/").split("/")[-1]
            if local == "otherPropertyType":
                return "Other"
            return local.replace("-", " ").title()

        bindings = ppi_data.get("results", {}).get("bindings", [])
        is_partial = len(bindings) > PPI_RESULT_CAP
        bindings = bindings[:PPI_RESULT_CAP]
        transactions: list[LandTitleTransaction] = []
        for b in bindings:
            price_raw = _val(b, "pricePaid")
            price_int: int | None
            try:
                price_int = int(float(price_raw)) if price_raw else None
            except ValueError:
                price_int = None

            transactions.append(
                LandTitleTransaction(
                    price_paid=price_int,
                    transaction_date=_val(b, "transactionDate")[:10] or None,
                    postcode=_val(b, "postcode") or None,
                    paon=_val(b, "paon") or None,
                    saon=_val(b, "saon") or None,
                    street=_val(b, "street") or None,
                    town=_val(b, "town") or None,
                    county=_val(b, "county") or None,
                    property_type=_uri_label(_val(b, "propertyType")) or None,
                    estate_type=_uri_label(_val(b, "estateType")) or None,
                    transaction_category=TRANSACTION_CATEGORY_LABELS.get(
                        _val(b, "cat").rstrip("/").split("/")[-1]
                    ),
                )
            )

        return LandTitleSearchResult(
            postcode=postcode,
            total=len(transactions),
            is_partial=is_partial,
            coverage_note=COVERAGE_NOTE,
            transactions=transactions,
        )
