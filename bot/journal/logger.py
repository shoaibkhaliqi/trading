import json
import logging
import logging.handlers
from pathlib import Path
from typing import Any, Dict, Optional

from bot.config import Config


class DetailedTradeLogger:
    def __init__(self) -> None:
        self.logger = logging.getLogger("trade_journal")

    def log_decision(self, decision: Dict[str, Any]) -> None:
        self.logger.info("DECISION: %s", json.dumps(decision, default=str))

    def log_entry(self, signal: Any) -> None:
        entry_info = {
            "type": "ENTRY",
            "symbol": signal.symbol,
            "side": signal.side,
            "entry": signal.entry_price,
            "sl": signal.stop_loss,
            "tp1": signal.take_profit_1,
            "tp2": signal.take_profit_2,
            "confidence": signal.confidence,
            "reasoning": signal.reasoning,
        }
        self.logger.info("ENTRY: %s", json.dumps(entry_info, default=str))

    def log_exit(self, trade_id: int, exit_price: float, pnl: float, reason: str) -> None:
        exit_info = {
            "type": "EXIT",
            "trade_id": trade_id,
            "exit_price": exit_price,
            "pnl": pnl,
            "reason": reason,
        }
        self.logger.info("EXIT: %s", json.dumps(exit_info, default=str))

    def log_vault_transfer(self, trade_id: int, amount: float) -> None:
        transfer_info = {
            "type": "VAULT_TRANSFER",
            "trade_id": trade_id,
            "amount": amount,
        }
        self.logger.info("VAULT: %s", json.dumps(transfer_info, default=str))

    def log_kill_switch(self, reason: str) -> None:
        self.logger.critical("KILL_SWITCH: %s", reason)


def setup_logging(config: Config) -> None:
    log_cfg = config.get("logging", default={})
    level = getattr(logging, log_cfg.get("level", "INFO").upper(), logging.INFO)
    log_file = Path(log_cfg.get("file", "logs/bot.log"))
    max_bytes = int(log_cfg.get("max_bytes", 52428800))
    backup_count = int(log_cfg.get("backup_count", 5))

    log_file.parent.mkdir(parents=True, exist_ok=True)

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = logging.handlers.RotatingFileHandler(
        log_file, maxBytes=max_bytes, backupCount=backup_count,
    )
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("pybit").setLevel(logging.WARNING)
    logging.getLogger("aiosqlite").setLevel(logging.WARNING)

    logging.info("Logging initialized: level=%s file=%s", level, log_file)
