from __future__ import annotations

import math
import statistics
import time
from dataclasses import dataclass
from typing import Any

import requests


SYMBOL_TO_COINBASE = {
    "BTC": "BTC-USD",
    "ETH": "ETH-USD",
    "SOL": "SOL-USD",
    "XRP": "XRP-USD",
    "DOGE": "DOGE-USD",
    "BNB": "BNB-USD",
    "HYPE": "HYPE-USD",
}


@dataclass(frozen=True)
class CryptoSnapshot:
    symbol: str
    spot: float
    annualized_vol: float
    source: str = "coinbase"


class CryptoData:
    def __init__(self, timeout: int = 10):
        self.timeout = timeout
        self.session = requests.Session()
        self._cache: dict[str, tuple[float, CryptoSnapshot]] = {}

    def snapshot(self, symbol: str) -> CryptoSnapshot:
        symbol = symbol.upper()
        now = time.time()
        cached = self._cache.get(symbol)
        if cached and now - cached[0] < 30:
            return cached[1]

        product_id = SYMBOL_TO_COINBASE[symbol]
        spot = self._spot(product_id)
        vol = self._annualized_vol(product_id)
        snap = CryptoSnapshot(symbol=symbol, spot=spot, annualized_vol=vol)
        self._cache[symbol] = (now, snap)
        return snap

    def _spot(self, product_id: str) -> float:
        url = f"https://api.exchange.coinbase.com/products/{product_id}/ticker"
        response = self.session.get(url, timeout=self.timeout)
        response.raise_for_status()
        return float(response.json()["price"])

    def _annualized_vol(self, product_id: str) -> float:
        url = f"https://api.exchange.coinbase.com/products/{product_id}/candles"
        response = self.session.get(url, params={"granularity": 60}, timeout=self.timeout)
        response.raise_for_status()
        candles: list[list[Any]] = response.json()
        closes = [float(candle[4]) for candle in sorted(candles)]
        returns = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes)) if closes[i - 1] > 0]
        if len(returns) < 20:
            return 0.80
        minute_vol = statistics.pstdev(returns)
        minutes_per_year = 365 * 24 * 60
        return max(0.05, min(3.00, minute_vol * math.sqrt(minutes_per_year)))
