"""Шаги синхронизации и источники активов.

Каждый шаг синхронизации — объект с одним интерфейсом SyncStep.run(conn, progress) → сообщение.
Источники активов (Binance, скины, акции) — адаптеры: у коннекторов разные интерфейсы (класс Binance с балансами
по кошелькам, функции CSFloat и Steam, котировки yfinance), а наружу каждый источник отдаёт одно и то же —
список Holding, который сохраняется в таблицу holdings.
"""
from __future__ import annotations

import sqlite3
import time
from abc import ABC, abstractmethod
from datetime import date
from typing import Callable

import requests

from . import analytics, secrets
from .connectors import csfloat, fx_nbk, quotes, steam
from .connectors.binance import DEFAULT_BASE, Binance
from .db import get_setting
from .holdings import Holding, kzt, save_holdings, total_kzt

Progress = Callable[[float, str], None]   # (доля от 0 до 1, текущий предмет)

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

    def fetch(self, conn, progress):
        key, secret = secrets.get("binance_api_key"), secrets.get("binance_api_secret")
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
    """Скины CS2: инвентарь CSFloat с оценкой, а если CSFloat недоступен — Steam + цены листингов CSFloat."""
    name = "Скины CS2"
    asset_class = "skins"

    def fetch(self, conn, progress):
        api_key = secrets.get("csfloat_api_key")
        if not api_key:
            raise Skipped("пропущено: нет ключа CSFloat")
        usd = fx_nbk.rate(conn, "USD") or fx_nbk.update(conn)["USD"]

        # Основной путь: CSFloat отдаёт инвентарь владельца ключа одним запросом, с оценкой каждого предмета
        try:
            inventory = csfloat.my_inventory(api_key)
        except (csfloat.CSFloatError, requests.RequestException) as e:
            inventory, fallback_reason = None, str(e)
        if inventory is not None:
            groups: dict[str, dict] = {}
            for it in inventory:
                g = groups.setdefault(it["name"], {"count": 0, "cents": 0, "priced": 0, "type": it["type"]})
                g["count"] += 1
                if it["price_cents"] is not None:
                    g["cents"] += it["price_cents"]
                    g["priced"] += 1
            holdings, unpriced = [], 0
            for name, g in groups.items():
                if not g["priced"]:
                    unpriced += g["count"]
                    continue
                # у части предметов может не быть оценки — считаем их по средней цене остальных того же названия
                avg = g["cents"] / g["priced"] / 100
                holdings.append(Holding(name, g["count"], avg, "USD", avg * g["count"] * usd,
                                        {"type": g["type"], "source": "CSFloat"}))
            n = sum(g["count"] for g in groups.values())
            return holdings, (f"CSFloat: предметов {n} ({len(groups)} названий), всего {kzt(total_kzt(holdings))}"
                              + (f", без оценки: {unpriced}" if unpriced else ""))

        # Запасной путь: инвентарь из Steam + минимальная цена предложения на CSFloat по каждому названию
        steam_id = get_setting(conn, "steam_id")
        if not steam_id:
            raise RuntimeError(f"CSFloat не отдал инвентарь ({fallback_reason}), а SteamID для запасного пути не указан")
        items = steam.fetch_inventory(steam_id)
        today = date.today().isoformat()
        http = requests.Session()
        holdings, unpriced = [], []
        for i, it in enumerate(items):
            name = it["market_hash_name"]
            if progress:
                progress(i / max(len(items), 1), name)
            cached = conn.execute(
                "SELECT price_usd FROM skin_prices WHERE market_hash_name = ? AND date = ?", (name, today)
            ).fetchone()
            if cached:
                price = cached["price_usd"]
            else:
                # Медали и монеты продать нельзя — не тратим на них запросы.
                # Остальное спрашиваем всегда: предметы под трейд-защитой временно «не продаются», но стоят денег.
                if any(w in it["type"] for w in ("Collectible", "Medal")):
                    price = None
                else:
                    price = csfloat.lowest_price_usd(name, api_key, http)
                    time.sleep(1.2)
                conn.execute(
                    "INSERT OR REPLACE INTO skin_prices(market_hash_name, date, price_usd) VALUES (?, ?, ?)",
                    (name, today, price),
                )
                conn.commit()
            if price is None:
                unpriced.append(name)
                continue
            holdings.append(Holding(name, it["count"], price, "USD", price * it["count"] * usd,
                                    {"type": it["type"], "tradable": it["tradable"], "source": "Steam + листинги CSFloat"}))
        return holdings, (f"Steam + CSFloat (запасной путь: {fallback_reason}): с ценой {len(holdings)}, "
                          f"без цены {len(unpriced)}, всего {kzt(total_kzt(holdings))}")


class StocksSource(AssetSource):
    """Адаптер к котировкам yfinance и ручным ценам: позиции из stock_positions × цена."""
    name = "Акции"
    asset_class = "stocks"

    def fetch(self, conn, progress):
        us = [r["ticker"] for r in conn.execute("SELECT ticker FROM stock_positions WHERE market = 'US'")]
        prices = quotes.last_prices(us) if us else {}
        holdings = [
            Holding(v["ticker"], v["quantity"], v["price"], v["currency"], v["value_kzt"],
                    {"market": v["market"], "price_date": v["price_date"], "avg_price": v["avg_price"], "name": v["name"]})
            for v in analytics.stocks_valuation(conn, prices)
        ]
        missing = [t for t in us if t not in prices]
        message = f"позиций: {len(holdings)}, всего {kzt(total_kzt(holdings))}"
        return holdings, message + (f"; нет котировки: {', '.join(missing)}" if missing else "")
