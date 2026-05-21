import logging
from typing import Optional

import httpx

logger = logging.getLogger(__name__)


class DiscordNotifier:
    def __init__(self, webhook_url_env: str = "DISCORD_WEBHOOK_URL", enabled: bool = False) -> None:
        import os
        self.webhook_url = os.getenv(webhook_url_env, "")
        self._enabled = bool(enabled and self.webhook_url)
        self._client = httpx.AsyncClient(timeout=10.0)

    async def send(self, message: str) -> bool:
        if not self._enabled:
            logger.debug("Discord not configured — skipping message")
            return False
        try:
            payload = {"content": message}
            resp = await self._client.post(self.webhook_url, json=payload)
            if resp.status_code in (200, 204):
                logger.info("Discord alert sent")
                return True
            else:
                logger.warning("Discord send failed: %s", resp.text)
                return False
        except Exception as e:
            logger.warning("Discord exception: %s", e)
            return False

    async def send_entry(self, symbol: str, side: str, price: float, qty: float, reason: str) -> bool:
        msg = f"**ENTRY: {symbol}**\nSide: {side.upper()}\nPrice: {price:.2f}\nQty: {qty:.4f}\nReason: {reason}"
        return await self.send(msg)

    async def send_exit(self, symbol: str, side: str, entry: float, exit_price: float, pnl: float, reason: str) -> bool:
        emoji = "🟢" if pnl >= 0 else "🔴"
        msg = f"{emoji} **EXIT: {symbol}**\nSide: {side.upper()}\nEntry: {entry:.2f} → Exit: {exit_price:.2f}\nPnL: {pnl:.2f} USDT\nReason: {reason}"
        return await self.send(msg)

    async def send_vault_transfer(self, amount: float, trade_id: int) -> bool:
        msg = f"🏦 **VAULT TRANSFER**\nAmount: {amount:.2f} USDT\nFrom: Trade #{trade_id}"
        return await self.send(msg)

    async def send_drawdown_warning(self, dd_pct: float, limit_pct: float, dd_type: str) -> bool:
        msg = f"⚠️ **DRAWDOWN WARNING**\nType: {dd_type}\nCurrent: {dd_pct:.2f}%\nLimit: {limit_pct:.1f}%"
        return await self.send(msg)

    async def send_kill_switch(self, reason: str) -> bool:
        msg = f"🚨 **KILL SWITCH ENGAGED**\nReason: {reason}\nAction: All positions closed. Manual restart required."
        return await self.send(msg)

    async def send_heartbeat_failure(self) -> bool:
        msg = "💀 **HEARTBEAT FAILURE**\nAPI not responding. Process will terminate."
        return await self.send(msg)

    async def close(self) -> None:
        await self._client.aclose()
