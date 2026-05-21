import asyncio
import json
import logging
import time
import uuid
from typing import Any, Dict, List, Optional

from bot.alerts.discord import DiscordNotifier
from bot.alerts.telegram import TelegramNotifier
from bot.config import Config
from bot.exchange.bybit_client import BybitClient
from bot.journal.database import TradeDatabase
from bot.journal.logger import DetailedTradeLogger
from bot.research.macro import MacroDataFetcher
from bot.research.scanner import AssetScanner
from bot.research.sentiment import SentimentAnalyzer
from bot.risk.drawdown_manager import DrawdownManager
from bot.risk.kelly import KellyCalculator
from bot.risk.position_sizing import PositionSizingEngine
from bot.risk.vault import VaultManager
from bot.strategy.asset_rotation import AssetRotationManager
from bot.strategy.layers import StrategyEngine, TradeSignal
from bot.utils.helpers import GracefulShutdown, utc_now

logger = logging.getLogger(__name__)


class TradingBot:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.shutdown = GracefulShutdown()

        self.trading_exchange = BybitClient(config, vault=False)
        self.vault_exchange = BybitClient(config, vault=True)
        self.db = TradeDatabase()
        self.trade_logger = DetailedTradeLogger()

        self.drawdown = DrawdownManager(config, self.db)
        self.kelly = KellyCalculator(fraction=config.kelly_fraction)
        self.position_sizing = PositionSizingEngine(config, self.trading_exchange)
        self.vault = VaultManager(config, self.trading_exchange, self.vault_exchange, self.db)

        self.strategy = StrategyEngine(config, self.trading_exchange)
        self.asset_rotation = AssetRotationManager(config, self.trading_exchange)
        self.scanner = AssetScanner(config, self.trading_exchange)
        self.macro = MacroDataFetcher()
        self.sentiment = SentimentAnalyzer()

        self.telegram = TelegramNotifier(
            bot_token_env=config.get("alerts", "telegram", "bot_token_env", default="TELEGRAM_BOT_TOKEN"),
            chat_id_env=config.get("alerts", "telegram", "chat_id_env", default="TELEGRAM_CHAT_ID"),
            enabled=bool(config.get("alerts", "telegram", "enabled", default=False)),
        )
        self.discord = DiscordNotifier(
            webhook_url_env=config.get("alerts", "discord", "webhook_url_env", default="DISCORD_WEBHOOK_URL"),
            enabled=bool(config.get("alerts", "discord", "enabled", default=False)),
        )

        self.trading_balance: float = 0.0
        self.open_trades: Dict[int, Dict[str, Any]] = {}
        self._pending_orders: Dict[str, Dict[str, Any]] = {}
        self._heartbeat_last: float = 0.0
        self._running = False
        self._kill_switched = False
        self._gold_symbol = config.default_asset
        self._current_asset = self._gold_symbol

        self._alert_on: List[str] = config.get("alerts", "notify_on", default=["ENTRY", "EXIT", "PROFIT_TRANSFER", "DRAWDOWN_WARNING", "KILL_SWITCH", "HEARTBEAT_FAILURE"])
        self._test_mode = config.is_test_mode

    def _safe_float(self, value: Any, default: float = 0.0) -> float:
        try:
            if value in (None, ""):
                return default
            return float(value)
        except (TypeError, ValueError):
            return default

    def _calculate_leg_pnl(self, side: str, entry_price: float, exit_price: float, quantity: float) -> float:
        if side.lower() == "buy":
            return (exit_price - entry_price) * quantity
        return (entry_price - exit_price) * quantity

    def _build_open_trade_state(
        self,
        trade_id: int,
        order_id: str,
        symbol: str,
        side: str,
        entry_price: float,
        stop_loss: float,
        take_profit_1: float,
        take_profit_2: Optional[float],
        quantity: float,
        entry_time: str,
        reasoning: Any,
        *,
        is_test: int = 0,
        scaled_out: bool = False,
        realized_pnl: float = 0.0,
    ) -> Dict[str, Any]:
        return {
            "trade_id": trade_id,
            "order_id": order_id,
            "symbol": symbol,
            "side": side,
            "entry_price": entry_price,
            "stop_loss": stop_loss,
            "take_profit_1": take_profit_1,
            "take_profit_2": take_profit_2,
            "quantity": quantity,
            "original_quantity": quantity,
            "remaining_quantity": quantity,
            "entry_time": entry_time,
            "reasoning": reasoning,
            "status": "OPEN",
            "is_test": is_test,
            "scaled_out": scaled_out,
            "realized_pnl": realized_pnl,
        }

    def _exchange_take_profit(self, take_profit_1: float, take_profit_2: Optional[float]) -> float:
        if take_profit_2 is not None and self.strategy.scale_out_pct > 0:
            return take_profit_2
        return take_profit_1

    def _extract_fill_details(
        self,
        position: Dict[str, Any],
        fallback_entry: float,
        fallback_qty: float,
    ) -> tuple[float, float]:
        entry_price = self._safe_float(
            position.get("avgPrice", position.get("entryPrice", fallback_entry)),
            fallback_entry,
        )
        quantity = self._safe_float(position.get("size"), fallback_qty)
        return entry_price, quantity

    async def _restore_open_trades(self, open_positions: List[Dict[str, Any]]) -> None:
        db_open_trades = await self.db.get_open_trades()
        live_positions = {
            pos["symbol"]: pos
            for pos in open_positions
            if self._safe_float(pos.get("size")) > 0
        }

        for record in db_open_trades:
            symbol = record["symbol"]
            is_test = int(record.get("is_test", 0))
            live_pos = live_positions.get(symbol)

            if not is_test and live_pos is None:
                logger.warning(
                    "Open DB trade %d for %s has no matching live position; leaving it untracked until reconciled",
                    record["id"], symbol,
                )
                continue

            original_quantity = self._safe_float(record.get("quantity"))
            remaining_quantity = original_quantity if is_test else self._safe_float(live_pos.get("size"), original_quantity)
            scaled_out = remaining_quantity < original_quantity
            state = self._build_open_trade_state(
                trade_id=int(record["id"]),
                order_id="",
                symbol=symbol,
                side=record["side"],
                entry_price=self._safe_float(record.get("entry_price")),
                stop_loss=self._safe_float(record.get("stop_loss")),
                take_profit_1=self._safe_float(record.get("take_profit_1")),
                take_profit_2=self._safe_float(record.get("take_profit_2"), None) if record.get("take_profit_2") is not None else None,
                quantity=original_quantity,
                entry_time=str(record.get("entry_time", utc_now().isoformat())),
                reasoning=record.get("reasoning", {}),
                is_test=is_test,
                scaled_out=scaled_out,
            )
            state["remaining_quantity"] = remaining_quantity
            self.open_trades[int(record["id"])] = state

        tracked_symbols = {trade["symbol"] for trade in self.open_trades.values() if not trade.get("is_test")}
        for symbol in sorted(set(live_positions) - tracked_symbols):
            logger.error(
                "Untracked live position detected for %s. Reconcile it before running the bot live.",
                symbol,
            )

    async def initialize(self) -> None:
        logger.info("=" * 60)
        logger.info("TRADING BOT INITIALIZING")
        logger.info("=" * 60)

        await self.db.initialize()
        await self.macro.initialize()
        await self.sentiment.initialize()

        watchlist = self.config.get("assets", "watchlist", default=[self._gold_symbol])
        await self.trading_exchange.load_instruments(watchlist)

        self.trading_balance = await self.trading_exchange.get_wallet_balance()
        logger.info("Trading account balance: %.4f USDT", self.trading_balance)

        await self.vault.sync_vault_balance()

        await self.drawdown.initialize(self.trading_balance)

        open_positions = await self.trading_exchange.get_open_positions()
        await self._restore_open_trades(open_positions)
        for pos in open_positions:
            logger.info("Found open position: %s %s %s", pos["side"], pos["size"], pos["symbol"])

        await self.db.record_equity_snapshot(
            trading_balance=self.trading_balance,
            vault_balance=self.vault.vault_balance,
            daily_dd=self.drawdown.daily_drawdown_pct,
            total_dd=self.drawdown.total_drawdown_pct,
            open_positions=len(self.open_trades),
        )

        if self._test_mode:
            logger.info("Test mode enabled — skipping leverage changes")
        else:
            await self._set_leverages(watchlist)

        self.shutdown.install()
        self._running = True
        logger.info("Bot initialized. Gold-only mode: %s", self.config.gold_only_mode)
        await self._alert(f"Bot started — Gold-only mode: {self.config.gold_only_mode}")

    async def _set_leverages(self, symbols: List[str]) -> None:
        for sym in symbols:
            lev = self.position_sizing._get_leverage(sym)
            await self.trading_exchange.set_leverage(sym, lev)
            await asyncio.sleep(0.1)

    async def run(self) -> None:
        if self._test_mode:
            logger.warning("=" * 60)
            logger.warning("TEST MODE ACTIVE — dry run, no real orders or transfers")
            logger.warning("=" * 60)
        try:
            await self.initialize()
            while self._running and not self.shutdown.triggered:
                try:
                    await self._heartbeat()
                    await self._main_cycle()
                except asyncio.CancelledError:
                    break
                except Exception as e:
                    logger.error("Cycle error: %s", e, exc_info=True)
                await asyncio.sleep(60)
        except Exception as e:
            logger.critical("Fatal error: %s", e, exc_info=True)
        finally:
            await self.shutdown_bot()

    async def _main_cycle(self) -> None:
        if self._kill_switched:
            logger.warning("Kill switch active — bot halted")
            return

        if await self.drawdown.in_cooldown():
            logger.info("Daily drawdown cooldown active — skipping cycle")
            return

        if await self.drawdown.is_kill_switched():
            logger.warning("Total drawdown kill switch active — skipping cycle")
            return

        self.trading_balance = await self.trading_exchange.get_wallet_balance()
        await self.drawdown.update(self.trading_balance)

        if await self.drawdown.check_total_limit():
            await self._trigger_kill_switch("Total drawdown limit exceeded")
            return

        if await self.drawdown.check_daily_limit():
            await self._alert_drawdown("DAILY", self.drawdown.daily_drawdown_pct, self.config.daily_drawdown_limit)
            active_symbols = set(t["symbol"] for t in self.open_trades.values())
            active_symbols.update(p["symbol"] for p in self._pending_orders.values())
            for symbol in active_symbols:
                await self.trading_exchange.cancel_all_orders(symbol)
            await self.trading_exchange.close_all_positions()
            return

        await self._check_open_positions()

        gold_has_setup = await self._scan_gold()
        if gold_has_setup:
            signal = await self.strategy.analyze(self._gold_symbol)
            if signal:
                await self._execute_signal(signal)
                return
            else:
                logger.debug("Gold scanned but no valid setup found")
                self.asset_rotation.record_gold_check()
        else:
            logger.info("Gold volatility too low for setup")

        if self.config.gold_only_mode:
            gold_timeout = self.config.gold_only_timeout_hours * 3600
            if self.asset_rotation._gold_last_setup:
                elapsed = time.time() - self.asset_rotation._gold_last_setup
                if elapsed < gold_timeout:
                    logger.debug("Gold-only mode: %.1fh remaining before rotation check", (gold_timeout - elapsed) / 3600)
                    return
            else:
                return

            gold_vol_check = await self.asset_rotation.gold_volatility_check()
            if gold_vol_check:
                logger.info("Gold volatility recovered — staying on %s", self._gold_symbol)
                return

        await self._scan_and_rotate()

    async def _scan_gold(self) -> bool:
        try:
            klines = await self.trading_exchange.get_kline(self._gold_symbol, "1h", limit=40)
            if len(klines) < 20:
                logger.warning("Gold scan skipped: insufficient 1h kline data for %s", self._gold_symbol)
                return False
            highs = [float(k[2]) for k in klines]
            lows = [float(k[3]) for k in klines]
            closes = [float(k[4]) for k in klines]
            from bot.strategy.indicators import TechnicalIndicators as TI
            atr_vals = TI.atr(highs, lows, closes, 14)
            if len(atr_vals) < 2:
                return False
            current_atr = atr_vals[-1]
            atr_sma = TI.atr_sma(atr_vals, 20)
            if atr_sma <= 0:
                return False
            ratio = current_atr / atr_sma
            min_ratio = self.config.get("strategy", "asset_rotation", "min_atr_ratio", default=1.0)
            logger.debug("Gold ATR ratio: %.3f (threshold: %.1f)", ratio, min_ratio)
            return ratio >= min_ratio
        except Exception as e:
            logger.warning("Gold scan error: %s", e)
            return False

    async def _scan_and_rotate(self) -> None:
        logger.info("Scanning for alternative assets...")
        tradable = await self.scanner.get_tradable_assets()
        if not tradable:
            logger.info("No tradable assets found — staying in cash (USDT)")
            return

        macro_data = await self.macro.fetch_gold_fundamentals()
        sentiment_data = await self.sentiment.fetch_rss_sentiment()

        best = await self.asset_rotation.find_best_alternative(tradable)
        if best is None:
            logger.info("No alternative asset scores >= %d — staying in cash (USDT)",
                        self.config.get("strategy", "asset_rotation", "min_trend_score", default=70))
            return

        self._current_asset = best.symbol
        signal = await self.strategy.analyze(best.symbol)
        if signal:
            signal.reasoning["rotation_from_gold"] = True
            signal.reasoning["macro_context"] = macro_data
            signal.reasoning["sentiment"] = sentiment_data
            await self._execute_signal(signal)
        else:
            logger.info("No valid signal for rotated asset %s", best.symbol)

    async def _execute_signal(self, signal: TradeSignal) -> None:
        logger.info("=" * 60)
        logger.info("EXECUTING SIGNAL: %s", signal)
        logger.info("=" * 60)

        if any(trade["symbol"] == signal.symbol for trade in self.open_trades.values()):
            logger.warning("Existing tracked trade on %s — skipping duplicate signal", signal.symbol)
            return

        if any(order["symbol"] == signal.symbol for order in self._pending_orders.values()):
            logger.warning("Existing pending order on %s — skipping duplicate signal", signal.symbol)
            return

        live_positions = await self.trading_exchange.get_open_positions(signal.symbol)
        if any(self._safe_float(pos.get("size")) > 0 for pos in live_positions if pos.get("symbol") == signal.symbol):
            logger.warning("Live position already exists on %s — skipping duplicate signal", signal.symbol)
            return

        self.trade_logger.log_entry(signal)

        entry_price = signal.entry_price
        ob = await self.trading_exchange.get_orderbook(signal.symbol, limit=5)
        if ob and ob.get("a") and ob.get("b"):
            best_ask = float(ob["a"][0][0])
            best_bid = float(ob["b"][0][0])
            if signal.side.lower() == "buy":
                entry_price = min(entry_price, best_ask)
            else:
                entry_price = max(entry_price, best_bid)

        sizing_result = await self.position_sizing.calculate_lot(
            symbol=signal.symbol,
            entry_price=entry_price,
            stop_loss=signal.stop_loss,
            side=signal.side,
            balance=self.trading_balance,
        )

        if not sizing_result.valid:
            logger.warning("Position sizing rejected: %s", sizing_result.reason)
            return

        lot = sizing_result.lot_size
        logger.info("Lot size calculated: %.6f (risk=%.2f%%)", lot, sizing_result.risk_pct)

        if self._test_mode:
            logger.warning("TEST MODE: Recording hypothetical %s %s %s @ %.2f SL=%.2f TP=%.2f",
                           signal.side, lot, signal.symbol, entry_price,
                           signal.stop_loss, signal.take_profit_1)
            lev = self.position_sizing._get_leverage(signal.symbol)
            order_id = f"test_{uuid.uuid4().hex[:8]}"
            trade_record = {
                "symbol": signal.symbol,
                "side": signal.side,
                "entry_price": entry_price,
                "stop_loss": signal.stop_loss,
                "take_profit_1": signal.take_profit_1,
                "take_profit_2": signal.take_profit_2,
                "quantity": lot,
                "leverage": lev,
                "risk_pct": sizing_result.risk_pct,
                "rr_ratio": signal.effective_risk_reward,
                "confidence": signal.confidence,
                "reasoning": signal.reasoning,
                "is_test": 1,
            }
            trade_id = await self.db.record_trade(trade_record)
            self.open_trades[trade_id] = self._build_open_trade_state(
                trade_id=trade_id,
                order_id=order_id,
                symbol=signal.symbol,
                side=signal.side,
                entry_price=entry_price,
                stop_loss=signal.stop_loss,
                take_profit_1=signal.take_profit_1,
                take_profit_2=signal.take_profit_2,
                quantity=lot,
                entry_time=utc_now().isoformat(),
                reasoning=signal.reasoning,
                is_test=1,
            )
            self.trade_logger.log_decision({
                "type": "TEST_ENTRY",
                "trade_id": trade_id,
                "symbol": signal.symbol,
                "side": signal.side,
                "entry": entry_price,
                "sl": signal.stop_loss,
                "tp1": signal.take_profit_1,
                "tp2": signal.take_profit_2,
                "lot": lot,
                "risk_pct": sizing_result.risk_pct,
                "rr": signal.effective_risk_reward,
                "confidence": signal.confidence,
                "reasoning": signal.reasoning,
            })
            return

        lev = self.position_sizing._get_leverage(signal.symbol)
        order = await self.trading_exchange.place_limit_order(
            symbol=signal.symbol,
            side=signal.side,
            qty=lot,
            price=entry_price,
            post_only=True,
        )

        if not order:
            logger.error("Order placement failed — aborting trade")
            return

        order_id = order.get("orderId", "")

        positions = await self.trading_exchange.get_open_positions(signal.symbol)
        position = next(
            (
                p for p in positions
                if p.get("symbol") == signal.symbol and self._safe_float(p.get("size")) > 0
            ),
            None,
        )
        if position is None:
            logger.warning("Limit order %s not yet filled — will track in next cycle", order_id)
            self._pending_orders[order_id] = {
                "order_id": order_id,
                "symbol": signal.symbol,
                "side": signal.side,
                "entry_price": entry_price,
                "stop_loss": signal.stop_loss,
                "take_profit_1": signal.take_profit_1,
                "take_profit_2": signal.take_profit_2,
                "quantity": lot,
                "original_quantity": lot,
                "remaining_quantity": lot,
                "leverage": lev,
                "entry_time": utc_now().isoformat(),
                "reasoning": signal.reasoning,
                "risk_pct": sizing_result.risk_pct,
                "rr_ratio": signal.effective_risk_reward,
                "confidence": signal.confidence,
                "scaled_out": False,
                "realized_pnl": 0.0,
            }
            return

        await self.trading_exchange.cancel_all_orders(signal.symbol)
        actual_entry_price, actual_quantity = self._extract_fill_details(position, entry_price, lot)

        trade_record = {
            "symbol": signal.symbol,
            "side": signal.side,
            "entry_price": actual_entry_price,
            "stop_loss": signal.stop_loss,
            "take_profit_1": signal.take_profit_1,
            "take_profit_2": signal.take_profit_2,
            "quantity": actual_quantity,
            "leverage": lev,
            "risk_pct": sizing_result.risk_pct,
            "rr_ratio": signal.effective_risk_reward,
            "confidence": signal.confidence,
            "reasoning": signal.reasoning,
        }
        trade_id = await self.db.record_trade(trade_record)

        await self.trading_exchange.set_stop_loss_and_take_profit(
            symbol=signal.symbol,
            side=signal.side,
            stop_loss=signal.stop_loss,
            take_profit=self._exchange_take_profit(signal.take_profit_1, signal.take_profit_2),
        )

        self.open_trades[trade_id] = self._build_open_trade_state(
            trade_id=trade_id,
            order_id=order_id,
            symbol=signal.symbol,
            side=signal.side,
            entry_price=actual_entry_price,
            stop_loss=signal.stop_loss,
            take_profit_1=signal.take_profit_1,
            take_profit_2=signal.take_profit_2,
            quantity=actual_quantity,
            entry_time=utc_now().isoformat(),
            reasoning=signal.reasoning,
        )

        await self.db.record_equity_snapshot(
            trading_balance=self.trading_balance,
            vault_balance=self.vault.vault_balance,
            daily_dd=self.drawdown.daily_drawdown_pct,
            total_dd=self.drawdown.total_drawdown_pct,
            open_positions=len(self.open_trades),
        )

        await self._alert_entry(signal, lot, sizing_result.risk_pct)
        logger.info("Trade %d executed: %s %s %s @ %.2f SL=%.2f TP=%.2f",
                    trade_id, signal.side, actual_quantity, signal.symbol, actual_entry_price,
                    signal.stop_loss, signal.take_profit_1)

    async def _check_open_positions(self) -> None:
        for order_id, pending in list(self._pending_orders.items()):
            try:
                positions = await self.trading_exchange.get_open_positions(pending["symbol"])
                position = next(
                    (
                        p for p in positions
                        if p.get("symbol") == pending["symbol"] and self._safe_float(p.get("size")) > 0
                    ),
                    None,
                )
                if position is not None:
                    await self.trading_exchange.cancel_all_orders(pending["symbol"])
                    actual_entry_price, actual_quantity = self._extract_fill_details(
                        position,
                        pending["entry_price"],
                        pending["quantity"],
                    )
                    trade_record = {
                        "symbol": pending["symbol"],
                        "side": pending["side"],
                        "entry_price": actual_entry_price,
                        "stop_loss": pending["stop_loss"],
                        "take_profit_1": pending["take_profit_1"],
                        "take_profit_2": pending["take_profit_2"],
                        "quantity": actual_quantity,
                        "leverage": pending.get("leverage", 10),
                        "risk_pct": pending.get("risk_pct", 0),
                        "rr_ratio": pending.get("rr_ratio", 0),
                        "confidence": pending.get("confidence", 0),
                        "reasoning": pending.get("reasoning", {}),
                    }
                    trade_id = await self.db.record_trade(trade_record)
                    await self.trading_exchange.set_stop_loss_and_take_profit(
                        symbol=pending["symbol"],
                        side=pending["side"],
                        stop_loss=pending["stop_loss"],
                        take_profit=self._exchange_take_profit(
                            pending["take_profit_1"],
                            pending.get("take_profit_2"),
                        ),
                    )
                    state = self._build_open_trade_state(
                        trade_id=trade_id,
                        order_id=order_id,
                        symbol=pending["symbol"],
                        side=pending["side"],
                        entry_price=actual_entry_price,
                        stop_loss=pending["stop_loss"],
                        take_profit_1=pending["take_profit_1"],
                        take_profit_2=pending["take_profit_2"],
                        quantity=actual_quantity,
                        entry_time=pending["entry_time"],
                        reasoning=pending.get("reasoning", {}),
                    )
                    state["realized_pnl"] = pending.get("realized_pnl", 0.0)
                    state["scaled_out"] = pending.get("scaled_out", False)
                    self.open_trades[trade_id] = state
                    self._pending_orders.pop(order_id, None)
                    logger.info("Pending order %s filled — trade %d recorded", order_id, trade_id)
            except Exception as e:
                logger.error("Error checking pending order %s: %s", order_id, e)

        for trade_id, trade in list(self.open_trades.items()):
            try:
                if trade.get("is_test"):
                    current_price = await self.trading_exchange.get_mid_price(trade["symbol"])
                    if current_price is None:
                        continue
                    side = trade["side"]
                    entry = trade["entry_price"]
                    sl = trade["stop_loss"]
                    tp1 = trade["take_profit_1"]
                    tp2 = trade.get("take_profit_2")
                    trade["last_seen_price"] = current_price

                    if side.lower() == "buy":
                        hit_sl = current_price <= sl
                        hit_tp1 = current_price >= tp1
                        hit_tp2 = tp2 and current_price >= tp2
                    else:
                        hit_sl = current_price >= sl
                        hit_tp1 = current_price <= tp1
                        hit_tp2 = tp2 and current_price <= tp2

                    if hit_tp1 and tp2 and not trade.get("scaled_out"):
                        await self._scale_out_test_trade(trade_id, trade, tp1)
                        continue

                    if hit_sl:
                        loss = self._calculate_leg_pnl(side, entry, sl, trade.get("remaining_quantity", trade["quantity"]))
                        logger.info("TEST: Trade %d SL hit @ %.2f (loss=%.2f)", trade_id, current_price, loss)
                        await self._close_trade(trade_id, sl, "STOP_LOSS_HIT", -loss)
                    elif hit_tp2:
                        logger.info("TEST: Trade %d TP2 hit @ %.2f", trade_id, current_price)
                        tp2_profit = self._calculate_leg_pnl(side, entry, tp2, trade.get("remaining_quantity", trade["quantity"]))
                        await self._close_trade(trade_id, tp2, "TAKE_PROFIT_2_HIT", tp2_profit)
                    elif hit_tp1:
                        logger.info("TEST: Trade %d TP1 hit @ %.2f", trade_id, current_price)
                        tp1_profit = self._calculate_leg_pnl(side, entry, tp1, trade.get("remaining_quantity", trade["quantity"]))
                        await self._close_trade(trade_id, tp1, "TAKE_PROFIT_1_HIT", tp1_profit)
                    continue

                positions = await self.trading_exchange.get_open_positions(trade["symbol"])
                pos = next((p for p in positions if p["symbol"] == trade["symbol"]), None)

                if pos is None or float(pos.get("size", 0)) == 0:
                    await self._handle_position_closed(trade_id, trade)
                    continue

                current_price = float(pos.get("markPrice", 0))
                if current_price == 0:
                    continue

                trade["last_seen_price"] = current_price
                entry = trade["entry_price"]
                side = trade["side"]
                if side.lower() == "buy":
                    unrealized_pnl = (current_price - entry) * trade["quantity"]
                else:
                    unrealized_pnl = (entry - current_price) * trade["quantity"]

                tp1 = trade.get("take_profit_1")
                tp2 = trade.get("take_profit_2")
                if tp1 and tp2 and not trade.get("scaled_out"):
                    scale_out_hit = (side.lower() == "buy" and current_price >= tp1) or (
                        side.lower() == "sell" and current_price <= tp1
                    )
                    if scale_out_hit:
                        await self._scale_out_live_trade(trade_id, trade, current_price)
                        continue

                if tp2:
                    if side.lower() == "buy" and current_price >= tp2:
                        logger.info("Trailing target reached for trade %d", trade_id)
                        await self._close_trade(trade_id, current_price, "TRAILING_TP_HIT")
                    elif side.lower() == "sell" and current_price <= tp2:
                        logger.info("Trailing target reached for trade %d", trade_id)
                        await self._close_trade(trade_id, current_price, "TRAILING_TP_HIT")

            except Exception as e:
                logger.error("Error checking position %d: %s", trade_id, e)

    async def _scale_out_test_trade(self, trade_id: int, trade: Dict[str, Any], exit_price: float) -> None:
        close_qty = trade["original_quantity"] * self.strategy.scale_out_pct
        close_qty = min(close_qty, trade.get("remaining_quantity", trade["quantity"]))
        if close_qty <= 0:
            trade["scaled_out"] = True
            return

        realized = self._calculate_leg_pnl(
            trade["side"],
            trade["entry_price"],
            exit_price,
            close_qty,
        )
        trade["realized_pnl"] = trade.get("realized_pnl", 0.0) + realized
        trade["remaining_quantity"] = max(0.0, trade.get("remaining_quantity", trade["quantity"]) - close_qty)
        trade["scaled_out"] = True
        logger.info(
            "TEST: Trade %d scaled out %.6f @ %.2f (realized=%.2f, remaining=%.6f)",
            trade_id,
            close_qty,
            exit_price,
            realized,
            trade["remaining_quantity"],
        )

    async def _scale_out_live_trade(self, trade_id: int, trade: Dict[str, Any], exit_price: float) -> None:
        symbol = trade["symbol"]
        remaining_qty = trade.get("remaining_quantity", trade["quantity"])
        desired_close_qty = min(trade["original_quantity"] * self.strategy.scale_out_pct, remaining_qty)
        step_size = self.trading_exchange.get_step_size(symbol)
        min_lot = self.trading_exchange.get_min_lot(symbol)
        close_qty = round((desired_close_qty // step_size) * step_size, 12)
        remaining_after = remaining_qty - close_qty

        if close_qty < min_lot or remaining_after < min_lot:
            trade["scaled_out"] = True
            logger.warning(
                "Scale-out skipped for trade %d on %s because the remaining size would violate lot constraints",
                trade_id,
                symbol,
            )
            return

        order = await self.trading_exchange.place_market_order(
            symbol=symbol,
            side="sell" if trade["side"].lower() == "buy" else "buy",
            qty=close_qty,
            reduce_only=True,
        )
        if not order:
            logger.error("Scale-out order failed for trade %d on %s", trade_id, symbol)
            return

        realized = self._calculate_leg_pnl(
            trade["side"],
            trade["entry_price"],
            exit_price,
            close_qty,
        )
        trade["realized_pnl"] = trade.get("realized_pnl", 0.0) + realized
        trade["remaining_quantity"] = remaining_after
        trade["scaled_out"] = True
        logger.info(
            "Scaled out trade %d on %s: closed %.6f @ %.2f (realized=%.2f, remaining=%.6f)",
            trade_id,
            symbol,
            close_qty,
            exit_price,
            realized,
            remaining_after,
        )

    async def _handle_position_closed(self, trade_id: int, trade: Dict[str, Any]) -> None:
        try:
            executions = await self.trading_exchange.get_executions(trade["symbol"], limit=50)
            exit_side = "sell" if trade["side"].lower() == "buy" else "buy"
            related = [
                e for e in executions
                if e.get("side", "").lower() == exit_side
            ]
            if related:
                last = related[0]
                exit_price = self._safe_float(last.get("execPrice"), trade["entry_price"])
            else:
                exit_price = self._safe_float(trade.get("last_seen_price"), trade["entry_price"])
            pnl = self._calculate_leg_pnl(
                trade["side"],
                trade["entry_price"],
                exit_price,
                trade.get("remaining_quantity", trade["quantity"]),
            )

            await self._close_trade(trade_id, exit_price, "EXTERNAL_CLOSE", pnl)
        except Exception as e:
            logger.error("Error handling closed position %d: %s", trade_id, e)
            await self._close_trade(trade_id, trade["entry_price"], "UNKNOWN_CLOSE", 0.0)

    async def _close_trade(self, trade_id: int, exit_price: float, reason: str, pnl: float = 0.0) -> None:
        trade = self.open_trades.get(trade_id)
        if not trade:
            return

        gross_pnl = trade.get("realized_pnl", 0.0) + pnl
        fees = abs(gross_pnl) * 0.001
        net_pnl = gross_pnl - fees

        await self.db.close_trade(trade_id, exit_price, reason, gross_pnl, fees, net_pnl)
        self.trade_logger.log_exit(trade_id, exit_price, net_pnl, reason)

        await self._alert_exit(trade, exit_price, net_pnl, reason)

        is_test = trade.get("is_test", 0)
        if net_pnl > 0 and not is_test:
            await self.vault.process_profit_split(trade_id, net_pnl, trade["symbol"])

        trade["status"] = "CLOSED"
        self.open_trades.pop(trade_id, None)

        if is_test:
            if net_pnl > 0:
                transfer_amount = net_pnl * (self.config.vault_transfer_pct / 100.0)
                self.trading_balance += net_pnl - transfer_amount
                self.vault._vault_balance += transfer_amount
            else:
                self.trading_balance += net_pnl
        else:
            self.trading_balance = await self.trading_exchange.get_wallet_balance()
        await self.drawdown.update(self.trading_balance)

        await self.db.record_equity_snapshot(
            trading_balance=self.trading_balance,
            vault_balance=self.vault.vault_balance,
            daily_dd=self.drawdown.daily_drawdown_pct,
            total_dd=self.drawdown.total_drawdown_pct,
            open_positions=len(self.open_trades),
        )

        logger.info("Trade %d closed: exit=%.2f pnl=%.2f reason=%s", trade_id, exit_price, net_pnl, reason)

    async def _trigger_kill_switch(self, reason: str) -> None:
        self._kill_switched = True
        logger.critical("KILL SWITCH: %s", reason)
        self.trade_logger.log_kill_switch(reason)

        await self.trading_exchange.close_all_positions()
        await self.db.record_drawdown_event(
            event_type="TOTAL_DRAWDOWN",
            drawdown_pct=self.drawdown.total_drawdown_pct,
            limit_pct=self.config.total_drawdown_limit,
            action_taken="All positions closed. Manual restart required.",
        )

        await self._alert_kill_switch(reason)
        self._running = False

    async def _heartbeat(self) -> None:
        now = time.time()
        if now - self._heartbeat_last < 30:
            return
        self._heartbeat_last = now

        try:
            healthy = await asyncio.wait_for(
                self.trading_exchange.health_check(), timeout=10.0
            )
            if not healthy:
                raise TimeoutError("API health check failed")
            logger.debug("Heartbeat OK")
        except (asyncio.TimeoutError, Exception) as e:
            logger.critical("HEARTBEAT FAILURE: %s", e)
            await self._alert_heartbeat_failure()
            if self.config.get("general", "process_kill_on_api_timeout", default=True):
                self._running = False

    async def _alert(self, message: str) -> None:
        await self.telegram.send(message)
        await self.discord.send(message)

    async def _alert_entry(self, signal: TradeSignal, qty: float, risk_pct: float) -> None:
        reason_str = json.dumps(signal.reasoning.get("why_this_direction", ""), default=str)
        if "ENTRY" in self._alert_on:
            await self.telegram.send_entry(signal.symbol, signal.side, signal.entry_price, qty, reason_str)
            await self.discord.send_entry(signal.symbol, signal.side, signal.entry_price, qty, reason_str)

    async def _alert_exit(self, trade: Dict[str, Any], exit_price: float, pnl: float, reason: str) -> None:
        if "EXIT" in self._alert_on:
            await self.telegram.send_exit(
                trade["symbol"], trade["side"], trade["entry_price"], exit_price, pnl, reason,
            )
            await self.discord.send_exit(
                trade["symbol"], trade["side"], trade["entry_price"], exit_price, pnl, reason,
            )

    async def _alert_drawdown(self, dd_type: str, dd_pct: float, limit: float) -> None:
        if "DRAWDOWN_WARNING" in self._alert_on:
            await self.telegram.send_drawdown_warning(dd_pct, limit, dd_type)
            await self.discord.send_drawdown_warning(dd_pct, limit, dd_type)

    async def _alert_kill_switch(self, reason: str) -> None:
        if "KILL_SWITCH" in self._alert_on:
            await self.telegram.send_kill_switch(reason)
            await self.discord.send_kill_switch(reason)

    async def _alert_heartbeat_failure(self) -> None:
        if "HEARTBEAT_FAILURE" in self._alert_on:
            await self.telegram.send_heartbeat_failure()
            await self.discord.send_heartbeat_failure()

    async def shutdown_bot(self) -> None:
        logger.info("Shutting down bot...")
        self._running = False

        for order_id in list(self._pending_orders.keys()):
            pending = self._pending_orders[order_id]
            try:
                await self.trading_exchange.cancel_all_orders(pending["symbol"])
            except Exception as e:
                logger.error("Shutdown cancel error for order %s: %s", order_id, e)
            self._pending_orders.pop(order_id, None)

        if self.open_trades:
            if self._test_mode:
                for trade_id in list(self.open_trades.keys()):
                    trade = self.open_trades[trade_id]
                    try:
                        current_price = await self.trading_exchange.get_mid_price(trade["symbol"])
                        exit_price = current_price or trade["entry_price"]
                        pnl = self._calculate_leg_pnl(
                            trade["side"],
                            trade["entry_price"],
                            exit_price,
                            trade.get("remaining_quantity", trade["quantity"]),
                        )
                        await self._close_trade(trade_id, exit_price, "SHUTDOWN", pnl)
                    except Exception as e:
                        logger.error("Shutdown close error for trade %d: %s", trade_id, e)
            else:
                try:
                    await self.trading_exchange.close_all_positions()
                    await asyncio.sleep(1.0)
                except Exception as e:
                    logger.error("Shutdown position-close error: %s", e)

                live_positions = {
                    pos["symbol"]: pos
                    for pos in await self.trading_exchange.get_open_positions()
                    if self._safe_float(pos.get("size")) > 0
                }
                for trade_id in list(self.open_trades.keys()):
                    trade = self.open_trades[trade_id]
                    if trade["symbol"] in live_positions:
                        logger.error(
                            "Trade %d on %s is still open after shutdown close attempt; leaving DB status OPEN",
                            trade_id,
                            trade["symbol"],
                        )
                        continue
                    try:
                        await self._handle_position_closed(trade_id, trade)
                    except Exception as e:
                        logger.error("Shutdown reconciliation error for trade %d: %s", trade_id, e)

        await self.db.record_equity_snapshot(
            trading_balance=self.trading_balance,
            vault_balance=self.vault.vault_balance,
            daily_dd=self.drawdown.daily_drawdown_pct,
            total_dd=self.drawdown.total_drawdown_pct,
            open_positions=0,
        )

        await self.macro.close()
        await self.telegram.close()
        await self.discord.close()
        await self.db.close()
        logger.info("Bot shutdown complete")
