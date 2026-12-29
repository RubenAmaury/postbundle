"""Retries for transient errors, the same for every network."""

import random
from collections.abc import Callable

from postbundle.ports import Clock, TransientError

ATTEMPTS = 5
MAX_WAIT_SECONDS = 60


def retrying[T](clock: Clock, attempt: Callable[[], T]) -> T:
    """Runs `attempt` until it stops raising TransientError, waiting longer each time."""
    failures = 0
    while True:
        try:
            return attempt()
        except TransientError as error:
            failures += 1
            if failures == ATTEMPTS:
                raise
            wait_seconds = 2**failures * random.uniform(0.5, 1)
            clock.sleep(min(max(wait_seconds, error.retry_after_seconds), MAX_WAIT_SECONDS))
