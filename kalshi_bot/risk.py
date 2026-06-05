from __future__ import annotations

import datetime as dt
from dataclasses import dataclass


@dataclass(frozen=True)
class RiskConfig:
    max_order_contracts: int
    max_position_contracts_per_market: int
    max_daily_loss_dollars: float
    block_market_prefixes: list[str]
    block_yes_within_minutes_of_close: int
    allow_live_trading: bool
    min_net_edge_cents: float = 2.0


@dataclass
class RiskState:
    daily_realized_pnl_dollars: float = 0.0
    positions: dict[str, int] | None = None

    def __post_init__(self) -> None:
        if self.positions is None:
            self.positions = {}


@dataclass(frozen=True)
class OrderIntent:
    ticker: str
    side: str  # "bid" buys YES; "paper_no" is a paper-only NO signal.
    count: int
    price_cents: int
    expected_edge_cents: float
    close_time: dt.datetime | None = None


class RiskManager:
    def __init__(self, config: RiskConfig, state: RiskState | None = None):
        self.config = config
        self.state = state or RiskState()

    def approve(self, intent: OrderIntent, *, live: bool) -> tuple[bool, str]:
        if live and not self.config.allow_live_trading:
            return False, "live trading disabled by config"
        if live and intent.side == "paper_no":
            return False, "NO signals are paper-only until live order mapping is implemented"
        if self.state.daily_realized_pnl_dollars <= -abs(self.config.max_daily_loss_dollars):
            return False, "daily stop-loss reached"
        if any(intent.ticker.startswith(prefix) for prefix in self.config.block_market_prefixes):
            return False, "blocked market prefix"
        if intent.count > self.config.max_order_contracts:
            return False, "order count exceeds limit"
        current_position = self.state.positions.get(intent.ticker, 0)
        if current_position + intent.count > self.config.max_position_contracts_per_market:
            return False, "market position limit exceeded"
        if intent.side == "bid" and intent.close_time:
            minutes_left = (intent.close_time - dt.datetime.now(tz=dt.UTC)).total_seconds() / 60
            if minutes_left < self.config.block_yes_within_minutes_of_close:
                return False, "too close to market close for a YES buy"
        if intent.expected_edge_cents <= 0:
            return False, "no positive expected edge"
        if intent.expected_edge_cents < self.config.min_net_edge_cents:
            return False, "net edge below risk threshold"
        return True, "approved"
