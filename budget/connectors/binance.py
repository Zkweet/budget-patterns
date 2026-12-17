"""Балансы Binance через официальный API. Ключу достаточно права «чтение» — торговлю и вывод не включай."""
from __future__ import annotations

import hashlib
import hmac
import time
from collections import defaultdict
from urllib.parse import urlencode

import requests

from . import USER_AGENT

DEFAULT_BASE = "https://api.binance.com"
STABLES = {"USDT", "USDC", "FDUSD", "TUSD", "DAI", "BUSD"}


class BinanceError(RuntimeError):
    pass


class Binance:
    def __init__(self, api_key: str, api_secret: str, base_url: str = DEFAULT_BASE):
        self.key = api_key
        self.secret = api_secret.encode()
        self.base = base_url.rstrip("/")
        self.http = requests.Session()
        self.http.headers.update({"X-MBX-APIKEY": api_key, "User-Agent": USER_AGENT})
        self.offset_ms: int | None = None

    def _sync_time(self) -> None:
        """Часы ПК могут расходиться с Binance на секунду-другую, а Binance отклоняет запросы
        «из будущего» (ошибка -1021). Берём время сервера и считаем поправку."""
        t0 = time.time()
        resp = self.http.get(f"{self.base}/api/v3/time", timeout=10)
        resp.raise_for_status()
        t1 = time.time()
        self.offset_ms = int(resp.json()["serverTime"] - (t0 + t1) / 2 * 1000)

    def _signed(self, method: str, path: str, **params) -> object:
        if self.offset_ms is None:
            self._sync_time()
        for attempt in range(2):
            # −500 мс: метка чуть «в прошлом» безопасна (окно 10 с), а «в будущем» — нет
            params["timestamp"] = int(time.time() * 1000) + self.offset_ms - 500
            params["recvWindow"] = 10000
            query = urlencode(params)
            signature = hmac.new(self.secret, query.encode(), hashlib.sha256).hexdigest()
            resp = self.http.request(method, f"{self.base}{path}?{query}&signature={signature}", timeout=20)
            if resp.status_code == 400 and '"code":-1021' in resp.text.replace(" ", "") and attempt == 0:
                self._sync_time()
                continue
            if resp.status_code >= 400:
                raise BinanceError(f"{path}: HTTP {resp.status_code} {resp.text[:300]}")
            return resp.json()
        raise BinanceError(f"{path}: не удалось согласовать время с Binance")

    # --- кошельки -------------------------------------------------------------
    def spot(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for a in self._signed("POST", "/sapi/v3/asset/getUserAsset"):
            qty = sum(float(a.get(k, 0) or 0) for k in ("free", "locked", "freeze", "withdrawing"))
            if qty:
                out[a["asset"]] = qty
        return out

    def funding(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for a in self._signed("POST", "/sapi/v1/asset/get-funding-asset"):
            qty = sum(float(a.get(k, 0) or 0) for k in ("free", "locked", "freeze", "withdrawing"))
            if qty:
                out[a["asset"]] = qty
        return out

    def earn(self) -> dict[str, float]:
        out: dict[str, float] = defaultdict(float)
        for path, field in (
            ("/sapi/v1/simple-earn/flexible/position", "totalAmount"),
            ("/sapi/v1/simple-earn/locked/position", "amount"),
        ):
            page = 1
            while True:
                data = self._signed("GET", path, current=page, size=100)
                rows = data.get("rows", []) if isinstance(data, dict) else []
                for r in rows:
                    out[r["asset"]] += float(r.get(field, 0) or 0)
                if len(rows) < 100:
                    break
                page += 1
        return dict(out)

    def balances(self) -> tuple[dict[str, dict[str, float]], list[str]]:
        """{актив: {кошелёк: количество}} и список предупреждений (если какой-то кошелёк недоступен)."""
        result: dict[str, dict[str, float]] = defaultdict(dict)
        warnings: list[str] = []
        earn_ok = False
        for wallet, fn in (("Earn", self.earn), ("Spot", self.spot), ("Funding", self.funding)):
            try:
                data = fn()
            except (BinanceError, requests.RequestException) as e:
                warnings.append(f"{wallet}: {e}")
                continue
            if wallet == "Earn":
                earn_ok = True
            for asset, qty in data.items():
                # старые «LD»-токены Earn в спотовом кошельке — не считаем дважды
                if wallet == "Spot" and earn_ok and asset.startswith("LD") and len(asset) > 2:
                    continue
                result[asset][wallet] = result[asset].get(wallet, 0.0) + qty
        if not result and warnings:
            raise BinanceError("; ".join(warnings))
        return dict(result), warnings

    # --- цены -----------------------------------------------------------------
    def prices_usd(self, assets: list[str]) -> dict[str, float]:
        resp = self.http.get(f"{self.base}/api/v3/ticker/price", timeout=20)
        resp.raise_for_status()
        tick = {t["symbol"]: float(t["price"]) for t in resp.json()}
        out: dict[str, float] = {}
        btc = tick.get("BTCUSDT")
        for a in assets:
            if a in STABLES:
                out[a] = 1.0
            elif f"{a}USDT" in tick:
                out[a] = tick[f"{a}USDT"]
            elif f"{a}FDUSD" in tick:
                out[a] = tick[f"{a}FDUSD"]
            elif f"{a}BTC" in tick and btc:
                out[a] = tick[f"{a}BTC"] * btc
        return out
