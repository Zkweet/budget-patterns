"""Снимок активов: позиция Holding и её сохранение в таблицу holdings."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import date


@dataclass
class Holding:
    """Одна позиция в снимке активов: актив, количество и оценка."""
    asset: str
    quantity: float
    price: float | None
    price_ccy: str | None
    value_kzt: float | None
    extra: dict = field(default_factory=dict)


def kzt(amount: float) -> str:
    return f"{amount:,.0f}".replace(",", " ") + " ₸"


def total_kzt(holdings: list[Holding]) -> float:
    return sum(h.value_kzt or 0 for h in holdings)


def save_holdings(conn: sqlite3.Connection, asset_class: str, holdings: list[Holding]) -> None:
    """Снимок класса активов на сегодня заменяет предыдущий снимок за этот же день."""
    today = date.today().isoformat()
    conn.execute("DELETE FROM holdings WHERE date = ? AND asset_class = ?", (today, asset_class))
    conn.executemany(
        "INSERT INTO holdings(date, asset_class, asset, quantity, price, price_ccy, value_kzt, extra) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [(today, asset_class, h.asset, h.quantity, h.price, h.price_ccy, h.value_kzt,
          json.dumps(h.extra, ensure_ascii=False)) for h in holdings],
    )
