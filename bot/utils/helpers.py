import asyncio
import logging
import signal
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from typing import Optional

logger = logging.getLogger(__name__)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def round_down_to_step(value: float, step: float) -> float:
    step_str = str(step)
    step_dec = Decimal(str(step))
    value_dec = Decimal(str(value))
    quant = step_dec
    result = (value_dec // quant) * quant
    return float(result)


def round_down_n_dp(value: float, n: int) -> float:
    d = Decimal(str(value))
    quant = Decimal("0." + "0" * n)
    return float(d.quantize(quant, rounding=ROUND_DOWN))


def pct_diff(a: float, b: float) -> float:
    if b == 0:
        return 0.0
    return ((a - b) / b) * 100.0


class GracefulShutdown:
    def __init__(self) -> None:
        self._shutdown = asyncio.Event()
        self._caught = False

    def _handler(self, signum: int, frame) -> None:
        if self._caught:
            return
        self._caught = True
        sig_name = signal.Signals(signum).name
        logger.warning("Received %s — initiating graceful shutdown", sig_name)
        self._shutdown.set()

    def install(self) -> None:
        loop = asyncio.get_event_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, lambda s=sig: self._handler(s, None))
            except NotImplementedError:
                signal.signal(sig, self._handler)

    @property
    def triggered(self) -> bool:
        return self._shutdown.is_set()

    async def wait(self) -> None:
        await self._shutdown.wait()
