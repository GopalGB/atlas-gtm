# Example: a cited research loop driven by any MCP agent

Prompt your agent (Claude Code with Atlas connected):

> Use atlas-gtm. Research "How are Indian fintechs responding to RBI's 2026 digital lending rules?".
> Find 6-8 authoritative URLs with your own web search, gather them into a ledger, write a
> 400-word brief citing [source_id] for every fact, run research_check_citations, fix every issue,
> then save it with research_build_report.

What happens:
1. The agent searches with its own tool and calls `research_gather(question, urls=[...])`.
2. Atlas fetches each page politely, ranks sentences, and returns verbatim quotes with source tiers.
3. The agent writes the brief, citing ledger ids only.
4. `research_check_citations` flags unsupported sentences, unknown ids and uncited figures.
5. `research_build_report` writes `workspace/reports/<title>.md` with a bibliography and audit.

Total Atlas token cost: 0. The only tokens spent are your agent's own reasoning.
