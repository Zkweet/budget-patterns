"""Выписка Freedom Bank по карте Super Card."""
from __future__ import annotations

import re

from ..categorize import normalize_merchant
from ..money import parse_amount_en, parse_date
from .base import ParsedAccount, ParsedTxn, StatementParser, clean

DATE = r"\d{2}\.\d{2}\.\d{4}"


class FreedomParser(StatementParser):
    name = "Freedom"
    bank = "freedom"
    bank_name = "Freedom"
    markers = ("KSNVKZKA", "Фридом Банк", "bankffin")
    date_pattern = DATE
    period_pattern = rf"за период с ({DATE}) по ({DATE})"
    min_cells = 5

    def find_accounts(self, text, rows, period_from, period_to):
        # Таблица счетов: Номер счёта | Валюта | Остаток
        card = re.search(r"Номер карты:\s*\*+(\d{4})", text)
        suffix = f" *{card.group(1)}" if card else ""
        accounts = {   # по валюте: повтор строки той же валюты заменяет предыдущую
            clean(row[1]): ParsedAccount(number=clean(row[0]), currency=clean(row[1]), name=f"Freedom {clean(row[1])}{suffix}",
                                         opening=None,   # Freedom не печатает входящий остаток
                                         closing=_amount(row[2]))
            for row in rows
            if len(row) == 3 and clean(row[0]).startswith("KZ") and re.fullmatch(r"[A-Z]{3}", clean(row[1]))
        }
        if not accounts:
            raise self.error("не нашёл таблицу счетов")
        return list(accounts.values())

    def parse_row(self, row, accounts):
        # Дата | Сумма | Валюта | Операция | Детали
        ccy = clean(row[2]) or "KZT"
        account = next((a for a in accounts if a.currency == ccy), accounts[0])
        details = clean(row[4])
        return ParsedTxn(
            account_number=account.number,
            date=parse_date(clean(row[0])),
            amount=_amount(row[1]),
            currency=account.currency,
            op_type=clean(row[3]),
            description=details,
            merchant=_merchant(details),
        )

    def notes(self):
        return ["Freedom не печатает входящий остаток: сохранены остатки на конец периода, сверка по сумме операций не делается."]


def _amount(cell: str) -> float:
    """«-6,573.00 ₸» / «1.50 $» → число."""
    return parse_amount_en(re.sub(r"[^\d,.\-+]", "", clean(cell)))


def _merchant(details: str) -> str:
    m = re.search(r'(?:ТОО|ИП|АО)\s*"([^"]+)"', details)
    if m:
        name = re.sub(r"\s*\(.*?\)", "", m.group(1))  # «Arbuz Group (Арбуз Груп)» → «Arbuz Group»
        return normalize_merchant(name)
    return normalize_merchant(details[:40])
