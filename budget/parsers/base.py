from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date

from ..money import parse_amount_ru, parse_date


@dataclass
class ParsedAccount:
    number: str            # полный номер нужен только для хеша, в базу не попадает
    currency: str
    name: str
    opening: float | None = None
    closing: float | None = None
    summary_total: float | None = None   # сумма движений из сводки самого банка (если есть)


@dataclass
class ParsedTxn:
    account_number: str
    date: date
    amount: float          # со знаком, в валюте счёта
    currency: str
    op_type: str
    description: str
    merchant: str


@dataclass
class ParsedStatement:
    bank: str
    period_from: date | None
    period_to: date | None
    accounts: list[ParsedAccount]
    transactions: list[ParsedTxn]
    notes: list[str] = field(default_factory=list)


@dataclass
class CheckResult:
    account: str
    status: str            # ok | mismatch | n/a
    note: str


class UnsupportedStatement(ValueError):
    pass


def clean(cell: str | None) -> str:
    return re.sub(r"\s+", " ", (cell or "").replace("\n", " ")).strip()


def signed_amount(sign: str, number: str) -> float:
    """Знак и число из выписки («-», «2 287,65») → −2287.65."""
    value = parse_amount_ru(number)
    return -value if sign == "-" else value


class StatementParser(ABC):
    """Разбор выписки одного банка. Шаблонный метод parse() задаёт порядок шагов, одинаковый для всех банков:
    период → счета → операции → ParsedStatement. Подкласс заполняет только то, чем его банк отличается."""

    name: str            # для сообщений об ошибках: «Kaspi Депозит»
    bank: str            # код банка в базе: kaspi | halyk | freedom
    bank_name: str       # название банка в интерфейсе: «Kaspi»
    markers: tuple[str, ...] = ()   # строки, по которым банк узнаётся в шапке выписки
    date_pattern: str    # дата в таблице операций (регулярное выражение)
    period_pattern: str  # период в тексте; две группы — первый и последний день
    min_cells = 4        # строка таблицы операций короче этого — не операция

    def recognizes(self, head: str) -> bool:
        """Узнаёт ли парсер свою выписку по началу текста. Каждый банк решает сам — фабрике не нужно знать как."""
        return any(marker in head for marker in self.markers)

    def parse(self, text: str, rows: list[list[str]]) -> ParsedStatement:
        """Шаблонный метод: порядок шагов не меняется, подклассы переопределяют сами шаги."""
        period_from, period_to = self.find_period(text)
        accounts = self.find_accounts(text, rows, period_from, period_to)
        transactions = self.find_transactions(text, rows, accounts)
        return ParsedStatement(self.bank, period_from, period_to,
                               self.keep_accounts(accounts, transactions), transactions, self.notes())

    # --- шаги шаблона -------------------------------------------------------------------------------------------
    def find_period(self, text: str) -> tuple[date, date]:
        found = re.search(self.period_pattern, text)
        if not found:
            raise self.error("не нашёл период выписки")
        return parse_date(found.group(1)), parse_date(found.group(2))

    @abstractmethod
    def find_accounts(self, text: str, rows: list[list[str]], period_from: date, period_to: date) -> list[ParsedAccount]:
        """Счета из шапки выписки (или из таблицы счетов) с остатками на начало и конец периода."""

    def find_transactions(self, text: str, rows: list[list[str]], accounts: list[ParsedAccount]) -> list[ParsedTxn]:
        transactions = []
        for row in self.operation_rows(rows):
            txn = self.parse_row(row, accounts)
            if txn:
                transactions.append(txn)
        return transactions

    @abstractmethod
    def parse_row(self, row: list[str], accounts: list[ParsedAccount]) -> ParsedTxn | None:
        """Одна строка таблицы операций → операция (None — строка не подошла)."""

    def keep_accounts(self, accounts: list[ParsedAccount], transactions: list[ParsedTxn]) -> list[ParsedAccount]:
        """Какие счета сохранить (по умолчанию — все найденные)."""
        return accounts

    def notes(self) -> list[str]:
        """Пояснения к выписке для пользователя."""
        return []

    # --- общие помощники ----------------------------------------------------------------------------------------
    def operation_rows(self, rows: list[list[str]]) -> list[list[str]]:
        """Строки таблицы, которые начинаются с даты, — это операции; шапки и итоги пропускаются."""
        return [row for row in rows if len(row) >= self.min_cells and re.fullmatch(self.date_pattern, clean(row[0]))]

    def error(self, problem: str) -> UnsupportedStatement:
        return UnsupportedStatement(f"{self.name}: {problem}")


def reconcile(st: ParsedStatement) -> list[CheckResult]:
    """Входящий остаток + сумма операций должна совпасть с исходящим."""
    out = []
    for a in st.accounts:
        txs = [t for t in st.transactions if t.account_number == a.number]
        if a.opening is None or a.closing is None:
            out.append(CheckResult(a.name, "n/a", "в выписке нет входящего остатка — сверка невозможна"))
            continue
        total = round(sum(t.amount for t in txs), 2)
        diff = round(a.opening + total - a.closing, 2)
        if abs(diff) < 0.01:
            out.append(CheckResult(a.name, "ok", f"{len(txs)} операций, остатки сходятся"))
        elif a.summary_total is not None and abs(total - a.summary_total) < 0.01:
            # все операции разобраны (сумма совпала со сводкой банка), а остаток не сходится в самой выписке —
            # у Kaspi так бывает из-за заблокированных сумм: «Доступно» их не включает
            out.append(CheckResult(a.name, "ok", f"{len(txs)} операций, совпадают со сводкой банка; остаток в самой "
                                                 f"выписке отличается на {diff:+,.2f} {a.currency} (заблокированные суммы)"
                                   .replace(",", " ")))
        else:
            out.append(CheckResult(a.name, "mismatch", f"расхождение {diff:+,.2f} {a.currency}".replace(",", " ")))
    return out
