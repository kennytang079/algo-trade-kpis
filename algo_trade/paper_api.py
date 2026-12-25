"""Narrow clients for Alpaca Paper, IEX market data, and public Kalshi data."""

import json
import os
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .fomc import EASTERN


PAPER = "https://paper-api.alpaca.markets"
DATA = "https://data.alpaca.markets"
KALSHI = "https://external-api.kalshi.com/trade-api/v2"
SYMBOL = "IEF"
TERMINAL_ORDERS = {"filled", "canceled", "expired", "rejected", "replaced"}


class ApiError(RuntimeError):
    def __init__(self, status, method, path):
        self.status = status
        super().__init__(f"{method} {path} returned HTTP {status}" if status else f"{method} {path} unavailable")


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def request(host, path, *, query=None, headers=None, method="GET", payload=None, missing=False):
    url = host + path + ("?" + urlencode(query) if query else "")
    body = json.dumps(payload).encode() if payload is not None else None
    req = Request(url, data=body, method=method,
                  headers={"Accept": "application/json", "Content-Type": "application/json", **(headers or {})})
    try:
        with build_opener(RejectRedirects()).open(req, timeout=6) as response:
            raw = response.read()
    except HTTPError as exc:
        if missing and exc.code == 404:
            return None
        raise ApiError(exc.code, method, path) from None
    except (URLError, OSError):
        raise ApiError(None, method, path) from None
    return json.loads(raw, parse_float=Decimal) if raw else None


class PaperBroker:
    def __init__(self, *, allow_orders=False, credentials=None):
        key, secret = credentials or (os.environ.get("ALPACA_PAPER_API_KEY_ID"),
                                      os.environ.get("ALPACA_PAPER_API_SECRET_KEY"))
        if not key or not secret:
            raise ValueError("Set ALPACA_PAPER_API_KEY_ID and ALPACA_PAPER_API_SECRET_KEY for the paper account")
        self.headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
        self.allow_orders = allow_orders

    def paper(self, path, *, method="GET", **kwargs):
        if method != "GET" and not self.allow_orders:
            raise ValueError("Order writes require --submit-paper-orders")
        return request(PAPER, "/v2" + path, headers=self.headers, method=method, **kwargs)

    def account_details(self):
        account = self.paper("/account")
        if (account["status"] != "ACTIVE" or account.get("trading_blocked") or account.get("trades_blocked")
                or account.get("account_blocked")):
            raise ValueError("The Alpaca paper account is inactive or blocked")
        return account

    def account(self):
        account = self.account_details()
        asset = self.paper(f"/assets/{SYMBOL}")
        if asset["symbol"] != SYMBOL or not asset["tradable"]:
            raise ValueError(f"{SYMBOL} is unavailable for paper trading")
        return account["id"]

    def session_and_previous(self, day):
        calendar = self.calendar(day - timedelta(days=10), day)
        sessions = sorted(calendar, key=lambda row: row["date"])
        if len(sessions) < 2 or sessions[-1]["date"] != day.isoformat():
            raise ValueError("The meeting date needs a regular Alpaca session and a previous session")
        return sessions[-1], date.fromisoformat(sessions[-2]["date"])

    def calendar(self, start, end):
        return self.paper("/calendar", query={"start": start.isoformat(), "end": end.isoformat()})

    def portfolio_history(self, start, end):
        return self.paper("/account/portfolio/history", query={"start": start.isoformat(),
                          "end": end.isoformat(), "timeframe": "1D"})

    def positions(self):
        return self.paper("/positions")

    def position(self):
        position = self.paper(f"/positions/{SYMBOL}", missing=True)
        return Decimal(position["qty"]) if position else Decimal(0)

    def open_orders(self):
        return self.paper("/orders", query={"status": "open", "symbols": SYMBOL})

    def is_open(self):
        return self.paper("/clock")["is_open"] is True

    def order(self, client_id):
        return self.paper("/orders:by_client_order_id", query={"client_order_id": client_id}, missing=True)

    def place(self, client_id, side, shares):
        if side not in {"buy", "sell"} or not isinstance(shares, int) or not 1 <= shares <= 100:
            raise ValueError("Paper orders are limited to 1–100 IEF shares")
        return self.paper("/orders", method="POST", payload={"symbol": SYMBOL, "qty": str(shares),
                          "side": side, "type": "market", "time_in_force": "day",
                          "extended_hours": False, "client_order_id": client_id})

    def cancel(self, order_id):
        return self.paper("/orders/" + quote(order_id, safe=""), method="DELETE", missing=True)

    def latest_quote(self):
        return request(DATA, f"/v2/stocks/{SYMBOL}/quotes/latest", headers=self.headers,
                       query={"feed": "iex"})["quote"]


def market_for(day):
    ticker = f"KXFEDDECISION-{day.strftime('%y%b').upper()}-C25"
    market = request(KALSHI, f"/markets/{ticker}", missing=True)
    if market is None:
        return None
    item = market["market"]
    if (item["ticker"] != ticker or not re.search(r"\bcut of 25\s*bps\b", item["rules_primary"], re.I)
            or datetime.fromisoformat(item["close_time"]).astimezone(EASTERN).date() != day):
        raise ValueError("Kalshi contract terms do not match the configured exact 25 bp cut meeting")
    return ticker


def cutoff_candle(ticker, cutoff, max_age):
    if not ticker:
        return None
    end = int(cutoff.timestamp())
    data = request(KALSHI, f"/series/KXFEDDECISION/markets/{ticker}/candlesticks",
                   query={"start_ts": end - 60 * (max_age + 1), "end_ts": end, "period_interval": 1},
                   missing=True)
    eligible = []
    for row in data["candlesticks"] if data else []:
        at = row["end_period_ts"]
        bid, ask = (row[side].get("close_dollars", row[side].get("close")) for side in ("yes_bid", "yes_ask"))
        if not end - max_age * 60 <= at <= end - 60 or bid is None or ask is None:
            continue
        bid, ask = Decimal(bid), Decimal(ask)
        if 0 <= bid <= ask <= 1 and ask > 0:
            eligible.append((at, bid, ask))
    if eligible:
        at, bid, ask = max(eligible)
        return {"end_epoch": at, "bid": str(bid), "ask": str(ask), "mid": str((bid + ask) / 2)}
    return None
