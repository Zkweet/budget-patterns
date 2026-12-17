"""Выписка Kaspi Gold (PDF «Справка об остатке» + приложенная выписка)."""
from __future__ import annotations

import re
from datetime import date

from ..categorize import normalize_merchant
from ..money import parse_date
from .base import ParsedAccount, ParsedTxn, StatementParser, clean, signed_amount

DATE = r"\d{2}\.\d{2}\.\d{2}"
AMOUNT = r"([+-])\s*([\d\s ]+,\d{2})"
ROW_TEXT = re.compile(rf"^({DATE})\s+{AMOUNT}\s*₸\s+(.*)$")
OPS = ["Перевод на свой счет", "Перевод на свой", "Пополнение", "Покупка", "Перевод", "Снятие", "Разное", "Платеж"]
SUMMARY = re.compile(
    rf"^\s*(?:Пополнения|Поступления со своих счетов|Зачисления кредитов|Переводы на свои счета|Переводы|"
    rf"Покупки|Снятия|Разное)\s+{AMOUNT}\s*₸", re.M)


class KaspiParser(StatementParser):
    name = "Kaspi"
    bank = "kaspi"
    bank_name = "Kaspi"
    markers = ("Kaspi Bank", "Kaspi Gold", "CASPKZKA")
    date_pattern = DATE
    period_pattern = rf"за период с ({DATE}) по ({DATE})"

    def find_accounts(self, text, rows, period_from, period_to):
        acc = re.search(r"Номер сч[её]та:\s*(KZ[0-9A-Z]+)", text)
        if not acc:
            raise self.error("не нашёл номер счёта")
        card = re.search(r"Номер карты:\s*\*?(\d{4})", text)
        summary = SUMMARY.findall(text)
        return [ParsedAccount(
            number=acc.group(1),
            currency="KZT",
            name=f"Kaspi Gold *{card.group(1)}" if card else "Kaspi Gold",
            opening=_available_on(text, period_from),
            closing=_available_on(text, period_to),
            summary_total=round(sum(signed_amount(s, n) for s, n in summary), 2) if summary else None,
        )]

    def find_transactions(self, text, rows, accounts):
        # запасной путь: таблица не распозналась — читаем строки текста
        return super().find_transactions(text, rows, accounts) or _from_text(accounts[0].number, text)

    def parse_row(self, row, accounts):
        # «- 2 287,65 ₸» или с валютой покупки на второй строке: «- 2 287,65 ₸ (- 5,00 USD)»
        am = re.match(rf"{AMOUNT}\s*₸", clean(row[1]))
        if not am:
            return None
        details_lines = [ln.strip() for ln in (row[3] or "").split("\n") if ln.strip()]
        fx = re.search(r"\(([^)]*[A-Z]{3})\)", clean(row[1]))
        if fx:
            details_lines.append(f"({fx.group(1)})")
        return _txn(accounts[0].number, clean(row[0]), signed_amount(am.group(1), am.group(2)), clean(row[2]), details_lines)


def _available_on(text: str, day: date) -> float | None:
    """Остаток «Доступно на 01.11.26» из шапки выписки."""
    found = re.search(rf"Доступно на {re.escape(f'{day:%d.%m.%y}')}:?\s*{AMOUNT}", text)
    return signed_amount(found.group(1), found.group(2)) if found else None


def _txn(number: str, d: str, amount: float, op: str, details_lines: list[str]) -> ParsedTxn:
    description = " ".join(details_lines)
    return ParsedTxn(
        account_number=number,
        date=parse_date(d),
        amount=amount,
        currency="KZT",
        op_type=op,
        description=description,
        merchant=normalize_merchant(details_lines[0] if details_lines else op),
    )


def _from_text(number: str, text: str) -> list[ParsedTxn]:
    txs: list[ParsedTxn] = []
    lines = text.splitlines()
    in_table = False
    for line in lines:
        line = line.strip()
        if line.startswith("Дата Сумма Операция"):
            in_table = True
            continue
        if not in_table:
            continue
        m = ROW_TEXT.match(line)
        if m:
            rest = m.group(4)
            op = next((o for o in OPS if rest.startswith(o)), rest.split(" ")[0])
            details = rest[len(op):].strip()
            txs.append(_txn(number, m.group(1), signed_amount(m.group(2), m.group(3)), op, [details] if details else []))
        elif txs and line and not line.startswith(("- Сумма", "Раздел", "счета»", "АО «", "ААОО")):
            if line == "счет" and txs[-1].op_type == "Перевод на свой":
                txs[-1].op_type = "Перевод на свой счет"
            else:
                txs[-1].description = f"{txs[-1].description} {line}".strip()
        elif line.startswith(("- Сумма", "Раздел")):
            in_table = False
    return txs
