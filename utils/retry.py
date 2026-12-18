"""Retry helper with exponential backoff for transient failures.

Provides ``retry_call`` and a ``retry`` decorator. Both retry a callable on
transient errors (connection/timeout/5xx/429) with exponential backoff. The
sleep function is injectable so callers (and tests) can avoid real waits.
"""

import functools
import logging
import time
from typing import Any, Callable, Optional, Tuple, Type

logger = logging.getLogger(__name__)

# Exceptions treated as transient by default. Callers can override via
# ``exceptions`` / ``retryable``.
_DEFAULT_TRANSIENT = (ConnectionError, TimeoutError)


def _is_transient(exc: BaseException) -> bool:
    """Return True if ``exc`` looks like a transient failure."""
    # requests exceptions are optional; handle them if installed.
    try:
        import requests

        if isinstance(exc, requests.exceptions.ConnectionError):
            return True
        if isinstance(exc, requests.exceptions.Timeout):
            return True
        if isinstance(exc, requests.exceptions.HTTPError):
            resp = getattr(exc, "response", None)
            status = getattr(resp, "status_code", None)
            if status is not None and (status >= 500 or status == 429):
                return True
            return False
        if isinstance(exc, requests.exceptions.RequestException):
            # Other request errors are usually transient (network blips).
            return True
    except ImportError:
        pass

    if isinstance(exc, _DEFAULT_TRANSIENT):
        return True
    return False


def retry_call(
    func: Callable[..., Any],
    *args: Any,
    retries: int = 3,
    base_delay: float = 0.5,
    factor: float = 2.0,
    max_delay: float = 30.0,
    exceptions: Tuple[Type[BaseException], ...] = (Exception,),
    retryable: Optional[Callable[[BaseException], bool]] = None,
    sleep: Callable[[float], None] = time.sleep,
    logger: Optional[logging.Logger] = None,
    **kwargs: Any,
) -> Any:
    """Call ``func(*args, **kwargs)``, retrying on transient failures.

    Args:
        func: Callable to invoke.
        retries: Maximum number of retries after the first attempt.
        base_delay: Delay before the first retry (seconds).
        factor: Multiplier applied to the delay after each retry.
        max_delay: Upper bound for the delay (seconds).
        exceptions: Exception types eligible for retry.
        retryable: Optional predicate overriding the transient check.
        sleep: Sleep function (injectable for tests).
        logger: Logger for retry warnings.

    Returns:
        The return value of ``func``.

    Raises:
        The last exception if all attempts fail, or any non-retryable
        exception immediately.
    """
    log = logger or logging.getLogger(__name__)
    last_exc: Optional[BaseException] = None
    for attempt in range(retries + 1):
        try:
            return func(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - retry boundary
            if not isinstance(exc, exceptions):
                raise
            if retryable is not None:
                if not retryable(exc):
                    raise
            elif not _is_transient(exc):
                raise
            last_exc = exc
            if attempt >= retries:
                break
            delay = min(base_delay * (factor ** attempt), max_delay)
            log.warning(
                "retry_call: attempt %d/%d failed (%s); retrying in %.2fs",
                attempt + 1, retries + 1, exc, delay,
            )
            sleep(delay)
    assert last_exc is not None
    raise last_exc


def retry(
    retries: int = 3,
    base_delay: float = 0.5,
    factor: float = 2.0,
    max_delay: float = 30.0,
    exceptions: Tuple[Type[BaseException], ...] = (Exception,),
    retryable: Optional[Callable[[BaseException], bool]] = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator form of :func:`retry_call`."""

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            return retry_call(
                func, *args, retries=retries, base_delay=base_delay,
                factor=factor, max_delay=max_delay, exceptions=exceptions,
                retryable=retryable, **kwargs,
            )

        return wrapper

    return decorator