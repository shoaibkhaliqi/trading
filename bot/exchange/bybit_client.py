import asyncio
import logging
import time
import uuid
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from pybit.unified_trading import HTTP as BybitHTTP

from bot.config import Config
from bot.exchange.rate_limiter import RateLimiter

logger = logging.getLogger(__name__)


class BybitClient:
    def __init__(self, config: Config, vault: bool = False) -> None:
        self.config = config
        self.is_vault = vault
        prefix = "vault" if vault else "exchange"
        self.api_key = config.get(prefix, "api_key", default="")
        self.api_secret = config.get(prefix, "api_secret", default="")
        self.testnet = config.is_testnet
        self.recv_window = config.recv_window

        self._session: Optional[BybitHTTP] = None
        self._limiter = RateLimiter(
            max_calls=config.get("general", "max_requests_per_5_seconds", default=120),
            window=5.0,
        )
        self._instrument_cache: Dict[str, Dict[str, Any]] = {}
        self._min_lots: Dict[str, float] = {}
        self._max_lots: Dict[str, float] = {}
        self._step_sizes: Dict[str, float] = {}
        self._contract_sizes: Dict[str, float] = {}
        self._tick_sizes: Dict[str, float] = {}
        self._connected = False
        self._lock = asyncio.Lock()

    def _normalize_symbol(self, symbol: str) -> str:
        return {"XAUUSD": "XAUUSDT"}.get(symbol, symbol)

    def _normalize_interval(self, interval: str) -> str:
        interval_str = str(interval).strip()
        return {
            "1m": "1",
            "3m": "3",
            "5m": "5",
            "15m": "15",
            "30m": "30",
            "1h": "60",
            "2h": "120",
            "4h": "240",
            "6h": "360",
            "12h": "720",
            "1d": "D",
            "1w": "W",
            "1M": "M",
        }.get(interval_str, interval_str)

    def _as_float(self, value: Any, default: float = 0.0) -> float:
        try:
            if value in (None, ""):
                return default
            return float(value)
        except (TypeError, ValueError):
            return default

    @property
    def session(self) -> BybitHTTP:
        if self._session is None:
            self._session = BybitHTTP(
                testnet=self.testnet,
                api_key=self.api_key,
                api_secret=self.api_secret,
                recv_window=self.recv_window,
            )
        return self._session

    async def _request(self, method: str, **kwargs: Any) -> Dict[str, Any]:
        await self._limiter.acquire()
        try:
            start = time.monotonic()
            func = getattr(self.session, method, None)
            if func is None:
                raise ValueError(f"Unknown method: {method}")
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(None, lambda: func(**kwargs))
            elapsed = time.monotonic() - start
            logger.debug("API call %s took %.3fs", method, elapsed)
            return result
        except Exception as e:
            logger.error("API call %s failed: %s", method, e)
            raise

    async def load_instruments(self, symbols: List[str]) -> None:
        async with self._lock:
            for symbol in symbols:
                symbol = self._normalize_symbol(symbol)
                try:
                    resp = await self._request(
                        "get_instruments_info",
                        category="linear",
                        symbol=symbol,
                    )
                    if resp.get("retCode") != 0:
                        logger.warning("Failed to load instrument %s: %s", symbol, resp.get("retMsg"))
                        continue
                    data = resp["result"]["list"][0]
                    self._instrument_cache[symbol] = data
                    lot_size_filter = data.get("lotSizeFilter", {})
                    self._min_lots[symbol] = float(lot_size_filter.get("minOrderQty", 0.001))
                    self._max_lots[symbol] = float(lot_size_filter.get("maxOrderQty", 1000000))
                    self._step_sizes[symbol] = float(lot_size_filter.get("qtyStep", 0.001))
                    price_filter = data.get("priceFilter", {})
                    self._tick_sizes[symbol] = float(price_filter.get("tickSize", 0.01))
                    self._contract_sizes[symbol] = float(data.get("contractSize", 1))
                    logger.info(
                        "Loaded instrument %s: min=%s max=%s step=%s tick=%s",
                        symbol, self._min_lots[symbol], self._max_lots[symbol],
                        self._step_sizes[symbol], self._tick_sizes[symbol],
                    )
                except Exception as e:
                    logger.error("Error loading instrument %s: %s", symbol, e)

    def get_min_lot(self, symbol: str) -> float:
        symbol = self._normalize_symbol(symbol)
        return self._min_lots.get(symbol, 0.001)

    def get_max_lot(self, symbol: str) -> float:
        symbol = self._normalize_symbol(symbol)
        return self._max_lots.get(symbol, 1000000)

    def get_step_size(self, symbol: str) -> float:
        symbol = self._normalize_symbol(symbol)
        return self._step_sizes.get(symbol, 0.001)

    def get_tick_size(self, symbol: str) -> float:
        symbol = self._normalize_symbol(symbol)
        return self._tick_sizes.get(symbol, 0.01)

    def get_contract_size(self, symbol: str) -> float:
        symbol = self._normalize_symbol(symbol)
        return self._contract_sizes.get(symbol, 1)

    async def get_wallet_balance(self, coin: str = "USDT") -> float:
        resp = await self._request(
            "get_wallet_balance",
            accountType="UNIFIED",
        )
        if resp.get("retCode") != 0:
            logger.error("Failed to get wallet balance: %s", resp.get("retMsg"))
            return 0.0
        balance_list = resp["result"]["list"]
        if not balance_list:
            return 0.0
        for item in balance_list[0]["coin"]:
            if item["coin"] == coin:
                return float(item["walletBalance"])
        return 0.0

    async def get_available_balance(self, coin: str = "USDT") -> float:
        resp = await self._request(
            "get_wallet_balance",
            accountType="UNIFIED",
        )
        if resp.get("retCode") != 0:
            return 0.0
        balance_list = resp["result"]["list"]
        if not balance_list:
            return 0.0
        account = balance_list[0]
        total_available = self._as_float(account.get("totalAvailableBalance"), default=-1.0)
        if total_available >= 0:
            return total_available
        for item in account["coin"]:
            if item["coin"] == coin:
                available = self._as_float(item.get("availableToWithdraw"), default=-1.0)
                if available >= 0:
                    return available
                return self._as_float(item.get("walletBalance"))
        return 0.0

    async def set_leverage(self, symbol: str, leverage: int) -> None:
        symbol = self._normalize_symbol(symbol)
        try:
            await self._request(
                "set_leverage",
                category="linear",
                symbol=symbol,
                buyLeverage=str(leverage),
                sellLeverage=str(leverage),
            )
            logger.info("Leverage set to %dx for %s", leverage, symbol)
        except Exception as e:
            logger.warning("Failed to set leverage for %s: %s", symbol, e)

    async def get_positions(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        params: Dict[str, Any] = {"category": "linear", "settleCoin": "USDT"}
        if symbol:
            params["symbol"] = self._normalize_symbol(symbol)
        resp = await self._request("get_positions", **params)
        if resp.get("retCode") != 0:
            logger.error("Failed to get positions: %s", resp.get("retMsg"))
            return []
        return resp["result"]["list"]

    async def get_open_positions(self, symbol: Optional[str] = None) -> List[Dict[str, Any]]:
        positions = await self.get_positions(symbol)
        return [p for p in positions if float(p.get("size", 0)) > 0]

    async def place_limit_order(
        self,
        symbol: str,
        side: str,
        qty: float,
        price: float,
        reduce_only: bool = False,
        post_only: bool = True,
        time_in_force: str = "PostOnly",
    ) -> Optional[Dict[str, Any]]:
        symbol = self._normalize_symbol(symbol)
        qty_str = str(qty)
        price_str = str(price)
        resp = await self._request(
            "place_order",
            category="linear",
            symbol=symbol,
            side=side.capitalize(),
            orderType="Limit",
            qty=qty_str,
            price=price_str,
            timeInForce=time_in_force,
            reduceOnly=reduce_only,
            positionIdx=0,
        )
        if resp.get("retCode") != 0:
            logger.error("Order failed: %s — %s", symbol, resp.get("retMsg"))
            return None
        order = resp["result"]
        logger.info("Order placed: %s %s %s @ %s → ID: %s", side, qty, symbol, price, order.get("orderId"))
        return order

    async def place_market_order(
        self,
        symbol: str,
        side: str,
        qty: float,
        reduce_only: bool = False,
    ) -> Optional[Dict[str, Any]]:
        symbol = self._normalize_symbol(symbol)
        qty_str = str(qty)
        resp = await self._request(
            "place_order",
            category="linear",
            symbol=symbol,
            side=side.capitalize(),
            orderType="Market",
            qty=qty_str,
            reduceOnly=reduce_only,
            positionIdx=0,
        )
        if resp.get("retCode") != 0:
            logger.error("Market order failed: %s — %s", symbol, resp.get("retMsg"))
            return None
        order = resp["result"]
        logger.info("Market order placed: %s %s %s → ID: %s", side, qty, symbol, order.get("orderId"))
        return order

    async def set_stop_loss_and_take_profit(
        self,
        symbol: str,
        side: str,
        stop_loss: float,
        take_profit: float,
    ) -> None:
        symbol = self._normalize_symbol(symbol)
        resp = await self._request(
            "set_trading_stop",
            category="linear",
            symbol=symbol,
            tpslMode="Full",
            stopLoss=str(stop_loss),
            takeProfit=str(take_profit),
            slTriggerBy="MarkPrice",
            tpTriggerBy="MarkPrice",
            positionIdx=0,
        )
        if resp.get("retCode") != 0:
            logger.error("Failed to set SL/TP for %s: %s", symbol, resp.get("retMsg"))
        else:
            logger.info("SL/TP set for %s: SL=%.2f TP=%.2f", symbol, stop_loss, take_profit)

    async def cancel_all_orders(self, symbol: str) -> None:
        symbol = self._normalize_symbol(symbol)
        try:
            await self._request(
                "cancel_all_orders",
                category="linear",
                symbol=symbol,
            )
            logger.info("All orders cancelled for %s", symbol)
        except Exception as e:
            logger.warning("Failed to cancel orders for %s: %s", symbol, e)

    async def close_all_positions(self) -> None:
        positions = await self.get_open_positions()
        for pos in positions:
            symbol = pos["symbol"]
            size = float(pos["size"])
            side = pos["side"]
            close_side = "Sell" if side == "Buy" else "Buy"
            try:
                await self.place_market_order(
                    symbol=symbol,
                    side=close_side,
                    qty=abs(size),
                    reduce_only=True,
                )
                logger.warning("Closed position: %s %s %s", close_side, size, symbol)
            except Exception as e:
                logger.error("Failed to close position %s: %s", symbol, e)

    async def internal_transfer(
        self,
        amount: float,
        coin: str = "USDT",
        from_account_type: str = "UNIFIED",
        to_account_type: str = "UNIFIED",
    ) -> bool:
        trading_uid = self.config.get("vault", "trading_uid", default="")
        vault_uid = self.config.get("vault", "vault_uid", default="")
        if not trading_uid or not vault_uid:
            logger.error("Sub-account transfer UIDs not configured")
            return False

        import uuid
        try:
            resp = await self._request(
                "create_universal_transfer",
                transferId=str(uuid.uuid4()),
                coin=coin,
                amount=str(amount),
                fromAccountType=from_account_type,
                toAccountType=to_account_type,
                fromMemberId=int(trading_uid),
                toMemberId=int(vault_uid),
            )
            if resp.get("retCode") == 0:
                logger.info("Universal transfer: %.4f %s → Vault [OK]", amount, coin)
                return True
            else:
                logger.error("Sub-account transfer failed: %s", resp.get("retMsg"))
                return False
        except Exception as e:
            logger.error("Sub-account transfer exception: %s", e)
            return False

    async def get_executions(self, symbol: str, limit: int = 100) -> List[Dict[str, Any]]:
        symbol = self._normalize_symbol(symbol)
        try:
            resp = await self._request(
                "get_executions",
                category="linear",
                symbol=symbol,
                limit=limit,
            )
            if resp.get("retCode") == 0:
                return resp["result"]["list"]
            return []
        except Exception:
            return []

    async def get_recent_trades(self, symbol: str, limit: int = 100) -> List[Dict[str, Any]]:
        symbol = self._normalize_symbol(symbol)
        try:
            resp = await self._request(
                "get_public_trading_history",
                category="linear",
                symbol=symbol,
                limit=limit,
            )
            if resp.get("retCode") == 0:
                return resp["result"]["list"]
            return []
        except Exception:
            return []

    async def get_kline(
        self, symbol: str, interval: str, limit: int = 200
    ) -> List[Dict[str, Any]]:
        symbol = self._normalize_symbol(symbol)
        interval = self._normalize_interval(interval)
        resp = await self._request(
            "get_kline",
            category="linear",
            symbol=symbol,
            interval=interval,
            limit=limit,
        )
        if resp.get("retCode") == 0:
            return resp["result"]["list"]
        return []

    async def get_orderbook(self, symbol: str, limit: int = 50) -> Optional[Dict[str, Any]]:
        symbol = self._normalize_symbol(symbol)
        resp = await self._request(
            "get_orderbook",
            category="linear",
            symbol=symbol,
            limit=limit,
        )
        if resp.get("retCode") == 0:
            return resp["result"]
        return None

    async def get_spread(self, symbol: str) -> Optional[float]:
        ob = await self.get_orderbook(symbol, limit=1)
        if ob and ob.get("a") and ob.get("b"):
            best_ask = float(ob["a"][0][0])
            best_bid = float(ob["b"][0][0])
            return best_ask - best_bid
        return None

    async def get_mid_price(self, symbol: str) -> Optional[float]:
        ob = await self.get_orderbook(symbol, limit=1)
        if ob and ob.get("a") and ob.get("b"):
            best_ask = float(ob["a"][0][0])
            best_bid = float(ob["b"][0][0])
            return (best_ask + best_bid) / 2.0
        return None

    async def health_check(self) -> bool:
        try:
            await self._request("get_server_time")
            return True
        except Exception:
            return False
