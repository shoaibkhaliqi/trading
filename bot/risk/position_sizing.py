import logging
from decimal import Decimal, ROUND_DOWN
from typing import Any, Dict, Optional, Tuple

from bot.config import Config
from bot.exchange.bybit_client import BybitClient

logger = logging.getLogger(__name__)


class LotValidationResult:
    def __init__(
        self,
        valid: bool,
        lot_size: float = 0.0,
        dollar_risk: float = 0.0,
        risk_pct: float = 0.0,
        reason: str = "",
    ) -> None:
        self.valid = valid
        self.lot_size = lot_size
        self.dollar_risk = dollar_risk
        self.risk_pct = risk_pct
        self.reason = reason


class PositionSizingEngine:
    MODE_RISK_BASED = "RISK_BASED_AUTO"
    MODE_MINIMUM = "MINIMUM_LOT"
    MODE_MANUAL = "MANUAL_FIXED"

    def __init__(self, config: Config, exchange: BybitClient) -> None:
        self.config = config
        self.exchange = exchange
        self.mode = config.lot_sizing_mode
        self.max_risk_pct = config.max_risk_per_trade_pct
        self.kelly_fraction = config.kelly_fraction

    async def calculate_lot(
        self,
        symbol: str,
        entry_price: float,
        stop_loss: float,
        side: str,
        balance: float,
    ) -> LotValidationResult:
        stop_distance = abs(entry_price - stop_loss)

        if stop_distance <= 0:
            return LotValidationResult(False, reason="Stop distance is zero or negative")

        available_balance = await self.exchange.get_available_balance()

        if self.mode == self.MODE_RISK_BASED:
            return await self._risk_based(symbol, entry_price, stop_distance, balance, available_balance)
        elif self.mode == self.MODE_MINIMUM:
            return await self._minimum_lot(symbol, entry_price, stop_distance, balance, available_balance)
        elif self.mode == self.MODE_MANUAL:
            return await self._manual_fixed(symbol, entry_price, stop_distance, balance, available_balance)
        else:
            logger.warning("Unknown lot sizing mode %s — falling back to MINIMUM_LOT", self.mode)
            return await self._minimum_lot(symbol, entry_price, stop_distance, balance, available_balance)

    async def _risk_based(
        self,
        symbol: str,
        entry_price: float,
        stop_distance: float,
        balance: float,
        available_balance: float,
    ) -> LotValidationResult:
        risk_amount = balance * (self.max_risk_pct / 100.0)
        contract_size = self.exchange.get_contract_size(symbol)
        raw_lot = risk_amount / (stop_distance * contract_size)

        return await self._validate_and_finalize(
            symbol, raw_lot, stop_distance, contract_size, entry_price, balance, available_balance, is_risk_mode=True,
        )

    async def _minimum_lot(
        self,
        symbol: str,
        entry_price: float,
        stop_distance: float,
        balance: float,
        available_balance: float,
    ) -> LotValidationResult:
        min_lot = self.exchange.get_min_lot(symbol)
        contract_size = self.exchange.get_contract_size(symbol)
        dollar_risk = stop_distance * min_lot * contract_size
        risk_pct = (dollar_risk / balance) * 100 if balance > 0 else 100.0

        allow_oversized = self.config.get("lot_sizing", "minimum_lot", "allow_oversized_risk", default=False)
        max_acceptable = self.config.get("lot_sizing", "minimum_lot", "max_acceptable_risk_pct", default=1.5)

        if not allow_oversized and risk_pct > max_acceptable:
            return LotValidationResult(
                False, lot_size=min_lot, dollar_risk=dollar_risk, risk_pct=risk_pct,
                reason=f"ACTUAL_RISK_PCT: {risk_pct:.2f}% exceeds max {max_acceptable}%. Trade skipped.",
            )

        logger.info("MINIMUM_LOT: %s @ %.4f, risk=%.2f%%", symbol, min_lot, risk_pct)

        return await self._validate_and_finalize(
            symbol, min_lot, stop_distance, contract_size, entry_price, balance, available_balance, is_risk_mode=False,
        )

    async def _manual_fixed(
        self,
        symbol: str,
        entry_price: float,
        stop_distance: float,
        balance: float,
        available_balance: float,
    ) -> LotValidationResult:
        global_default = float(self.config.get("lot_sizing", "manual_fixed", "global_default", default=0.05))
        asset_specific = self.config.get("lot_sizing", "manual_fixed", "asset_specific", default={})
        lot = asset_specific.get(symbol)
        if lot is None:
            lot = global_default

        if lot is None or lot <= 0:
            return LotValidationResult(False, reason=f"MANUAL_LOT_INVALID: No valid lot for {symbol}")

        contract_size = self.exchange.get_contract_size(symbol)
        dollar_risk = stop_distance * lot * contract_size
        risk_pct = (dollar_risk / balance) * 100 if balance > 0 else 100.0

        if risk_pct > self.max_risk_pct:
            return LotValidationResult(
                False, lot_size=lot, dollar_risk=dollar_risk, risk_pct=risk_pct,
                reason=f"MANUAL_LOT_RISK_BREACH: Requires {risk_pct:.2f}% risk, max allowed {self.max_risk_pct}%. "
                       f"Reduce manual lot or widen stop.",
            )

        return await self._validate_and_finalize(
            symbol, lot, stop_distance, contract_size, entry_price, balance, available_balance, is_risk_mode=False,
        )

    async def _validate_and_finalize(
        self,
        symbol: str,
        raw_lot: float,
        stop_distance: float,
        contract_size: float,
        entry_price: float,
        balance: float,
        available_balance: float,
        is_risk_mode: bool,
    ) -> LotValidationResult:
        min_lot = self.exchange.get_min_lot(symbol)
        max_lot = self.exchange.get_max_lot(symbol)
        step_size = self.exchange.get_step_size(symbol)

        if raw_lot < min_lot:
            logger.warning("INSUFFICIENT_RISK_BUFFER: Calculated lot %.6f below minimum %.6f for %s. Trade aborted.",
                           raw_lot, min_lot, symbol)
            return LotValidationResult(
                False, lot_size=raw_lot, reason=f"INSUFFICIENT_RISK_BUFFER: Calculated lot below minimum for {symbol}. Trade aborted.",
            )

        capped_lot = min(raw_lot, max_lot)
        if capped_lot < raw_lot:
            logger.warning("POSITION_CAPPED: Risk reduced to max lot limit for %s (%.6f)", symbol, max_lot)

        step_dec = Decimal(str(step_size))
        lot_dec = Decimal(str(capped_lot))
        rounded_lot = float((lot_dec // step_dec) * step_dec)

        if rounded_lot < min_lot:
            rounded_lot = min_lot

        dollar_risk = stop_distance * rounded_lot * contract_size
        risk_pct = (dollar_risk / balance) * 100 if balance > 0 else 100.0

        leverage = self._get_leverage(symbol)
        position_value = rounded_lot * contract_size * entry_price
        required_margin = position_value / leverage if leverage > 0 else float("inf")

        max_margin_pct = float(self.config.get("leverage", "max_margin_pct", default=25))
        margin_threshold = available_balance * (max_margin_pct / 100.0)

        if required_margin > margin_threshold and rounded_lot > min_lot:
            reduction_factor = margin_threshold / required_margin
            rounded_lot = float((Decimal(str(rounded_lot * reduction_factor * 0.95)) // step_dec) * step_dec)
            dollar_risk = stop_distance * rounded_lot * contract_size
            risk_pct = (dollar_risk / balance) * 100 if balance > 0 else 100.0
            logger.warning("Margin cap triggered: lot reduced to %.6f for %s", rounded_lot, symbol)

        if rounded_lot < min_lot:
            return LotValidationResult(
                False,
                lot_size=rounded_lot,
                dollar_risk=dollar_risk,
                risk_pct=risk_pct,
                reason=f"MARGIN_CAP_TOO_LOW: Available margin cannot support minimum lot for {symbol}. Trade aborted.",
            )

        if risk_pct > self.max_risk_pct:
            logger.warning("Risk check failed: %.2f%% > %.2f%% for %s. Trade aborted.",
                           risk_pct, self.max_risk_pct, symbol)
            return LotValidationResult(
                False, lot_size=rounded_lot, dollar_risk=dollar_risk, risk_pct=risk_pct,
                reason=f"Risk check failed: {risk_pct:.2f}% > {self.max_risk_pct}%. Trade aborted.",
            )

        if is_risk_mode:
            logger.info(
                "RISK_BASED_AUTO: %s lot=%.6f risk=%.2f (%.2f%%)",
                symbol, rounded_lot, dollar_risk, risk_pct,
            )

        return LotValidationResult(
            valid=True,
            lot_size=rounded_lot,
            dollar_risk=dollar_risk,
            risk_pct=risk_pct,
            reason="All checks passed",
        )

    def _get_leverage(self, symbol: str) -> int:
        overrides = self.config.get("leverage", "asset_overrides", default={})
        return int(overrides.get(symbol, self.config.get("leverage", "default", default=10)))
