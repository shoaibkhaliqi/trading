import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from bot.config import Config
from bot.journal.database import TradeDatabase

logger = logging.getLogger(__name__)


class DrawdownManager:
    def __init__(self, config: Config, db: TradeDatabase) -> None:
        self.config = config
        self.db = db
        self.daily_limit = config.daily_drawdown_limit
        self.total_limit = config.total_drawdown_limit
        self.cooldown_hours_daily = config.get("drawdown", "cooldown_hours_daily", default=24)
        self.cooldown_hours_total = config.get("drawdown", "cooldown_hours_total", default=999999)

        self._daily_drawdown: float = 0.0
        self._total_drawdown: float = 0.0
        self._initial_balance: Optional[float] = None
        self._daily_high: Optional[float] = None
        self._daily_anchor_date: Optional[date] = None
        self._daily_drawdown_pct: float = 0.0
        self._total_drawdown_pct: float = 0.0
        self._kill_switched: bool = False
        self._cooldown_until: Optional[datetime] = None

    async def initialize(self, trading_balance: float) -> None:
        persisted = await self.db.get_initial_balance()
        self._initial_balance = persisted if persisted is not None else trading_balance
        if persisted is not None and persisted > trading_balance:
            self._total_drawdown = persisted - trading_balance
            self._total_drawdown_pct = (self._total_drawdown / persisted) * 100
        else:
            self._total_drawdown = 0.0
            self._total_drawdown_pct = 0.0
        self._daily_high = trading_balance
        self._daily_anchor_date = datetime.now(timezone.utc).date()
        logger.info("DrawdownManager initialized: initial=%.2f current=%.2f total_dd=%.2f%%",
                     self._initial_balance, trading_balance, self._total_drawdown_pct)

    async def update(self, current_balance: float) -> None:
        if not self._initial_balance:
            return

        current_date = datetime.now(timezone.utc).date()
        if self._daily_anchor_date != current_date:
            self._daily_anchor_date = current_date
            self._daily_high = current_balance
            self._daily_drawdown = 0.0
            self._daily_drawdown_pct = 0.0
            logger.info("Daily drawdown tracker rolled over for %s", current_date.isoformat())

        if current_balance > (self._daily_high or 0):
            self._daily_high = current_balance

        peak = self._daily_high or current_balance
        self._daily_drawdown = peak - current_balance
        self._daily_drawdown_pct = (self._daily_drawdown / peak) * 100 if peak > 0 else 0.0

        self._total_drawdown = max(0.0, self._initial_balance - current_balance)
        self._total_drawdown_pct = (self._total_drawdown / self._initial_balance) * 100 if self._initial_balance > 0 else 0.0

        logger.debug(
            "Drawdown: daily=%.2f%% (limit=%.1f%%) total=%.2f%% (limit=%.1f%%)",
            self._daily_drawdown_pct, self.daily_limit,
            self._total_drawdown_pct, self.total_limit,
        )

    async def check_daily_limit(self) -> bool:
        if self._daily_drawdown_pct >= self.daily_limit:
            self._cooldown_until = datetime.now(timezone.utc) + timedelta(hours=self.cooldown_hours_daily)
            logger.warning(
                "Daily drawdown limit hit: %.2f%% >= %.1f%%. Cooldown until %s",
                self._daily_drawdown_pct, self.daily_limit, self._cooldown_until,
            )
            return True
        return False

    async def check_total_limit(self) -> bool:
        if self._total_drawdown_pct >= self.total_limit:
            self._kill_switched = True
            logger.critical(
                "TOTAL DRAWDOWN LIMIT HIT: %.2f%% >= %.1f%%. KILL SWITCH ENGAGED.",
                self._total_drawdown_pct, self.total_limit,
            )
            return True
        return False

    async def is_kill_switched(self) -> bool:
        return self._kill_switched

    async def in_cooldown(self) -> bool:
        if self._cooldown_until and datetime.now(timezone.utc) < self._cooldown_until:
            remaining = (self._cooldown_until - datetime.now(timezone.utc)).total_seconds() / 3600
            logger.info("Cooldown active: %.1f hours remaining", remaining)
            return True
        return False

    @property
    def daily_drawdown_pct(self) -> float:
        return self._daily_drawdown_pct

    @property
    def total_drawdown_pct(self) -> float:
        return self._total_drawdown_pct

    async def reset_daily(self) -> None:
        self._daily_high = None
        self._daily_anchor_date = datetime.now(timezone.utc).date()
        self._daily_drawdown = 0.0
        self._daily_drawdown_pct = 0.0
        self._cooldown_until = None
        logger.info("Daily drawdown tracker reset")
