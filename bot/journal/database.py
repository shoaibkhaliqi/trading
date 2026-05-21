import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import aiosqlite

logger = logging.getLogger(__name__)


class TradeDatabase:
    def __init__(self, db_path: str = "data/trade_journal.db") -> None:
        self.db_path = db_path
        self._conn: Optional[aiosqlite.Connection] = None

    async def initialize(self) -> None:
        self._conn = await aiosqlite.connect(self.db_path, timeout=30.0)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA busy_timeout = 30000")
        await self._create_tables()
        logger.info("Database initialized: %s", self.db_path)

    async def _create_tables(self) -> None:
        await self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                entry_price REAL NOT NULL,
                exit_price REAL,
                stop_loss REAL NOT NULL,
                take_profit_1 REAL NOT NULL,
                take_profit_2 REAL,
                quantity REAL NOT NULL,
                leverage INTEGER DEFAULT 10,
                entry_time TEXT NOT NULL,
                exit_time TEXT,
                exit_reason TEXT,
                gross_profit REAL,
                gross_loss REAL,
                net_profit REAL,
                fees REAL DEFAULT 0,
                risk_pct REAL,
                rr_ratio REAL,
                confidence REAL DEFAULT 0,
                reasoning TEXT,
                status TEXT DEFAULT 'OPEN',
                is_test INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS vault_transfers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_id INTEGER NOT NULL,
                amount REAL NOT NULL,
                source_balance_before REAL NOT NULL,
                vault_balance_before REAL DEFAULT 0,
                vault_balance_after REAL DEFAULT 0,
                transfer_time TEXT NOT NULL,
                FOREIGN KEY (trade_id) REFERENCES trades(id)
            );

            CREATE TABLE IF NOT EXISTS equity_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                trading_balance REAL NOT NULL,
                vault_balance REAL DEFAULT 0,
                daily_drawdown_pct REAL DEFAULT 0,
                total_drawdown_pct REAL DEFAULT 0,
                open_positions INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS drawdown_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                drawdown_pct REAL NOT NULL,
                limit_pct REAL NOT NULL,
                triggered_at TEXT NOT NULL,
                action_taken TEXT NOT NULL
            );
        """)
        await self._conn.commit()

    async def record_trade(self, trade_data: Dict[str, Any]) -> int:
        is_test = trade_data.get("is_test", 0)
        query = """
            INSERT INTO trades
                (symbol, side, entry_price, stop_loss, take_profit_1, take_profit_2,
                 quantity, leverage, entry_time, risk_pct, rr_ratio, confidence, reasoning, status, is_test)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
        """
        cursor = await self._conn.execute(query, (
            trade_data["symbol"],
            trade_data["side"],
            trade_data["entry_price"],
            trade_data["stop_loss"],
            trade_data["take_profit_1"],
            trade_data.get("take_profit_2"),
            trade_data["quantity"],
            trade_data.get("leverage", 10),
            datetime.now(timezone.utc).isoformat(),
            trade_data.get("risk_pct", 0),
            trade_data.get("rr_ratio", 0),
            trade_data.get("confidence", 0),
            str(trade_data.get("reasoning", {})),
            is_test,
        ))
        await self._conn.commit()
        return cursor.lastrowid or 0

    async def close_trade(
        self, trade_id: int, exit_price: float, exit_reason: str,
        gross_profit: float, fees: float = 0.0, net_profit: float = 0.0,
    ) -> None:
        query = """
            UPDATE trades SET
                exit_price = ?, exit_time = ?, exit_reason = ?,
                gross_profit = ?, fees = ?, net_profit = ?, status = 'CLOSED'
            WHERE id = ?
        """
        await self._conn.execute(query, (
            exit_price, datetime.now(timezone.utc).isoformat(),
            exit_reason, gross_profit, fees, net_profit, trade_id,
        ))
        await self._conn.commit()
        logger.info("Trade %d closed: exit=%.4f reason=%s pnl=%.4f", trade_id, exit_price, exit_reason, net_profit)

    async def record_vault_transfer(
        self, trade_id: int, amount: float,
        source_balance_before: float, vault_balance_after: float,
    ) -> None:
        query = """
            INSERT INTO vault_transfers
                (trade_id, amount, source_balance_before, vault_balance_after, transfer_time)
            VALUES (?, ?, ?, ?, ?)
        """
        await self._conn.execute(query, (
            trade_id, amount, source_balance_before,
            vault_balance_after, datetime.now(timezone.utc).isoformat(),
        ))
        await self._conn.commit()

    async def record_equity_snapshot(
        self, trading_balance: float, vault_balance: float = 0.0,
        daily_dd: float = 0.0, total_dd: float = 0.0, open_positions: int = 0,
    ) -> None:
        query = """
            INSERT INTO equity_snapshots
                (timestamp, trading_balance, vault_balance, daily_drawdown_pct, total_drawdown_pct, open_positions)
            VALUES (?, ?, ?, ?, ?, ?)
        """
        await self._conn.execute(query, (
            datetime.now(timezone.utc).isoformat(),
            trading_balance, vault_balance, daily_dd, total_dd, open_positions,
        ))
        await self._conn.commit()

    async def record_drawdown_event(
        self, event_type: str, drawdown_pct: float,
        limit_pct: float, action_taken: str,
    ) -> None:
        query = """
            INSERT INTO drawdown_events
                (event_type, drawdown_pct, limit_pct, triggered_at, action_taken)
            VALUES (?, ?, ?, ?, ?)
        """
        await self._conn.execute(query, (
            event_type, drawdown_pct, limit_pct,
            datetime.now(timezone.utc).isoformat(), action_taken,
        ))
        await self._conn.commit()

    async def get_open_trades(self) -> List[Dict[str, Any]]:
        cursor = await self._conn.execute("SELECT * FROM trades WHERE status = 'OPEN'")
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def get_trade_history(self, limit: int = 100) -> List[Dict[str, Any]]:
        cursor = await self._conn.execute(
            "SELECT * FROM trades ORDER BY entry_time DESC LIMIT ?", (limit,)
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

    async def get_initial_balance(self) -> Optional[float]:
        cursor = await self._conn.execute(
            "SELECT trading_balance FROM equity_snapshots ORDER BY id ASC LIMIT 1"
        )
        row = await cursor.fetchone()
        return float(row[0]) if row else None

    async def has_equity_snapshots(self) -> bool:
        cursor = await self._conn.execute("SELECT COUNT(*) FROM equity_snapshots")
        row = await cursor.fetchone()
        return row is not None and row[0] > 0

    async def get_win_loss_stats(self) -> Dict[str, Any]:
        cursor = await self._conn.execute(
            "SELECT COUNT(*) as total, "
            "SUM(CASE WHEN net_profit > 0 THEN 1 ELSE 0 END) as wins, "
            "SUM(CASE WHEN net_profit <= 0 THEN 1 ELSE 0 END) as losses, "
            "AVG(CASE WHEN net_profit > 0 THEN net_profit ELSE NULL END) as avg_win, "
            "AVG(CASE WHEN net_profit < 0 THEN net_profit ELSE NULL END) as avg_loss "
            "FROM trades WHERE status = 'CLOSED'"
        )
        row = await cursor.fetchone()
        if not row:
            return {"total": 0, "wins": 0, "losses": 0}
        return dict(row)

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            logger.info("Database connection closed")
