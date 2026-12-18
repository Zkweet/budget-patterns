"""Демо-база на синтетических данных: полгода операций в трёх банках, курсы, крипта, скины, акции и история капитала.

Все счета, суммы и мерчанты выдуманы. Выписки проходят через тот же фасад импорта, что и настоящие PDF
(категории, правила, поиск своих переводов работают как обычно), рыночные данные — через репозитории.
Случайность с фиксированным зерном: при той же дате запуска база получается одинаковой.

Запуск из корня репозитория:
    python -m budget.demo                 → data/demo.db
    python -m budget.demo путь/к/базе.db  → другая база
    python -m budget.demo --force         → пересоздать демо-базу, если она уже есть
Потом приложение на демо-базе:  BUDGET_DB=data/demo.db streamlit run app.py --server.port 8502
"""
from __future__ import annotations

import argparse
import random
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from . import analytics, categorize, db
from .connectors import fx_nbk
from .holdings import Holding
from .importer import StatementImporter
from .parsers.base import ParsedAccount, ParsedStatement, ParsedTxn
from .repositories import HoldingRepository, ManualAssetRepository, StockPositionRepository

DEFAULT_PATH = db.ROOT / "data" / "demo.db"
DEMO_MARK = "demo_data"   # настройка, по которой демо-база отличается от настоящей
MONTHS = 6
SEED = 2026


@dataclass
class DemoAccount:
    """Выдуманный счёт: номер вида DEMO-…, хранится в базе только хешем, как настоящий."""
    bank: str
    number: str
    name: str
    balance: float
    transactions: list[ParsedTxn] = field(default_factory=list)

    def add(self, day: date, amount: float, op_type: str, description: str, merchant: str = "") -> None:
        self.transactions.append(ParsedTxn(self.number, day, round(amount, 2), "KZT", op_type, description, merchant))

    def statement(self, start: date, end: date) -> ParsedStatement:
        """Выписка за период; остатки сходятся с операциями, как в настоящей выписке."""
        opening = self.balance
        self.balance = round(opening + sum(t.amount for t in self.transactions), 2)
        account = ParsedAccount(self.number, "KZT", self.name, opening=opening, closing=self.balance)
        statement = ParsedStatement(self.bank, start, end, [account], self.transactions)
        self.transactions = []
        return statement


def month_starts(today: date, count: int = MONTHS) -> list[date]:
    """Первые числа последних count месяцев, текущий — последний."""
    year, month = today.year, today.month
    starts = []
    for _ in range(count):
        starts.append(date(year, month, 1))
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    return starts[::-1]


def month_end(start: date, today: date) -> date:
    following = (start + timedelta(days=32)).replace(day=1)
    return min(following - timedelta(days=1), today)


# --- Операции за месяц --------------------------------------------------------------------------------------

GROCERIES = ["MAGNUM", "SMALL", "GALMART", "ANVAR"]
UNKNOWN_SHOPS = ["CHAIHANA NAVAT", "TECHNODOM", "FLOWERS ALMATY"]   # правила их не знают: разметит Claude


def fill_month(rng: random.Random, start: date, end: date, halyk: DemoAccount, kaspi: DemoAccount,
               freedom: DemoAccount) -> None:
    """Типичный месяц: зарплата на Halyk, перевод на Kaspi, повседневные траты, вложения, проценты."""
    def day(n: int) -> date | None:
        d = start + timedelta(days=n - 1)
        return d if d <= end else None

    def spend(account: DemoAccount, n: int, merchant: str, low: int, high: int) -> None:
        if d := day(n):
            account.add(d, -rng.randrange(low, high, 10), "Покупка", f"{merchant} ALMATY", merchant)

    if d := day(5):
        halyk.add(d, 650_000, "Поступление", "Поступление на счёт: заработная плата ТОО «Демо»")
    if d := day(6):
        amount = rng.choice([180_000, 200_000, 220_000])
        halyk.add(d, -amount, "Перевод", "Перевод на другую карту")
        kaspi.add(day(7) or d, amount, "Пополнение", "С карты другого банка")
    spend(halyk, 3, "BEELINE", 3_000, 4_000)
    spend(halyk, 10, "АПТЕКА ПЛЮС", 2_000, 9_000)
    if d := day(12):
        halyk.add(d, -50_000, "Перевод", "Пополнение брокерского счёта Halyk Invest")
    spend(halyk, 20, "MAGNUM", 15_000, 40_000)

    for n in range(2, 29, 3):
        spend(kaspi, n, rng.choice(GROCERIES), 4_000, 25_000)
    for n in (4, 11, 18, 25):
        spend(kaspi, n, rng.choice(["GLOVO", "WOLT"]), 3_500, 9_000)
    for n in range(1, 29, 4):
        spend(kaspi, n, "YANDEX.GO", 900, 3_500)
    spend(kaspi, 1, "SPOTIFY", 1_990, 2_000)
    spend(kaspi, 15, "NETFLIX", 3_990, 4_000)
    spend(kaspi, 9, "KINOPARK", 3_000, 7_000)
    spend(kaspi, 16, rng.choice(UNKNOWN_SHOPS), 5_000, 60_000)
    if d := day(14):
        kaspi.add(d, -30_000, "Покупка", "BINANCE.COM покупка цифровых активов", "BINANCE.COM")
    if start.month % 2 == 0 and (d := day(21)):
        kaspi.add(d, -12_000, "Покупка", "CSFLOAT MARKET", "CSFLOAT")
    if start.month % 3 == 0:
        spend(kaspi, 23, "STEAMGAMES.COM", 8_000, 20_000)
    if d := day(28):
        kaspi.add(d, round(rng.uniform(1_000, 4_000)), "Пополнение", "Kaspi Бонус: вознаграждение")

    spend(freedom, 8, "SMALL", 3_000, 8_000)
    if end.day >= 28:   # проценты приходят в последний день месяца
        freedom.add(end, 8_500, "Пополнение", "Выплата процентов по вкладу")


# --- Рыночные данные -----------------------------------------------------------------------------------------

@dataclass
class Market:
    """Курс доллара и цены активов: случайное блуждание от месяца к месяцу."""
    rng: random.Random
    usd: float = 505.0
    prices: dict[str, float] = field(default_factory=lambda: {
        "BTC": 62_000.0, "ETH": 3_100.0, "AAPL": 210.0, "KCEL": 2_500.0,
        "AK-47 | Redline (Field-Tested)": 38.0, "Recoil Case": 0.9,
    })

    def step(self) -> None:
        self.usd = round(self.usd * self.rng.uniform(0.985, 1.02), 2)
        for asset, price in self.prices.items():
            self.prices[asset] = round(price * self.rng.uniform(0.9, 1.12), 2)


def save_market(conn: sqlite3.Connection, day: date, market: Market) -> None:
    fx_nbk.save_rates(conn, day, {"USD": market.usd, "EUR": round(market.usd * 1.08, 2)})
    p, usd, iso = market.prices, market.usd, day.isoformat()
    holdings = HoldingRepository(conn)
    holdings.replace_day(iso, "crypto", [
        Holding("BTC", 0.02, p["BTC"], "USD", 0.02 * p["BTC"] * usd, {"wallets": {"Spot": 0.02}}),
        Holding("ETH", 0.3, p["ETH"], "USD", 0.3 * p["ETH"] * usd, {"wallets": {"Spot": 0.2, "Earn": 0.1}}),
        Holding("USDT", 400, 1.0, "USD", 400 * usd, {"wallets": {"Funding": 400}}),
    ])
    holdings.replace_day(iso, "skins", [
        Holding(name, count, p[name], "USD", count * p[name] * usd, {"type": kind, "tradable": True, "source": "демо"})
        for name, count, kind in (("AK-47 | Redline (Field-Tested)", 2, "Rifle"), ("Recoil Case", 15, "Container"))
    ])
    holdings.replace_day(iso, "stocks", [
        Holding("AAPL", 4, p["AAPL"], "USD", 4 * p["AAPL"] * usd,
                {"market": "US", "price_date": iso, "avg_price": 190.0, "name": "Apple"}),
        Holding("KCEL", 30, p["KCEL"], "KZT", 30 * p["KCEL"],
                {"market": "KZ", "price_date": iso, "avg_price": 2_300.0, "name": "Kcell"}),
    ])


def save_positions(conn: sqlite3.Connection, today: date) -> None:
    positions = StockPositionRepository(conn)
    positions.add("AAPL", "Apple", "US", "USD", 4, None, avg_price=190.0)
    positions.add("KCEL", "Kcell", "KZ", "KZT", 30, None, avg_price=2_300.0, manual_price=2_500.0,
                  price_date=today.isoformat())
    ManualAssetRepository(conn).replace_all([
        ("Наличные", "bank", "KZT", 80_000, today.isoformat()),
        ("Kaspi Депозит", "bank", "KZT", 500_000, today.isoformat()),
    ])


# --- Сборка ---------------------------------------------------------------------------------------------------

def build(conn: sqlite3.Connection, today: date | None = None, seed: int = SEED) -> None:
    """Наполнить пустую базу: по месяцу выписки трёх банков, рынок и снимок капитала на конец месяца."""
    today = today or date.today()
    rng = random.Random(seed)
    db.set_setting(conn, DEMO_MARK, "1")
    save_positions(conn, today)
    halyk = DemoAccount("halyk", "DEMO-HALYK-0001", "Halyk *0001", 300_000)
    kaspi = DemoAccount("kaspi", "DEMO-KASPI-0002", "Kaspi Gold *0002", 150_000)
    freedom = DemoAccount("freedom", "DEMO-FREEDOM-0003", "Freedom *0003", 1_000_000)
    market = Market(rng)

    statements: dict[bytes, ParsedStatement] = {}
    importer = StatementImporter(conn, parse=statements.pop)
    for start in month_starts(today):
        end = month_end(start, today)
        fill_month(rng, start, end, halyk, kaspi, freedom)
        for account in (halyk, kaspi, freedom):
            file = f"demo-{account.bank}-{start:%Y-%m}".encode()
            statements[file] = account.statement(start, end)
            importer.import_pdf(file, f"{file.decode()}.pdf")
        market.step()
        save_market(conn, end, market)
        analytics.record_networth_snapshot(conn, end.isoformat())

    categorize.apply_rule_to_merchant(conn, "KINOPARK", "expense", "Развлечения", "user")
    for source in ("Курсы Нацбанка", "Binance", "Скины CS2", "Акции"):
        db.log_sync(conn, source, True, "демо-данные")
    conn.commit()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Демо-база на синтетических данных")
    parser.add_argument("path", nargs="?", default=str(DEFAULT_PATH))
    parser.add_argument("--force", action="store_true", help="пересоздать демо-базу, если она уже есть")
    args = parser.parse_args(argv)
    path = Path(args.path)
    if path.exists():
        if not args.force:
            print(f"{path} уже есть. Чтобы пересоздать демо-базу, добавь --force.")
            return 1
        if not is_demo(path):
            print(f"{path} — не демо-база. Её не трогаю.")
            return 1
        path.unlink()
    with db.session(path) as conn:
        build(conn)
    print(f"Демо-база готова: {path}")
    return 0


def is_demo(path: Path) -> bool:
    """Пересоздать можно только базу, которую сделал этот скрипт (у неё есть отметка demo_data)."""
    try:
        # with у sqlite3 не закрывает соединение, а Windows не даёт удалить открытый файл
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (DEMO_MARK,)).fetchone()
    except sqlite3.Error:
        return False
    return bool(row and row[0] == "1")


if __name__ == "__main__":
    sys.exit(main())
