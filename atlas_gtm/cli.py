"""`atlas` command line. Zero-token commands print JSON (compact when piped, pretty in a terminal),
so shell-capable agents can call them directly. `atlas mcp` serves every tool over MCP."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, NoReturn

import typer
import yaml

from . import registry

app = typer.Typer(add_completion=False, no_args_is_help=True,
                  help="Atlas GTM: zero-token research, lead-gen, sales & marketing tools for AI agents.")
tools_app = typer.Typer(help="Inspect and call tools.", no_args_is_help=True)
app.add_typer(tools_app, name="tools")


def _emit(result: Any, pretty: bool | None = None) -> None:
    pretty = sys.stdout.isatty() if pretty is None else pretty
    text = json.dumps(result, indent=2 if pretty else None, separators=None if pretty else (",", ":"),
                      ensure_ascii=False, default=str)
    typer.echo(text)
    if isinstance(result, dict) and result.get("ok") is False:
        raise typer.Exit(1)


def _run(tool: str, args: dict, pretty: bool | None) -> None:
    _emit(registry.call(tool, {k: v for k, v in args.items() if v is not None}), pretty)


def _fail(message: str) -> NoReturn:
    _emit({"ok": False, "error": message})
    raise typer.Exit(1)


def _load(path: Path | None) -> dict | None:
    """Read a YAML or JSON file given on the command line; a bad path or file is a clean JSON error."""
    if path is None:
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as e:
        _fail(f"cannot read {path}: {e.strerror or e}")
    except yaml.YAMLError as e:
        _fail(f"{path} is not valid YAML/JSON: {e}")
    if not isinstance(data, dict):
        _fail(f"{path} must contain a mapping of fields, got {type(data).__name__}")
    return data


PRETTY = typer.Option(None, "--pretty/--compact", help="Pretty JSON (default: pretty only in a terminal).")


# ------------------------------------------------------------------ tool plumbing
@tools_app.command("list")
def tools_list(category: str = typer.Option(None, help="research | leads | sales | marketing | workspace")):
    """List available tools."""
    for s in registry.specs(category):
        flag = " (offline)" if not s.network else ""
        flag += " (writes externally)" if s.side_effects else ""
        typer.echo(f"{s.category:10} {s.name:26} {s.summary[:90]}{flag}")


@tools_app.command("schema")
def tools_schema(fmt: str = typer.Option("anthropic", "--format", help="anthropic | openai | json"),
                 out: Path = typer.Option(None, help="Write to a file instead of stdout.")):
    """Export tool definitions for any agent framework."""
    data = registry.export(fmt)
    text = json.dumps(data, indent=2)
    if out:
        out.write_text(text, encoding="utf-8")
        typer.echo(f"wrote {len(data)} tools to {out}")
    else:
        typer.echo(text)


@app.command("call")
def call_tool(tool: str, args: str = typer.Option("{}", "--args", help="JSON object of arguments"),
              args_file: Path = typer.Option(None, help="JSON/YAML file with arguments"), pretty: bool = PRETTY):
    """Call any tool by name: atlas call enrich_company --args '{"domain": "acme.com"}'"""
    if args_file:
        payload = _load(args_file)
    else:
        try:
            payload = json.loads(args)
        except ValueError as e:
            _fail(f"--args is not valid JSON: {e}")
    _emit(registry.call(tool, payload), pretty)


@app.command()
def mcp():
    """Serve all tools over MCP (stdio). Add to Claude Code: claude mcp add atlas-gtm -- atlas mcp"""
    from .mcp_server import main

    main()


@app.command("mcp-config")
def mcp_config():
    """Print config snippets to connect Atlas to MCP clients."""
    # Desktop apps do not see your shell's PATH or virtualenv, so point them at this interpreter.
    exe, args = sys.executable, ["-m", "atlas_gtm", "mcp"]
    typer.echo(f"Claude Code:\n  claude mcp add atlas-gtm -- {exe} {' '.join(args)}\n")
    typer.echo("Claude Desktop / Cursor / Windsurf (mcpServers JSON):")
    typer.echo(json.dumps({"mcpServers": {"atlas-gtm": {"command": exe, "args": args,
                                                        "env": {"ATLAS_WORKSPACE": str(Path('workspace').resolve())}}}}, indent=2))


# ------------------------------------------------------------------ research
@app.command()
def search(query: str, source: list[str] = typer.Option(None, "--source", "-s", help="repeatable"),
           limit: int = 8, pretty: bool = PRETTY):
    """Multi-source search (web/news/hackernews/github/openalex/arxiv/crossref/wikipedia/sec)."""
    _run("web_search", {"query": query, "sources": source or None, "limit": limit}, pretty)


@app.command()
def fetch(url: str, max_chars: int = 6000, links: bool = False, pretty: bool = PRETTY):
    """Fetch a page as clean markdown."""
    _run("fetch_page", {"url": url, "max_chars": max_chars, "include_links": links}, pretty)


@app.command()
def research(question: str, url: list[str] = typer.Option(None, "--url", "-u", help="repeatable"),
             source: list[str] = typer.Option(None, "--source", "-s"), max_sources: int = 8,
             ledger: str = typer.Option(None, help="extend an existing ledger"), pretty: bool = PRETTY):
    """Build a verbatim-quote evidence ledger for a question (zero tokens)."""
    _run("research_gather", {"question": question, "urls": url or None, "sources": source or None,
                             "max_sources": max_sources, "ledger_id": ledger}, pretty)


@app.command()
def report(title: str, draft: Path, ledger: str, pretty: bool = PRETTY):
    """Audit a markdown draft citing \\[n] markers and save it with a bibliography."""
    try:
        markdown = draft.read_text(encoding="utf-8")
    except OSError as e:
        _fail(f"cannot read {draft}: {e.strerror or e}")
    _run("research_build_report", {"title": title, "markdown": markdown, "ledger_id": ledger}, pretty)


# ------------------------------------------------------------------ leads
@app.command()
def discover(query: str, limit: int = 20, no_lists: bool = typer.Option(False, "--no-lists", help="Don't open list articles"),
             pretty: bool = PRETTY):
    """Find candidate company domains for a market query (also reads 'top N startups' list articles)."""
    _run("discover_companies", {"query": query, "limit": limit, "expand_lists": not no_lists}, pretty)


@app.command()
def enrich(domain: str, no_hiring: bool = False, pretty: bool = PRETTY):
    """Enrich a company from its website + public job boards."""
    _run("enrich_company", {"domain": domain, "include_hiring": not no_hiring}, pretty)


@app.command()
def score(domains: list[str], icp: Path = typer.Option(..., help="ICP YAML/JSON file"), pretty: bool = PRETTY):
    """Enrich (if needed) and score domains against an ICP."""
    icp_data = _load(icp)
    results = [registry.call("score_company", {"domain": d, "icp": icp_data}) for d in domains]
    rows = [r["result"] for r in results if r["ok"]]
    rows.sort(key=lambda r: r["score"], reverse=True)
    errors = [{"domain": d, **{k: v for k, v in r.items() if k not in ("ok", "domain")}}
              for d, r in zip(domains, results) if not r["ok"]]
    if errors and not rows:
        _emit({"ok": False, "error": f"none of the {len(domains)} domains could be scored", "errors": errors}, pretty)
    _emit({"ok": True, "result": rows, "errors": errors}, pretty)


@app.command()
def qualify(query: str = typer.Argument(None, help="Market to search for (optional when --domain is given)"),
            icp: Path = typer.Option(..., help="ICP YAML/JSON file"),
            domain: list[str] = typer.Option(None, "--domain", "-d", help="repeatable"), limit: int = 10,
            pretty: bool = PRETTY):
    """Find, enrich and score accounts in one go: atlas qualify "fraud API India" --icp icp.yaml"""
    _run("qualify_accounts", {"icp": _load(icp), "query": query, "domains": domain or None, "limit": limit}, pretty)


@app.command()
def changes(domain: str, pretty: bool = PRETTY):
    """Re-read a company and report what changed since the last look (run on a schedule)."""
    _run("account_changes", {"domain": domain}, pretty)


@app.command()
def export(min_score: float = 0, fmt: str = typer.Option("csv", "--format"), path: str = None, pretty: bool = PRETTY):
    """Export enriched accounts to CSV/JSON."""
    _run("export_accounts", {"min_score": min_score, "format": fmt, "path": path}, pretty)


# ------------------------------------------------------------------ sales / marketing
@app.command()
def news(company: str, limit: int = 8, max_age_days: int = typer.Option(365, help="0 keeps everything"),
         pretty: bool = PRETTY):
    """Recent news + HN mentions for a company, newest first."""
    _run("company_news", {"company": company, "limit": limit, "max_age_days": max_age_days}, pretty)


@app.command()
def sequence(domain: str, offer: Path = typer.Option(..., help="Offer YAML/JSON file"), first_name: str = "",
             segment: str = "", pain: str = typer.Option("", help="Overrides the offer file's pain"),
             kind: str = typer.Option("cold_4_step", "--sequence", help="cold_4_step | trigger_based | linkedin_connect"),
             pretty: bool = PRETTY):
    """Draft an evidence-backed outreach sequence (drafts only)."""
    _run("outreach_sequence", {"domain": domain, "offer": _load(offer), "first_name": first_name,
                               "segment": segment, "pain": pain, "sequence": kind}, pretty)


@app.command()
def seo(url: str, keyword: str = None, pretty: bool = PRETTY):
    """On-page SEO audit."""
    _run("seo_audit", {"url": url, "keyword": keyword}, pretty)


@app.command()
def watch(url: str, pretty: bool = PRETTY):
    """Snapshot a page and diff against the last snapshot."""
    _run("watch_page", {"url": url}, pretty)


@app.command()
def status(pretty: bool = PRETTY):
    """Show configuration (search providers, workspace)."""
    _run("atlas_status", {}, pretty)


# ------------------------------------------------------------------ optional Claude layer
@app.command("deep-research")
def deep_research(question: str, depth: str = typer.Option("standard", help="quick | standard | deep"),
                  allow: list[str] = typer.Option(None, "--allow-domain"), block: list[str] = typer.Option(None, "--block-domain"),
                  pretty: bool = PRETTY):
    """[Claude, spends tokens] Plan -> search -> verify -> synthesize a cited report."""

    def go():
        from .ai.client import LLM
        from .ai.deep_research import DeepResearcher

        llm = LLM(on_event=lambda m: typer.echo(f"· {m}", err=True))
        return DeepResearcher(llm, depth).run(question, allowed_domains=allow or None, blocked_domains=block or None)

    _run_claude(go, pretty)


@app.command()
def autopilot(goal: str, max_steps: int = 25, allow_side_effects: bool = False, pretty: bool = PRETTY):
    """[Claude, spends tokens] Let Claude pursue a GTM goal using every Atlas tool."""

    def go():
        from .ai.autopilot import run

        return run(goal, max_steps=max_steps, allow_side_effects=allow_side_effects,
                   on_event=lambda m: typer.echo(f"· {m}", err=True))

    _run_claude(go, pretty)


def _run_claude(fn, pretty: bool | None) -> None:
    """Run a Claude-layer command; fixable failures become {"ok": false, "error": ...} instead of a traceback."""
    from .ai import explain_error, require_anthropic

    try:
        require_anthropic()
        result = fn()
    except Exception as e:  # noqa: BLE001 - re-raised below unless we can explain it
        message = explain_error(e)
        if message is None:
            raise
        _emit({"ok": False, "error": message}, pretty)
        return
    _emit(result, pretty)


if __name__ == "__main__":
    app()
