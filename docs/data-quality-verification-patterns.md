---
status: proposed
repo: uk-due-diligence-mcp
date: 2026-12-20
as_of: ac1217e
purpose: Reusable data-quality verification patterns, for later extraction into a cross-project engineering skill
sources: data-quality review 2026-12-14; PRs #115, #118, #119, #120, #121
---

# Data-quality verification patterns (proposed)

These are patterns for checking that a tool over an upstream register
returns evidence an agent can rely on. They were drawn from the
14 December 2026 review and from the fixes for F1 to F5 and F9 to F14.
Each pattern names the failure, how to detect it, the test shape that
proves the fix, and a worked example from this repo.

This document is a proposal. It is written so that the repo-specific
examples can be removed and the rest turned into a skill for
uk-legal-mcp, uk-business-mcp and the other fleet servers. It is not a
framework. Every fix below is a few lines in the provider adapter that
owns the input, next to the existing `_normalise_company_number`.

## The core question

For every tool, ask what an agent could wrongly conclude from a
well-formed, successful response. Most defects found were not errors.
They were confident results that meant less than they appeared to:

| Failure shape | What the agent concludes | Examples |
|---|---|---|
| A bad input gives a clean empty result | "None on record" | F2 filing category, F3 postcode spacing, F8 Gazette `notice_type` |
| A cap without a completeness signal | "These are all of them" | F4 Price Paid `LIMIT 10`, #114 `max_notices` |
| A text match presented as identity | "This is (or isn't) the entity" | F9 sanctions, F11 disqualification, F12 officer IDs, #106 Gazette name |
| Unknown turned into negative or positive | "Solvent", "offshore" | F5 PSC flag, F7 charity flags, F13 placeholders |
| Scope boundary not enforced at every entry point | Data outside the assessed processing | F1 personal insolvency through `search` |
| A dropped upstream field | "No history" | F6 PSC statements, F10 previous names |

## Patterns

### P1. Find the upstream's "silent empty" inputs

**Failure.** Many registers answer an unknown filter, a malformed
identifier or a mis-spaced key with HTTP 200 and nothing in it.
Companies House does this for filing `category`, and a SPARQL exact
match does it for any string variant. An existence probe that then
confirms the parent record makes the empty result look authoritative.

**Detect.** For each parameter that reaches the upstream, send one
known-good value and one near-miss (a plural, a typo, the unspaced form,
a padded number) against a record known to have data. If the near-miss
returns 200 and empty, the parameter needs a check.

**Fix.** Choose one of two:
- *Canonicalise* when every variant has one meaning: postcode to outward
  code, one space, inward code; company number zero-padded.
- *Refuse* when the variant has no meaning: an unknown category becomes
  a `validation` error, sent before any request, naming the closest
  valid value (`difflib.get_close_matches`) and listing the accepted
  values.

Build the allow-list from the published enumeration plus values observed
live, and say in a comment where each came from. Published enums are
often incomplete. Companies House's omits `insolvency`, the most
DD-relevant category. A value the upstream adds later should fail
loudly, not produce a false empty.

**Watch for valid-but-empty values.** `liquidation` is in Companies
House's enum but matches nothing; liquidation filings sit under
`insolvency`. Accept it, and attach a note pointing to the value that
works.

**Test shape.**
- The near-miss raises `validation`, and a recording transport shows
  **zero requests**.
- Every accepted spelling sends the same canonical value. Assert on the
  outgoing request, not only on the result.
- An empty or whitespace-only list is `validation`.
- Known-good values still pass, and an omitted parameter sends nothing.

**Example.** `tests/test_input_canonicalisation.py` (#118).

### P2. Every cap reports whether it truncated

**Failure.** `LIMIT 10` or `max_notices` with `total = len(returned)`.
The agent can't tell "all sales" from "the first ten".

**Fix.** Ask the upstream for `cap + 1`, return `cap`, and set
`is_partial = got > cap`. Where a filter or cap applies after paging,
either include it in `is_partial` or say in the description, in one
sentence, that `is_partial` covers pages only.

**Test shape.** With a mock that honours the query's `LIMIT` as the real
endpoint does: `cap + 5` rows give `cap` returned and `is_partial`
true; 0, 1 and `cap` rows give false; the outgoing query asks for
`cap + 1`.

**Example.** `tests/test_land_completeness.py` (#120).

### P3. A derived flag reads only fields that mean what the flag says

**Failure.** The PSC overseas flag fell back to `legal_authority`, a
statute and not a place. It used an exact-match alias set of seven UK
spellings and counted ceased PSCs. A fixture with no offshore owner
scored 3.

**Fix.**
- Read only fields whose meaning matches the flag; here, country, then
  place registered.
- Exclude records that are no longer in force (ceased, resigned,
  satisfied).
- Classify free text by its words rather than by exact spellings. Pin
  the look-alikes that must stay out (Ireland vs Northern Ireland, New
  South Wales, United States, Crown Dependencies).
- Report the records the flag could not classify in their own count,
  instead of folding them into either side.

**Test shape.**
- The review's adversarial fixture gives the right answer (0).
- A positive control gives 1.
- A parametrised list of in-set spellings, and a list of look-alikes
  that must stay outside.
- Missing, blank or placeless input goes to "unknown", never to either
  answer.
- Ceased records are ignored, while the record count is unchanged.

**Example.** `tests/test_psc_overseas_flag.py` (#119).

### P4. Unknown is not negative, and not positive

A missing upstream flag is `None`, never `False` (see AGENTS.md, error
and input contracts). The same rule applies to derived counts: an
unclassifiable record is not counted as either answer. Where changing
`bool` to `bool | None` would break consumers, add an additive "unknown"
count first, and hold the type change for a breaking release with a
`### Breaking` CHANGELOG entry (F7 charity flags, pending approval).

**Test shape.** An upstream body without the field gives `None` or the
unknown count. It never gives the default `False` or 0.

### P5. Text match is not identity, so say so where the agent reads

**Failure.** Name searches (sanctions, disqualification, Gazette) and
per-ID histories (officer appointments) were described as if they
identified a person or entity.

**Fix.**
- The description states the match rule ("the whole name must equal a
  listed name").
- It lists the variants that miss, with one real example.
- It names the disambiguator the tool does not return (date of birth).
- It says what an empty result does not show.
- Prefer identifier paths (company number) where the upstream has one
  (#106).

**Test shape.** Read the tool and output schemas through the MCP client
and assert that the misleading claim is absent **and** the qualifying
words are present, so deleting the claim without adding the
qualification still fails. Placeholder fields that are never computed
say "not computed" and "null is not a negative".

**Example.** `tests/test_agent_facing_descriptions.py` (#121).

### P6. Enforce a scope boundary at every entry point, not one

**Failure.** Personal-insolvency notices were excluded from
`gazette_insolvency`, but the cross-register `search` queried the same
feed with no category (F1).

**Detect.** List every code path that reaches the upstream: tools,
resources, `search` and `fetch` fan-out, and prompts. For each one,
check that the scope filter is both requested from the upstream and
enforced on the response.

**Test shape.** Assert on the outgoing request parameter
(`categorycode == "24"`), and inject an out-of-scope entry into the
mocked response to check it is dropped.

**Live acceptance without collecting personal data.** Replay the
server's exact upstream request in a script that prints only codes,
counts and years, never names or notice text. Then compare the IDs the
deployed tool returned with the codes from the replay. This was done for
F1 on prod v1.10.1 on 20 Dec 2026: 5 of 5 IDs had corporate codes
2404, 2405, 2446, 2457 and 2462.

**Example.** `tests/test_search_corporate_gazette_only.py` (#115).

## Evidence discipline for each material change

Record each of the following in the PR body:

1. **Original behaviour and evidence.** A live reproduction on staging,
   with the build named from `/health`, or a synthetic fixture when live
   data would mean personal data.
2. **Expected behaviour.**
3. **Corrected behaviour.**
4. **Failing tests first.** Commit the regression tests, run them
   against unchanged `main` and paste the failure count and the key
   assertion lines (for example `assert 3 == 0`). Then run them again
   after the fix. A test that never failed proves nothing about the fix.
5. **Controls.** Positive (known data still found), negative (known
   absence still empty), and malformed (refused before any request).
6. **Effect on downstream conclusions.** Name the sentence an agent
   would have written, and why it can't now.
7. **Compatibility.** Schema (additive or breaking), value changes, and
   host caching of tool definitions.
8. **Staging acceptance.** A checklist of exact calls with expected
   results, run after merge. Merging deploys staging only.

## Live-check etiquette

- Use public companies, commercial postcodes and publicly designated
  entities.
- Make probes that could touch personal data print only codes, counts
  and dates.
- Keep live calls few and record each one. The server's own fair-use
  User-Agent applies to direct probes too.
- Name the build checked (`/health` `version` and `git_sha`), because
  staging and prod can differ.

## Not covered yet

- Gazette `notice_type` and date validation (F8), and charity number
  normalisation (F7) — P1 applies.
- PSC statements (F6) and dropped profile fields (F10) — "dropped
  upstream field" pattern: compare the adapter's mapped fields against
  the upstream specification, and test with a fixture that carries every
  specified field.
