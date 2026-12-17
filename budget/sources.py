"""Шаги синхронизации и источники активов.

Каждый шаг синхронизации — объект с одним интерфейсом SyncStep.run(conn, progress) → сообщение.
Источники активов (Binance, скины, акции) — адаптеры: у коннекторов разные интерфейсы (класс Binance с балансами
по кошелькам, функции CSFloat и Steam, котировки yfinance), а наружу каждый источник отдаёт одно и то же —
список Holding, который сохраняется в таблицу holdings.
"""
from __future__ import annotations

import sqlite3
from abc import ABC, abstractmethod

from . import analytics
from .connectors import fx_nbk, quotes
from .connectors.binance import DEFAULT_BASE, Binance
from .db import get_setting
from .holdings import Holding, kzt, save_holdings, total_kzt
from .repositories import StockPositionRepository
from .secrets import KeyStore
from .skin_pricing import CSFloatInventoryValuation, Progress, SkinValuation, SteamListingsValuation, ValuationUnavailable

DUST_KZT = 1   # крипту дешевле 1 ₸ не храним


class Skipped(Exception):
    """Шаг пропущен (например, нет ключа) — это не ошибка; текст исключения уходит пользователю."""


class SyncStep(ABC):
    """Шаг синхронизации. run_all() знает только этот интерфейс, а не конкретные коннекторы."""
    name: str   # название шага в интерфейсе и в журнале синхронизации

    @abstractmethod
    def run(self, conn: sqlite3.Connection, progress: Progress | None = None) -> str:
        """Выполнить шаг и вернуть короткий итог для пользователя. Ошибка — исключение."""


class AssetSource(SyncStep):
    """Источник активов одного класса: получить позиции → сохранить снимок → вернуть итог."""
    asset_class: str   # crypto | skins | stocks

    def run(self, conn, progress=None):
        try:
            holdings, message = self.fetch(conn, progress)
        except Skipped as skipped:
            return str(skipped)
        save_holdings(conn, self.asset_class, holdings)
        return message

    @abstractmethod
    def fetch(self, conn: sqlite3.Connection, progress: Progress | None) -> tuple[list[Holding], str]:
        """Позиции и итог для пользователя."""


class FxRatesStep(SyncStep):
    """Курсы Нацбанка: не активы, но нужны остальным шагам для пересчёта в тенге."""
    name = "Курсы Нацбанка"

    def run(self, conn, progress=None):
        rates = fx_nbk.update(conn)
        return f"USD {rates['USD']:.2f} ₸, EUR {rates.get('EUR', 0):.2f} ₸"


class BinanceSource(AssetSource):
    """Адаптер к клиенту Binance: балансы по кошелькам × цены в долларах → позиции в тенге."""
    name = "Binance"
    asset_class = "crypto"

    def __init__(self, keys: KeyStore) -> None:
        self.keys = keys

    def fetch(self, conn, progress):
        key, secret = self.keys.get("binance_api_key"), self.keys.get("binance_api_secret")
        if not key or not secret:
            raise Skipped("пропущено: нет ключа Binance")
        api = Binance(key, secret, get_setting(conn, "binance_base_url", DEFAULT_BASE))
        balances, warnings = api.balances()
        prices = api.prices_usd(list(balances))
        usd = fx_nbk.rate(conn, "USD")
        holdings = []
        for asset, wallets in balances.items():
            quantity = sum(wallets.values())
            price = prices.get(asset)
            value_kzt = quantity * price * usd if price is not None and usd else None
            if value_kzt is not None and value_kzt < DUST_KZT:
                continue
            holdings.append(Holding(asset, quantity, price, "USD", value_kzt, {"wallets": wallets}))
        message = f"активов: {len(holdings)}, всего {kzt(total_kzt(holdings))}"
        return holdings, message + (f" (не удалось: {'; '.join(warnings)})" if warnings else "")


class SkinsSource(AssetSource):
    """Скины CS2. Как оценивать, решают стратегии: основная и запасная (если основная недоступна)."""
    name = "Скины CS2"
    asset_class = "skins"

    def __init__(self, keys: KeyStore, primary: SkinValuation | None = None, fallback: SkinValuation | None = None):
        self.keys = keys
        self.primary = primary or CSFloatInventoryValuation()
        self.fallback = fallback or SteamListingsValuation()

    def fetch(self, conn, progress):
        api_key = self.keys.get("csfloat_api_key")
        if not api_key:
            raise Skipped("пропущено: нет ключа CSFloat")
        usd = fx_nbk.rate(conn, "USD") or fx_nbk.update(conn)["USD"]
        try:
            holdings, details = self.primary.value(conn, api_key, usd, progress)
            return holdings, f"{self.primary.label}: {details}"
        except ValuationUnavailable as primary_failed:
            reason = str(primary_failed)
        try:
            holdings, details = self.fallback.value(conn, api_key, usd, progress)
        except ValuationUnavailable as fallback_failed:
            raise RuntimeError(f"{self.primary.label} не отдал инвентарь ({reason}), а {fallback_failed}") from None
        return holdings, f"{self.fallback.label} (запасной путь: {reason}): {details}"


class StocksSource(AssetSource):
    """Адаптер к котировкам yfinance и ручным ценам: позиции из stock_positions × цена."""
    name = "Акции"
    asset_class = "stocks"

    def fetch(self, conn, progress):
        us = StockPositionRepository(conn).us_tickers()
        prices = quotes.last_prices(us) if us else {}
        holdings = [
            Holding(v["ticker"], v["quantity"], v["price"], v["currency"], v["value_kzt"],
                    {"market": v["market"], "price_date": v["price_date"], "avg_price": v["avg_price"], "name": v["name"]})
            for v in analytics.stocks_valuation(conn, prices)
        ]
        missing = [t for t in us if t not in prices]
        message = f"позиций: {len(holdings)}, всего {kzt(total_kzt(holdings))}"
        return holdings, message + (f"; нет котировки: {', '.join(missing)}" if missing else "")


def default_steps(keys: KeyStore) -> list[SyncStep]:
    """Шаги синхронизации по порядку: сначала курсы (по ним считаются остальные)."""
    return [FxRatesStep(), BinanceSource(keys), SkinsSource(keys), StocksSource()]
