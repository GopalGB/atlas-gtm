# Changelog

## 0.2.0 (not released yet)

Everything below was found or built by running the workflows end to end, as an agent would.

### Changed behaviour

- **One `ok` per result.** A tool that could not do its job is `{"ok": false, "error": ...}` at the top
  level, the CLI exits 1 and the MCP result is flagged as an error. Before, the failure sat inside a
  successful result. If you checked `result.ok`, check the top-level `ok` instead.
- **Unknown is not negative.** No public job board found is "hiring unknown" (neutral, listed under
  `missing_data`), not zero open roles. A company whose site could not be read is an error, not a
  score of 0. Scores for accounts without a job board go up accordingly.
- Searches where every source failed (`web_search`, `company_news`, `serp_snapshot`,
  `discover_companies`) fail with the reasons instead of returning nothing.
- `crm_push_hubspot` no longer overwrites fields a rep filled in.
- `mcp>=1.20`, new dependency `pypdf`.

### Added

- `qualify_accounts` / `atlas qualify`: discover, enrich and score in one call.
- `account_changes` / `atlas changes`: what changed at a company since the last look, with history,
  feeding outreach hooks.
- Job boards: SmartRecruiters, Recruitee, Personio, BambooHR and Workday, next to Greenhouse, Lever,
  Ashby and Workable. Guessed boards are marked `board_verified: false` until confirmed.
- Company size, headquarters country and founding year from Wikidata when the site does not say.
- PDFs are read as text. Sources carry the page's publication date.
- Optional headless-browser fallback for JavaScript-built pages (`ATLAS_RENDER`).
- HubSpot: score, tier, signals, open roles and tech stack in `atlas_*` company properties.
- `lint_email(kind="followup")`, `atlas sequence --pain`, `python -m atlas_gtm`, the `atlas-gtm`
  command (so `uvx atlas-gtm mcp` works once published).

### Fixed

- Page text: copy held in plain `<div>`s was dropped, and inline links put stray spaces into quotes.
- Outreach templates used the value proposition as a noun, lowercased company names mid-sentence and
  repeated the proof point when there was no second hook.
- Research: only pages that yielded a quote become sources; ledger ids no longer collide; a cited
  source with no quotes is flagged; nothing to cite is a failure with no empty ledger left behind.
- `root_domain` on IP addresses, localhost and hosted sites; robots.txt rules that name AtlasGTM.
- Files are written as UTF-8 and timestamps are ISO 8601.

### Not verified against live services

The Wikidata lookup, the five new job-board readers and the HubSpot property calls are written
from each service's documented format and tested on fixtures.
