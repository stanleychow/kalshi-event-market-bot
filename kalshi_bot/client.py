from __future__ import annotations

import base64
import datetime as dt
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding


class KalshiRateLimitError(RuntimeError):
    pass


@dataclass(frozen=True)
class KalshiCredentials:
    api_key_id: str
    private_key_pem: bytes

    @classmethod
    def from_env(cls, api_key_id_env: str, private_key_path_env: str) -> "KalshiCredentials":
        api_key_id = os.environ.get(api_key_id_env)
        private_key_path = os.environ.get(private_key_path_env)
        if not api_key_id or not private_key_path:
            raise RuntimeError(
                f"Set {api_key_id_env} and {private_key_path_env} before authenticated requests."
            )
        return cls(api_key_id=api_key_id, private_key_pem=Path(private_key_path).read_bytes())


class KalshiClient:
    def __init__(
        self,
        base_url: str,
        credentials: KalshiCredentials | None = None,
        timeout: int = 20,
        max_retries: int = 0,
    ):
        self.base_url = base_url.rstrip("/")
        self.credentials = credentials
        self.timeout = timeout
        self.max_retries = max_retries
        self.session = requests.Session()

    def get_markets(
        self,
        *,
        status: str = "open",
        limit: int = 100,
        cursor: str | None = None,
        series_ticker: str | None = None,
        min_close_ts: int | None = None,
        mve_filter: str | None = "exclude",
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"status": status, "limit": limit}
        if cursor:
            params["cursor"] = cursor
        if series_ticker:
            params["series_ticker"] = series_ticker
        if min_close_ts:
            params["min_close_ts"] = min_close_ts
        if mve_filter:
            params["mve_filter"] = mve_filter
        return self._request("GET", "/markets", params=params, auth=False)

    def get_market(self, ticker: str) -> dict[str, Any]:
        return self._request("GET", f"/markets/{ticker}", auth=False)

    def get_orderbook(self, ticker: str) -> dict[str, Any]:
        return self._request("GET", f"/markets/{ticker}/orderbook", auth=False)

    def get_balance(self) -> dict[str, Any]:
        return self._request("GET", "/portfolio/balance", auth=True)

    def get_positions(self, *, count_filter: str = "position", limit: int = 100) -> dict[str, Any]:
        return self._request(
            "GET",
            "/portfolio/positions",
            params={"count_filter": count_filter, "limit": limit},
            auth=True,
        )

    def get_orders(self, *, status: str = "resting", limit: int = 100) -> dict[str, Any]:
        return self._request(
            "GET",
            "/portfolio/orders",
            params={"status": status, "limit": limit},
            auth=True,
        )

    def cancel_order(self, order_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"/portfolio/events/orders/{order_id}", auth=True)

    def create_order(
        self,
        *,
        ticker: str,
        side: str,
        count: int,
        price_cents: int,
        client_order_id: str,
        post_only: bool = True,
    ) -> dict[str, Any]:
        payload = {
            "ticker": ticker,
            "client_order_id": client_order_id,
            "side": side,
            "count": f"{count:.2f}",
            "price": f"{price_cents / 100:.4f}",
            "time_in_force": "good_till_canceled",
            "self_trade_prevention_type": "taker_at_cross",
            "post_only": post_only,
            "cancel_order_on_pause": True,
            "reduce_only": False,
        }
        return self._request("POST", "/portfolio/events/orders", json_body=payload, auth=True)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        auth: bool,
    ) -> dict[str, Any]:
        url = self.base_url + path
        headers = {"Content-Type": "application/json"}
        if auth:
            if not self.credentials:
                raise RuntimeError("Authenticated request requires KalshiCredentials.")
            headers.update(self._auth_headers(method, url))
        response = None
        for attempt in range(self.max_retries + 1):
            response = self.session.request(
                method,
                url,
                params=params,
                json=json_body,
                headers=headers,
                timeout=self.timeout,
            )
            if response.status_code != 429:
                break
            if attempt == self.max_retries:
                break
            retry_after = response.headers.get("Retry-After")
            if retry_after:
                sleep_seconds = float(retry_after)
            else:
                sleep_seconds = 30
            print(f"Rate limited on {method} {path}; sleeping {sleep_seconds:.0f}s")
            time.sleep(sleep_seconds)

        assert response is not None
        if response.status_code >= 400:
            if response.status_code == 429:
                raise KalshiRateLimitError(f"{method} {path} failed: {response.status_code} {response.text}")
            raise RuntimeError(f"{method} {path} failed: {response.status_code} {response.text}")
        if not response.text:
            return {}
        return response.json()

    def _auth_headers(self, method: str, url: str) -> dict[str, str]:
        assert self.credentials is not None
        timestamp_ms = str(int(dt.datetime.now(tz=dt.UTC).timestamp() * 1000))
        sign_path = urlparse(url).path
        message = f"{timestamp_ms}{method.upper()}{sign_path}".encode("utf-8")
        private_key = serialization.load_pem_private_key(self.credentials.private_key_pem, password=None)
        signature = private_key.sign(
            message,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
            hashes.SHA256(),
        )
        return {
            "KALSHI-ACCESS-KEY": self.credentials.api_key_id,
            "KALSHI-ACCESS-SIGNATURE": base64.b64encode(signature).decode("ascii"),
            "KALSHI-ACCESS-TIMESTAMP": timestamp_ms,
        }


def pretty_json(data: Any) -> str:
    return json.dumps(data, indent=2, sort_keys=True)
