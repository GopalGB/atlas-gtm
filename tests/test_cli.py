"""CLI behaviour agents rely on: JSON out, exit codes, and clean setup errors for the Claude layer."""

import json

from typer.testing import CliRunner

from atlas_gtm import ai
from atlas_gtm.cli import app

runner = CliRunner()


def test_call_returns_json_and_exit_code():
    ok = runner.invoke(app, ["call", "source_credibility", "--args", '{"urls": ["https://www.sec.gov/x"]}'])
    assert ok.exit_code == 0 and json.loads(ok.stdout)["ok"] is True
    bad = runner.invoke(app, ["call", "no_such_tool", "--args", "{}"])
    assert bad.exit_code == 1 and json.loads(bad.stdout)["ok"] is False


def test_claude_commands_explain_missing_sdk(monkeypatch):
    def missing():
        raise ai.SetupError(f"The Claude layer needs the Anthropic SDK: {ai.INSTALL_HINT}")

    monkeypatch.setattr(ai, "require_anthropic", missing)
    out = runner.invoke(app, ["deep-research", "q"])
    assert out.exit_code == 1
    err = json.loads(out.stdout)["error"]
    assert "git+https://github.com" in err and "Traceback" not in out.output


def test_claude_commands_explain_missing_credentials(monkeypatch):
    import pytest

    pytest.importorskip("anthropic")
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    out = runner.invoke(app, ["autopilot", "q", "--max-steps", "1"])
    assert out.exit_code == 1
    assert "ant auth login" in json.loads(out.stdout.strip().splitlines()[-1])["error"]
