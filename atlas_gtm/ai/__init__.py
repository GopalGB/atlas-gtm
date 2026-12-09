"""Optional Claude-powered layer. Requires `pip install "atlas-gtm[llm]"` and ANTHROPIC_API_KEY
(or `ant auth login`). Everything else in Atlas runs without it."""

from __future__ import annotations


def require_anthropic() -> None:
    try:
        import anthropic  # noqa: F401
    except ImportError as e:  # pragma: no cover
        raise RuntimeError('The Claude layer needs the Anthropic SDK: pip install "atlas-gtm[llm]"') from e
