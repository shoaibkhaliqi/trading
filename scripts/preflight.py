#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import socket
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml
from dotenv import dotenv_values


ROOT = Path(__file__).resolve().parent.parent


def get_nested(data: Dict[str, Any], *keys: str, default: Any = None) -> Any:
    current: Any = data
    for key in keys:
        if not isinstance(current, dict):
            return default
        current = current.get(key)
        if current is None:
            return default
    return current


def is_placeholder(value: Optional[str]) -> bool:
    if value is None:
        return True
    normalized = value.strip().strip("\"'")
    if not normalized:
        return True
    lowered = normalized.lower()
    return lowered.startswith("your_") or lowered in {
        "changeme",
        "change_me",
        "replace_me",
        "example",
        "placeholder",
    }


def resolve_env(env_path: Path) -> Dict[str, str]:
    file_values = {}
    if env_path.exists():
        file_values = {
            str(k): str(v)
            for k, v in dotenv_values(env_path).items()
            if k is not None and v is not None
        }
    merged = dict(file_values)
    for key, value in os.environ.items():
        merged[key] = value
    return merged


def detect_running_instances(root: Path) -> List[str]:
    instances: List[str] = []
    proc_root = Path("/proc")
    if not proc_root.exists():
        return instances

    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = entry.name
        if int(pid) == os.getpid():
            continue

        cmdline_path = entry / "cmdline"
        cwd_path = entry / "cwd"
        try:
            raw = cmdline_path.read_bytes()
            if not raw:
                continue
            args = [part.decode("utf-8", errors="ignore") for part in raw.split(b"\x00") if part]
            if not any(arg.endswith("main.py") or Path(arg).name == "main.py" for arg in args):
                continue
            cwd = cwd_path.resolve()
        except (FileNotFoundError, PermissionError, OSError):
            continue

        if cwd != root:
            continue
        instances.append(f"pid={pid} cmd={' '.join(args)}")

    return instances


def port_is_available(port: int) -> bool:
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                sock.settimeout(0.2)
                if sock.connect_ex((host, port)) == 0:
                    return False
        except OSError:
            continue
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Preflight checks for the trading bot.")
    parser.add_argument("--config", default=os.getenv("CONFIG_PATH", "config.yaml"))
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--dashboard-port", type=int, default=None)
    parser.add_argument("--expect", choices=("dry", "live"), default=None)
    args = parser.parse_args()

    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = ROOT / config_path

    env_path = Path(args.env_file)
    if not env_path.is_absolute():
        env_path = ROOT / env_path

    failures: List[str] = []
    warnings: List[str] = []
    infos: List[str] = []

    if not config_path.exists():
        failures.append(f"Config file not found: {config_path}")
        for failure in failures:
            print(f"FAIL: {failure}")
        return 1

    if not env_path.exists():
        warnings.append(f"Env file not found: {env_path}. Falling back to current process environment.")

    try:
        raw_config = yaml.safe_load(config_path.read_text()) or {}
    except Exception as exc:
        failures.append(f"Could not parse config file {config_path}: {exc}")
        for failure in failures:
            print(f"FAIL: {failure}")
        return 1

    env = resolve_env(env_path)

    default_asset = get_nested(
        raw_config,
        "general",
        "default_asset",
        default=get_nested(raw_config, "assets", "primary", default="XAUUSDT"),
    )
    watchlist = get_nested(raw_config, "assets", "watchlist", default=[])
    test_mode = bool(get_nested(raw_config, "general", "test_mode", default=False))
    testnet = bool(get_nested(raw_config, "exchange", "testnet", default=False))
    vault_transfer_pct = float(get_nested(raw_config, "risk", "vault_transfer_pct", default=0))

    dashboard_port = args.dashboard_port
    if dashboard_port is None:
        dashboard_port = int(env.get("DASHBOARD_PORT", "8080"))

    if args.expect == "dry" and not test_mode:
        failures.append("Expected dry mode, but config has general.test_mode=false.")
    if args.expect == "live" and test_mode:
        failures.append("Expected live mode, but config has general.test_mode=true.")

    if test_mode and testnet:
        infos.append("Mode: dry run on Bybit testnet.")
    elif test_mode and not testnet:
        warnings.append("Mode: dry run on live Bybit endpoints. The bot will read real balances and positions.")
    elif not test_mode and testnet:
        warnings.append("Mode: live-order logic on Bybit testnet, not mainnet.")
    else:
        infos.append("Mode: live trading on Bybit mainnet.")

    if not isinstance(watchlist, list) or not watchlist:
        failures.append("assets.watchlist must be a non-empty list.")
    elif default_asset not in watchlist:
        failures.append(f"Default asset {default_asset} is not present in assets.watchlist.")
    else:
        infos.append(f"Default asset {default_asset} is present in watchlist.")

    for key in ("BYBIT_API_KEY", "BYBIT_API_SECRET"):
        if is_placeholder(env.get(key)):
            failures.append(f"{key} is missing or still uses a placeholder value.")

    telegram_enabled = bool(get_nested(raw_config, "alerts", "telegram", "enabled", default=False))
    telegram_token_env = str(get_nested(raw_config, "alerts", "telegram", "bot_token_env", default="TELEGRAM_BOT_TOKEN"))
    telegram_chat_env = str(get_nested(raw_config, "alerts", "telegram", "chat_id_env", default="TELEGRAM_CHAT_ID"))
    if telegram_enabled:
        if is_placeholder(env.get(telegram_token_env)):
            failures.append(f"Telegram alerts are enabled, but {telegram_token_env} is missing.")
        if is_placeholder(env.get(telegram_chat_env)):
            failures.append(f"Telegram alerts are enabled, but {telegram_chat_env} is missing.")

    discord_enabled = bool(get_nested(raw_config, "alerts", "discord", "enabled", default=False))
    discord_webhook_env = str(get_nested(raw_config, "alerts", "discord", "webhook_url_env", default="DISCORD_WEBHOOK_URL"))
    if discord_enabled and is_placeholder(env.get(discord_webhook_env)):
        failures.append(f"Discord alerts are enabled, but {discord_webhook_env} is missing.")

    if not test_mode and not telegram_enabled and not discord_enabled:
        warnings.append("Live mode is configured without Telegram or Discord alerts enabled.")

    if not test_mode and vault_transfer_pct > 0:
        for key in (
            "BYBIT_VAULT_API_KEY",
            "BYBIT_VAULT_API_SECRET",
            "BYBIT_TRADING_UID",
            "BYBIT_VAULT_UID",
        ):
            if is_placeholder(env.get(key)):
                failures.append(
                    f"Live mode with vault_transfer_pct={vault_transfer_pct:.1f} requires {key}; it is missing."
                )

    db_url = env.get("DATABASE_URL")
    if db_url:
        if db_url.startswith("postgresql"):
            infos.append("Database: PostgreSQL configured via DATABASE_URL.")
        else:
            sqlite_path = Path(db_url.replace("sqlite:///", "", 1))
            if not sqlite_path.is_absolute():
                sqlite_path = ROOT / sqlite_path
            db_parent = sqlite_path.parent
            if not db_parent.exists():
                failures.append(f"SQLite directory does not exist: {db_parent}")
            elif not os.access(db_parent, os.W_OK):
                failures.append(f"SQLite directory is not writable: {db_parent}")
            else:
                infos.append(f"Database: SQLite at {sqlite_path}")
    else:
        db_type = str(get_nested(raw_config, "database", "type", default="sqlite"))
        if db_type == "postgresql":
            dsn = get_nested(raw_config, "database", "postgres_dsn", default=None)
            if not dsn:
                failures.append("database.type is postgresql, but no postgres_dsn or DATABASE_URL is configured.")
            else:
                infos.append("Database: PostgreSQL configured in config.yaml.")
        else:
            sqlite_path = Path(str(get_nested(raw_config, "database", "sqlite_path", default="data/trade_journal.db")))
            if not sqlite_path.is_absolute():
                sqlite_path = ROOT / sqlite_path
            db_parent = sqlite_path.parent
            if not db_parent.exists():
                failures.append(f"SQLite directory does not exist: {db_parent}")
            elif not os.access(db_parent, os.W_OK):
                failures.append(f"SQLite directory is not writable: {db_parent}")
            else:
                infos.append(f"Database: SQLite at {sqlite_path}")

    instances = detect_running_instances(ROOT)
    if instances:
        failures.append("Another bot instance is already running in this repo:")
        failures.extend(instances)
    else:
        infos.append("Single-instance check passed.")

    if port_is_available(dashboard_port):
        infos.append(f"Dashboard port {dashboard_port} is available.")
    else:
        failures.append(f"Dashboard port {dashboard_port} is already in use.")

    print(f"Preflight root: {ROOT}")
    print(f"Config file: {config_path}")
    print(f"Env file: {env_path}")
    print(f"Dashboard port: {dashboard_port}")
    print("")

    for item in infos:
        print(f"INFO: {item}")
    for item in warnings:
        print(f"WARN: {item}")
    for item in failures:
        print(f"FAIL: {item}")

    print("")
    if failures:
        print("RESULT: NOT READY")
        return 1

    if warnings:
        print("RESULT: READY WITH WARNINGS")
    else:
        print("RESULT: READY")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
