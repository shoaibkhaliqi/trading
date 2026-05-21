# Trading Bot Runbook

## Overview

This bot has two separate mode controls:

- `general.test_mode`
  - `true`: dry run. The bot reads market/account data and evaluates signals, but it does not place orders, transfer funds, or change leverage.
  - `false`: live trading. The bot can place orders, set leverage, manage stops/targets, and transfer profit to the vault account if vault credentials are configured.

- `exchange.testnet`
  - `true`: use Bybit testnet endpoints and testnet API keys.
  - `false`: use live Bybit endpoints and live API keys.

These settings are independent.

Examples:

- Dry run against live market/account data:
  - `test_mode: true`
  - `testnet: false`

- Dry run against Bybit testnet:
  - `test_mode: true`
  - `testnet: true`

- Live trading on Bybit mainnet:
  - `test_mode: false`
  - `testnet: false`

## Prerequisites

1. Create and activate a virtual environment.

```bash
cd /home/shoaib/Desktop/Trading/trading_bot
python3.11 -m venv .venv
source .venv/bin/activate
```

2. Install dependencies.

```bash
python -m pip install -r requirements.txt
```

3. Create `.env` from `.env.example` and fill in the required values.

Minimum fields:

- `BYBIT_API_KEY`
- `BYBIT_API_SECRET`
- `DATABASE_URL`

Optional but recommended:

- `BYBIT_VAULT_API_KEY`
- `BYBIT_VAULT_API_SECRET`
- `BYBIT_TRADING_UID`
- `BYBIT_VAULT_UID`
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`
- `DISCORD_WEBHOOK_URL`
- `FRED_API_KEY`

4. Review `config.yaml` before every run.

Important fields:

- `general.test_mode`
- `exchange.testnet`
- `assets.watchlist`
- `risk.max_risk_per_trade_pct`
- `drawdown.daily_limit_pct`
- `drawdown.total_limit_pct`
- `lot_sizing.mode`

5. Run the preflight check before every launch.

```bash
cd /home/shoaib/Desktop/Trading/trading_bot
source .venv/bin/activate
python scripts/preflight.py --dashboard-port 8082 --expect dry
```

## Dry Mode

### Recommended config

In `config.yaml`:

```yaml
general:
  test_mode: true

exchange:
  testnet: false
```

Use `testnet: true` instead if you want Bybit testnet rather than live endpoints.

### Start command

```bash
cd /home/shoaib/Desktop/Trading/trading_bot
source .venv/bin/activate
python scripts/preflight.py --dashboard-port 8082 --expect dry
env DASHBOARD_PORT=8082 python main.py
```

If port `8080` is free, you can omit `DASHBOARD_PORT`.

### What dry mode does

- Reads instrument metadata from Bybit
- Reads balances and positions
- Runs the strategy and records hypothetical trades in SQLite
- Updates the dashboard and journal

### What dry mode does not do

- Does not place orders
- Does not transfer funds
- Does not change leverage

### Dashboard

Open:

- `http://127.0.0.1:8082`

Health checks:

- `http://127.0.0.1:8082/health`
- `http://127.0.0.1:8082/api/mode`

## Live Mode

### Required config

In `config.yaml`:

```yaml
general:
  test_mode: false

exchange:
  testnet: false
```

### Pre-live checklist

Before running live, confirm all of the following:

1. API keys are for the correct Bybit account.
2. `test_mode` is `false`.
3. `testnet` is `false`.
4. `risk.max_risk_per_trade_pct` is acceptable.
5. `drawdown.daily_limit_pct` and `drawdown.total_limit_pct` are acceptable.
6. `assets.watchlist` contains only symbols you intend to trade.
7. Alerts are configured and tested.
8. Vault credentials are configured if you want automatic profit transfers.
9. No other instance of this bot is running.

### Start command

```bash
cd /home/shoaib/Desktop/Trading/trading_bot
source .venv/bin/activate
python scripts/preflight.py --dashboard-port 8082 --expect live
env DASHBOARD_PORT=8082 python main.py
```

### Live-mode behavior

- The bot can place orders
- The bot can change leverage
- The bot will set stop-loss and take-profit on live positions
- The bot will attempt to cancel pending orders and flatten live positions during shutdown

## Stop The Bot

Press `Ctrl+C` in the terminal where the bot is running.

Behavior:

- Pending orders are cancelled
- In dry mode, open simulated trades are closed in the journal
- In live mode, the bot attempts to close live positions before final reconciliation

## Operational Notes

- Run only one instance at a time when using the default SQLite database.
- If the dashboard port is already in use, choose another:

```bash
env DASHBOARD_PORT=8090 python main.py
```

- Missing vault credentials no longer crash startup; vault sync is skipped.
- Dry mode on live endpoints still reads real balances and positions. If you want full separation, use Bybit testnet keys with `exchange.testnet: true`.

## Logs And Data

- Log file: `logs/bot.log`
- SQLite DB: `data/trade_journal.db`

## Current Known Limits

- SQLite is fine for a single local instance, but it is not the right backend for multiple concurrent bot instances.
- Fee calculation is still approximate.
- News sentiment uses external RSS feeds and is best treated as a weak signal, not a primary execution trigger.
