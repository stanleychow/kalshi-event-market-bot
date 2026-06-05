from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import time
import tomllib
import uuid
from pathlib import Path

from .client import KalshiClient, KalshiCredentials, KalshiRateLimitError, pretty_json
from .crypto import CryptoData
from .momentum import MomentumConfig, run_momentum_paper
from .risk import RiskConfig, RiskManager
from .strategy import StrategyConfig, build_intent


def append_paper_log(path: Path, intent, reason: str) -> None:
    exists = path.exists()
    with path.open("a", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "timestamp_utc",
                "ticker",
                "side",
                "count",
                "price_cents",
                "expected_edge_cents",
                "risk_reason",
            ],
        )
        if not exists:
            writer.writeheader()
        writer.writerow(
            {
                "timestamp_utc": dt.datetime.now(tz=dt.UTC).isoformat(),
                "ticker": intent.ticker,
                "side": intent.side,
                "count": intent.count,
                "price_cents": intent.price_cents,
                "expected_edge_cents": round(intent.expected_edge_cents, 4),
                "risk_reason": reason,
            }
        )


def append_live_order_log(path: Path, intent, result: dict, reason: str) -> None:
    exists = path.exists()
    with path.open("a", newline="") as fh:
        writer = csv.DictWriter(
            fh,
            fieldnames=[
                "timestamp_utc",
                "ticker",
                "side",
                "count",
                "price_cents",
                "expected_edge_cents",
                "risk_reason",
                "order_id",
                "client_order_id",
                "fill_count",
                "remaining_count",
                "average_fill_price",
                "average_fee_paid",
            ],
        )
        if not exists:
            writer.writeheader()
        writer.writerow(
            {
                "timestamp_utc": dt.datetime.now(tz=dt.UTC).isoformat(),
                "ticker": intent.ticker,
                "side": intent.side,
                "count": intent.count,
                "price_cents": intent.price_cents,
                "expected_edge_cents": round(intent.expected_edge_cents, 4),
                "risk_reason": reason,
                "order_id": result.get("order_id", ""),
                "client_order_id": result.get("client_order_id", ""),
                "fill_count": result.get("fill_count", ""),
                "remaining_count": result.get("remaining_count", ""),
                "average_fill_price": result.get("average_fill_price", ""),
                "average_fee_paid": result.get("average_fee_paid", ""),
            }
        )


def account_blocked_tickers(client: KalshiClient) -> set[str]:
    blocked: set[str] = set()
    positions = client.get_positions(count_filter="position", limit=100).get("market_positions", [])
    for position in positions:
        ticker = position.get("ticker") or position.get("market_ticker")
        yes_count = float(position.get("yes_count", position.get("position", 0)) or 0)
        no_count = float(position.get("no_count", 0) or 0)
        if ticker and (yes_count or no_count):
            blocked.add(ticker)

    orders = client.get_orders(status="resting", limit=100).get("orders", [])
    for order in orders:
        ticker = order.get("ticker")
        remaining = float(order.get("remaining_count_fp", order.get("remaining_count", 0)) or 0)
        if ticker and remaining:
            blocked.add(ticker)
    return blocked


def cancel_resting_orders(client: KalshiClient) -> None:
    orders = client.get_orders(status="resting", limit=100).get("orders", [])
    if not orders:
        print("No resting orders to cancel.")
        return

    canceled = 0
    for order in orders:
        order_id = order.get("order_id")
        ticker = order.get("ticker", "")
        if not order_id:
            continue
        result = client.cancel_order(order_id)
        canceled += 1
        print(f"Canceled {ticker} {order_id}: {pretty_json(result)}")
    print(f"Canceled {canceled} resting orders.")


def read_csv_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="") as fh:
        return list(csv.DictReader(fh))


def bot_report(paper_log_path: Path, scored_path: Path, live_log_path: Path) -> None:
    paper_rows = read_csv_rows(paper_log_path)
    scored_rows = read_csv_rows(scored_path)
    live_rows = read_csv_rows(live_log_path)

    settled = [row for row in scored_rows if row.get("settlement_status") == "settled"]
    paper_pnl = sum(float(row.get("paper_pnl_cents") or 0) for row in settled)
    wins = sum(1 for row in settled if float(row.get("paper_pnl_cents") or 0) > 0)

    live_filled = [
        row
        for row in live_rows
        if float(row.get("fill_count") or 0) > 0
    ]
    live_resting = [
        row
        for row in live_rows
        if float(row.get("remaining_count") or 0) > 0
    ]

    print("Bot Report")
    print(f"Paper signals: {len(paper_rows)}")
    print(f"Scored paper signals: {len(scored_rows)}")
    print(f"Settled paper signals: {len(settled)}")
    if settled:
        print(f"Paper win rate: {wins / len(settled):.1%}")
        print(f"Paper P&L: ${paper_pnl / 100:.2f}")
    print(f"Live order attempts: {len(live_rows)}")
    print(f"Live filled attempts: {len(live_filled)}")
    print(f"Live resting attempts logged: {len(live_resting)}")


def settle_paper_trades(client: KalshiClient, paper_log_path: Path, scored_path: Path) -> None:
    if not paper_log_path.exists():
        print(f"No paper log found at {paper_log_path}")
        return

    with paper_log_path.open(newline="") as fh:
        rows = list(csv.DictReader(fh))

    scored_rows = []
    settled_count = 0
    net_pnl_cents = 0.0
    for row in rows:
        ticker = row["ticker"]
        try:
            payload = client.get_market(ticker)
            market = payload.get("market", payload)
        except Exception as exc:
            row.update({"settlement_status": "fetch_error", "result": "", "paper_pnl_cents": "", "error": str(exc)})
            scored_rows.append(row)
            continue

        result = (market.get("result") or "").lower()
        status = market.get("status") or ""
        if result not in {"yes", "no"}:
            row.update({"settlement_status": status or "unsettled", "result": result, "paper_pnl_cents": "", "error": ""})
            scored_rows.append(row)
            continue

        count = float(row["count"])
        price_cents = float(row["price_cents"])
        side = row["side"]
        if side == "bid":
            pnl_cents = (100 - price_cents) * count if result == "yes" else -price_cents * count
        elif side == "paper_no":
            pnl_cents = (100 - price_cents) * count if result == "no" else -price_cents * count
        else:
            pnl_cents = 0.0

        row.update(
            {
                "settlement_status": "settled",
                "result": result,
                "paper_pnl_cents": round(pnl_cents, 4),
                "error": "",
            }
        )
        settled_count += 1
        net_pnl_cents += pnl_cents
        scored_rows.append(row)

    fieldnames = list(dict.fromkeys([key for row in scored_rows for key in row.keys()]))
    with scored_path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(scored_rows)

    print(f"Scored {len(scored_rows)} paper trades; settled={settled_count}; net_pnl=${net_pnl_cents / 100:.2f}")
    print(f"Wrote {scored_path}")


def load_config(path: Path) -> dict:
    with path.open("rb") as fh:
        return tomllib.load(fh)


def iter_candidate_markets(
    client: KalshiClient,
    prefixes: list[str],
    max_markets: int,
    watchlist_tickers: list[str] | None = None,
    allow_broad_scan: bool = False,
    auto_discover_series: list[str] | None = None,
):
    if watchlist_tickers:
        for ticker in watchlist_tickers[:max_markets]:
            payload = client.get_market(ticker)
            yield payload.get("market", payload)
        return

    if auto_discover_series:
        discovered = 0
        min_close_ts = int((dt.datetime.now(tz=dt.UTC) + dt.timedelta(minutes=5)).timestamp())
        for series_ticker in auto_discover_series:
            if discovered >= max_markets:
                return
            payload = client.get_markets(
                series_ticker=series_ticker,
                status="open",
                limit=min(3, max_markets - discovered),
                min_close_ts=min_close_ts,
            )
            markets = sorted(
                payload.get("markets", []),
                key=lambda market: float(market.get("volume_24h_fp") or market.get("volume_fp") or 0),
                reverse=True,
            )
            for market in markets:
                discovered += 1
                print(f"Auto-discovered {market['ticker']} from {series_ticker}")
                yield market
                if discovered >= max_markets:
                    return
        return

    if not allow_broad_scan:
        print("No watchlist_tickers configured; skipping broad /markets scan.")
        print("Add exact tickers to config.toml or set auto_discover_series under [universe].")
        return

    cursor = None
    seen = 0
    while seen < max_markets:
        payload = client.get_markets(limit=min(20, max_markets), cursor=cursor)
        for market in payload.get("markets", []):
            ticker = market.get("ticker", "")
            if any(ticker.startswith(prefix) for prefix in prefixes):
                seen += 1
                yield market
                if seen >= max_markets:
                    return
        cursor = payload.get("cursor")
        if not cursor:
            return


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--once", action="store_true", help="Run one scan cycle, then exit.")
    parser.add_argument("--live", action="store_true", help="Actually place approved live YES-buy orders.")
    parser.add_argument("--orderbook", help="Fetch one exact ticker orderbook, print it, then exit.")
    parser.add_argument("--inspect-ticker", help="Fetch one exact ticker market + orderbook, print both, then exit.")
    parser.add_argument("--discover", action="store_true", help="Discover filtered series markets, print tickers, then exit.")
    parser.add_argument("--check-auth", action="store_true", help="Check authenticated Kalshi balance endpoint, then exit.")
    parser.add_argument("--settle-paper", action="store_true", help="Score paper_trades.csv against settled market results, then exit.")
    parser.add_argument("--cancel-resting", action="store_true", help="Cancel all resting Kalshi orders, then exit.")
    parser.add_argument("--report", action="store_true", help="Summarize paper/live bot logs, then exit.")
    parser.add_argument("--momentum-paper", action="store_true", help="Run a paper-only momentum sampler, then exit.")
    args = parser.parse_args()

    cfg = load_config(args.config)
    execution_mode = cfg["execution"]["mode"]
    live = execution_mode == "live" and args.live

    credentials = None
    if execution_mode == "live" and not args.live:
        print("Config is live, but --live was not passed; running in paper mode.")

    if live:
        credentials = KalshiCredentials.from_env(
            cfg["kalshi"]["api_key_id_env"],
            cfg["kalshi"]["private_key_path_env"],
        )
    elif os.environ.get(cfg["kalshi"]["api_key_id_env"]) and os.environ.get(cfg["kalshi"]["private_key_path_env"]):
        credentials = KalshiCredentials.from_env(
            cfg["kalshi"]["api_key_id_env"],
            cfg["kalshi"]["private_key_path_env"],
        )

    client = KalshiClient(cfg["kalshi"]["base_url"], credentials=credentials)
    risk = RiskManager(RiskConfig(**cfg["risk"]))
    strategy = StrategyConfig(**cfg["strategy"])
    crypto = CryptoData()
    log_path = Path(cfg["execution"].get("paper_log_path", "paper_trades.csv"))
    live_log_path = Path(cfg["execution"].get("live_order_log_path", "live_orders.csv"))
    scored_path = Path(cfg["execution"].get("scored_paper_log_path", "paper_trades_scored.csv"))

    if args.momentum_paper:
        tickers = [
            market["ticker"]
            for market in iter_candidate_markets(
                client,
                cfg["universe"]["market_prefixes"],
                cfg["universe"]["max_markets"],
                cfg["universe"].get("watchlist_tickers"),
                cfg["universe"].get("allow_broad_scan", False),
                cfg["universe"].get("auto_discover_series"),
            )
        ]
        run_momentum_paper(
            client=client,
            tickers=tickers,
            config=MomentumConfig(**cfg.get("momentum", {})),
            log_path=Path(cfg["execution"].get("momentum_log_path", "momentum_paper.csv")),
        )
        return

    if args.report:
        bot_report(log_path, scored_path, live_log_path)
        return

    if args.settle_paper:
        settle_paper_trades(client, log_path, scored_path)
        return

    if args.cancel_resting:
        auth_credentials = credentials or KalshiCredentials.from_env(
            cfg["kalshi"]["api_key_id_env"],
            cfg["kalshi"]["private_key_path_env"],
        )
        auth_client = KalshiClient(cfg["kalshi"]["base_url"], credentials=auth_credentials)
        cancel_resting_orders(auth_client)
        return

    if args.check_auth:
        auth_credentials = credentials or KalshiCredentials.from_env(
            cfg["kalshi"]["api_key_id_env"],
            cfg["kalshi"]["private_key_path_env"],
        )
        auth_client = KalshiClient(cfg["kalshi"]["base_url"], credentials=auth_credentials)
        print(pretty_json(auth_client.get_balance()))
        return

    if args.orderbook:
        try:
            print(pretty_json(client.get_orderbook(args.orderbook)))
        except KalshiRateLimitError as exc:
            print(f"Rate limited on exact ticker orderbook: {exc}")
        return

    if args.inspect_ticker:
        try:
            market_payload = client.get_market(args.inspect_ticker)
            orderbook_payload = client.get_orderbook(args.inspect_ticker)
            print("MARKET")
            print(pretty_json(market_payload))
            print("ORDERBOOK")
            print(pretty_json(orderbook_payload))
        except KalshiRateLimitError as exc:
            print(f"Rate limited on exact ticker inspect: {exc}")
        return

    if args.discover:
        try:
            tickers = [
                market["ticker"]
                for market in iter_candidate_markets(
                    client,
                    cfg["universe"]["market_prefixes"],
                    cfg["universe"]["max_markets"],
                    cfg["universe"].get("watchlist_tickers"),
                    cfg["universe"].get("allow_broad_scan", False),
                    cfg["universe"].get("auto_discover_series"),
                )
            ]
            if tickers:
                print("Discovered tickers:")
                for ticker in tickers:
                    print(ticker)
            else:
                print("No tickers discovered.")
        except KalshiRateLimitError as exc:
            print(f"Discovery skipped after rate limit: {exc}")
        return

    print(f"Starting Kalshi bot in {'live' if live else 'paper'} mode")
    while True:
        candidates_seen = 0
        blocked_tickers: set[str] = set()
        if live:
            try:
                blocked_tickers = account_blocked_tickers(client)
                if blocked_tickers:
                    print(f"Account guard: skipping {len(blocked_tickers)} tickers with positions/resting orders")
            except Exception as exc:
                print(f"Account guard failed; skipping live cycle: {exc}")
                if args.once:
                    return
                time.sleep(cfg["execution"]["poll_seconds"])
                continue
        try:
            for market in iter_candidate_markets(
                client,
                cfg["universe"]["market_prefixes"],
                cfg["universe"]["max_markets"],
                cfg["universe"].get("watchlist_tickers"),
                cfg["universe"].get("allow_broad_scan", False),
                cfg["universe"].get("auto_discover_series"),
            ):
                candidates_seen += 1
                if market["ticker"] in blocked_tickers:
                    print(f"{market['ticker']}: skipped; existing position or resting order")
                    continue
                orderbook = client.get_orderbook(market["ticker"])
                intent = build_intent(
                    market=market,
                    orderbook=orderbook,
                    config=strategy,
                    order_count=cfg["execution"]["dry_run_order_count"],
                    crypto=crypto,
                )
                if intent is None:
                    continue

                approved, reason = risk.approve(intent, live=live)
                print(f"{intent.ticker}: {reason}; edge={intent.expected_edge_cents:.2f}c price={intent.price_cents}c")
                if not approved:
                    continue

                if live:
                    if intent.side != "bid":
                        print(f"{intent.ticker}: live skipped; only YES buys are enabled")
                        continue
                    result = client.create_order(
                        ticker=intent.ticker,
                        side=intent.side,
                        count=intent.count,
                        price_cents=intent.price_cents,
                        client_order_id=str(uuid.uuid4()),
                        post_only=True,
                    )
                    print(pretty_json(result))
                    append_live_order_log(live_log_path, intent, result, reason)
                else:
                    print(
                        f"PAPER ORDER {intent.side} {intent.count} {intent.ticker} "
                        f"@ {intent.price_cents}c edge={intent.expected_edge_cents:.2f}c"
                    )
                    append_paper_log(log_path, intent, reason)
        except KalshiRateLimitError as exc:
            print(f"Cycle skipped after rate limit: {exc}")

        print(f"Cycle complete: scanned {candidates_seen} matching markets")
        if args.once:
            return
        time.sleep(cfg["execution"]["poll_seconds"])


if __name__ == "__main__":
    main()
