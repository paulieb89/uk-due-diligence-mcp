"""Agent-facing descriptions must not invite a clearance or identity
reading that the tool cannot support (data-quality review 2026-12-14, F9,
F11, F12, F13).

Descriptions are part of the contract an agent reasons from. These tests
read the live tool and output schemas through the MCP client, as a host
would, and assert on the claims that misled:

F9   sanctions_screen said "a company/entity legal name matches reliably".
     Live on staging (2026-12-20): "Rosneft" hits OFSI RUS3064 and OFAC;
     "Rosneft Oil Company" hits OFAC only. Suffix and word-order variants
     miss, and ownership/control (the 50% rule) is not screened.
F11  disqualified_search opened "Check whether a named individual is
     banned", inviting a clearance reading from a name search over a
     register that drops expired orders.
F12  officer_appointments promised a person's "full" history, but Companies
     House can hold one person under several officer IDs.
F13  appointment_count and high_appointment_count_flag are never computed
     (always null) yet were described as a nominee-risk signal.
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from fastmcp import Client

from server import mcp


@pytest_asyncio.fixture
async def tools():
    async with Client(mcp) as c:
        return {t.name: t for t in await c.list_tools()}


@pytest.mark.asyncio
async def test_sanctions_does_not_claim_reliable_entity_matching(tools):
    desc = tools["sanctions_screen"].description
    assert "matches reliably" not in desc
    lowered = desc.lower()
    assert "suffix" in lowered and "word order" in lowered
    assert "ownership" in lowered  # 50% rule not screened
    assert "date of birth" in lowered  # person hits need disambiguation outside the tool


@pytest.mark.asyncio
async def test_disqualified_search_is_not_a_clearance(tools):
    desc = tools["disqualified_search"].description
    assert not desc.startswith("Check whether")
    lowered = desc.lower()
    assert "expired" in lowered
    assert "not evidence" in lowered or "does not show" in lowered


@pytest.mark.asyncio
async def test_officer_appointments_does_not_promise_a_whole_person(tools):
    desc = tools["officer_appointments"].description
    assert "full company appointment history" not in desc
    assert "more than one officer ID" in desc or "several officer IDs" in desc


@pytest.mark.asyncio
async def test_placeholder_fields_say_they_are_not_computed(tools):
    schema = tools["company_officers"].outputSchema
    flag = schema["properties"]["high_appointment_count_flag"]["description"]
    assert "not computed" in flag.lower()
    assert "risk signal" not in flag.lower() or "not a negative" in flag.lower()
    officer = schema["properties"]["officers"]["items"]["properties"]["appointment_count"]["description"]
    assert "not computed" in officer.lower()
