"""Reusable Groq API error handling for Mio.

Provides a ``@groq_safe`` decorator that wraps any function making Groq
calls with:

* **Exponential backoff** on ``RateLimitError`` (honours ``retry-after``
  header when present).
* **Automatic fallback** on ``APITimeoutError``, ``APIConnectionError``,
  and other transient Groq errors.
* **Parse-error guard** for malformed responses.

Usage::

    @groq_safe(fallback="CONVERSATION")
    def classify_intent(command: str) -> str:
        ...                              # only the happy path

    @groq_safe(fallback=lambda cmd: cmd)   # return first arg on failure
    def _extract_music_query(command: str) -> str:
        ...
"""

from __future__ import annotations

import functools
import logging
import time
from typing import Any, Callable, TypeVar, overload

from groq import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    PermissionDeniedError,
    RateLimitError,
)

log = logging.getLogger("mio")

T = TypeVar("T")

# Groq exceptions worth retrying (transient network / server issues).
_RETRYABLE = (RateLimitError, APITimeoutError, APIConnectionError)

# Groq exceptions that are permanent for this request.
_PERMANENT = (AuthenticationError, PermissionDeniedError, APIStatusError)

# Client-side parse errors that indicate a malformed response.
_PARSE_ERRORS = (AttributeError, IndexError, TypeError, ValueError)


def groq_safe(
    *,
    fallback: T | Callable[..., T],
    max_retries: int = 3,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    label: str = "",
) -> Callable:
    """Decorator factory for safe Groq API calls.

    Parameters
    ----------
    fallback:
        Value returned when every retry is exhausted.  If *callable*, it
        is invoked with the same ``(*args, **kwargs)`` that the wrapped
        function received, so you can do things like
        ``fallback=lambda cmd: cmd`` to echo back the input.
    max_retries:
        How many times to retry on retryable errors (default 3).
    base_delay:
        Initial backoff in seconds (doubled each retry).
    max_delay:
        Cap for the backoff sleep.
    label:
        Human-readable name used in log messages.  Defaults to the
        wrapped function's ``__name__``.
    """

    def decorator(fn: Callable[..., T]) -> Callable[..., T]:
        tag = label or fn.__name__

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            delay = base_delay

            for attempt in range(1, max_retries + 1):
                try:
                    return fn(*args, **kwargs)

                except RateLimitError as exc:
                    retry_after = _parse_retry_after(exc)
                    wait = retry_after if retry_after is not None else delay
                    log.warning(
                        "%s: rate-limited (attempt %d/%d), retrying in %.1fs",
                        tag, attempt, max_retries, wait,
                    )
                    time.sleep(wait)
                    delay = min(delay * 2, max_delay)

                except (APITimeoutError, APIConnectionError) as exc:
                    log.warning(
                        "%s: transient error (attempt %d/%d): %s",
                        tag, attempt, max_retries, exc,
                    )
                    time.sleep(delay)
                    delay = min(delay * 2, max_delay)

                except _PERMANENT as exc:
                    log.error("%s: permanent Groq error: %s", tag, exc)
                    return _resolve_fallback(fallback, args, kwargs)

                except _PARSE_ERRORS as exc:
                    log.error("%s: response parse error: %s", tag, exc)
                    return _resolve_fallback(fallback, args, kwargs)

            # All retries exhausted.
            log.error("%s: all %d retries exhausted", tag, max_retries)
            return _resolve_fallback(fallback, args, kwargs)

        return wrapper

    return decorator


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _resolve_fallback(
    fallback: T | Callable[..., T],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> T:
    """Return a static fallback or invoke a callable fallback."""
    if callable(fallback):
        return fallback(*args, **kwargs)
    return fallback


def _parse_retry_after(exc: RateLimitError) -> float | None:
    """Extract ``retry-after`` seconds from a RateLimitError, if present."""
    try:
        headers = exc.response.headers if exc.response else {}
        raw = headers.get("retry-after")
        if raw is not None:
            return float(raw)
    except (AttributeError, TypeError, ValueError):
        pass
    return None
