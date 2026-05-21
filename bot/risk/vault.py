import logging
from typing import Optional

from bot.config import Config
from bot.exchange.bybit_client import BybitClient
from bot.journal.database import TradeDatabase

logger = logging.getLogger(__name__)


class VaultManager:
    def __init__(self, config: Config, trading_exchange: BybitClient, vault_exchange: BybitClient, db: TradeDatabase) -> None:
        self.config = config
        self.trading_exchange = trading_exchange
        self.vault_exchange = vault_exchange
        self.db = db
        self.transfer_pct = config.vault_transfer_pct
        self._test_mode = config.is_test_mode
        self._vault_balance: float = 0.0

    async def sync_vault_balance(self) -> float:
        if not self.vault_exchange.api_key or not self.vault_exchange.api_secret:
            logger.info("Vault API keys not configured — skipping vault balance sync")
            self._vault_balance = 0.0
            return self._vault_balance
        try:
            self._vault_balance = await self.vault_exchange.get_wallet_balance()
        except Exception as e:
            logger.warning("Vault sync failed (no vault keys?): %s", e)
            self._vault_balance = 0.0
        logger.info("Vault balance synced: %.4f USDT", self._vault_balance)
        return self._vault_balance

    async def process_profit_split(self, trade_id: int, net_profit: float, symbol: str) -> bool:
        if net_profit <= 0:
            logger.debug("No profit to split for trade %d (profit=%.4f)", trade_id, net_profit)
            return False

        transfer_amount = net_profit * (self.transfer_pct / 100.0)
        if transfer_amount <= 0:
            logger.debug("Transfer amount too small: %.8f", transfer_amount)
            return False

        if self._test_mode:
            logger.warning("TEST MODE: Would transfer %.4f USDT to Vault (%.1f%% of %.4f profit)",
                           transfer_amount, self.transfer_pct, net_profit)
            self._vault_balance += transfer_amount
            return True

        success = await self.trading_exchange.internal_transfer(
            amount=transfer_amount,
            coin="USDT",
            from_account_type="UNIFIED",
            to_account_type="UNIFIED",
        )

        if success:
            self._vault_balance += transfer_amount
            await self.db.record_vault_transfer(
                trade_id=trade_id,
                amount=transfer_amount,
                source_balance_before=net_profit,
                vault_balance_after=self._vault_balance,
            )
            logger.info(
                "VAULT TRANSFER: %.4f USDT (%.1f%% of %.4f profit) transferred after trade %d",
                transfer_amount, self.transfer_pct, net_profit, trade_id,
            )
        else:
            logger.error("VAULT TRANSFER FAILED for trade %d (amount=%.4f)", trade_id, transfer_amount)

        return success

    @property
    def vault_balance(self) -> float:
        return self._vault_balance
