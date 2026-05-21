import asyncio
import time
import logging

logger = logging.getLogger(__name__)


class RateLimiter:
    def __init__(self, max_calls: int = 120, window: float = 5.0) -> None:
        self.max_calls = max_calls
        self.window = window
        self._calls: list[float] = []

    async def acquire(self) -> None:
        now = time.monotonic()
        self._calls = [t for t in self._calls if now - t < self.window]
        if len(self._calls) >= self.max_calls:
            sleep_for = self._calls[0] + self.window - now
            if sleep_for > 0:
                logger.debug("Rate limit hit — sleeping %.2fs", sleep_for)
                await asyncio.sleep(sleep_for)
        self._calls.append(time.monotonic())
