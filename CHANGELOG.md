# Changelog

All notable changes to `uk-due-diligence-mcp` are documented here, starting with 1.7.0. Earlier releases are described in their GitHub release notes.

## [Unreleased]

### Changed

- Agent-facing descriptions no longer invite a clearance or identity reading the data cannot support:
  - `sanctions_screen` drops the claim that entity legal names "match reliably". It now states that suffix variants (LIMITED vs LTD), word order and extra words miss for entities too ("Rosneft Oil Company" misses the UK listing that "Rosneft" finds), that ownership and control (the 50% rule) are not screened, and that person hits carry no date of birth.
  - `disqualified_search` is described as a name search, not a ban check. No match is not evidence that a person was never disqualified, because expired orders drop off the register.
  - `officer_appointments` covers the history under one officer ID. One person can hold more than one officer ID.
  - `company_officers` says `appointment_count` and `high_appointment_count_flag` are not computed (always null), and that null is not a negative.

## [1.10.1] — 2026-12-14

### Fixed

- `search` returns Gazette **corporate** insolvency notices only. Its Gazette leg sent no category filter, so a name or keyword query could return personal-insolvency notices (category 25: bankruptcy orders and related notices) of any age, bypassing the opt-in tools, 15-month window and historical-record label that `PRIVACY.md` describes. It now asks the feed for category 24 and drops any entry whose code is not a known corporate code, as `gazette_insolvency` does.

## [1.10.0] — 2026-11-24

### Breaking

- `gazette_notice`, the `notice://{id}` resource and `fetch("notice:…")` return a `GazetteNoticeResult` (the notice's full `text` plus labelled fields: `notice_id`, `notice_url`, `title`, `notice_code`, `notice_type`, `category`, `publication_date`, `company_number`, `company_name`, `previous_company_name`) instead of a JSON-LD record. Absent fields are null. `fetch("notice:…")` puts the text in `content` and `notice_code`, `publication_date`, `company_number` and `notice_url` in `metadata`.

### Fixed

- The notice's full text is available again, via a robots-compliant route: one `GET /notice/{id}` with `Accept: application/xml`, under the existing Gazette User-Agent, pacing and 429 pause. Legacy `L-…`/`E-…` notice IDs are accepted; any other ID is a `validation` error and sends no request (#98).

## [1.9.0] — 2026-11-23

### Added

- `sanctions_screen`: new `lists_stale` (lists screened from a previous load because their latest refresh failed) and `list_as_at` (each screened list's own load time) fields. `as_at` is now the oldest screened list's load time (#26).
- `uvx uk-due-diligence-mcp` runs the server over stdio for local MCP clients: the console script now points at a new `server:main_stdio` entry point. The sanctions index loads on the first `sanctions_screen` call in this mode. The Docker image (`python server.py`) still serves streamable HTTP (#51).

### Changed

- Every upstream request (Companies House, Charity Commission, The Gazette, HMLR, sanctions list downloads) sends one identifying User-Agent, `uk-due-diligence-mcp/<version>` with the project URL and maintainer contact, as the Gazette's fair-use policy asks (#86).
- FastMCP 4.1.3 → 4.1.8 (#49).

### Fixed

- `sanctions_screen` keeps a list's last verified records when a refresh of that list fails, instead of dropping the list for up to 24 hours. Freshness is tracked per list; a list whose last successful load is more than 7 days old is dropped and reported in `lists_unavailable` (#26).
- During a sanctions list outage a failed list is retried at most once per 5 minutes, instead of every call re-downloading every list (#28).
- Arguments a tool's input schema rejects (e.g. `sanctions_screen` with `entity_type="company"`, `gazette_insolvency` with a one-character `name`) return a structured fleet error with `error_category: "validation"` and `is_retryable: false`, carrying pydantic's message in `description`, instead of plain text. A new `StructuredErrorMiddleware`, ported from uk-legal-mcp, classifies any other tool failure that arrives without a fleet payload the same way; an unregistered tool name is unchanged. In `tool_calls_total` these schema rejections keep `error_category="validation"` but are now labelled `source="tool"` rather than `source="middleware"` (#41).
- Sanctions bulk-list downloads now retry a 429, 503, timeout or connection error under the shared retry policy (3 attempts with backoff), still streaming to disk, and a final failure is logged as a structured error. A failed download no longer leaves its temp file behind (#68).
- `gazette_notice` no longer requests the robots-disallowed notice data URL, whose 429 (`Retry-After: 900`) paused every Gazette tool for 15 minutes. It now returns a structured error until #98. A local Gazette pause is reported as local, with its retry time (#107).

## [1.8.0] — 2026-11-21

### Added

- `gazette_insolvency`: new `upstream_total` (the feed's match count, null when absent), `page` and `is_partial` fields, and a `page` parameter to read past the first 100 feed entries. Requests now ask only for corporate insolvency notices (#83).

### Fixed

- `gazette_insolvency` is explicitly corporate-only: the `name`, `query` and `entity_name` descriptions no longer claim individual search, the tool description states that personal insolvency is not covered and notes that the Individual Insolvency Register covers England and Wales only (Scotland and Northern Ireland have separate registers), and new `skipped_unrecognised` and `unrecognised_codes` fields report feed entries with codes outside the corporate taxonomy (#69).
- `sanctions_screen` treats an underscore as a word separator, so `Begemot_Sun` and `Begemot Sun` match each other on every list (#29).
- `charity_search` percent-encodes the query as one path segment, so `/`, `?`, `#` and `%` are searched for instead of changing the request URL (#70).
- The sanctions startup cache warm keeps a reference to its task, so it can no longer be garbage-collected mid-flight (#67).
- A failed charges check inside `company_profile` no longer logs the company number.

## [1.7.0] — 2026-11-18

### Breaking

- `company_profile`: `accounts.overdue` and `confirmation_statement.overdue` are null when Companies House sends no flag (previously false).
- `company_search`: `company_status`/`company_type` are now applied by the server (Companies House ignored them). New fields: `next_start_index`, `upstream_total`, `filtered_returned`, `filters_applied`, `upstream_scanned`, `is_partial`, `partial_reason`. Page with `next_start_index`.

### Fixed

- Company numbers are trimmed and format-checked; malformed numbers return `validation`, not `not_found`.
- `sanctions_screen` rejects an unknown `entity_type` instead of ignoring it.
- Non-JSON upstream bodies and dropped connections return a structured `transient` error instead of an anonymous one (#37).
- MCP handshake reports `uk-due-diligence-mcp` and the package version (was FastMCP's 4.1.3).

### Added

- `/health` reports `version` and `git_sha`.
