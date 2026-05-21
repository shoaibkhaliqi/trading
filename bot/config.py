import os
from pathlib import Path
from typing import Any, Dict, Optional

import yaml
from dotenv import load_dotenv

load_dotenv()

CONFIG_PATH = Path(os.getenv("CONFIG_PATH", "config.yaml"))


class Config:
    _instance: Optional["Config"] = None

    def __new__(cls) -> "Config":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._loaded = False
        return cls._instance

    def __init__(self) -> None:
        if self._loaded:
            return
        with open(CONFIG_PATH) as f:
            self._raw: Dict[str, Any] = yaml.safe_load(f)
        self._loaded = True
        self._override_from_env()

    def _override_from_env(self) -> None:
        api_key = os.getenv("BYBIT_API_KEY")
        api_secret = os.getenv("BYBIT_API_SECRET")
        if api_key:
            self._raw.setdefault("exchange", {})["api_key"] = api_key
        if api_secret:
            self._raw.setdefault("exchange", {})["api_secret"] = api_secret

        vault_key = os.getenv("BYBIT_VAULT_API_KEY")
        vault_secret = os.getenv("BYBIT_VAULT_API_SECRET")
        if vault_key:
            self._raw.setdefault("vault", {})["api_key"] = vault_key
        if vault_secret:
            self._raw.setdefault("vault", {})["api_secret"] = vault_secret

        trading_uid = os.getenv("BYBIT_TRADING_UID")
        vault_uid = os.getenv("BYBIT_VAULT_UID")
        if trading_uid:
            self._raw.setdefault("vault", {})["trading_uid"] = trading_uid
        if vault_uid:
            self._raw.setdefault("vault", {})["vault_uid"] = vault_uid

        fred_key = os.getenv("FRED_API_KEY")
        if fred_key:
            self._raw["fred_api_key"] = fred_key

        db_url = os.getenv("DATABASE_URL")
        if db_url:
            if db_url.startswith("postgresql"):
                self._raw.setdefault("database", {})["type"] = "postgresql"
                self._raw.setdefault("database", {})["postgres_dsn"] = db_url
            else:
                self._raw.setdefault("database", {})["type"] = "sqlite"
                self._raw.setdefault("database", {})["sqlite_path"] = db_url.replace("sqlite:///", "")

    def get(self, *keys: str, default: Any = None) -> Any:
        val: Any = self._raw
        for key in keys:
            if isinstance(val, dict):
                val = val.get(key)
                if val is None:
                    return default
            else:
                return default
        return val if val is not None else default

    @property
    def raw(self) -> Dict[str, Any]:
        return self._raw

    @property
    def lot_sizing_mode(self) -> str:
        return self.get("lot_sizing", "mode", default="RISK_BASED_AUTO")

    @property
    def max_risk_per_trade_pct(self) -> float:
        return float(self.get("risk", "max_risk_per_trade_pct", default=0.5))

    @property
    def kelly_fraction(self) -> float:
        return float(self.get("risk", "kelly_fraction", default=0.25))

    @property
    def vault_transfer_pct(self) -> float:
        return float(self.get("risk", "vault_transfer_pct", default=50))

    @property
    def daily_drawdown_limit(self) -> float:
        return float(self.get("drawdown", "daily_limit_pct", default=3.0))

    @property
    def total_drawdown_limit(self) -> float:
        return float(self.get("drawdown", "total_limit_pct", default=8.0))

    @property
    def default_asset(self) -> str:
        return self.get(
            "general",
            "default_asset",
            default=self.get("assets", "primary", default="XAUUSDT"),
        )

    @property
    def gold_only_mode(self) -> bool:
        return bool(self.get("general", "gold_only_mode", default=True))

    @property
    def gold_only_timeout_hours(self) -> int:
        return int(self.get("general", "gold_only_timeout_hours", default=4))

    @property
    def is_test_mode(self) -> bool:
        return bool(self.get("general", "test_mode", default=False))

    @property
    def is_testnet(self) -> bool:
        return bool(self.get("exchange", "testnet", default=False))

    @property
    def recv_window(self) -> int:
        return int(self.get("exchange", "recv_window", default=5000))
