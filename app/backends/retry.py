"""Retries for failures that usually go away on their own."""

import logging
import random
from collections.abc import Callable

from app.backends.base import BackendUnavailableError, RateLimitError

logger = logging.getLogger(__name__)

ATTEMPTS = 5
MAX_DELAY = 32.0


def retry_transient[T](call: Callable[[], T], sleep: Callable[[float], None]) -> T:
    """Run `call`, retrying throttling and outages with exponential backoff.

    Half of each delay is random so that parallel clients do not retry in step.
    """
    for attempt in range(ATTEMPTS):
        try:
            return call()
        except (RateLimitError, BackendUnavailableError) as error:
            if attempt == ATTEMPTS - 1:
                raise
            delay = min(MAX_DELAY, 2.0**attempt) * random.uniform(0.5, 1)
            logger.info("retrying in %.1fs: %s", delay, error)
            sleep(delay)
    raise AssertionError("unreachable")
