"""Выписка Freedom Bank по карте Super Card."""
from __future__ import annotations

import re

from ..categorize import normalize_merchant
from ..money import parse_amount_en, parse_date
from .base import ParsedAccount, ParsedStatement, ParsedTxn, UnsupportedStatement, clean

DATE = r"\d{2}\.\d{2}\.\d{4}"


def parse(text: str, rows: list[list[str]]) -> ParsedStatement:
    m = re.search(rf"за период с ({DATE}) по ({DATE})", text)
    if not m:
        raise UnsupportedStatement("Freedom: не нашёл период выписки")
    card = re.search(r"Номер карты:\s*\*+(\d{4})", text)
    suffix = f" *{card.group(1)}" if card else ""

    accounts: dict[str, ParsedAccount] = {}
    for row in rows:
        if len(row) == 3 and clean(row[0]).startswith("KZ") and re.fullmatch(r"[A-Z]{3}", clean(row[1])):
            ccy = clean(row[1])
            accounts[ccy] = ParsedAccount(
                number=clean(row[0]),
                currency=ccy,
                name=f"Freedom {ccy}{suffix}",
                opening=None,   # Freedom не печатает входящий остаток
                closing=parse_amount_en(re.sub(r"[^\d,.\-+]", "", clean(row[2]))),
            )
    if not accounts:
        raise UnsupportedStatement("Freedom: не нашёл таблицу счетов")

    txs: list[ParsedTxn] = []
    for row in rows:
        if len(row) < 5 or not re.fullmatch(DATE, clean(row[0])):
            continue
        ccy = clean(row[2]) or "KZT"
        acc = accounts.get(ccy) or next(iter(accounts.values()))
        details = clean(row[4])
        txs.append(
            ParsedTxn(
                account_number=acc.number,
                date=parse_date(clean(row[0])),
                amount=parse_amount_en(re.sub(r"[^\d,.\-+]", "", clean(row[1]))),
                currency=acc.currency,
                op_type=clean(row[3]),
                description=details,
                merchant=_merchant(details),
            )
        )
    notes = ["Freedom не печатает входящий остаток: сохранены остатки на конец периода, сверка по сумме операций не делается."]
    return ParsedStatement("freedom", parse_date(m.group(1)), parse_date(m.group(2)), list(accounts.values()), txs, notes)


def _merchant(details: str) -> str:
    m = re.search(r'(?:ТОО|ИП|АО)\s*"([^"]+)"', details)
    if m:
        name = re.sub(r"\s*\(.*?\)", "", m.group(1))  # «Arbuz Group (Арбуз Груп)» → «Arbuz Group»
        return normalize_merchant(name)
    return normalize_merchant(details[:40])
