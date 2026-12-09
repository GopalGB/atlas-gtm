"""Atlas GTM: research + go-to-market toolkit for AI agents.

Zero-token by default: every tool in `atlas_gtm.tools` is deterministic Python (search
APIs, fetching, parsing, ranking, scoring) so any agent (Claude Code, Cursor, your own
framework) can call it and spend its *own* reasoning, not ours. The optional
`atlas_gtm.ai` package adds Claude-powered deep research and an autopilot.
"""

from .config import Settings, get_settings

__all__ = ["Settings", "get_settings"]
__version__ = "0.1.0"
