"""Выписка по Kaspi Депозиту (бывает на английском: «DEPOSIT statement balance for the period…»)."""
from __future__ import annotations

import re
from datetime import date

from ..categorize import normalize_merchant
from ..money import mask, parse_date
from .base import ParsedAccount, ParsedTxn, StatementParser, clean, signed_amount

DATE = r"\d{2}\.\d{2}\.\d{2}"
AMOUNT = r"([+-]?)\s*([\d\s ]+,\d{2})"


class KaspiDepositParser(StatementParser):
    name = "Kaspi Депозит"
    bank = "kaspi"
    bank_name = "Kaspi"
    date_pattern = DATE
    period_pattern = rf"(?:from|с)\s+({DATE})\s+(?:to|по)\s+({DATE})"

    def recognizes(self, head):
        h = head.lower()
        return ("deposit" in h and "statement" in h) or "по kaspi депозит" in h or "выписка по депозиту" in h

    def find_accounts(self, text, rows, period_from, period_to):
        acc = re.search(r"(?:Account number|Номер сч[её]та):\s*(KZ[0-9A-Z]+)", text)
        if not acc:
            raise self.error("не нашёл номер счёта")
        number = acc.group(1)
        ccy_m = re.search(r"(?:Currency|Валюта):\s*([A-Z]{3}|тенге|теңге)", text)
        ccy = ccy_m.group(1) if ccy_m and len(ccy_m.group(1)) == 3 else "KZT"
        return [ParsedAccount(number=number, currency=ccy, name=f"Kaspi Депозит {mask(number)}",
                              opening=_balance_on(text, period_from), closing=_balance_on(text, period_to))]

    def parse_row(self, row, accounts):
        # Дата | Сумма | Операция | Детали | Остаток
        am = re.match(rf"{AMOUNT}\s*₸", clean(row[1]))
        if not am:
            return None
        account = accounts[0]
        op, details = clean(row[2]), clean(row[3])
        return ParsedTxn(
            account_number=account.number, date=parse_date(clean(row[0])), amount=signed_amount(am.group(1), am.group(2)),
            currency=account.currency, op_type=op, description=details, merchant=normalize_merchant(details),
        )


def _balance_on(text: str, day: date) -> float | None:
    found = re.search(rf"(?:Deposit balance|Остаток на депозите|Баланс депозита)\s+(?:на\s+)?"
                      rf"{re.escape(f'{day:%d.%m.%y}')}:?\s*{AMOUNT}\s*₸", text)
    return signed_amount(found.group(1), found.group(2)) if found else None
