import logging
from typing import Any, Dict, List, Optional, Tuple

from bot.config import Config
from bot.exchange.bybit_client import BybitClient
from bot.strategy.indicators import TechnicalIndicators as TI

logger = logging.getLogger(__name__)


class AssetScore:
    def __init__(self, symbol: str, trend_score: float, volatility_score: float, catalyst: bool) -> None:
        self.symbol = symbol
        self.trend_score = trend_score
        self.volatility_score = volatility_score
        self.catalyst = catalyst
        self.composite = (trend_score * 0.5) + (volatility_score * 0.3) + (100.0 if catalyst else 0.0) * 0.2

    def __repr__(self) -> str:
        return (f"AssetScore({self.symbol}, trend={self.trend_score:.1f}, "
                f"vol={self.volatility_score:.1f}, cat={self.catalyst}, "
                f"composite={self.composite:.1f})")


class AssetRotationManager:
    def __init__(self, config: Config, exchange: BybitClient) -> None:
        self.config = config
        self.exchange = exchange
        self.gold_symbol = config.default_asset
        self.min_trend_score = config.get("strategy", "asset_rotation", "min_trend_score", default=70)
        self.min_atr_ratio = config.get("strategy", "asset_rotation", "min_atr_ratio", default=1.0)
        self.atr_lookback = config.get("strategy", "asset_rotation", "atr_lookback", default=20)
        self._gold_last_setup: Optional[float] = None

    def record_gold_check(self) -> None:
        import time
        self._gold_last_setup = time.time()

    async def gold_volatility_check(self) -> bool:
        klines = await self.exchange.get_kline(self.gold_symbol, "1h", limit=self.atr_lookback + 20)
        if len(klines) < self.atr_lookback + 1:
            return False
        highs = [float(k[2]) for k in klines]
        lows = [float(k[3]) for k in klines]
        closes = [float(k[4]) for k in klines]
        atr_values = TI.atr(highs, lows, closes, period=14)
        if len(atr_values) < 2:
            return False
        current_atr = atr_values[-1]
        atr_sma_val = TI.atr_sma(atr_values, self.atr_lookback)
        if atr_sma_val <= 0:
            return True
        ratio = current_atr / atr_sma_val
        logger.info("Gold ATR ratio: %.2f (current=%.4f, avg=%.4f)", ratio, current_atr, atr_sma_val)
        return ratio >= self.min_atr_ratio

    async def score_asset(self, symbol: str) -> Optional[AssetScore]:
        try:
            klines_4h = await self.exchange.get_kline(symbol, "4h", limit=60)
            if len(klines_4h) < 30:
                return None
            closes_4h = [float(k[4]) for k in klines_4h]
            highs_4h = [float(k[2]) for k in klines_4h]
            lows_4h = [float(k[3]) for k in klines_4h]

            trend = TI.detect_trend(closes_4h, period=20)
            trend_score = 0.0
            if trend == "BULLISH":
                sma_vals = TI.sma(closes_4h, 20)
                if sma_vals and len(sma_vals) > 1:
                    slope = (sma_vals[-1] - sma_vals[-min(10, len(sma_vals))]) / sma_vals[-min(10, len(sma_vals))]
                    trend_score = min(100.0, max(0.0, 50.0 + slope * 5000))
            elif trend == "BEARISH":
                sma_vals = TI.sma(closes_4h, 20)
                if sma_vals and len(sma_vals) > 1:
                    slope = abs((sma_vals[-1] - sma_vals[-min(10, len(sma_vals))])) / sma_vals[-min(10, len(sma_vals))]
                    trend_score = min(100.0, max(0.0, 50.0 + slope * 5000))

            volumes = [float(k[5]) for k in klines_4h]
            vol_profile = TI.volume_profile(closes_4h, volumes)
            vol_trend = sum(volumes[-5:]) / sum(volumes[-20:]) if sum(volumes[-20:]) > 0 else 1.0
            volatility_score = min(100.0, vol_trend * 50.0)

            atr_vals = TI.atr(highs_4h, lows_4h, closes_4h, 14)
            if len(atr_vals) > 1 and atr_vals[-1] > 0:
                volatility_score = min(100.0, volatility_score + 20.0)

            return AssetScore(symbol, trend_score, volatility_score, catalyst=False)
        except Exception as e:
            logger.error("Error scoring asset %s: %s", symbol, e)
            return None

    async def find_best_alternative(self, watchlist: List[str]) -> Optional[AssetScore]:
        scores: List[AssetScore] = []
        for symbol in watchlist:
            if symbol == self.config.default_asset:
                continue
            score = await self.score_asset(symbol)
            if score:
                scores.append(score)
        if not scores:
            return None
        scores.sort(key=lambda s: s.composite, reverse=True)
        best = scores[0]
        if best.composite >= self.min_trend_score:
            logger.info("Best alternative: %s (composite=%.1f)", best.symbol, best.composite)
            return best
        logger.info("No alternative score >= %d. Best was %s at %.1f", self.min_trend_score, best.symbol, best.composite)
        return None
