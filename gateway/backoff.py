from __future__ import annotations

import random


def exponential_backoff(attempt: int, base: float = 2.0, cap: float = 300.0, rand=random.random) -> float:
    """attempt is the number of attempts already made (>=1). +/-20% jitter."""
    delay = min(cap, base * (2 ** max(0, attempt - 1)))
    return delay * (0.8 + 0.4 * rand())
