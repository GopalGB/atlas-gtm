"""Optional Claude-powered layer (deep research, autopilot). Needs the `llm` extra and Claude API
credentials (`ant auth login`, or ANTHROPIC_API_KEY). Everything else in Atlas runs without it."""

from __future__ import annotations

INSTALL_HINT = ('pip install "atlas-gtm[llm] @ git+https://github.com/GopalGB/atlas-gtm.git" '
                '(or, from a clone: pip install -e ".[llm]")')
AUTH_HINT = "run `ant auth login`, or set ANTHROPIC_API_KEY"


class SetupError(RuntimeError):
    """The Claude layer is not installed or not signed in. The message says how to fix it."""


def require_anthropic() -> None:
    try:
        import anthropic  # noqa: F401
    except ImportError as e:
        raise SetupError(f"The Claude layer needs the Anthropic SDK: {INSTALL_HINT}") from e


def explain_error(exc: BaseException) -> str | None:
    """A one-line, actionable message for errors a user can fix; None for anything unexpected."""
    from ..usage import BudgetExceeded
    from .client import RefusalError

    if isinstance(exc, SetupError | BudgetExceeded | RefusalError):
        return str(exc)
    if isinstance(exc, TypeError) and "Could not resolve authentication method" in str(exc):
        return f"No Claude API credentials found: {AUTH_HINT}."
    try:
        import anthropic
    except ImportError:
        return None
    if isinstance(exc, anthropic.AuthenticationError):
        return f"Claude API rejected the credentials (401): {AUTH_HINT} with a valid key."
    if isinstance(exc, anthropic.PermissionDeniedError):
        return f"Claude API denied access (403): check the key's workspace and model access. {exc.message}"
    if isinstance(exc, anthropic.NotFoundError):
        return f"Claude API returned 404, usually an unknown model id (see ATLAS_MODEL). {exc.message}"
    if isinstance(exc, anthropic.RateLimitError):
        return "Claude API rate limit reached; wait a minute or lower ATLAS_MAX_PARALLEL."
    if isinstance(exc, anthropic.APIConnectionError):
        return f"Could not reach the Claude API: {exc}"
    if isinstance(exc, anthropic.APIStatusError):
        return f"Claude API error {exc.status_code}: {exc.message}"
    return None
