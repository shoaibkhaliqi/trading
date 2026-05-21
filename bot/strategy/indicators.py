import logging
import math
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)


class TechnicalIndicators:
    @staticmethod
    def rsi(prices: List[float], period: int = 14) -> List[float]:
        if len(prices) < period + 1:
            return [50.0] * len(prices)
        deltas = [prices[i] - prices[i - 1] for i in range(1, len(prices))]
        gains = [d if d > 0 else 0.0 for d in deltas]
        losses = [-d if d < 0 else 0.0 for d in deltas]

        avg_gain = sum(gains[:period]) / period
        avg_loss = sum(losses[:period]) / period

        rsi_values = [50.0] * period
        for i in range(period, len(prices)):
            avg_gain = (avg_gain * (period - 1) + gains[i - 1]) / period
            avg_loss = (avg_loss * (period - 1) + losses[i - 1]) / period
            if avg_loss == 0:
                rsi_values.append(100.0)
            else:
                rs = avg_gain / avg_loss
                rsi_values.append(100.0 - (100.0 / (1.0 + rs)))
        return rsi_values

    @staticmethod
    def atr(highs: List[float], lows: List[float], closes: List[float], period: int = 14) -> List[float]:
        if len(closes) < period + 1:
            return [0.0] * len(closes)
        tr_values = []
        for i in range(1, len(closes)):
            hl = highs[i] - lows[i]
            hc = abs(highs[i] - closes[i - 1])
            lc = abs(lows[i] - closes[i - 1])
            tr_values.append(max(hl, hc, lc))

        atr_values = [0.0]  # first value
        if len(tr_values) >= period:
            atr = sum(tr_values[:period]) / period
            atr_values.append(atr)
            for i in range(period, len(tr_values)):
                atr = (atr * (period - 1) + tr_values[i]) / period
                atr_values.append(atr)
        else:
            atr_values.extend([0.0] * (len(tr_values)))
        return atr_values

    @staticmethod
    def vwap(highs: List[float], lows: List[float], closes: List[float], volumes: List[float]) -> List[float]:
        vwap_values = []
        cum_pv = 0.0
        cum_v = 0.0
        for i in range(len(closes)):
            tp = (highs[i] + lows[i] + closes[i]) / 3.0
            cum_pv += tp * volumes[i]
            cum_v += volumes[i]
            vwap_values.append(cum_pv / cum_v if cum_v > 0 else closes[i])
        return vwap_values

    @staticmethod
    def sma(values: List[float], period: int) -> List[float]:
        if len(values) < period:
            return [0.0] * len(values)
        result = [0.0] * (period - 1)
        for i in range(period - 1, len(values)):
            result.append(sum(values[i - period + 1:i + 1]) / period)
        return result

    @staticmethod
    def ema(values: List[float], period: int) -> List[float]:
        if len(values) < period:
            return [0.0] * len(values)
        multiplier = 2.0 / (period + 1)
        result = [0.0] * (period - 1)
        ema_val = sum(values[:period]) / period
        result.append(ema_val)
        for i in range(period, len(values)):
            ema_val = (values[i] - ema_val) * multiplier + ema_val
            result.append(ema_val)
        return result

    @staticmethod
    def detect_trend(prices: List[float], period: int = 20) -> str:
        if len(prices) < period:
            return "NEUTRAL"
        sma_val = TechnicalIndicators.sma(prices, period)
        if len(sma_val) < 1:
            return "NEUTRAL"
        current_sma = sma_val[-1]
        price_above = prices[-1] > current_sma
        sma_slope = sma_val[-1] - sma_val[-min(5, len(sma_val))]
        if price_above and sma_slope > 0:
            return "BULLISH"
        elif not price_above and sma_slope < 0:
            return "BEARISH"
        return "NEUTRAL"

    @staticmethod
    def volume_profile(prices: List[float], volumes: List[float], num_bins: int = 12) -> Tuple[float, float, float]:
        if not prices or not volumes:
            return (0.0, 0.0, 0.0)
        min_p = min(prices)
        max_p = max(prices)
        if max_p == min_p:
            return (min_p, min_p, min_p)
        bin_size = (max_p - min_p) / num_bins
        bins = [0.0] * num_bins
        for i in range(len(prices)):
            idx = min(int((prices[i] - min_p) / bin_size), num_bins - 1)
            bins[idx] += volumes[i]
        max_vol_bin = bins.index(max(bins))
        poc = min_p + (max_vol_bin + 0.5) * bin_size
        total_vol = sum(bins)
        cumulative = 0.0
        vah = max_p
        val = min_p
        for i in range(num_bins):
            cumulative += bins[i]
            if cumulative >= total_vol * 0.3 and val == min_p:
                val = min_p + i * bin_size
            if cumulative >= total_vol * 0.7:
                vah = min_p + (i + 1) * bin_size
                break
        return (val, poc, vah)

    @staticmethod
    def atr_sma(atr_values: List[float], period: int = 20) -> float:
        if len(atr_values) < period:
            return 0.0
        return sum(atr_values[-period:]) / period
