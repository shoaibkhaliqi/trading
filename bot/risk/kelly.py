import logging
from typing import Optional

logger = logging.getLogger(__name__)


class KellyCalculator:
    def __init__(self, fraction: float = 0.25) -> None:
        self.fraction = fraction

    def calculate(
        self,
        win_rate: float,
        avg_win: float,
        avg_loss: float,
    ) -> float:
        if avg_loss <= 0:
            return 0.0
        r = avg_win / avg_loss
        kelly_pct = win_rate - ((1.0 - win_rate) / r)
        kelly_pct = max(0.0, kelly_pct)
        return kelly_pct * self.fraction

    def from_trade_history(self, wins: list[float], losses: list[float]) -> float:
        if not wins or not losses:
            return 0.25 * self.fraction
        total_trades = len(wins) + len(losses)
        if total_trades == 0:
            return 0.25 * self.fraction
        win_rate = len(wins) / total_trades
        avg_win = sum(wins) / len(wins)
        avg_loss = abs(sum(losses)) / len(losses)
        return self.calculate(win_rate, avg_win, avg_loss)
