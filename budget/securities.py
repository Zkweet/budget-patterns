"""Выписка с лицевого счёта ценных бумаг (Halyk, HTML) → позиции в «Акциях».

В выписке есть только эмитент, ISIN и количество — цен нет. Тикер определяется по ISIN:
казахстанские бумаги — по встроенному справочнику KASE, остальные — поиском Yahoo Finance.
ФИО и данные документа из шапки выписки не читаются и не сохраняются.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from html.parser import HTMLParser

from .money import file_hash
from .repositories import StatementRepository, StockPositionRepository

# Простые акции на KASE: ISIN → (тикер, короткое название)
KASE_SHARES = {
    "KZ000A0LE0S4": ("HSBK", "Halyk Bank"),
    "KZ000A0F4546": ("ASBN", "ForteBank"),
    "KZ1C00000876": ("KCEL", "Kcell"),
    "KZ1C00004050": ("AIRA", "Air Astana"),
    "KZ0009094645": ("KZTKp", "Казахтелеком (привилегированные)"),
    "KZ1C00001122": ("KMG", "КазМунайГаз"),
    "KZ1C00001619": ("KZAP", "Казатомпром"),
    "KZ1C00000959": ("KEGC", "KEGOC"),
}

ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}\d$")


@dataclass
class Holding:
    name: str
    isin: str
    quantity: float
    is_bond: bool = False


@dataclass
class SecuritiesStatement:
    as_of: date | None
    holdings: list[Holding] = field(default_factory=list)


class _Cells(HTMLParser):
    """Собирает строки таблиц: [[текст ячейки, ...], ...]."""

    def __init__(self):
        super().__init__()
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._row = []
        elif tag == "td" and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag == "td" and self._row is not None and self._cell is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def is_securities_statement(text: str) -> bool:
    return "Выписка с лицевого счета" in text or "Securities statement" in text


def _num(cell: str) -> float:
    cell = cell.replace(" ", "").replace(" ", "").replace(",", ".")
    try:
        return float(cell)
    except ValueError:
        return 0.0


def parse(html: str) -> SecuritiesStatement:
    m = re.search(r"по состоянию на\s*(\d{2}\.\d{2}\.\d{4})", html)
    as_of = datetime.strptime(m.group(1), "%d.%m.%Y").date() if m else None
    p = _Cells()
    p.feed(html)
    st = SecuritiesStatement(as_of=as_of)
    for row in p.rows:
        # № | эмитент | адрес | ISIN | погашение | основной | блокирование | репо | обременение | иные | доп.
        if len(row) < 7 or not row[0].isdigit() or not ISIN_RE.match(row[3].strip()):
            continue
        qty = _num(row[5]) + _num(row[6])
        if qty <= 0:
            continue
        st.holdings.append(Holding(
            name=row[1].strip(),
            isin=row[3].strip(),
            quantity=qty,
            is_bond=row[4].strip() not in ("", "---"),
        ))
    return st


def resolve_isin(conn: sqlite3.Connection, isin: str, name: str) -> dict:
    """→ {ticker, market, currency, name}. Результат кешируется в isin_map."""
    positions = StockPositionRepository(conn)
    row = positions.ticker_for(isin)
    if row:
        return dict(row)
    if isin in KASE_SHARES:
        ticker, short = KASE_SHARES[isin]
        info = {"ticker": ticker, "market": "KZ", "currency": "KZT", "name": short}
    elif isin.startswith("KZ"):
        # неизвестная казахстанская бумага: тикер можно поправить вручную в «Активах»
        info = {"ticker": isin, "market": "KZ", "currency": "KZT", "name": name}
    else:
        info = {"ticker": isin, "market": "US", "currency": "USD", "name": name}
        try:
            import yfinance as yf

            quotes = yf.Search(isin, max_results=3).quotes
            if quotes and quotes[0].get("symbol"):
                info["ticker"] = quotes[0]["symbol"]
                info["name"] = quotes[0].get("shortname") or name
        except Exception:
            pass  # без сети тикер останется ISIN — его можно поправить руками
    if info["ticker"] != isin:  # кешируем только удачные сопоставления
        positions.remember_ticker(isin, info["ticker"], info["market"], info["currency"], info["name"])
    info["isin"] = isin
    return info


@dataclass
class SecuritiesImportResult:
    status: str = "ok"          # ok | duplicate | older | error
    as_of: str = ""
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    need_price: list[str] = field(default_factory=list)
    error: str = ""


def update_positions(conn: sqlite3.Connection, holdings: list, res: SecuritiesImportResult) -> None:
    """Свежая выписка — полный список бумаг: новые добавляются, изменённые обновляются, пропавшие удаляются."""
    positions = StockPositionRepository(conn)
    for h in holdings:
        info = resolve_isin(conn, h.isin, h.name)
        if info["ticker"] == h.isin and info["market"] == "US":
            res.unresolved.append(h.name)
        existing = positions.by_isin(h.isin)
        if not existing:
            positions.add(info["ticker"], info["name"], info["market"], info["currency"], h.quantity, h.isin)
            res.added.append(f"{info['ticker']} × {h.quantity:g}")
        elif existing["quantity"] != h.quantity:
            positions.set_quantity(existing["id"], h.quantity)
            res.updated.append(f"{info['ticker']}: {existing['quantity']:g} → {h.quantity:g}")
    in_statement = {h.isin for h in holdings}
    for r in positions.with_isin():
        if r["isin"] not in in_statement:  # бумаги нет в свежей выписке — значит, продана
            positions.delete(r["id"])
            res.removed.append(r["ticker"])


def import_html(conn: sqlite3.Connection, data: bytes) -> SecuritiesImportResult:
    statements, positions = StatementRepository(conn), StockPositionRepository(conn)
    res = SecuritiesImportResult()
    fh = file_hash(data)
    if statements.exists(fh):
        res.status = "duplicate"
        return res
    st = parse(data.decode("utf-8", errors="replace"))
    if not st.holdings:
        res.status, res.error = "error", "В выписке не нашлось ценных бумаг"
        return res
    res.as_of = st.as_of.isoformat() if st.as_of else ""

    last = statements.last_period_end("halyk_invest")
    if last and res.as_of and res.as_of < last:
        res.status = "older"  # позиции из старой выписки не перезаписывают более свежие
        return res

    update_positions(conn, st.holdings, res)
    res.need_price = positions.kz_without_price()
    statements.add(fh, "halyk_invest", res.as_of, res.as_of, "n/a", f"позиций: {len(st.holdings)}",
                   tx_new=len(st.holdings))
    conn.commit()
    return res
