"""Runtime settings, read from environment variables (and an optional .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; AtlasGTM/0.1; research tool)"


def _load_dotenv(path: Path = Path(".env")) -> None:
    """Minimal .env loader so we don't need python-dotenv. Existing env vars win."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    workspace: Path = field(default_factory=lambda: Path("workspace"))

    # --- Polite web access (zero-token tools) -------------------------------------
    user_agent: str = DEFAULT_USER_AGENT
    respect_robots: bool = True
    per_host_delay_s: float = 1.0
    fetch_timeout_s: float = 20.0
    max_fetch_bytes: int = 3_000_000
    cache_ttl_s: int = 24 * 3600  # repeated fetches/searches are free for a day
    max_parallel: int = 4
    render: str = "off"  # off | js | blocked: read pages with a headless browser (see render.py)
    browser_path: str | None = None  # Chromium to use; default is the one Playwright installed

    # --- Search providers (all optional; keyless ones work out of the box) ---------
    searxng_url: str | None = None  # self-hosted, free general web search (see docker-compose.yml)
    brave_api_key: str | None = None
    tavily_api_key: str | None = None
    serper_api_key: str | None = None
    github_token: str | None = None
    sec_contact: str | None = None  # SEC asks automated clients to identify themselves

    # --- Optional Claude layer (atlas_gtm.ai) -------------------------------------
    model: str = DEFAULT_MODEL
    worker_model: str = DEFAULT_MODEL
    fast_model: str = DEFAULT_MODEL
    fallbacks: bool = True
    max_searches_per_question: int = 6
    max_fetches_per_question: int = 4
    autopilot_max_steps: int = 25
    budget_usd: float = 25.0
    max_retries: int = 3

    # --- Integrations ---------------------------------------------------------------
    hubspot_token: str | None = None

    @classmethod
    def from_env(cls) -> Settings:
        _load_dotenv()
        env = os.environ.get
        model = env("ATLAS_MODEL", DEFAULT_MODEL)
        return cls(
            workspace=Path(env("ATLAS_WORKSPACE", "workspace")),
            user_agent=env("ATLAS_USER_AGENT", DEFAULT_USER_AGENT),
            respect_robots=_env_bool("ATLAS_RESPECT_ROBOTS", True),
            per_host_delay_s=float(env("ATLAS_PER_HOST_DELAY", "1.0")),
            fetch_timeout_s=float(env("ATLAS_FETCH_TIMEOUT", "20")),
            max_fetch_bytes=int(env("ATLAS_MAX_FETCH_BYTES", "3000000")),
            cache_ttl_s=int(env("ATLAS_CACHE_TTL", str(24 * 3600))),
            max_parallel=int(env("ATLAS_MAX_PARALLEL", "4")),
            render=env("ATLAS_RENDER", "off"),
            browser_path=env("ATLAS_BROWSER_PATH") or None,
            searxng_url=env("SEARXNG_URL") or None,
            brave_api_key=env("BRAVE_API_KEY") or None,
            tavily_api_key=env("TAVILY_API_KEY") or None,
            serper_api_key=env("SERPER_API_KEY") or None,
            github_token=env("GITHUB_TOKEN") or None,
            sec_contact=env("ATLAS_SEC_CONTACT") or None,
            model=model,
            worker_model=env("ATLAS_WORKER_MODEL", model),
            fast_model=env("ATLAS_FAST_MODEL", model),
            fallbacks=_env_bool("ATLAS_FALLBACKS", True),
            max_searches_per_question=int(env("ATLAS_MAX_SEARCHES", "6")),
            max_fetches_per_question=int(env("ATLAS_MAX_FETCHES", "4")),
            autopilot_max_steps=int(env("ATLAS_AUTOPILOT_MAX_STEPS", "25")),
            budget_usd=float(env("ATLAS_BUDGET_USD", "25")),
            max_retries=int(env("ATLAS_MAX_RETRIES", "3")),
            hubspot_token=env("HUBSPOT_ACCESS_TOKEN") or None,
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings.from_env()
