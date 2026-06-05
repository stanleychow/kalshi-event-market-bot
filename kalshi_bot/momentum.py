from __future__ import annotations

import csv
import datetime as dt
import time
from dataclasses import dataclass
from pathlib import Path

from .client import KalshiClient
from .strategy import quoted_asks


@dataclass(frozen=True)
class MomentumConfig:
    samples: int = 6
    interval_seconds: int = 10
    min_move_cents: float = 4
    max_yes_ask_cents: int = 90
    min_yes_ask_cents: int = 5
    min_top_ask_contracts: float = 5


def append_momentum_log(path: Path, row: dict) -> None:
    exists = path.exists()
    with path.open("a", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "timestamp_utc",
                "ticker",
                "samples",
                "start_yes_ask",
                "end_yes_ask",
                "move_cents",
                "yes_ask_size",
                "signal",
                "reason",
            ],
        )
        if not exists:
            writer.writeheader()
        writer.writerow(row)


def run_momentum_paper(
    *,
    client: KalshiClient,
    tickers: list[str],
    config: MomentumConfig,
    log_path: Path,
) -> None:
    if not tickers:
        print("No tickers supplied for momentum paper mode.")
        return

    history: dict[str, list[int]] = {ticker: [] for ticker in tickers}
    last_size: dict[str, float] = {ticker: 0 for ticker in tickers}

    for sample_index in range(config.samples):
        for ticker in tickers:
            orderbook = client.get_orderbook(ticker)
            quote = quoted_asks(orderbook)
            if quote.yes_ask_cents is not None:
                history[ticker].append(quote.yes_ask_cents)
                last_size[ticker] = quote.yes_ask_size
                print(f"{ticker}: sample {sample_index + 1}/{config.samples} yes_ask={quote.yes_ask_cents} size={quote.yes_ask_size}")
            else:
                print(f"{ticker}: sample {sample_index + 1}/{config.samples} no usable yes ask")
        if sample_index != config.samples - 1:
            time.sleep(config.interval_seconds)

    for ticker, values in history.items():
        if len(values) < 2:
            row = {
                "timestamp_utc": dt.datetime.now(tz=dt.UTC).isoformat(),
                "ticker": ticker,
                "samples": len(values),
                "start_yes_ask": "",
                "end_yes_ask": "",
                "move_cents": "",
                "yes_ask_size": last_size.get(ticker, 0),
                "signal": "no",
                "reason": "not enough samples",
            }
            append_momentum_log(log_path, row)
            print(f"{ticker}: no momentum signal; not enough samples")
            continue

        start = values[0]
        end = values[-1]
        move = end - start
        size = last_size.get(ticker, 0)
        signal = (
            move >= config.min_move_cents
            and config.min_yes_ask_cents <= end <= config.max_yes_ask_cents
            and size >= config.min_top_ask_contracts
        )
        reason = "approved momentum" if signal else "move/liquidity/price gate failed"
        row = {
            "timestamp_utc": dt.datetime.now(tz=dt.UTC).isoformat(),
            "ticker": ticker,
            "samples": len(values),
            "start_yes_ask": start,
            "end_yes_ask": end,
            "move_cents": move,
            "yes_ask_size": size,
            "signal": "yes" if signal else "no",
            "reason": reason,
        }
        append_momentum_log(log_path, row)
        if signal:
            print(f"{ticker}: MOMENTUM PAPER SIGNAL yes_ask {start}->{end} move={move}c size={size}")
        else:
            print(f"{ticker}: no momentum signal; yes_ask {start}->{end} move={move}c size={size}")
