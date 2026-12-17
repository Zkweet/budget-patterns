"""Стратегии оценки скинов CS2. У обеих один интерфейс SkinValuation, SkinsSource выбирает, какую применить.

- CSFloatInventoryValuation — основная: CSFloat отдаёт инвентарь владельца ключа одним запросом, с оценкой
  каждого предмета.
- SteamListingsValuation — запасная: инвентарь из открытого профиля Steam + минимальная цена «купить сейчас»
  на CSFloat по каждому названию (медленно: запрос на каждое название, цены кешируются на день).
"""
from __future__ import annotations

import sqlite3
import time
from abc import ABC, abstractmethod
from datetime import date
from typing import Callable

import requests

from .connectors import csfloat, steam
from .db import get_setting
from .holdings import Holding, kzt, total_kzt

Progress = Callable[[float, str], None]   # (доля от 0 до 1, текущий предмет)

LISTING_REQUEST_PAUSE = 1.2               # секунд между запросами цен, чтобы CSFloat не ограничил частоту
UNSELLABLE_TYPES = ("Collectible", "Medal")   # медали и монеты продать нельзя — цену не спрашиваем


class ValuationUnavailable(Exception):
    """Стратегия не может оценить скины (нет доступа, нет настроек) — можно попробовать другую."""


class SkinValuation(ABC):
    label: str   # откуда цены — для сообщения пользователю

    @abstractmethod
    def value(self, conn: sqlite3.Connection, api_key: str, usd: float,
              progress: Progress | None) -> tuple[list[Holding], str]:
        """Позиции со стоимостью в тенге и подробности для сообщения."""


class CSFloatInventoryValuation(SkinValuation):
    label = "CSFloat"

    def value(self, conn, api_key, usd, progress):
        try:
            inventory = csfloat.my_inventory(api_key)
        except (csfloat.CSFloatError, requests.RequestException) as e:
            raise ValuationUnavailable(str(e)) from e
        groups: dict[str, dict] = {}
        for item in inventory:
            group = groups.setdefault(item["name"], {"count": 0, "cents": 0, "priced": 0, "type": item["type"]})
            group["count"] += 1
            if item["price_cents"] is not None:
                group["cents"] += item["price_cents"]
                group["priced"] += 1
        holdings, unpriced = [], 0
        for name, group in groups.items():
            if not group["priced"]:
                unpriced += group["count"]
                continue
            # у части предметов может не быть оценки — считаем их по средней цене остальных того же названия
            average = group["cents"] / group["priced"] / 100
            holdings.append(Holding(name, group["count"], average, "USD", average * group["count"] * usd,
                                    {"type": group["type"], "source": "CSFloat"}))
        count = sum(group["count"] for group in groups.values())
        details = f"предметов {count} ({len(groups)} названий), всего {kzt(total_kzt(holdings))}"
        return holdings, details + (f", без оценки: {unpriced}" if unpriced else "")


class SteamListingsValuation(SkinValuation):
    label = "Steam + CSFloat"

    def value(self, conn, api_key, usd, progress):
        steam_id = get_setting(conn, "steam_id")
        if not steam_id:
            raise ValuationUnavailable("SteamID для запасного пути не указан")
        items = steam.fetch_inventory(steam_id)
        http = requests.Session()
        holdings, unpriced = [], []
        for i, item in enumerate(items):
            name = item["market_hash_name"]
            if progress:
                progress(i / max(len(items), 1), name)
            price = self._price(conn, item, api_key, http)
            if price is None:
                unpriced.append(name)
                continue
            holdings.append(Holding(name, item["count"], price, "USD", price * item["count"] * usd,
                                    {"type": item["type"], "tradable": item["tradable"], "source": "Steam + листинги CSFloat"}))
        return holdings, f"с ценой {len(holdings)}, без цены {len(unpriced)}, всего {kzt(total_kzt(holdings))}"

    def _price(self, conn: sqlite3.Connection, item: dict, api_key: str, http: requests.Session) -> float | None:
        """Цена в долларах из кеша на сегодня или с CSFloat (None — продать нельзя или нет предложений)."""
        name, today = item["market_hash_name"], date.today().isoformat()
        cached = conn.execute("SELECT price_usd FROM skin_prices WHERE market_hash_name = ? AND date = ?",
                              (name, today)).fetchone()
        if cached:
            return cached["price_usd"]
        # Предметы под трейд-защитой временно «не продаются», но стоят денег — их цену спрашиваем
        if any(word in item["type"] for word in UNSELLABLE_TYPES):
            price = None
        else:
            price = csfloat.lowest_price_usd(name, api_key, http)
            time.sleep(LISTING_REQUEST_PAUSE)
        conn.execute("INSERT OR REPLACE INTO skin_prices(market_hash_name, date, price_usd) VALUES (?, ?, ?)",
                     (name, today, price))
        conn.commit()
        return price
