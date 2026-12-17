"""Выписка Halyk Bank по мультивалютному карточному счёту."""
from __future__ import annotations

import re

from ..categorize import normalize_merchant
from ..money import mask, parse_amount_ru, parse_date
from .base import ParsedAccount, ParsedTxn, StatementParser, clean

DATE = r"\d{2}\.\d{2}\.\d{4}"
CCY = r"(KZT|USD|EUR|RUB|GBP|CNY|AED|TRY)"
BAL = re.compile(rf"(-?[\d\s ]+,\d{{2}})\s*{CCY}")


class HalykParser(StatementParser):
    name = "Halyk"
    bank = "halyk"
    bank_name = "Halyk"
    markers = ("HSBKKZKX", "Народный Банк", "halykbank")
    date_pattern = DATE
    period_pattern = rf"Период выписки:\s*с\s*({DATE})\s*по\s*({DATE})"
    min_cells = 9

    def find_accounts(self, text, rows, period_from, period_to):
        # первый счёт в шапке (обычно KZT) — основной: к нему привязана карта
        numbers = dict(re.findall(rf"Номер сч[её]та {CCY}:\s*(KZ[0-9A-Z]+)", text))
        if not numbers:
            raise self.error("не нашёл номера счетов")
        opening = _balances(text, "Входящий остаток")
        closing = _balances(text, "Исходящий остаток")
        return [ParsedAccount(number=n, currency=c, name=f"Halyk {c} {mask(n)}", opening=opening.get(c), closing=closing.get(c))
                for c, n in numbers.items()]

    def parse_row(self, row, accounts):
        numbers = {a.currency: a.number for a in accounts}
        primary = accounts[0].currency
        desc = clean(row[2])
        amount = round(_num(row[5]) + _num(row[6]) + _num(row[7]), 2)
        op_ccy, op_amount = clean(row[4]), _num(row[3])
        cm = re.search(rf"\({CCY}\)", clean(row[8]))
        if cm:
            ccy = cm.group(1)
        elif op_ccy in numbers and op_ccy != primary and abs(abs(amount) - abs(op_amount)) < 0.005:
            # операция по карте в валюте, и сумма в валюте счёта совпала с суммой операции —
            # значит, списали с валютного счёта (например, покупка в долларах с долларового счёта)
            ccy = op_ccy
        else:
            ccy = primary
        return ParsedTxn(
            account_number=numbers.get(ccy, numbers[primary]),
            date=parse_date(clean(row[0])),
            amount=amount,
            currency=ccy,
            op_type=_op_type(desc),
            description=desc,
            merchant=_merchant(desc),
        )

    def keep_accounts(self, accounts, transactions):
        """Пустые валютные счета (без операций и с нулевыми остатками) не создаём."""
        used = {t.currency for t in transactions}
        return [a for a in accounts if a.currency in used or a.closing or a.opening]


def _balances(text: str, label: str) -> dict[str, float]:
    m = re.search(rf"{label}:\s*(.+)", text)
    if not m:
        return {}
    return {c: parse_amount_ru(v) for v, c in BAL.findall(m.group(1))}


def _num(cell: str | None) -> float:
    c = clean(cell)
    return parse_amount_ru(c) if c else 0.0


def _op_type(desc: str) -> str:
    d = desc.lower()
    if "оплаты у коммерсанта" in d or d.startswith("покупка"):
        return "Покупка"
    if "комиссия" in d:
        return "Комиссия"
    if d.startswith("перевод"):
        return "Перевод"
    if d.startswith("поступление") or d.startswith("пополнение"):
        return "Поступление"
    if "снятие" in d:
        return "Снятие"
    return " ".join(desc.split()[:3])


def _merchant(desc: str) -> str:
    m = re.search(r"коммерсанта\s+(.+)", desc, re.I)
    return normalize_merchant(m.group(1) if m else desc)
