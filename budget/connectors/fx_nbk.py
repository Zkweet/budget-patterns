"""Официальные курсы Национального банка РК (тенге за единицу валюты)."""
from __future__ import annotations

import sqlite3
import xml.etree.ElementTree as ET
from datetime import date

import requests

from . import USER_AGENT

URL = "https://nationalbank.kz/rss/get_rates.cfm"

# Стейблкоины считаем по курсу доллара
USD_PEGGED = {"USDT", "USDC", "FDUSD", "TUSD", "DAI", "BUSD"}


def fetch_rates(day: date) -> dict[str, float]:
    resp = requests.get(
        URL, params={"fdate": day.strftime("%d.%m.%Y")}, headers={"User-Agent": USER_AGENT}, timeout=20
    )
    resp.raise_for_status()
    root = ET.fromstring(resp.content)
    rates: dict[str, float] = {}
    for item in root.iter("item"):
        code = (item.findtext("title") or "").strip().upper()
        value = (item.findtext("description") or "").strip().replace(",", ".")
        quant = (item.findtext("quant") or "1").strip() or "1"
        if code and value:
            rates[code] = float(value) / float(quant)
    if "USD" not in rates:
        raise ValueError("Нацбанк не вернул курс USD")
    return rates


def update(conn: sqlite3.Connection, day: date | None = None) -> dict[str, float]:
    day = day or date.today()
    rates = fetch_rates(day)
    save_rates(conn, day, rates)
    return rates


def save_rates(conn: sqlite3.Connection, day: date, rates: dict[str, float]) -> None:
    """Курсы на день: {валюта: тенге за 1 единицу}. Повторная запись за тот же день заменяет курс."""
    conn.executemany(
        "INSERT OR REPLACE INTO fx_rates(date, currency, rate_kzt) VALUES (?, ?, ?)",
        [(day.isoformat(), c, r) for c, r in rates.items()],
    )


def rate(conn: sqlite3.Connection, currency: str, on: str | None = None) -> float | None:
    """Курс на дату (или ближайший более ранний). Если раньше нет — ближайший более поздний."""
    currency = currency.upper()
    if currency == "KZT":
        return 1.0
    if currency in USD_PEGGED:
        currency = "USD"
    on = on or date.today().isoformat()
    row = conn.execute(
        "SELECT rate_kzt FROM fx_rates WHERE currency = ? AND date <= ? ORDER BY date DESC LIMIT 1",
        (currency, on),
    ).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT rate_kzt FROM fx_rates WHERE currency = ? ORDER BY date ASC LIMIT 1", (currency,)
        ).fetchone()
    return row["rate_kzt"] if row else None


def to_kzt(conn: sqlite3.Connection, amount: float, currency: str, on: str | None = None) -> float | None:
    r = rate(conn, currency, on)
    return None if r is None else amount * r
