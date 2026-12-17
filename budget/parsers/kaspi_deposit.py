"""Выписка по Kaspi Депозиту (бывает на английском: «DEPOSIT statement balance for the period…»)."""
from __future__ import annotations

import re

from ..categorize import normalize_merchant
from ..money import mask, parse_amount_ru, parse_date
from .base import ParsedAccount, ParsedStatement, ParsedTxn, UnsupportedStatement, clean

DATE = r"\d{2}\.\d{2}\.\d{2}"
AMOUNT = r"([+-]?)\s*([\d\s ]+,\d{2})"


def is_deposit(text_head: str) -> bool:
    h = text_head.lower()
    return ("deposit" in h and "statement" in h) or "по kaspi депозит" in h or "выписка по депозиту" in h


def _signed(sign: str, number: str) -> float:
    v = parse_amount_ru(number)
    return -v if sign == "-" else v


def parse(text: str, rows: list[list[str]]) -> ParsedStatement:
    m = re.search(rf"(?:from|с)\s+({DATE})\s+(?:to|по)\s+({DATE})", text)
    if not m:
        raise UnsupportedStatement("Kaspi Депозит: не нашёл период выписки")
    acc = re.search(r"(?:Account number|Номер сч[её]та):\s*(KZ[0-9A-Z]+)", text)
    if not acc:
        raise UnsupportedStatement("Kaspi Депозит: не нашёл номер счёта")
    number = acc.group(1)

    def balance_on(d: str) -> float | None:
        mm = re.search(rf"(?:Deposit balance|Остаток на депозите|Баланс депозита)\s+(?:на\s+)?{re.escape(d)}:?\s*{AMOUNT}\s*₸", text)
        return _signed(mm.group(1), mm.group(2)) if mm else None

    ccy_m = re.search(r"(?:Currency|Валюта):\s*([A-Z]{3}|тенге|теңге)", text)
    ccy = ccy_m.group(1) if ccy_m and len(ccy_m.group(1)) == 3 else "KZT"
    account = ParsedAccount(number=number, currency=ccy, name=f"Kaspi Депозит {mask(number)}",
                            opening=balance_on(m.group(1)), closing=balance_on(m.group(2)))

    txs: list[ParsedTxn] = []
    for row in rows:
        # Дата | Сумма | Операция | Детали | Остаток
        if len(row) < 4 or not re.fullmatch(DATE, clean(row[0])):
            continue
        am = re.match(rf"{AMOUNT}\s*₸", clean(row[1]))
        if not am:
            continue
        op, details = clean(row[2]), clean(row[3])
        txs.append(ParsedTxn(
            account_number=number, date=parse_date(clean(row[0])), amount=_signed(am.group(1), am.group(2)),
            currency=ccy, op_type=op, description=details, merchant=normalize_merchant(details),
        ))
    return ParsedStatement("kaspi", parse_date(m.group(1)), parse_date(m.group(2)), [account], txs)
