# Kalshi Event Market Bot

Paper-first Python trading bot for Kalshi event markets with market discovery, probability modeling, fee-aware edge checks, risk controls, paper/live modes, order logging, and paper settlement reporting.

This project is for research and engineering demonstration. It is not financial advice and does not guarantee profit.

## Features

- Kalshi REST V2 client with RSA-PSS request signing
- Filtered crypto market discovery by Kalshi series
- Exact ticker watchlists to avoid broad market scans
- Coinbase spot/candle data for crypto probability estimates
- Fee-aware edge gate with configurable safety buffer
- Paper mode by default
- Optional live mode with a two-step safety switch
- One-contract risk controls in the starter config
- Position/resting-order guard before live orders
- Resting-order cancellation command
- Paper trade scoring after market settlement
- Paper-only momentum sampler
- CSV logs and reporting

## Install

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp config.example.toml config.toml
```

## Paper Mode

Run one probability-model scan:

```bash
python -m kalshi_bot.bot --config config.toml --once
```

Discover filtered crypto markets:

```bash
python -m kalshi_bot.bot --config config.toml --discover
```

Paper-test short-term momentum:

```bash
python -m kalshi_bot.bot --config config.toml --momentum-paper
```

## Live Mode

Live trading requires both config approval and the `--live` flag.

Set credentials as environment variables:

```bash
export KALSHI_API_KEY_ID="..."
export KALSHI_PRIVATE_KEY_PATH="/path/to/private_key.pem"
```

Check auth:

```bash
python -m kalshi_bot.bot --config config.toml --check-auth
```

Run one live-enabled cycle:

```bash
python -m kalshi_bot.bot --config config.toml --once --live
```

Run continuously while keeping a Mac awake:

```bash
caffeinate -dimsu python -m kalshi_bot.bot --config config.toml --live
```

The example config defaults to paper mode and `allow_live_trading = false`. Do not commit a live `config.toml`.

## Reporting

Score settled paper signals:

```bash
python -m kalshi_bot.bot --config config.toml --settle-paper
```

Summarize logs:

```bash
python -m kalshi_bot.bot --config config.toml --report
```

Cancel all resting orders:

```bash
python -m kalshi_bot.bot --config config.toml --cancel-resting
```

## Strategy

The probability strategy:

- fetches Kalshi market metadata and orderbook
- fetches Coinbase spot and one-minute candles
- estimates annualized volatility
- parses the Kalshi target from market metadata
- estimates YES probability
- compares model probability to top-of-book ask
- subtracts estimated fees and a safety buffer
- emits a signal only when net edge clears configured thresholds

The momentum strategy is paper-only and samples YES ask movement over short windows. It should not be used live until exit logic and settlement results prove it has positive expectancy.

## Safety Notes

- Keep private keys out of git.
- Keep `config.toml` out of git.
- Keep logs and personal trading exports out of git.
- Use paper mode until you have enough scored outcomes to evaluate the strategy.
- Do not claim profitability without fee-adjusted settled results.

