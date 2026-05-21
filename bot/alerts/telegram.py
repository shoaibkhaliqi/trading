import logging
from typing import Optional

import httpx

logger = logging.getLogger(__name__)


class TelegramNotifier:
    def __init__(
        self,
        bot_token_env: str = "TELEGRAM_BOT_TOKEN",
        chat_id_env: str = "TELEGRAM_CHAT_ID",
        enabled: bool = False,
    ) -> None:
        import os
        self.bot_token = os.getenv(bot_token_env, "")
        self.chat_id = os.getenv(chat_id_env, "")
        self._enabled = bool(enabled and self.bot_token and self.chat_id)
        self._client = httpx.AsyncClient(timeout=10.0)

    async def send(self, message: str) -> bool:
        if not self._enabled:
            logger.debug("Telegram not configured — skipping message")
            return False
        try:
            url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
            payload = {"chat_id": self.chat_id, "text": message, "parse_mode": "HTML"}
            resp = await self._client.post(url, json=payload)
            if resp.status_code == 200:
                logger.info("Telegram alert sent")
                return True
            else:
                logger.warning("Telegram send failed: %s", resp.text)
                return False
        except Exception as e:
            logger.warning("Telegram exception: %s", e)
            return False

    async def send_entry(self, symbol: str, side: str, price: float, qty: float, reason: str) -> bool:
        msg = (
            f"<b>ENTRY: {symbol}</b>\n"
            f"Side: {side.upper()}\n"
            f"Price: {price:.2f}\n"
            f"Qty: {qty:.4f}\n"
            f"Reason: {reason}"
        )
        return await self.send(msg)

    async def send_exit(self, symbol: str, side: str, entry: float, exit_price: float, pnl: float, reason: str) -> bool:
        emoji = "🟢" if pnl >= 0 else "🔴"
        msg = (
            f"{emoji} <b>EXIT: {symbol}</b>\n"
            f"Side: {side.upper()}\n"
            f"Entry: {entry:.2f} → Exit: {exit_price:.2f}\n"
            f"PnL: {pnl:.2f} USDT\n"
            f"Reason: {reason}"
        )
        return await self.send(msg)

    async def send_vault_transfer(self, amount: float, trade_id: int) -> bool:
        msg = (
            f"🏦 <b>VAULT TRANSFER</b>\n"
            f"Amount: {amount:.2f} USDT\n"
            f"From: Trade #{trade_id}"
        )
        return await self.send(msg)

    async def send_drawdown_warning(self, dd_pct: float, limit_pct: float, dd_type: str) -> bool:
        msg = (
            f"⚠️ <b>DRAWDOWN WARNING</b>\n"
            f"Type: {dd_type}\n"
            f"Current: {dd_pct:.2f}%\n"
            f"Limit: {limit_pct:.1f}%"
        )
        return await self.send(msg)

    async def send_kill_switch(self, reason: str) -> bool:
        msg = (
            f"🚨 <b>KILL SWITCH ENGAGED</b>\n"
            f"Reason: {reason}\n"
            f"Action: All positions closed. Manual restart required."
        )
        return await self.send(msg)

    async def send_heartbeat_failure(self) -> bool:
        msg = "💀 <b>HEARTBEAT FAILURE</b>\nAPI not responding. Process will terminate."
        return await self.send(msg)

    async def close(self) -> None:
        await self._client.aclose()
