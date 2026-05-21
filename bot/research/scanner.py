import logging
from typing import Any, Dict, List, Optional

from bot.config import Config
from bot.exchange.bybit_client import BybitClient
from bot.strategy.indicators import TechnicalIndicators as TI

logger = logging.getLogger(__name__)


class AssetScanner:
    def __init__(self, config: Config, exchange: BybitClient) -> None:
        self.config = config
        self.exchange = exchange
        self.watchlist = config.get("assets", "watchlist", default=[config.default_asset])
        self.liquidity_threshold = float(config.get("assets", "liquidity_threshold", default=0.75))

    async def scan_liquidity(self, symbol: str) -> float:
        try:
            trades = await self.exchange.get_recent_trades(symbol, limit=100)
            if not trades or len(trades) < 10:
                return 0.0

            volumes = [float(t.get("size", 0)) for t in trades if t.get("size")]
            if not volumes:
                return 0.0

            total_vol = sum(volumes)
            trade_count = len(volumes)
            avg_size = total_vol / trade_count

            ob = await self.exchange.get_orderbook(symbol, limit=10)
            if not ob:
                return 0.0

            bid_vol = sum(float(b[1]) for b in ob.get("b", []))
            ask_vol = sum(float(a[1]) for a in ob.get("a", []))
            total_depth = bid_vol + ask_vol

            spread = await self.exchange.get_spread(symbol)

            score = 0.0
            if total_vol > 1000:
                score += 30.0
            if avg_size > 0.1:
                score += 20.0
            if total_depth > 10:
                score += 30.0
            if spread and spread < 0.1:
                score += 20.0

            return min(100.0, score)

        except Exception as e:
            logger.warning("Failed to scan liquidity for %s: %s", symbol, e)
            return 0.0

    async def rank_assets_by_liquidity(self) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        for symbol in self.watchlist:
            score = await self.scan_liquidity(symbol)
            results.append({"symbol": symbol, "liquidity_score": score})
            logger.info("Liquidity scan: %s score=%.1f/100", symbol, score)
        results.sort(key=lambda x: x["liquidity_score"], reverse=True)
        return results

    async def get_tradable_assets(self) -> List[str]:
        ranked = await self.rank_assets_by_liquidity()
        tradable = [r["symbol"] for r in ranked if r["liquidity_score"] >= self.liquidity_threshold * 100]
        if not tradable:
            logger.warning("No assets meet liquidity threshold")
            return []
        return tradable
