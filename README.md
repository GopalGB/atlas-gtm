# Atlas GTM

**Research, lead generation, sales and marketing tools that any AI agent can use, at zero LLM-token cost.**

Atlas is a toolbox, not another chatbot. Its 30 tools are deterministic code: search APIs, polite
crawling, HTML parsing, BM25 ranking and rule-based scoring. Your agent's own model does the
reasoning, so Atlas adds no LLM bill of its own. You plug it into Claude Code, Claude Desktop,
Cursor or your own framework through **MCP**, the **CLI** (JSON out) or **exported tool schemas**.
If you want Atlas to run on its own, an **optional Claude layer** adds deep research and an
autopilot agent.

```
            ┌──────────── your agent (Claude Code, Cursor, custom...) ───────────┐
            │                does the thinking with its own model                 │
            └───────────────┬───────────────────────┬────────────────────────────┘
                     MCP (atlas mcp)         CLI / JSON schemas
            ┌───────────────┴───────────────────────┴────────────────────────────┐
            │  Atlas tools (zero tokens): search · fetch · evidence ledger ·      │
            │  citation audit · enrichment · hiring & tech signals · ICP scoring  │
            │  · outreach drafts + lint · SEO audit · content gap · page watch    │
            └───────────────┬────────────────────────────────────────────────────┘
                   optional │ pip install -e ".[llm]"
            ┌───────────────┴────────────────────────────────────────────────────┐
            │  Claude layer: deep research (plan → search → verify → write) and  │
            │  autopilot (Claude driving the same tools)                         │
            └────────────────────────────────────────────────────────────────────┘
```

## Why it's different

- **Zero-token by default.** Atlas makes no hidden model calls. Tool results are compact JSON with
  bounded sizes (`limit` and `max_chars`), and the HTTP cache makes repeated calls free. That saves
  the calling agent's context too.
- **Citation discipline modeled on legal-research tools.** `research_gather` keeps only
  *verbatim* sentences from sources it actually fetched, web pages and PDFs alike. Each source gets
  a credibility tier and, where the page states one, its publication date. Atlas
  flags corroboration between sources and numeric conflicts between them. `research_check_citations`
  audits any draft sentence by sentence (unknown `[n]`, unsupported claims, uncited figures), and
  `research_build_report` adds a bibliography and an audit footer.
- **Real buying signals from first-party sources.** Atlas reads a company's own website for tech
  stack, pricing model, GTM motion, key pages and location hints. It reads open roles by department
  from the company's public job board (Greenhouse, Lever, Ashby, Workable, SmartRecruiters,
  Recruitee, Personio, BambooHR, Workday) and turns them into signals like
  *"scaling its sales team (39 open roles)"* or *"expanding risk and compliance (4 open roles)"*.
- **Transparent scoring.** ICP scores come with reasons and list the data that was missing. Unknown
  data scores neutral (half credit) and is listed as missing, so a verified match always outranks an
  unknown. A company with no public job board is "hiring unknown", not "not hiring", and a company
  whose site could not be read is an error, not a score of zero. Disqualifiers are explicit.
- **One result shape.** Every call returns `{"ok": true, "result": ...}` or
  `{"ok": false, "error": "..."}`. A page that would not load, a site that blocks crawlers or a
  search with every source down is `ok: false` with the reason, the CLI exits 1, and the MCP result
  is flagged as an error.
- **Safe by design.** Atlas respects robots.txt, rate-limits each host, collects only role-based
  emails (no personal contact scraping), and produces outreach as drafts only. The one tool that
  writes to an external system (HubSpot) is flagged, and autopilot withholds it unless you opt in.

## Install

```bash
git clone https://github.com/GopalGB/atlas-gtm.git && cd atlas-gtm
pip install -e .            # tools + MCP server + CLI (zero tokens)
pip install -e ".[llm]"     # + optional Claude layer
pip install -e ".[browser]" # + optional headless browser for JavaScript-built pages
```

Or run it without installing anything, straight from the repository (needs [uv](https://docs.astral.sh/uv/)):

```bash
uvx --from git+https://github.com/GopalGB/atlas-gtm atlas-gtm status
```

Not on PyPI yet (see Releasing below). Python 3.10+. If `atlas` is not on your PATH (a virtualenv
that is not active, for example), `python -m atlas_gtm` is the same command.

## Connect it to your agent

**Claude Code**

```bash
claude mcp add atlas-gtm -- atlas mcp
# or, with nothing installed:
claude mcp add atlas-gtm -- uvx --from git+https://github.com/GopalGB/atlas-gtm atlas-gtm mcp
```

Once `atlas` is installed and on your PATH, opening this repo in Claude Code also works: the
included `.mcp.json` registers the server. In a Claude Code cloud session the repo is cloned fresh,
so add `cd atlas-gtm && pip install -e .` to the environment's setup script; without it the
server fails to start with "Executable not found in $PATH: atlas".

**Claude Desktop / Cursor / Windsurf / any MCP client.** Run `atlas mcp-config` for a ready-made
snippet. It points at the Python interpreter Atlas is installed in, because desktop apps do not see
your shell's PATH or virtualenv:

```json
{ "mcpServers": { "atlas-gtm": { "command": "/path/to/python", "args": ["-m", "atlas_gtm", "mcp"] } } }
```

**Any other framework (OpenAI-style, LangGraph, CrewAI, your own loop)**

```bash
atlas tools schema --format openai > atlas_tools.json      # or --format anthropic / json
```

```python
from atlas_gtm import registry
registry.call("enrich_company", {"domain": "acme.com"})   # -> {"ok": true, "result": {...}}
registry.call("enrich_company", {"domain": "gone.example"})  # -> {"ok": false, "error": "could not read ..."}
```

**Shell-capable agents** can call the CLI directly. It prints compact JSON when piped:

```bash
atlas call score_company --args '{"domain":"acme.com","icp":{"keywords":["fraud"]}}'
```

## The tools

| Category | Tools |
|---|---|
| Research | `web_search`, `fetch_page`, `research_gather`, `research_ledger`, `research_verify_claims`, `research_check_citations`, `research_build_report`, `source_credibility` |
| Leads | `qualify_accounts`, `discover_companies`, `enrich_company`, `hiring_signals`, `detect_tech_stack`, `score_company`, `score_accounts`, `account_changes`, `list_accounts`, `export_accounts`, `crm_push_hubspot`* |
| Sales | `company_news`, `outreach_hooks`, `outreach_sequence`, `lint_email` |
| Marketing | `seo_audit`, `content_gap`, `serp_snapshot`, `watch_page` |
| Workspace | `save_note`, `list_artifacts`, `atlas_status` |

\* writes to an external system, so ask the user first. Run `atlas tools list` for one-line descriptions.

**Search sources.** These work with no keys: `news` (Google News RSS, falling back to GDELT), `gdelt`, `hackernews`,
`hackernews_recent` (newest stories whose title matches), `github`,
`openalex`, `arxiv`, `crossref` and `wikipedia`. `sec` (EDGAR full-text) also needs no key, but set
`ATLAS_SEC_CONTACT` to identify yourself. General `web` search uses whichever provider you
configure: **SearXNG (free, self-hosted)**, Brave, Tavily or Serper. If none is configured, an
agent with its own web search just passes URLs to `research_gather` or `fetch_page`.

Free general web search in one command:

```bash
docker compose up -d searxng && export SEARXNG_URL=http://localhost:8080
```

It listens on localhost only. Edit the port line in `docker-compose.yml` to share it on your network.

## Workflows

### Research with an audit trail (zero tokens)

```bash
atlas research "How large is the fraud detection market and how fast is it growing?" \
  -u https://example.com/market-report -u https://example.com/annual-report.pdf
# -> ledger_id, sources [id, url, credibility tier, date], verbatim quotes E1..En, possible_conflicts,
#    failed (could not fetch) and no_quotes (fetched, but nothing on the question)
```

Only pages that yielded a quote become citable sources. PDFs are read up to 60 pages and 25 MB.

Your agent then writes the answer and cites `[source_id]`. `atlas report "Fraud market" draft.md
<ledger_id>` audits the draft and saves it with a bibliography. Through MCP, the agent runs the
same loop: `research_gather` → write → `research_check_citations` → fix → `research_build_report`.

### Lead generation

```bash
atlas qualify "fraud detection API for fintech India" --icp examples/icp.yaml   # discover + enrich + score
atlas export --min-score 55                                     # workspace/accounts.csv
atlas changes acmepay.io                                        # later: what changed since the last look
```

`qualify` is the short path. The steps are also there one by one:

```bash
atlas discover "fraud detection API for fintech India" --limit 25
atlas score acmepay.io other.com --icp examples/icp.yaml      # enriches if needed, ranks with reasons
```

Discovery classifies each search result as a company, a list article ("top 20 fraud detection
startups") or noise, opens the list articles and collects the companies they link to
(`--no-lists` skips that). Enrichment reads the site and public job boards. It records the
company's country from its structured address, job locations, domain and phone numbers, and
lists open roles by department. Headcount, headquarters country and founding year come from the
site when it states them, otherwise from Wikidata (matched by official website; only notable
companies are there), and the profile says which.

`atlas changes <domain>` reads a company again and reports what is different: open roles by
department, technologies added or dropped, pricing, key pages, messaging. Run it weekly for your
target accounts. A fresh change becomes the first outreach hook ("open sales roles went from 3 to
7 in the last 3 weeks"), and each run with changes is appended to `workspace/changes/`.

`examples/icp.yaml` covers keywords, negative keywords, `tech_any` and `tech_none`, countries,
employee range, required pages, hiring departments, GTM motion and weights.

### Sales outreach (drafts only)

```bash
atlas news "Acme Pay"
atlas sequence acmepay.io --offer examples/offer.yaml --first-name Priya --segment fintech
```

`atlas news` lists the newest items first and drops anything older than a year
(`--max-age-days`). Hooks come from evidence (hiring, tech stack, pricing model, recent news),
and each one carries its source. A job board found by guessing its name from the domain is marked
as unverified in the hook's evidence. When an account has no evidence-backed hook, the draft keeps
`{{hook}}` for you to write and says so under `warnings`. Write `value_prop` as a verb phrase
("cut chargebacks 30%"): the templates put it after "to" and "helps". Every email is linted for
length, spam triggers, links, unfilled merge fields, you-vs-we balance and CTA, with compliance
reminders.

### Marketing

```bash
atlas seo https://yoursite.com/page --keyword "fraud detection api"
atlas call content_gap --args '{"target_url":"https://you.com/p","competitor_urls":["https://a.com/p","https://b.com/p"]}'
atlas watch https://competitor.com/pricing     # run on a schedule; reports added/removed lines
```

## Optional: pages that need a browser

Many company sites send an empty HTML shell and build the page with JavaScript. A plain fetch reads
nothing from them, and `fetch_page` says so in a `note`. To read them:

```bash
pip install -e ".[browser]" && playwright install chromium
export ATLAS_RENDER=js         # render pages that came back without readable text
export ATLAS_RENDER=blocked    # also retry pages that answered 401/403 to the plain fetch
```

`fetch_page`, `research_gather` and `enrich_company` then fall back to headless Chromium for those
pages only, and mark the result `rendered`. The browser does not disguise itself: default headless
user agent, no stealth patches, robots.txt and the per-host delay still apply. A site that blocks
headless browsers stays blocked and is reported as such.

## Optional: the Claude layer (spends tokens)

```bash
pip install -e ".[llm]"
ant auth login        # or set ANTHROPIC_API_KEY
atlas deep-research "What is driving fraud-prevention spend at Indian fintechs in 2026?" --depth deep
atlas autopilot "Find 15 Series A-C fintechs in India that fit examples/icp.yaml, score them, and draft outreach for the top 5"
```

> If you run `ant auth login` inside Claude Code and Claude Code warns that its own `/login` is
> expiring or has ended, run `/login` first. Otherwise Claude Code can switch to this sign-in
> without asking, which sends the conversation so far to the Console organization and bills it.

- **Deep research.** Plans sub-questions, then investigates them in parallel with Claude's web
  search, which returns native citations carrying the verbatim cited text. It verifies each claim
  against the text it cites, runs gap and contradiction review with follow-up rounds, and writes a
  report that may only cite verified evidence. The same zero-token citation audit then runs on top.
- **Autopilot.** Claude drives *the same* Atlas tools plus server-side web search and fetch, and
  stops at `--max-steps`.
- **Defaults.** `claude-opus-5-5` with adaptive thinking. Cost is tuned with per-step `effort`
  (low for verification, high for planning and writing) rather than by swapping to a weaker model.
  Server-side refusal fallbacks are on. There is a per-run budget guard (`ATLAS_BUDGET_USD`) and
  usage plus cost is reported for every run. Override with `ATLAS_MODEL`, `ATLAS_WORKER_MODEL` and
  `ATLAS_FAST_MODEL`.

## Configuration

Copy `.env.example` to `.env`. All settings are optional.

| Variable | Purpose |
|---|---|
| `ATLAS_WORKSPACE` | Where ledgers, reports, accounts DB and cache live (default `./workspace`) |
| `SEARXNG_URL` / `BRAVE_API_KEY` / `TAVILY_API_KEY` / `SERPER_API_KEY` | General web search provider |
| `GITHUB_TOKEN` | Higher GitHub search rate limits |
| `ATLAS_SEC_CONTACT` | Enables SEC EDGAR search (e.g. `YourCo ops@yourco.com`) |
| `HUBSPOT_ACCESS_TOKEN` | Enables `crm_push_hubspot`. Private app token with `crm.objects.companies.read` and `.write`: updates the company with the same domain (filling empty fields only), else creates one. Add `crm.schemas.companies.read` and `.write` and the push also keeps `atlas_score`, `atlas_tier`, `atlas_signals`, `atlas_open_roles` and `atlas_tech_stack` up to date |
| `ATLAS_RESPECT_ROBOTS`, `ATLAS_PER_HOST_DELAY`, `ATLAS_CACHE_TTL` | Crawl politeness and caching |
| `ATLAS_RENDER`, `ATLAS_BROWSER_PATH` | Read JavaScript-built pages with a headless browser (see below) |
| `ANTHROPIC_API_KEY`, `ATLAS_MODEL`, `ATLAS_BUDGET_USD` | Optional Claude layer |

## Project layout

```
atlas_gtm/
  tools.py          agent-facing tool catalog (the 30 tools)
  registry.py       one registry -> MCP server, CLI, JSON schemas; errors returned as data
  mcp_server.py     MCP stdio server (mcp SDK 1.20+ and 2.x)
  cli.py            `atlas` command
  http.py           polite fetcher: robots.txt, per-host rate limit, size cap, disk cache
  pdf.py            PDF -> text
  extract.py        HTML -> text/markdown, metadata, dates, links, contacts, JSON-LD
  search/           keyless + configured search providers
  rank.py           BM25, passage re-ranking, sentence splitting
  research.py       evidence ledger, claim verification, citation audit, report builder
  citations.py      source registry, URL normalization, citation validation
  credibility.py    source credibility tiers
  leads.py          discovery, enrichment, hiring signals, ICP scoring, export, HubSpot
  jobboards.py      readers for nine public job boards
  firmographics.py  headcount, HQ country and founding year from Wikidata
  hubspot.py        company upsert with atlas_* score fields
  render.py         optional headless-browser fallback for JavaScript-built pages
  techstack.py      ~90 technology signatures
  outreach.py       hooks, sequences, email linter
  seo.py            SEO audit, content gap, SERP snapshot, page monitoring
  store.py          SQLite workspace (runs, artifacts, accounts)
  ai/               optional Claude layer: client, deep_research, autopilot
```

## Development

```bash
pip install -e ".[dev]"
pytest          # fully offline: fixtures, whole pipelines end to end, a real MCP stdio round-trip,
                # and the Claude layer driven through the real SDK against a mock server
ruff check .
```

### Releasing

The version lives in `atlas_gtm/__init__.py`. To publish: once, on pypi.org, add this repository as
a trusted publisher for `atlas-gtm` (workflow `release.yml`, environment `pypi`). Then create a
GitHub release tagged `v<version>`. The workflow runs the tests, checks the tag against the
version, builds and uploads. After the first release `pip install atlas-gtm` and
`uvx atlas-gtm mcp` work.

## Responsible use

Atlas fetches public pages slowly and respects robots.txt. It collects only role-based company
emails. It never sends messages. You are responsible for complying with the terms of the sites and
APIs you query, and with CAN-SPAM, GDPR/PECR and similar laws when you contact people.

## Credits

The design draws on ideas popularized by open-source research agents (multi-step
plan/search/synthesize loops, perspective-driven question decomposition), by legal-research AI
(every claim grounded in a quotable source), and by enrichment-waterfall GTM tools. All code here
is original. Atlas is not affiliated with any of those projects or companies.

## License

MIT
