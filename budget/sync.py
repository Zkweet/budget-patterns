"""Синхронизация рыночных данных: курсы → крипта → скины → акции → снимок капитала.

Запуск по расписанию:  .venv\\Scripts\\python.exe -m budget.sync
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from datetime import date
from typing import Callable

import requests

from . import analytics, secrets
from .connectors import csfloat, fx_nbk, quotes, steam
from .connectors.binance import DEFAULT_BASE, Binance
from .db import get_setting, log_sync, session


def _kzt(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ") + " ₸"


def _save_holdings(conn: sqlite3.Connection, asset_class: str, rows: list[dict]) -> None:
    today = date.today().isoformat()
    conn.execute("DELETE FROM holdings WHERE date = ? AND asset_class = ?", (today, asset_class))
    conn.executemany(
        "INSERT INTO holdings(date, asset_class, asset, quantity, price, price_ccy, value_kzt, extra) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (today, asset_class, r["asset"], r["quantity"], r.get("price"), r.get("price_ccy"),
             r.get("value_kzt"), json.dumps(r.get("extra") or {}, ensure_ascii=False))
            for r in rows
        ],
    )


def sync_fx(conn: sqlite3.Connection) -> str:
    rates = fx_nbk.update(conn)
    return f"USD {rates['USD']:.2f} ₸, EUR {rates.get('EUR', 0):.2f} ₸"


def sync_crypto(conn: sqlite3.Connection) -> str:
    key, secret = secrets.get("binance_api_key"), secrets.get("binance_api_secret")
    if not key or not secret:
        return "пропущено: нет ключа Binance"
    api = Binance(key, secret, get_setting(conn, "binance_base_url", DEFAULT_BASE))
    balances, warnings = api.balances()
    prices = api.prices_usd(list(balances))
    usd = fx_nbk.rate(conn, "USD")
    rows = []
    for asset, wallets in balances.items():
        qty = sum(wallets.values())
        price = prices.get(asset)
        value_kzt = qty * price * usd if price is not None and usd else None
        if value_kzt is not None and value_kzt < 1:  # пыль меньше 1 ₸ не храним
            continue
        rows.append({"asset": asset, "quantity": qty, "price": price, "price_ccy": "USD",
                     "value_kzt": value_kzt, "extra": {"wallets": wallets}})
    _save_holdings(conn, "crypto", rows)
    total = sum(r["value_kzt"] or 0 for r in rows)
    msg = f"активов: {len(rows)}, всего {_kzt(total)}"
    return msg + (f" (не удалось: {'; '.join(warnings)})" if warnings else "")


def sync_skins(conn: sqlite3.Connection, progress: Callable[[float, str], None] | None = None) -> str:
    api_key = secrets.get("csfloat_api_key")
    if not api_key:
        return "пропущено: нет ключа CSFloat"
    usd = fx_nbk.rate(conn, "USD")
    if usd is None:
        usd = fx_nbk.update(conn)["USD"]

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
        rows, unpriced = [], 0
        for name, g in groups.items():
            if not g["priced"]:
                unpriced += g["count"]
                continue
            # у части предметов может не быть оценки — считаем их по средней цене остальных того же названия
            avg = g["cents"] / g["priced"] / 100
            rows.append({"asset": name, "quantity": g["count"], "price": avg, "price_ccy": "USD",
                         "value_kzt": avg * g["count"] * usd,
                         "extra": {"type": g["type"], "source": "CSFloat"}})
        _save_holdings(conn, "skins", rows)
        total = sum(r["value_kzt"] for r in rows)
        n = sum(g["count"] for g in groups.values())
        return (f"CSFloat: предметов {n} ({len(groups)} названий), всего {_kzt(total)}"
                + (f", без оценки: {unpriced}" if unpriced else ""))

    # Запасной путь: инвентарь из Steam + минимальная цена предложения на CSFloat по каждому названию
    steam_id = get_setting(conn, "steam_id")
    if not steam_id:
        raise RuntimeError(f"CSFloat не отдал инвентарь ({fallback_reason}), а SteamID для запасного пути не указан")
    items = steam.fetch_inventory(steam_id)
    today = date.today().isoformat()
    http = requests.Session()
    rows, unpriced = [], []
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
        rows.append({"asset": name, "quantity": it["count"], "price": price, "price_ccy": "USD",
                     "value_kzt": price * it["count"] * usd,
                     "extra": {"type": it["type"], "tradable": it["tradable"], "source": "Steam + листинги CSFloat"}})
    _save_holdings(conn, "skins", rows)
    total = sum(r["value_kzt"] or 0 for r in rows)
    return (f"Steam + CSFloat (запасной путь: {fallback_reason}): с ценой {len(rows)}, "
            f"без цены {len(unpriced)}, всего {_kzt(total)}")


def sync_stocks(conn: sqlite3.Connection) -> str:
    us = [r["ticker"] for r in conn.execute("SELECT ticker FROM stock_positions WHERE market = 'US'")]
    prices = quotes.last_prices(us) if us else {}
    vals = analytics.stocks_valuation(conn, prices)
    rows = [
        {"asset": v["ticker"], "quantity": v["quantity"], "price": v["price"], "price_ccy": v["currency"],
         "value_kzt": v["value_kzt"], "extra": {"market": v["market"], "price_date": v["price_date"],
                                                "avg_price": v["avg_price"], "name": v["name"]}}
        for v in vals
    ]
    _save_holdings(conn, "stocks", rows)
    missing = [t for t in us if t not in prices]
    total = sum(r["value_kzt"] or 0 for r in rows)
    msg = f"позиций: {len(rows)}, всего {_kzt(total)}"
    return msg + (f"; нет котировки: {', '.join(missing)}" if missing else "")


STEPS: list[tuple[str, Callable]] = [
    ("Курсы Нацбанка", sync_fx),
    ("Binance", sync_crypto),
    ("Скины CS2", sync_skins),
    ("Акции", sync_stocks),
]


def run_all(
    conn: sqlite3.Connection,
    only: list[str] | None = None,
    on_step: Callable[[str, bool | None, str], None] | None = None,
    on_progress: Callable[[float, str], None] | None = None,
) -> list[tuple[str, bool, str]]:
    """Все шаги по порядку (или только названные в only).

    on_step(шаг, ok, сообщение) вызывается дважды на шаг: перед началом (ok=None) и с итогом (True/False) —
    по нему интерфейс показывает ход синхронизации. on_progress(доля, предмет) — ход запасного пути скинов.
    """
    results = []
    for name, fn in STEPS:
        if only and name not in only:
            continue
        if on_step:
            on_step(name, None, "")
        try:
            msg = fn(conn, progress=on_progress) if fn is sync_skins else fn(conn)
            ok = True
        except Exception as e:  # одна упавшая интеграция не должна ронять остальные
            msg, ok = f"{type(e).__name__}: {e}", False
        log_sync(conn, name, ok, msg)
        conn.commit()
        results.append((name, ok, msg))
        if on_step:
            on_step(name, ok, msg)
    analytics.record_networth_snapshot(conn)
    conn.commit()
    return results


def main() -> int:
    with session() as conn:
        results = run_all(conn)
    for name, ok, msg in results:
        print(f"[{'OK' if ok else 'ОШИБКА'}] {name}: {msg}")
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
