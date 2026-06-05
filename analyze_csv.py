from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("transactions_csv", type=Path)
    args = parser.parse_args()

    df = pd.read_csv(args.transactions_csv)
    numeric_cols = [
        "quantity",
        "entry_price_cents",
        "exit_price_cents",
        "open_fees_cents",
        "close_fees_cents",
        "realized_pnl_without_fees_cents",
        "realized_pnl_with_fees_cents",
    ]
    for col in numeric_cols:
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)

    df["family"] = df["market_ticker"].str.split("-").str[0]
    df["open_timestamp"] = pd.to_datetime(df["open_timestamp"], utc=True)
    df["close_timestamp"] = pd.to_datetime(df["close_timestamp"], utc=True)
    df["hold_min"] = (df["close_timestamp"] - df["open_timestamp"]).dt.total_seconds() / 60

    total_net = df["realized_pnl_with_fees_cents"].sum() / 100
    total_gross = df["realized_pnl_without_fees_cents"].sum() / 100
    total_fees = (df["open_fees_cents"].sum() + df["close_fees_cents"].sum()) / 100
    win_rate = (df["realized_pnl_with_fees_cents"] > 0).mean()

    print("Overall")
    print(f"Trades: {len(df):,}")
    print(f"Contracts: {df['quantity'].sum():,.2f}")
    print(f"Gross P&L: ${total_gross:,.2f}")
    print(f"Net P&L: ${total_net:,.2f}")
    print(f"Fees: ${total_fees:,.2f}")
    print(f"Win rate: {win_rate:.2%}")
    print(f"Average net/trade: ${df['realized_pnl_with_fees_cents'].mean() / 100:,.4f}")
    print(f"Median hold: {df['hold_min'].median():.2f} minutes")

    by_family = (
        df.groupby("family")
        .agg(
            trades=("type", "count"),
            contracts=("quantity", "sum"),
            net_cents=("realized_pnl_with_fees_cents", "sum"),
            gross_cents=("realized_pnl_without_fees_cents", "sum"),
            win_rate=("realized_pnl_with_fees_cents", lambda s: (s > 0).mean()),
            avg_entry=("entry_price_cents", "mean"),
            avg_hold=("hold_min", "mean"),
        )
        .sort_values("net_cents", ascending=False)
    )
    by_family["net_$"] = by_family["net_cents"] / 100
    by_family["gross_$"] = by_family["gross_cents"] / 100
    print("\nBy family")
    print(by_family[["trades", "contracts", "net_$", "gross_$", "win_rate", "avg_entry", "avg_hold"]])

    print("\nLargest losses")
    cols = [
        "market_ticker",
        "side",
        "quantity",
        "entry_price_cents",
        "exit_price_cents",
        "realized_pnl_with_fees_cents",
        "hold_min",
    ]
    print(df.sort_values("realized_pnl_with_fees_cents").head(10)[cols].to_string(index=False))


if __name__ == "__main__":
    main()

