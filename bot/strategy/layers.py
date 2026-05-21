import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from bot.config import Config
from bot.exchange.bybit_client import BybitClient
from bot.strategy.indicators import TechnicalIndicators as TI
from bot.strategy.market_structure import MarketStructureAnalyzer

logger = logging.getLogger(__name__)


class TradeSignal:
    def __init__(
        self,
        symbol: str,
        side: str,
        entry_price: float,
        stop_loss: float,
        take_profit_1: float,
        take_profit_2: Optional[float] = None,
        confidence: float = 0.0,
        reasoning: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.symbol = symbol
        self.side = side
        self.entry_price = entry_price
        self.stop_loss = stop_loss
        self.take_profit_1 = take_profit_1
        self.take_profit_2 = take_profit_2
        self.confidence = confidence
        self.reasoning = reasoning or {}

    @property
    def risk_reward_1(self) -> float:
        if self.stop_loss == self.entry_price:
            return 0.0
        if self.side.lower() == "buy":
            return (self.take_profit_1 - self.entry_price) / (self.entry_price - self.stop_loss)
        else:
            return (self.entry_price - self.take_profit_1) / (self.stop_loss - self.entry_price)

    @property
    def risk_reward_2(self) -> float:
        if self.take_profit_2 is None or self.stop_loss == self.entry_price:
            return self.risk_reward_1
        if self.side.lower() == "buy":
            return (self.take_profit_2 - self.entry_price) / (self.entry_price - self.stop_loss)
        return (self.entry_price - self.take_profit_2) / (self.stop_loss - self.entry_price)

    @property
    def effective_risk_reward(self) -> float:
        return max(self.risk_reward_1, self.risk_reward_2)

    def __repr__(self) -> str:
        return (f"Signal({self.symbol} {self.side} @ {self.entry_price:.2f} "
                f"SL={self.stop_loss:.2f} TP1={self.take_profit_1:.2f} "
                f"RR={self.effective_risk_reward:.2f} conf={self.confidence:.2f})")


class StrategyEngine:
    def __init__(self, config: Config, exchange: BybitClient) -> None:
        self.config = config
        self.exchange = exchange
        self.msa = MarketStructureAnalyzer()

        tf = config.get("strategy", "timeframes", default={})
        self.trend_tf = tf.get("trend", "4h")
        self.structure_tf = tf.get("structure", "1h")
        self.entry_tf = tf.get("entry", "15m")

        ind = config.get("strategy", "indicators", default={})
        self.rsi_period = ind.get("rsi_period", 14)
        self.atr_period = ind.get("atr_period", 14)
        self.atr_mult = ind.get("atr_multiplier_stop", 1.5)
        self.min_rr = ind.get("min_risk_reward", 2.0)
        self.scale_out_pct = ind.get("scale_out_pct", 50) / 100.0
        self.scale_out_r = ind.get("scale_out_target", 1.0)
        self.trail_min = ind.get("trail_target_min", 2.0)
        self.trail_max = ind.get("trail_target_max", 3.0)

        entry = config.get("strategy", "entry", default={})
        self.rsi_long_max = entry.get("rsi_long_max", 60)
        self.rsi_short_min = entry.get("rsi_short_min", 40)

    async def analyze(self, symbol: str) -> Optional[TradeSignal]:
        try:
            klines_4h = await self.exchange.get_kline(symbol, self.trend_tf, limit=120)
            klines_1h = await self.exchange.get_kline(symbol, self.structure_tf, limit=120)
            klines_15m = await self.exchange.get_kline(symbol, self.entry_tf, limit=200)

            if len(klines_4h) < 50 or len(klines_1h) < 50 or len(klines_15m) < 80:
                logger.warning("Insufficient kline data for %s", symbol)
                return None

            def extract(klines):
                return (
                    [float(k[2]) for k in klines],
                    [float(k[3]) for k in klines],
                    [float(k[4]) for k in klines],
                    [float(k[1]) for k in klines],
                    [float(k[5]) for k in klines],
                )

            h4, l4, c4, o4, v4 = extract(klines_4h)
            h1, l1, c1, o1, v1 = extract(klines_1h)
            h15, l15, c15, o15, v15 = extract(klines_15m)

            structure = self.msa.analyze(h4, l4, c4, o4, h1, l1, c1, o1, h15, l15, c15, o15)
            rsi_15m = TI.rsi(c15, self.rsi_period)
            atr_15m = TI.atr(h15, l15, c15, self.atr_period)
            vwap_15m = TI.vwap(h15, l15, c15, v15)
            atr_4h = TI.atr(h4, l4, c4, self.atr_period)

            current_price = c15[-1]
            current_rsi = rsi_15m[-1] if rsi_15m else 50.0
            current_atr = atr_15m[-1] if atr_15m else 0.0
            current_atr_4h = atr_4h[-1] if atr_4h else 0.0
            current_vwap = vwap_15m[-1] if vwap_15m else current_price

            reasoning: Dict[str, Any] = {
                "symbol": symbol,
                "price": current_price,
                "rsi_15m": current_rsi,
                "atr_15m": current_atr,
                "atr_4h": current_atr_4h,
                "vwap_15m": current_vwap,
                "trend_4h": structure["trend_4h"],
                "structure_4h": structure["structure_4h"],
                "structure_1h": structure["structure_1h"],
                "sweep_high": structure["sweep_high_15m"],
                "sweep_low": structure["sweep_low_15m"],
                "bullish_ob_4h": structure["bullish_ob_4h"],
                "bearish_ob_4h": structure["bearish_ob_4h"],
                "bullish_ob_1h": structure["bullish_ob_1h"],
                "bearish_ob_1h": structure["bearish_ob_1h"],
            }

            signal = await self._evaluate_long(symbol, structure, c15, h15, l15, o15, rsi_15m, atr_15m, current_price, reasoning)
            if signal:
                return signal

            signal = await self._evaluate_short(symbol, structure, c15, h15, l15, o15, rsi_15m, atr_15m, current_price, reasoning)
            if signal:
                return signal

            logger.debug("No valid signal for %s", symbol)
            return None

        except Exception as e:
            logger.error("Strategy analysis failed for %s: %s", symbol, e)
            return None

    async def _evaluate_long(
        self,
        symbol: str,
        structure: dict,
        closes: List[float],
        highs: List[float],
        lows: List[float],
        opens: List[float],
        rsi_vals: List[float],
        atr_vals: List[float],
        price: float,
        reasoning: dict,
    ) -> Optional[TradeSignal]:
        reasoning["evaluation"] = "LONG analysis"

        if structure["trend_4h"] != "BULLISH":
            reasoning["long_rejected"] = "4H trend not bullish"
            return None

        if rsi_vals and rsi_vals[-1] >= self.rsi_long_max:
            reasoning["long_rejected"] = f"RSI({rsi_vals[-1]:.1f}) >= {self.rsi_long_max} (overbought)"
            return None

        if not structure["bullish_ob_4h"] and not structure["bullish_ob_1h"]:
            reasoning["long_rejected"] = "No bullish order block found on 4H or 1H"
            return None

        if not structure["sweep_low_15m"]:
            reasoning["long_rejected"] = "No liquidity sweep (bearish) on 15m"
            return None

        ob = structure["bullish_ob_4h"] or structure["bullish_ob_1h"]
        if ob:
            ob_low, ob_high = ob
            if price > ob_high:
                reasoning["long_rejected"] = f"Price {price:.2f} above OB {ob_high:.2f}, waiting for return"
                return None

        entry = price
        atr_val = atr_vals[-1] if atr_vals and len(atr_vals) > 1 else 0.0
        if atr_val <= 0:
            reasoning["long_rejected"] = "ATR is zero"
            return None

        if structure.get("bullish_ob_4h"):
            stop_loss = min(structure["bullish_ob_4h"][0] - atr_val * 0.5,
                           lows[-1] - atr_val * 0.3)
        else:
            recent_low = min(lows[-10:]) if len(lows) >= 10 else lows[-1]
            stop_loss = min(recent_low - atr_val * 0.5, entry - atr_val * self.atr_mult)

        stop_loss = min(stop_loss, entry - atr_val * self.atr_mult)
        stop_distance = entry - stop_loss
        if stop_distance <= 0:
            reasoning["long_rejected"] = "Stop loss above entry"
            return None

        tp1 = entry + stop_distance * self.scale_out_r
        tp2 = entry + stop_distance * self.trail_min
        rr_tp1 = (tp1 - entry) / stop_distance
        rr_tp2 = (tp2 - entry) / stop_distance
        rr = max(rr_tp1, rr_tp2)

        if rr < self.min_rr:
            reasoning["long_rejected"] = f"RR {rr:.2f} < min {self.min_rr}"
            return None

        confidence = self._calculate_confidence(structure, rsi_vals[-1] if rsi_vals else 50.0, True)

        reasoning["entry"] = entry
        reasoning["stop_loss"] = stop_loss
        reasoning["take_profit_1"] = tp1
        reasoning["take_profit_2"] = tp2
        reasoning["risk_reward_tp1"] = rr_tp1
        reasoning["risk_reward_tp2"] = rr_tp2
        reasoning["risk_reward"] = rr
        reasoning["confidence"] = confidence
        reasoning["decision"] = "LONG"
        reasoning["why_this_asset"] = f"{symbol} shows bullish 4H trend with order block confluence"
        reasoning["why_this_direction"] = "LONG: bullish 4H trend + liquidity sweep + return to order block"
        reasoning["why_this_size"] = "Determined by PositionSizingEngine after signal generation"
        reasoning["invalidation"] = f"Price closes below {stop_loss:.2f} (below OB + ATR buffer)"

        logger.info("LONG signal generated for %s @ %.2f | RR=%.2f | conf=%.2f",
                    symbol, entry, rr, confidence)

        return TradeSignal(
            symbol=symbol,
            side="buy",
            entry_price=entry,
            stop_loss=stop_loss,
            take_profit_1=tp1,
            take_profit_2=tp2,
            confidence=confidence,
            reasoning=reasoning,
        )

    async def _evaluate_short(
        self,
        symbol: str,
        structure: dict,
        closes: List[float],
        highs: List[float],
        lows: List[float],
        opens: List[float],
        rsi_vals: List[float],
        atr_vals: List[float],
        price: float,
        reasoning: dict,
    ) -> Optional[TradeSignal]:
        reasoning["evaluation"] = "SHORT analysis"

        if structure["trend_4h"] != "BEARISH":
            reasoning["short_rejected"] = "4H trend not bearish"
            return None

        if rsi_vals and rsi_vals[-1] <= self.rsi_short_min:
            reasoning["short_rejected"] = f"RSI({rsi_vals[-1]:.1f}) <= {self.rsi_short_min} (oversold)"
            return None

        if not structure["bearish_ob_4h"] and not structure["bearish_ob_1h"]:
            reasoning["short_rejected"] = "No bearish order block found on 4H or 1H"
            return None

        if not structure["sweep_high_15m"]:
            reasoning["short_rejected"] = "No liquidity sweep (bullish) on 15m"
            return None

        ob = structure["bearish_ob_4h"] or structure["bearish_ob_1h"]
        if ob:
            ob_low, ob_high = ob
            if price < ob_low:
                reasoning["short_rejected"] = f"Price {price:.2f} below OB {ob_low:.2f}, waiting for return"
                return None

        entry = price
        atr_val = atr_vals[-1] if atr_vals and len(atr_vals) > 1 else 0.0
        if atr_val <= 0:
            reasoning["short_rejected"] = "ATR is zero"
            return None

        if structure.get("bearish_ob_4h"):
            stop_loss = max(structure["bearish_ob_4h"][1] + atr_val * 0.5,
                           highs[-1] + atr_val * 0.3)
        else:
            recent_high = max(highs[-10:]) if len(highs) >= 10 else highs[-1]
            stop_loss = max(recent_high + atr_val * 0.5, entry + atr_val * self.atr_mult)

        stop_loss = max(stop_loss, entry + atr_val * self.atr_mult)
        stop_distance = stop_loss - entry
        if stop_distance <= 0:
            reasoning["short_rejected"] = "Stop loss below entry"
            return None

        tp1 = entry - stop_distance * self.scale_out_r
        tp2 = entry - stop_distance * self.trail_min
        rr_tp1 = (entry - tp1) / stop_distance
        rr_tp2 = (entry - tp2) / stop_distance
        rr = max(rr_tp1, rr_tp2)

        if rr < self.min_rr:
            reasoning["short_rejected"] = f"RR {rr:.2f} < min {self.min_rr}"
            return None

        confidence = self._calculate_confidence(structure, rsi_vals[-1] if rsi_vals else 50.0, False)

        reasoning["entry"] = entry
        reasoning["stop_loss"] = stop_loss
        reasoning["take_profit_1"] = tp1
        reasoning["take_profit_2"] = tp2
        reasoning["risk_reward_tp1"] = rr_tp1
        reasoning["risk_reward_tp2"] = rr_tp2
        reasoning["risk_reward"] = rr
        reasoning["confidence"] = confidence
        reasoning["decision"] = "SHORT"
        reasoning["why_this_asset"] = f"{symbol} shows bearish 4H trend with order block confluence"
        reasoning["why_this_direction"] = "SHORT: bearish 4H trend + liquidity sweep + return to order block"
        reasoning["why_this_size"] = "Determined by PositionSizingEngine after signal generation"
        reasoning["invalidation"] = f"Price closes above {stop_loss:.2f} (above OB + ATR buffer)"

        logger.info("SHORT signal generated for %s @ %.2f | RR=%.2f | conf=%.2f",
                    symbol, entry, rr, confidence)

        return TradeSignal(
            symbol=symbol,
            side="sell",
            entry_price=entry,
            stop_loss=stop_loss,
            take_profit_1=tp1,
            take_profit_2=tp2,
            confidence=confidence,
            reasoning=reasoning,
        )

    def _calculate_confidence(self, structure: dict, rsi: float, is_long: bool) -> float:
        score = 50.0
        if "BOS" in structure.get("structure_4h", ""):
            score += 15.0
        if structure.get("bullish_ob_4h") or structure.get("bearish_ob_4h"):
            score += 10.0
        if structure.get("sweep_low_15m") or structure.get("sweep_high_15m"):
            score += 10.0
        if 30 <= rsi <= 70:
            score += 5.0
        if structure.get("structure_1h") == structure.get("structure_4h"):
            score += 10.0
        return min(100.0, max(0.0, score))
