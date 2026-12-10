# Using Atlas GTM as an agent

Atlas tools run deterministic code: they make no LLM calls, so you do the reasoning. Every result
is `{"ok": true, "result": ...}` or `{"ok": false, "error": ...}`. Read the errors and adapt.

## Start

Call `atlas_status` to see which web search provider is configured. If none is, use your own web
search and pass URLs to `research_gather` or `fetch_page`.

## Research (always cite)

1. `research_gather(question, urls?)` returns a `ledger_id`, sources with credibility tiers, and
   verbatim quotes. Call it again with the same `ledger_id` to add sub-questions or URLs.
2. Write your answer. Cite every factual sentence as `[source_id]`, using only ledger source ids.
3. `research_check_citations(markdown, ledger_id)`: fix or drop anything flagged unsupported or uncited.
4. `research_build_report(title, markdown, ledger_id)` saves the report with a bibliography and audit.

Prefer primary and official sources, and higher credibility tiers when sources conflict. Mention
any `possible_conflicts` explicitly.

## Lead generation

`discover_companies` → `enrich_company` (per domain) → `score_company` / `score_accounts` with an
ICP → `export_accounts`. Scores include reasons and missing data. Report both. Unknown data scores neutral
(half credit), so say what is missing rather than treating it as a negative.

## Outreach

`outreach_hooks` / `outreach_sequence` return drafts plus the evidence behind each hook. Rewrite
the drafts in your own words if needed, keep every claim traceable to its evidence, and run
`lint_email` on the final text. Never claim to have sent anything. Atlas doesn't send.

## Rules

- Ask the user before `crm_push_hubspot`, the only tool that writes to an external system.
- Keep tool outputs small with `limit` and `max_chars`. Results are cached, so re-calling is cheap.
- Don't collect or infer personal contact details. Atlas only returns role-based company emails.
