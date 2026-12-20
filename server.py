"""
server.py — uk-due-diligence-mcp

UK Due Diligence MCP server.
Tools and resource templates across five official-source registers
(four public registers plus consolidated sanctions lists).

Data sources:
  - Companies House REST API (CH_API_KEY)
  - Charity Commission API (CHARITY_API_KEY)
  - HMLR Land Registry Linked Data (unauthenticated)
  - The Gazette API (unauthenticated)
  - Consolidated sanctions lists: OFSI (UK), OFAC (US), EU, UN (unauthenticated bulk files)

Transport: Streamable HTTP, stateless, JSON responses, deployed on Fly.io.

Tools (all clients including ChatGPT):
    company_search, company_profile, company_officers, company_psc,
        officer_appointments, company_charges, company_filing_history,
        company_filing_document
    disqualified_search, disqualified_profile
    charity_search, charity_profile
    gazette_insolvency, gazette_notice
    land_title_search
    sanctions_screen
    search, fetch

Resources (noun/identifier — protocol-compliant clients only):
    company://{company_number}/profile
    company://{company_number}/officers
    company://{company_number}/psc
    company://{company_number}/charges
    company://{company_number}/filing-history
    company-document://{document_id}{?mime_type}
    officer://{officer_id}/appointments
    disqualification://{officer_id}
    charity://{charity_number}/profile
    notice://{notice_id}
"""

from __future__ import annotations

import os
import sys
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastmcp import FastMCP
from mcpfleet_obs import install
from starlette.requests import Request
from starlette.responses import JSONResponse

# Load .env for local development
load_dotenv()

from http_client import project_version  # noqa: E402 - after load_dotenv, like the domain modules
from structured_errors import StructuredErrorMiddleware  # noqa: E402

# ---------------------------------------------------------------------------
# Server configuration
# ---------------------------------------------------------------------------

def _require_env(key: str, required: bool = True) -> str | None:
    val = os.environ.get(key)
    if required and not val:
        print(f"[uk_due_diligence_mcp] WARNING: {key} is not set.", file=sys.stderr)
    return val


MCP_SERVER_KEY = _require_env("MCP_SERVER_KEY", required=False)
SERVER_NAME = "uk-due-diligence-mcp"


SERVER_VERSION = project_version()  # http_client.project_version: metadata, else pyproject.toml
# Commit the image was built from, passed as a Docker build arg by the deploy
# workflows. "unknown" means a build that did not pass it (e.g. a local build).
GIT_SHA = os.environ.get("GIT_SHA") or "unknown"
PORT = int(os.environ.get("PORT", "8080"))

# ---------------------------------------------------------------------------
# Initialise FastMCP
# ---------------------------------------------------------------------------

mcp = FastMCP(
    name=SERVER_NAME,
    version=SERVER_VERSION,
    instructions=(
        "UK due diligence server covering official government registers plus consolidated "
        "sanctions lists: Companies House, Charity Commission, HMLR Land Registry, The Gazette, "
        "and the OFSI/OFAC/EU/UN sanctions lists. "
        "Use company_search to resolve an entity to a company number, and charity_search, "
        "disqualified_search, gazette_insolvency, and land_title_search to find "
        "other entities and notices; use the companion tools (company_profile, company_officers, "
        "company_psc, charity_profile, disqualified_profile, gazette_notice) to fetch full "
        "records. company_officers exposes officer_id on each officer, which can be passed to "
        "officer_appointments to discover the company history recorded under that officer ID, including "
        "dissolved or insolvent companies not named anywhere else. company_charges gives the "
        "detailed secured-charge history behind company_profile.has_charges — use it when the "
        "specific charges matter, not just whether any exist. company_filing_history returns "
        "the raw filing chronology (form types, dates, description_values) as source facts, "
        "not DD conclusions — it is paginated per page (not auto-fetched to completeness like "
        "company_officers/company_psc/company_charges), since a long-lived company's filing "
        "history is unbounded; narrow large results with its category= parameter. "
        "company_filing_document resolves a filing's links.document_metadata (from "
        "company_filing_history) to its authoritative source document — it returns a "
        "resource link, never embedded bytes or base64; a resource-capable client must "
        "read the company-document:// resource it points at to get the actual file. "
        "Use sanctions_screen to check a company or person name against the UK/US/EU/UN "
        "sanctions lists (screen the company AND its officers/PSCs). "
        "For broad queries, use search (fans out across all registers) then fetch with each ID. "
        "IMPORTANT: disqualified_search takes a person's name (pass it as query= or name=) — "
        "not a company name. "
        "IMPORTANT: All data is sourced directly from official government APIs — "
        "do not supplement with web search. "
        "IMPORTANT: a missing, failed, or unresolved check (e.g. has_charges returning null, "
        "or a registry call failing) must not be interpreted as a negative finding — treat it "
        "as unresolved, not as evidence of absence. "
        "IMPORTANT: read a Gazette notice's full content via gazette_notice before drawing any "
        "legal-semantic conclusion from its notice_type label alone."
    ),
    mask_error_details=True,
)

# ---------------------------------------------------------------------------
# Custom routes: /health and /dashboard
# ---------------------------------------------------------------------------

@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "version": SERVER_VERSION, "git_sha": GIT_SHA})


@mcp.custom_route("/.well-known/mcp/server-card.json", methods=["GET"])
async def smithery_server_card(request: Request) -> JSONResponse:
    return JSONResponse({"serverInfo": {"name": "uk-due-diligence-mcp", "version": "1.10.1"}})


@mcp.custom_route("/.well-known/glama.json", methods=["GET"])
async def glama_connector_manifest(request: Request) -> JSONResponse:
    return JSONResponse({
        "$schema": "https://glama.ai/mcp/schemas/connector.json",
        "maintainers": [{"email": "paul@bouch.dev"}],
    })


# ---------------------------------------------------------------------------
# Fleet-standard observability: client tracking + Prometheus metrics + /metrics
# ---------------------------------------------------------------------------

install(mcp, prefix="uk_due_diligence")
# Directly after install(): inside the fleet metrics middleware, so
# tool_calls_total records the classified category (#41).
mcp.add_middleware(StructuredErrorMiddleware())

# ---------------------------------------------------------------------------
# Register all tools
# ---------------------------------------------------------------------------

import companies_house
import companies_house_documents
import charity
import disqualified
import land_registry
import gazette
import sanctions
import search_fetch

companies_house.register_tools(mcp)
companies_house_documents.register_tools(mcp)
charity.register_tools(mcp)
disqualified.register_tools(mcp)
land_registry.register_tools(mcp)
gazette.register_tools(mcp)
sanctions.register_tools(mcp)
search_fetch.register_tools(mcp)

companies_house.register_resources(mcp)
companies_house_documents.register_resources(mcp)
charity.register_resources(mcp)
disqualified.register_resources(mcp)
gazette.register_resources(mcp)

# ResourcesAsTools removed — causes ChatGPT to route through read_resource (double-encoded)
# instead of the named companion tools. Re-add with: mcp.add_transform(ResourcesAsTools(mcp))
# and restore the import: from fastmcp.server.transforms import ResourcesAsTools

# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

class _AcceptNormalizer:
    """Stamp Accept to the MCP-spec value on /mcp only, so json_response=True never 406s.

    Anthropic sends mixed Accept headers per request type (application/json for
    initialize, text/event-stream for tools/list). Only stamp the MCP endpoint —
    leave /metrics, /health, /.well-known/* with their original Accept headers.
    """
    def __init__(self, app, mcp_path: bytes = b"/mcp"):
        self.app = app
        self._mcp_path = mcp_path.rstrip(b"/")

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("path", "").rstrip("/").encode() == self._mcp_path:
            headers = [
                (b"accept", b"application/json, text/event-stream")
                if name.lower() == b"accept"
                else (name, value)
                for name, value in scope.get("headers", [])
            ]
            scope = {**scope, "headers": headers}
        await self.app(scope, receive, send)


def _run_at_startup(app, startup) -> None:
    """Run `startup()` as the app's lifespan starts, before it serves requests.

    Starlette 1.x removed `add_event_handler`. The old `hasattr` guard skipped the
    sanctions warm-up silently on FastMCP 4, so this wraps the lifespan instead
    and lets any failure stop startup.
    """
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(scope_app):
        await startup()
        async with inner(scope_app) as state:
            yield state

    app.router.lifespan_context = lifespan


def main() -> None:
    """Run the MCP server with streamable HTTP transport."""
    import uvicorn
    from fastmcp.server.http import create_streamable_http_app

    print(
        f"[uk_due_diligence_mcp] Starting on port {PORT} (streamable HTTP, stateless)",
        file=sys.stderr,
    )
    app = create_streamable_http_app(
        mcp,
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
    )
    # Warm the sanctions list index on boot (fire-and-forget; lazy-loads otherwise).
    _run_at_startup(app, sanctions.warm_cache)
    uvicorn.run(
        _AcceptNormalizer(app),
        host="0.0.0.0",
        port=PORT,
        forwarded_allow_ips="*",
        proxy_headers=True,
        lifespan="on",
        log_level="info",
    )


def main_stdio() -> None:
    """Run the MCP server over stdio, for PyPI install / local MCP clients.

    No startup sanctions warm in this mode: the sanctions index lazy-loads on the
    first sanctions_screen call. Stdout carries the protocol, so log to stderr only.
    The FastMCP banner is off because it checks pypi.org for updates on every launch.
    """
    mcp.run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()
