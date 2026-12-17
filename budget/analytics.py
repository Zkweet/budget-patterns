"""Все расчёты делает код; Claude получает уже посчитанные цифры."""
from __future__ import annotations

import json
import sqlite3
from datetime import date

import pandas as pd

from .connectors.fx_nbk import rate
from .db import get_setting

ASSET_CLASSES = {
    "bank": "Банки",
    "stocks": "Акции",
    "crypto": "Крипта",
    "skins": "Скины CS2",
}


def bank_balances(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """SELECT a.id, a.bank, a.name, a.currency, s.balance, s.date, s.source
           FROM accounts a
           JOIN balance_snapshots s ON s.account_id = a.id
           WHERE s.date = (SELECT MAX(date) FROM balance_snapshots WHERE account_id = a.id)
           ORDER BY a.bank, a.name"""
    ).fetchall()
    out = []
    for r in rows:
        fx = rate(conn, r["currency"])
        out.append({**dict(r), "value_kzt": None if fx is None else r["balance"] * fx})
    return out


def manual_assets(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for r in conn.execute("SELECT * FROM manual_assets ORDER BY asset_class, name"):
        fx = rate(conn, r["currency"])
        out.append({**dict(r), "value_kzt": None if fx is None else r["amount"] * fx})
    return out


def latest_holdings(conn: sqlite3.Connection, asset_class: str) -> tuple[str | None, list[dict]]:
    row = conn.execute("SELECT MAX(date) d FROM holdings WHERE asset_class = ?", (asset_class,)).fetchone()
    if not row or not row["d"]:
        return None, []
    items = conn.execute(
        "SELECT * FROM holdings WHERE asset_class = ? AND date = ? ORDER BY value_kzt DESC",
        (asset_class, row["d"]),
    ).fetchall()
    return row["d"], [{**dict(i), "extra": json.loads(i["extra"]) if i["extra"] else {}} for i in items]


def stocks_valuation(conn: sqlite3.Connection, live_prices: dict[str, float] | None = None) -> list[dict]:
    """Позиции × цена. Цена: свежая котировка (US) или введённая вручную (KZ)."""
    live_prices = live_prices or {}
    out = []
    for p in conn.execute("SELECT * FROM stock_positions ORDER BY market, ticker"):
        price = live_prices.get(p["ticker"]) if p["market"] == "US" else None
        price_date = date.today().isoformat() if price else p["price_date"]
        if price is None:
            price = p["manual_price"]
        fx = rate(conn, p["currency"])
        value_ccy = None if price is None else price * p["quantity"]
        out.append({
            **dict(p),
            "price": price,
            "price_date": price_date,
            "value": value_ccy,
            "value_kzt": None if value_ccy is None or fx is None else value_ccy * fx,
            "pnl": None if price is None or not p["avg_price"] else (price - p["avg_price"]) * p["quantity"],
        })
    return out


def net_worth(conn: sqlite3.Connection) -> dict:
    """Капитал по классам активов в тенге + свежесть данных."""
    banks = bank_balances(conn)
    manual = manual_assets(conn)
    classes = {k: 0.0 for k in ASSET_CLASSES}
    for b in banks:
        classes["bank"] += b["value_kzt"] or 0
    for m in manual:
        classes[m["asset_class"] if m["asset_class"] in classes else "bank"] += m["value_kzt"] or 0

    freshness = {}
    for cls in ("stocks", "crypto", "skins"):
        d, items = latest_holdings(conn, cls)
        classes[cls] += sum(i["value_kzt"] or 0 for i in items)
        freshness[cls] = d
    if not freshness.get("stocks"):
        # синхронизации ещё не было — считаем акции по сохранённым ценам
        classes["stocks"] = sum(s["value_kzt"] or 0 for s in stocks_valuation(conn))

    skins_liq = None
    if classes["skins"]:
        discount = float(get_setting(conn, "skins_discount", "0.10"))
        skins_liq = classes["skins"] * (1 - discount)

    usd = rate(conn, "USD")
    total = sum(classes.values())
    return {
        "total_kzt": total,
        "total_usd": total / usd if usd else None,
        "usd_rate": usd,
        "by_class": classes,
        "skins_liquidation_kzt": skins_liq,
        "banks": banks,
        "manual": manual,
        "freshness": {
            **freshness,
            "banks": {f"{b['name']}": b["date"] for b in banks},
        },
    }


def record_networth_snapshot(conn: sqlite3.Connection, day: str | None = None) -> dict:
    nw = net_worth(conn)
    day = day or date.today().isoformat()
    conn.executemany(
        "INSERT OR REPLACE INTO networth_snapshots(date, asset_class, value_kzt) VALUES (?, ?, ?)",
        [(day, k, v) for k, v in nw["by_class"].items()],
    )
    return nw


def networth_history(conn: sqlite3.Connection) -> pd.DataFrame:
    df = pd.read_sql_query("SELECT date, asset_class, value_kzt FROM networth_snapshots ORDER BY date", conn)
    if df.empty:
        return df
    return df.pivot_table(index="date", columns="asset_class", values="value_kzt", aggfunc="sum").fillna(0)


def transactions_df(
    conn: sqlite3.Connection,
    date_from: str | None = None,
    date_to: str | None = None,
) -> pd.DataFrame:
    q = """SELECT t.id, t.date, t.amount, t.currency, t.op_type, t.description, t.merchant,
                  t.kind, t.category, t.category_source, t.needs_review, t.transfer_group,
                  a.bank, a.name AS account
           FROM transactions t JOIN accounts a ON a.id = t.account_id WHERE 1=1"""
    params: list = []
    if date_from:
        q += " AND t.date >= ?"
        params.append(date_from)
    if date_to:
        q += " AND t.date <= ?"
        params.append(date_to)
    q += " ORDER BY t.date DESC, t.id DESC"
    df = pd.read_sql_query(q, conn, params=params)
    if df.empty:
        df["amount_kzt"] = []
        return df
    cache: dict[tuple[str, str], float] = {}

    def kzt(row):
        key = (row["currency"], row["date"])
        if key not in cache:
            cache[key] = rate(conn, row["currency"], row["date"]) or float("nan")
        return row["amount"] * cache[key]

    df["amount_kzt"] = df.apply(kzt, axis=1)
    return df


def cashflow_by_month(conn: sqlite3.Connection, months: int = 12) -> pd.DataFrame:
    df = transactions_df(conn)
    if df.empty:
        return pd.DataFrame(columns=["month", "income", "expense", "invest", "net"])
    df["month"] = df["date"].str[:7]
    g = df.groupby(["month", "kind"])["amount_kzt"].sum().unstack(fill_value=0)
    out = pd.DataFrame(index=g.index)
    out["income"] = g.get("income", 0)
    out["expense"] = -g.get("expense", 0)       # расходы — положительным числом
    out["invest"] = -g.get("invest", 0)
    out["net"] = out["income"] - out["expense"] - out["invest"]
    out = out.reset_index().sort_values("month").tail(months)
    return out


def spending_by_category(conn: sqlite3.Connection, date_from: str, date_to: str) -> pd.DataFrame:
    df = transactions_df(conn, date_from, date_to)
    if df.empty:
        return pd.DataFrame(columns=["category", "spent_kzt", "count"])
    df = df[df["kind"] == "expense"].copy()
    df["category"] = df["category"].fillna("Без категории")
    g = df.groupby("category").agg(spent_kzt=("amount_kzt", "sum"), count=("id", "count")).reset_index()
    g["spent_kzt"] = -g["spent_kzt"]
    return g.sort_values("spent_kzt", ascending=False)
