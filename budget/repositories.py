"""Repository: весь SQL по операциям, счетам, выпискам, правилам и снимкам активов — здесь.

Бизнес-логика (импорт, категоризация, поиск своих переводов) и страницы работают с методами
вроде `transactions.add(...)` или `transactions.count_uncategorized()` и не знают, как устроены таблицы.
Каждый репозиторий получает готовое подключение: кто открыл соединение, тот и делает commit.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import astuple, dataclass
from typing import TYPE_CHECKING

import pandas as pd

if TYPE_CHECKING:
    from .holdings import Holding

# Мерчанты, которых можно отдать на разметку Claude: только покупки и платежи. Входящие переводы
# от людей (там имена) не отправляем — их размечает сам пользователь. Условие живёт в одном месте.
FOR_AI = ("category IS NULL AND COALESCE(merchant, '') != '' "
          "AND (amount < 0 OR op_type LIKE '%окупк%')")

# Категорию, которую поставил пользователь или поиск своих переводов, правила и Claude не трогают.
NOT_MANUAL = "COALESCE(category_source, '') NOT IN ('user', 'match')"


@dataclass
class NewTransaction:
    """Операция, готовая к записи в таблицу transactions (поля в порядке колонок)."""
    account_id: int
    date: str
    amount: float
    currency: str
    op_type: str
    description: str
    merchant: str
    kind: str
    category: str | None
    category_source: str | None
    needs_review: bool
    dedupe_key: str
    statement_id: int


class StatementRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def exists(self, file_hash: str) -> bool:
        return self.conn.execute("SELECT 1 FROM statements WHERE file_hash = ?", (file_hash,)).fetchone() is not None

    def add(self, file_hash: str, bank: str, period_from: str | None, period_to: str | None,
            check_status: str, check_note: str, tx_new: int = 0) -> int:
        cur = self.conn.execute(
            "INSERT INTO statements(file_hash, bank, period_from, period_to, tx_new, check_status, check_note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (file_hash, bank, period_from, period_to, tx_new, check_status, check_note),
        )
        return cur.lastrowid

    def history_table(self) -> pd.DataFrame:
        """Загруженные выписки, новые первыми — для таблицы на странице «Выписки»."""
        return pd.read_sql_query(
            "SELECT bank, period_from, period_to, imported_at, tx_new, tx_dup, check_status, check_note "
            "FROM statements ORDER BY imported_at DESC", self.conn)

    def last_period_end(self, bank: str) -> str | None:
        return self.conn.execute("SELECT MAX(period_to) d FROM statements WHERE bank = ?", (bank,)).fetchone()["d"]

    def set_counts(self, statement_id: int, new: int, duplicates: int) -> None:
        self.conn.execute("UPDATE statements SET tx_new = ?, tx_dup = ? WHERE id = ?", (new, duplicates, statement_id))


class AccountRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def get_or_create(self, ext_key: str, bank: str, name: str, currency: str) -> int:
        row = self.conn.execute("SELECT id FROM accounts WHERE ext_key = ?", (ext_key,)).fetchone()
        if row:
            return row["id"]
        cur = self.conn.execute(
            "INSERT INTO accounts(ext_key, bank, name, currency) VALUES (?, ?, ?, ?)", (ext_key, bank, name, currency)
        )
        return cur.lastrowid

    def save_balance(self, account_id: int, day: str, balance: float) -> None:
        """Остаток на конец периода выписки; повторная загрузка перезаписывает его."""
        self.conn.execute(
            "INSERT OR REPLACE INTO balance_snapshots(account_id, date, balance, source) VALUES (?, ?, ?, 'statement')",
            (account_id, day, balance),
        )


class TransactionRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    # --- запись -------------------------------------------------------------------------
    def add(self, tx: NewTransaction) -> bool:
        """True — операция новая, False — такая уже есть (тот же dedupe_key)."""
        cur = self.conn.execute(
            """INSERT OR IGNORE INTO transactions
               (account_id, date, amount, currency, op_type, description, merchant, kind, category,
                category_source, needs_review, dedupe_key, statement_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            astuple(tx),  # bool needs_review sqlite хранит как 0/1
        )
        return cur.rowcount > 0

    def set_category(self, tx_id: int, kind: str, category: str, source: str, needs_review: bool) -> None:
        self.conn.execute(
            "UPDATE transactions SET kind = ?, category = ?, category_source = ?, needs_review = ? WHERE id = ?",
            (kind, category, source, int(needs_review), tx_id),
        )

    def set_category_for_merchant(self, merchant: str, kind: str, category: str, source: str) -> int:
        """Все операции мерчанта, кроме правленых вручную и найденных своих переводов."""
        cur = self.conn.execute(
            "UPDATE transactions SET category = ?, kind = ?, category_source = ?, needs_review = 0 "
            f"WHERE merchant = ? AND {NOT_MANUAL}",
            (category, kind, source, merchant),
        )
        return cur.rowcount

    def mark_transfer_pair(self, first_id: int, second_id: int, group: str) -> None:
        self.conn.execute(
            "UPDATE transactions SET kind = 'transfer', category = 'Свои счета', category_source = 'match', "
            "needs_review = 0, transfer_group = ? WHERE id IN (?, ?)",
            (group, first_id, second_id),
        )

    # --- чтение -------------------------------------------------------------------------
    def count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) n FROM transactions").fetchone()["n"]

    def count_needs_review(self) -> int:
        return self.conn.execute("SELECT COUNT(*) n FROM transactions WHERE needs_review = 1").fetchone()["n"]

    def count_uncategorized(self) -> int:
        return self.conn.execute("SELECT COUNT(*) n FROM transactions WHERE category IS NULL").fetchone()["n"]

    def uncategorized_for_rules(self) -> list[sqlite3.Row]:
        """Операции без категории, которые можно прогнать через правила заново."""
        return self.conn.execute(
            f"SELECT id, op_type, description, merchant, amount FROM transactions WHERE category IS NULL AND {NOT_MANUAL}"
        ).fetchall()

    def count_merchants_for_ai(self) -> int:
        return self.conn.execute(f"SELECT COUNT(DISTINCT merchant) n FROM transactions WHERE {FOR_AI}").fetchone()["n"]

    def merchants_for_ai(self, limit: int) -> list[sqlite3.Row]:
        """Мерчанты без категории, самые частые первыми: merchant, op_type, n, outgoing."""
        return self.conn.execute(
            f"""SELECT merchant, MIN(op_type) op_type, COUNT(*) n, SUM(amount < 0) outgoing
                FROM transactions WHERE {FOR_AI}
                GROUP BY merchant ORDER BY n DESC LIMIT ?""",
            (limit,),
        ).fetchall()

    def incoming_transfer_candidates(self, categories: tuple[str, ...]) -> list[sqlite3.Row]:
        """Зачисления без пары, похожие на перевод со своего счёта."""
        return self.conn.execute(
            f"""SELECT t.id, t.account_id, t.date, t.amount, t.currency, a.bank
                FROM transactions t JOIN accounts a ON a.id = t.account_id
                WHERE t.amount > 0 AND t.transfer_group IS NULL
                  AND COALESCE(t.category_source, '') != 'user'
                  AND t.category IN ({','.join('?' * len(categories))})""",
            categories,
        ).fetchall()

    def outgoing_without_pair(self, amount: float, currency: str, other_than_account: int) -> list[sqlite3.Row]:
        """Списания на ту же сумму с других счетов, ещё без пары."""
        return self.conn.execute(
            """SELECT t.id, t.date, t.op_type, t.description, a.bank
               FROM transactions t JOIN accounts a ON a.id = t.account_id
               WHERE t.amount = ? AND t.currency = ? AND t.account_id != ?
                 AND t.transfer_group IS NULL AND COALESCE(t.category_source, '') != 'user'""",
            (-amount, currency, other_than_account),
        ).fetchall()


class MerchantRuleRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def get(self, merchant: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT category, kind, source FROM merchant_rules WHERE merchant = ?", (merchant,)
        ).fetchone()

    def save(self, merchant: str, kind: str, category: str, source: str) -> None:
        self.conn.execute(
            "INSERT INTO merchant_rules(merchant, category, kind, source) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(merchant) DO UPDATE SET category = excluded.category, kind = excluded.kind, "
            "source = excluded.source",
            (merchant, category, kind, source),
        )


class HoldingRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def replace_day(self, day: str, asset_class: str, holdings: list[Holding]) -> None:
        """Снимок класса активов за день заменяет прежний снимок за этот же день."""
        self.conn.execute("DELETE FROM holdings WHERE date = ? AND asset_class = ?", (day, asset_class))
        self.conn.executemany(
            "INSERT INTO holdings(date, asset_class, asset, quantity, price, price_ccy, value_kzt, extra) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(day, asset_class, h.asset, h.quantity, h.price, h.price_ccy, h.value_kzt,
              json.dumps(h.extra, ensure_ascii=False)) for h in holdings],
        )


class StockPositionRepository:
    """Позиции брокерского счёта (stock_positions) и кеш сопоставлений ISIN → тикер (isin_map)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def as_table(self) -> pd.DataFrame:
        """Позиции для редактируемой таблицы на странице «Активы»."""
        return pd.read_sql_query(
            "SELECT ticker, name, market, currency, quantity, avg_price, manual_price, price_date, isin "
            "FROM stock_positions ORDER BY market, ticker", self.conn)

    def by_isin(self, isin: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT id, quantity FROM stock_positions WHERE isin = ?", (isin,)).fetchone()

    def with_isin(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT id, ticker, isin FROM stock_positions WHERE isin IS NOT NULL").fetchall()

    def us_tickers(self) -> list[str]:
        return [r["ticker"] for r in self.conn.execute("SELECT ticker FROM stock_positions WHERE market = 'US'")]

    def kz_without_price(self) -> list[str]:
        """Казахстанские бумаги без ручной цены: для них нет котировок, цену вводят руками."""
        return [r["ticker"] for r in self.conn.execute(
            "SELECT ticker FROM stock_positions WHERE market = 'KZ' AND manual_price IS NULL ORDER BY ticker")]

    def add(self, ticker: str, name: str | None, market: str, currency: str, quantity: float, isin: str | None,
            avg_price: float | None = None, manual_price: float | None = None, price_date: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO stock_positions(ticker, name, market, currency, quantity, avg_price, manual_price, "
            "price_date, isin) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ticker, name, market, currency, quantity, avg_price, manual_price, price_date, isin),
        )

    def set_quantity(self, position_id: int, quantity: float) -> None:
        self.conn.execute("UPDATE stock_positions SET quantity = ? WHERE id = ?", (quantity, position_id))

    def delete(self, position_id: int) -> None:
        self.conn.execute("DELETE FROM stock_positions WHERE id = ?", (position_id,))

    def delete_all(self) -> None:
        self.conn.execute("DELETE FROM stock_positions")

    def ticker_for(self, isin: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM isin_map WHERE isin = ?", (isin,)).fetchone()

    def remember_ticker(self, isin: str, ticker: str, market: str, currency: str, name: str | None) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO isin_map(isin, ticker, market, currency, name) VALUES (?, ?, ?, ?, ?)",
            (isin, ticker, market, currency, name),
        )


class ManualAssetRepository:
    """Активы, которые вводятся руками: депозиты в других банках, наличные, крипта вне Binance."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def as_table(self) -> pd.DataFrame:
        return pd.read_sql_query(
            "SELECT name, asset_class, currency, amount, updated_at FROM manual_assets ORDER BY name", self.conn)

    def replace_all(self, rows: list[tuple[str, str, str, float, str]]) -> None:
        """rows: (name, asset_class, currency, amount, updated_at). Таблица целиком заменяется тем, что на экране."""
        self.conn.execute("DELETE FROM manual_assets")
        self.conn.executemany(
            "INSERT INTO manual_assets(name, asset_class, currency, amount, updated_at) VALUES (?, ?, ?, ?, ?)", rows
        )


class NetWorthRepository:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def last_before(self, day: str) -> sqlite3.Row | None:
        """Последний снимок капитала до указанного дня: date, v (сумма по классам)."""
        return self.conn.execute(
            "SELECT date, SUM(value_kzt) v FROM networth_snapshots WHERE date < ? GROUP BY date ORDER BY date DESC LIMIT 1",
            (day,),
        ).fetchone()
