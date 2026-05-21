import logging
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)


class MarketStructureAnalyzer:
    def __init__(self) -> None:
        self._last_swing_high: Optional[float] = None
        self._last_swing_low: Optional[float] = None
        self._structure: str = "NEUTRAL"

    def find_swing_points(self, highs: List[float], lows: List[float], lookback: int = 5) -> Tuple[List[int], List[int]]:
        swing_highs: List[int] = []
        swing_lows: List[int] = []
        for i in range(lookback, len(highs) - lookback):
            if all(highs[i] > highs[j] for j in range(i - lookback, i)) and \
               all(highs[i] >= highs[j] for j in range(i + 1, i + lookback + 1)):
                swing_highs.append(i)
            if all(lows[i] < lows[j] for j in range(i - lookback, i)) and \
               all(lows[i] <= lows[j] for j in range(i + 1, i + lookback + 1)):
                swing_lows.append(i)
        return swing_highs, swing_lows

    def detect_bos_choch(
        self,
        highs: List[float],
        lows: List[float],
    ) -> Tuple[str, Optional[float], Optional[float]]:
        swing_highs, swing_lows = self.find_swing_points(highs, lows)
        if len(swing_highs) < 2 or len(swing_lows) < 2:
            return "NEUTRAL", None, None

        last_sh = swing_highs[-1]
        prev_sh = swing_highs[-2]
        last_sl = swing_lows[-1]
        prev_sl = swing_lows[-2]

        current_high = highs[-1]
        current_low = lows[-1]

        if current_high > highs[prev_sh] and current_high > highs[last_sh]:
            return "BOS_BULLISH", highs[prev_sh], highs[last_sh]
        elif current_low < lows[prev_sl] and current_low < lows[last_sl]:
            return "BOS_BEARISH", lows[prev_sl], lows[last_sl]
        elif current_low < lows[prev_sl] and current_low > lows[last_sl]:
            return "CHOCH_BULLISH", lows[prev_sl], lows[last_sl]
        elif current_high < highs[prev_sh] and current_high > highs[last_sh]:
            return "CHOCH_BEARISH", highs[prev_sh], highs[last_sh]
        return "NEUTRAL", None, None

    def find_order_blocks(
        self,
        highs: List[float],
        lows: List[float],
        closes: List[float],
        opens: List[float],
    ) -> Tuple[Optional[Tuple[float, float]], Optional[Tuple[float, float]]]:
        bullish_block: Optional[Tuple[float, float]] = None
        bearish_block: Optional[Tuple[float, float]] = None

        for i in range(min(20, len(closes) - 2), len(closes) - 1):
            prev_candle_bearish = closes[i] < opens[i]
            curr_candle_bullish = closes[i + 1] > opens[i + 1]

            if prev_candle_bearish and curr_candle_bullish:
                block_low = min(lows[i], lows[i + 1])
                block_high = max(highs[i], highs[i + 1])
                if bullish_block is None:
                    bullish_block = (block_low, block_high)
                elif abs(closes[i + 1] - block_high) < abs(closes[i + 1] - bullish_block[1]):
                    bullish_block = (block_low, block_high)

            prev_candle_bullish = closes[i] > opens[i]
            curr_candle_bearish = closes[i + 1] < opens[i + 1]

            if prev_candle_bullish and curr_candle_bearish:
                block_low = min(lows[i], lows[i + 1])
                block_high = max(highs[i], highs[i + 1])
                if bearish_block is None:
                    bearish_block = (block_low, block_high)
                elif abs(closes[i + 1] - block_low) < abs(closes[i + 1] - bearish_block[0]):
                    bearish_block = (block_low, block_high)

        return bullish_block, bearish_block

    def detect_liquidity_sweep(
        self,
        highs: List[float],
        lows: List[float],
        lookback: int = 20,
    ) -> Tuple[bool, bool]:
        if len(highs) < lookback + 2 or len(lows) < lookback + 2:
            return False, False
        recent_high = max(highs[-lookback - 1:-1])
        recent_low = min(lows[-lookback - 1:-1])
        sweep_high = highs[-1] > recent_high and highs[-2] <= recent_high
        sweep_low = lows[-1] < recent_low and lows[-2] >= recent_low
        return sweep_high, sweep_low

    def analyze(
        self,
        highs_4h: List[float],
        lows_4h: List[float],
        closes_4h: List[float],
        opens_4h: List[float],
        highs_1h: List[float],
        lows_1h: List[float],
        closes_1h: List[float],
        opens_1h: List[float],
        highs_15m: List[float],
        lows_15m: List[float],
        closes_15m: List[float],
        opens_15m: List[float],
    ) -> dict:
        structure_4h, sh, sl = self.detect_bos_choch(highs_4h, lows_4h)
        structure_1h, _, _ = self.detect_bos_choch(highs_1h, lows_1h)
        bullish_ob_4h, bearish_ob_4h = self.find_order_blocks(highs_4h, lows_4h, closes_4h, opens_4h)
        bullish_ob_1h, bearish_ob_1h = self.find_order_blocks(highs_1h, lows_1h, closes_1h, opens_1h)
        sweep_high_15m, sweep_low_15m = self.detect_liquidity_sweep(highs_15m, lows_15m)

        trend_4h = "BULLISH" if "BULLISH" in structure_4h or structure_4h == "BOS_BULLISH" else \
                   "BEARISH" if "BEARISH" in structure_4h or structure_4h == "BOS_BEARISH" else "NEUTRAL"

        return {
            "trend_4h": trend_4h,
            "structure_4h": structure_4h,
            "structure_1h": structure_1h,
            "bullish_ob_4h": bullish_ob_4h,
            "bearish_ob_4h": bearish_ob_4h,
            "bullish_ob_1h": bullish_ob_1h,
            "bearish_ob_1h": bearish_ob_1h,
            "sweep_high_15m": sweep_high_15m,
            "sweep_low_15m": sweep_low_15m,
        }
