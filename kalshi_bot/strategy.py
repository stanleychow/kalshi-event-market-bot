from __future__ import annotations

import datetime as dt
import math
import re
from dataclasses import dataclass
from typing import Any

from .crypto import CryptoData
from .risk import OrderIntent


@dataclass(frozen=True)
class StrategyConfig:
    min_edge_cents: int
    min_yes_ask_cents: int
    max_yes_ask_cents: int
    min_top_ask_contracts: int
    min_minutes_to_close: int = 2
    max_minutes_to_close: int = 60
    edge_buffer_cents: float = 2.0


@dataclass(frozen=True)
class Quote:
    yes_ask_cents: int | None
    yes_ask_size: float
    no_ask_cents: int | None
    no_ask_size: float


@dataclass(frozen=True)
class ModelEstimate:
    symbol: str
    spot: float
    target: float
    annualized_vol: float
    minutes_to_close: float
    yes_probability_cents: float


def _levels(orderbook: dict[str, Any], key: str) -> list[list[Any]]:
    book = orderbook.get("orderbook_fp") or orderbook.get("orderbook") or orderbook
    return book.get(key) or book.get(key.replace("_dollars", "")) or []


def _best_bid_cents(levels: list[list[Any]]) -> tuple[int, float] | None:
    parsed = []
    for level in levels:
        if len(level) < 2:
            continue
        price = float(level[0])
        if price <= 1:
            price *= 100
        parsed.append((round(price), float(level[1])))
    if not parsed:
        return None
    return max(parsed, key=lambda item: item[0])


def quoted_asks(orderbook: dict[str, Any]) -> Quote:
    yes_bid = _best_bid_cents(_levels(orderbook, "yes_dollars"))
    no_bid = _best_bid_cents(_levels(orderbook, "no_dollars"))
    yes_ask = 100 - no_bid[0] if no_bid else None
    no_ask = 100 - yes_bid[0] if yes_bid else None
    return Quote(
        yes_ask_cents=yes_ask,
        yes_ask_size=no_bid[1] if no_bid else 0,
        no_ask_cents=no_ask,
        no_ask_size=yes_bid[1] if yes_bid else 0,
    )


def crypto_symbol_from_ticker(ticker: str) -> str | None:
    match = re.match(r"KX(BTC|ETH|SOL|XRP|DOGE|BNB|HYPE)", ticker)
    if not match:
        return None
    return match.group(1)


def market_text(market: dict[str, Any]) -> str:
    values = []
    for key in ("title", "subtitle", "rules_primary", "rules_secondary", "strike_type", "floor_strike", "cap_strike"):
        value = market.get(key)
        if value is not None:
            values.append(str(value))
    return " ".join(values)


def target_from_market(market: dict[str, Any], spot: float | None = None) -> float | None:
    text = market_text(market)
    money_matches = re.findall(r"(?<![A-Za-z0-9.])\$?\d[\d,]*(?:\.\d+)?(?![A-Za-z0-9.])", text)
    numbers = [float(value.replace("$", "").replace(",", "")) for value in money_matches]
    useful = [value for value in numbers if value > 0]
    if not useful:
        return None
    if spot:
        plausible = [value for value in useful if spot * 0.50 <= value <= spot * 1.50]
        if plausible:
            return min(plausible, key=lambda value: abs(value - spot))
        print(f"{market['ticker']}: skipped; no target near spot found in numbers={useful[:12]}")
        return None
    return max(useful)


def close_time_from_market(market: dict[str, Any]) -> dt.datetime | None:
    for key in ("close_time", "close_ts", "expiration_time", "expiration_ts"):
        value = market.get(key)
        if value is None:
            continue
        if isinstance(value, (int, float)):
            return dt.datetime.fromtimestamp(value, tz=dt.UTC)
        if isinstance(value, str):
            normalized = value.replace("Z", "+00:00")
            return dt.datetime.fromisoformat(normalized).astimezone(dt.UTC)
    return None


def probability_above_target(spot: float, target: float, annualized_vol: float, minutes_to_close: float) -> float:
    if spot <= 0 or target <= 0 or annualized_vol <= 0 or minutes_to_close <= 0:
        return 0.5
    years = minutes_to_close / (365 * 24 * 60)
    sigma_t = annualized_vol * math.sqrt(years)
    if sigma_t <= 0:
        return 1.0 if spot > target else 0.0
    z = (math.log(spot / target) - 0.5 * annualized_vol * annualized_vol * years) / sigma_t
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def estimated_taker_fee_cents(price_cents: int, fee_multiplier: float = 1.0) -> float:
    p = max(0.01, min(0.99, price_cents / 100))
    return math.ceil(7 * p * (1 - p) * fee_multiplier)


def estimate_market(market: dict[str, Any], crypto: CryptoData) -> ModelEstimate | None:
    ticker = market["ticker"]
    symbol = crypto_symbol_from_ticker(ticker)
    close_time = close_time_from_market(market)
    if not symbol:
        print(f"{ticker}: skipped; unsupported crypto symbol")
        return None
    if not close_time:
        print(f"{ticker}: skipped; could not parse close time")
        return None
    try:
        snapshot = crypto.snapshot(symbol)
    except Exception as exc:
        print(f"{ticker}: skipped; could not fetch {symbol} spot/volatility: {exc}")
        return None
    target = target_from_market(market, snapshot.spot)
    if not target:
        print(f"{ticker}: skipped; could not parse target from market metadata")
        return None
    minutes_to_close = (close_time - dt.datetime.now(tz=dt.UTC)).total_seconds() / 60
    if minutes_to_close <= 0:
        print(f"{ticker}: skipped; market already closed")
        return None
    probability = probability_above_target(
        snapshot.spot,
        target,
        snapshot.annualized_vol,
        minutes_to_close,
    )
    return ModelEstimate(
        symbol=symbol,
        spot=snapshot.spot,
        target=target,
        annualized_vol=snapshot.annualized_vol,
        minutes_to_close=minutes_to_close,
        yes_probability_cents=probability * 100,
    )


def build_intent(
    *,
    market: dict[str, Any],
    orderbook: dict[str, Any],
    config: StrategyConfig,
    order_count: int,
    crypto: CryptoData | None = None,
) -> OrderIntent | None:
    ticker = market["ticker"]
    crypto = crypto or CryptoData()
    quote = quoted_asks(orderbook)
    estimate = estimate_market(market, crypto)
    if estimate is None:
        return None

    if estimate.minutes_to_close < config.min_minutes_to_close:
        print(f"{ticker}: skipped; only {estimate.minutes_to_close:.1f}m to close")
        return None
    if estimate.minutes_to_close > config.max_minutes_to_close:
        print(f"{ticker}: skipped; {estimate.minutes_to_close:.1f}m to close exceeds limit")
        return None
    if quote.yes_ask_cents is None and quote.no_ask_cents is None:
        print(f"{ticker}: skipped; no usable top-of-book quotes")
        return None

    intents: list[OrderIntent] = []
    if quote.yes_ask_cents is not None and quote.yes_ask_size >= config.min_top_ask_contracts:
        fee = estimated_taker_fee_cents(quote.yes_ask_cents, float(market.get("fee_multiplier") or 1))
        yes_edge = estimate.yes_probability_cents - quote.yes_ask_cents - fee - config.edge_buffer_cents
        if (
            config.min_yes_ask_cents <= quote.yes_ask_cents <= config.max_yes_ask_cents
            and yes_edge >= config.min_edge_cents
        ):
            intents.append(
                OrderIntent(
                    ticker=ticker,
                    side="bid",
                    count=order_count,
                    price_cents=quote.yes_ask_cents,
                    expected_edge_cents=yes_edge,
                    close_time=close_time_from_market(market),
                )
            )

    if quote.no_ask_cents is not None and quote.no_ask_size >= config.min_top_ask_contracts:
        no_probability = 100 - estimate.yes_probability_cents
        fee = estimated_taker_fee_cents(quote.no_ask_cents, float(market.get("fee_multiplier") or 1))
        no_edge = no_probability - quote.no_ask_cents - fee - config.edge_buffer_cents
        if no_edge >= config.min_edge_cents:
            intents.append(
                OrderIntent(
                    ticker=ticker,
                    side="paper_no",
                    count=order_count,
                    price_cents=quote.no_ask_cents,
                    expected_edge_cents=no_edge,
                    close_time=close_time_from_market(market),
                )
            )

    diagnostic = (
        f"model_yes={estimate.yes_probability_cents:.1f}c "
        f"spot={estimate.spot:.2f} target={estimate.target:.2f} "
        f"vol={estimate.annualized_vol:.1%} t={estimate.minutes_to_close:.1f}m "
        f"yes_ask={quote.yes_ask_cents} no_ask={quote.no_ask_cents}"
    )
    if not intents:
        print(f"{ticker}: no edge; {diagnostic}")
        return None
    selected = max(intents, key=lambda intent: intent.expected_edge_cents)
    print(f"{ticker}: signal; {diagnostic}")
    return selected
