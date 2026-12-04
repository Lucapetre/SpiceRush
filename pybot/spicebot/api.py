"""REST client: one keep-alive session per thread, rate-limit handling and a
server-clock estimate (auction deadlines are server epoch milliseconds)."""
from __future__ import annotations

import email.utils
import logging
import math
import threading
import time
from typing import Any

import requests

log = logging.getLogger("spicebot.api")


class ApiError(Exception):
    def __init__(self, status: int, code: str | None = None, message: str = "",
                 retry_after_ms: int | None = None, body: Any = None):
        super().__init__(f"HTTP {status} {code or ''} {message}".strip())
        self.status = status
        self.code = code
        self.message = message
        self.retry_after_ms = retry_after_ms
        self.body = body


class ClockSync:
    """Bounds on offset = server_time - local_time, in seconds.

    The HTTP Date header (1 s resolution) gives both bounds; the opening of an
    auction round (deadline minus round length) gives a lower bound.
    """

    def __init__(self) -> None:
        self.low = -math.inf
        self.high = math.inf
        self._lock = threading.Lock()

    def observe_date(self, date_header: str, t_send: float, t_recv: float) -> None:
        try:
            server_ts = email.utils.parsedate_to_datetime(date_header).timestamp()
        except (TypeError, ValueError):
            return
        with self._lock:
            self.low = max(self.low, server_ts - t_recv)
            self.high = min(self.high, server_ts + 1.0 - t_send)
            self._repair()

    def observe_lower_bound(self, server_ts: float, t_recv: float) -> None:
        with self._lock:
            self.low = max(self.low, server_ts - t_recv)
            self._repair()

    def _repair(self) -> None:
        # A local clock jump makes the bounds inconsistent: forget the old ones.
        if self.low > self.high + 0.05:
            self.low, self.high = self.high - 1.0, math.inf

    @property
    def offset(self) -> float:
        lo, hi = self.low, self.high
        if math.isfinite(lo) and math.isfinite(hi):
            return (lo + hi) / 2
        if math.isfinite(lo):
            return lo + 0.1
        if math.isfinite(hi):
            return hi - 0.5
        return 0.0

    @property
    def uncertainty(self) -> float:
        lo, hi = self.low, self.high
        if math.isfinite(lo) and math.isfinite(hi):
            return max(0.0, (hi - lo) / 2)
        return 0.5

    def server_now(self) -> float:
        return time.time() + self.offset


class Api:
    def __init__(self, base_url: str, api_key: str, clock: ClockSync, timeout: float = 6.0):
        self.base = base_url.rstrip("/")
        self.key = api_key
        self.clock = clock
        self.timeout = timeout
        self.rtt = 0.05
        self._local = threading.local()

    def _session(self) -> requests.Session:
        s = getattr(self._local, "session", None)
        if s is None:
            s = requests.Session()
            s.headers.update({"X-Api-Key": self.key, "Accept": "application/json",
                              "User-Agent": "spicebot/1.0"})
            self._local.session = s
        return s

    @staticmethod
    def _error(r: requests.Response) -> ApiError:
        code, message, retry_ms, body = None, "", None, None
        try:
            body = r.json()
            if isinstance(body, dict):
                code = body.get("code")
                message = body.get("error") or (str(body.get("errors")) if body.get("errors") else "")
                if body.get("retryAfterMs") is not None:
                    retry_ms = int(body["retryAfterMs"])
        except ValueError:
            message = r.text[:200]
        if retry_ms is None and r.headers.get("Retry-After"):
            try:
                retry_ms = int(float(r.headers["Retry-After"]) * 1000)
            except ValueError:
                pass
        return ApiError(r.status_code, code, message, retry_ms, body)

    def request(self, method: str, path: str, body: Any = None, *, retries: int = 2,
                idempotent: bool = True, timeout: float | None = None) -> Any:
        """Send a request. 429s are retried after Retry-After. Network errors and
        5xx are retried only for idempotent requests (a repeated contract POST
        would charge twice)."""
        attempt = 0
        while True:
            t0 = time.time()
            try:
                r = self._session().request(method, self.base + path, json=body,
                                            timeout=timeout or self.timeout)
            except requests.RequestException as e:
                if idempotent and attempt < retries:
                    attempt += 1
                    time.sleep(0.15 * attempt)
                    continue
                raise ApiError(0, "NETWORK", str(e)) from e
            t1 = time.time()
            self.rtt = 0.8 * self.rtt + 0.2 * (t1 - t0)
            date = r.headers.get("Date")
            if date:
                self.clock.observe_date(date, t0, t1)
            if r.status_code < 400:
                if not r.content:
                    return None
                try:
                    return r.json()
                except ValueError:
                    return None
            err = self._error(r)
            if attempt < retries and (r.status_code == 429 or (idempotent and r.status_code >= 500)):
                attempt += 1
                wait = (err.retry_after_ms or 300 * attempt) / 1000.0
                log.debug("%s %s -> %s, retrying in %.2fs", method, path, r.status_code, wait)
                time.sleep(min(wait, 5.0))
                continue
            raise err

    # --- reads ---
    def me(self) -> dict:
        return self.request("GET", "/teams/me")

    def game_state(self) -> dict:
        return self.request("GET", "/game/state")

    def store(self, store_id: int) -> dict:
        return self.request("GET", f"/stores/{store_id}")

    def suppliers(self) -> list[dict]:
        return self.request("GET", "/suppliers")

    def leaderboard(self) -> list[dict]:
        return self.request("GET", "/leaderboard")

    def game_map(self) -> dict:
        return self.request("GET", "/game/map")

    # --- writes ---
    def set_display_name(self, name: str) -> dict:
        return self.request("PUT", "/teams/me", {"displayName": name}, retries=0)

    def bid(self, round_id: int, amount: int) -> None:
        # No automatic retry: every attempt consumes the bid cooldown.
        self.request("POST", "/auction/bid", {"roundId": int(round_id), "amount": int(amount)},
                     retries=0, idempotent=False, timeout=3.0)

    def submit_contract(self, supplier_id: int, store_id: int, qty: int, price: int,
                        duration: int) -> None:
        self.request("POST", "/contracts", {
            "supplierId": int(supplier_id), "storeId": int(store_id),
            "quantityPerTick": int(qty), "offeredPrice": int(price),
            "durationTicks": int(duration)}, retries=1, idempotent=False)

    def cancel_contract(self, contract_id: int) -> None:
        self.request("DELETE", f"/contracts/{int(contract_id)}", retries=1, idempotent=False)

    def set_price(self, store_id: int, price: int, category: str = "PRODUCE",
                  tier: str = "STANDARD") -> None:
        self.request("PUT", f"/stores/{int(store_id)}/pricing", {
            "productCategory": category, "qualityTier": tier, "price": int(price)})
