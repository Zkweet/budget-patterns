"""Выписка Kaspi Gold (PDF «Справка об остатке» + приложенная выписка)."""
from __future__ import annotations

import re

from ..categorize import normalize_merchant
from ..money import parse_amount_ru, parse_date
from .base import ParsedAccount, ParsedStatement, ParsedTxn, UnsupportedStatement, clean

DATE = r"\d{2}\.\d{2}\.\d{2}"
AMOUNT = r"([+-])\s*([\d\s ]+,\d{2})"
ROW_TEXT = re.compile(rf"^({DATE})\s+{AMOUNT}\s*₸\s+(.*)$")
OPS = ["Перевод на свой счет", "Перевод на свой", "Пополнение", "Покупка", "Перевод", "Снятие", "Разное", "Платеж"]


def _signed(sign: str, number: str) -> float:
    value = parse_amount_ru(number)
    return -value if sign == "-" else value


def parse(text: str, rows: list[list[str]]) -> ParsedStatement:
    m = re.search(rf"за период с ({DATE}) по ({DATE})", text)
    if not m:
        raise UnsupportedStatement("Kaspi: не нашёл период выписки")
    p_from, p_to = parse_date(m.group(1)), parse_date(m.group(2))

    acc = re.search(r"Номер сч[её]та:\s*(KZ[0-9A-Z]+)", text)
    if not acc:
        raise UnsupportedStatement("Kaspi: не нашёл номер счёта")
    card = re.search(r"Номер карты:\s*\*?(\d{4})", text)
    number = acc.group(1)

    def balance_on(d: str) -> float | None:
        mm = re.search(rf"Доступно на {re.escape(d)}:?\s*{AMOUNT}", text)
        return _signed(mm.group(1), mm.group(2)) if mm else None

    summary = re.findall(
        rf"^\s*(?:Пополнения|Поступления со своих счетов|Зачисления кредитов|Переводы на свои счета|Переводы|"
        rf"Покупки|Снятия|Разное)\s+{AMOUNT}\s*₸", text, re.M)
    account = ParsedAccount(
        number=number,
        currency="KZT",
        name=f"Kaspi Gold *{card.group(1)}" if card else "Kaspi Gold",
        opening=balance_on(m.group(1)),
        closing=balance_on(m.group(2)),
        summary_total=round(sum(_signed(s, n) for s, n in summary), 2) if summary else None,
    )

    txs: list[ParsedTxn] = []
    for row in rows:
        if len(row) < 4 or not re.fullmatch(DATE, clean(row[0])):
            continue
        # «- 2 287,65 ₸» или с валютой покупки на второй строке: «- 2 287,65 ₸ (- 5,00 USD)»
        am = re.match(rf"{AMOUNT}\s*₸", clean(row[1]))
        if not am:
            continue
        op = clean(row[2])
        details_lines = [ln.strip() for ln in (row[3] or "").split("\n") if ln.strip()]
        fx = re.search(r"\(([^)]*[A-Z]{3})\)", clean(row[1]))
        if fx:
            details_lines.append(f"({fx.group(1)})")
        txs.append(_txn(number, clean(row[0]), _signed(am.group(1), am.group(2)), op, details_lines))

    if not txs:  # запасной путь: таблица не распозналась — читаем строки текста
        txs = _from_text(number, text)

    return ParsedStatement("kaspi", p_from, p_to, [account], txs)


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
            txs.append(_txn(number, m.group(1), _signed(m.group(2), m.group(3)), op, [details] if details else []))
        elif txs and line and not line.startswith(("- Сумма", "Раздел", "счета»", "АО «", "ААОО")):
            if line == "счет" and txs[-1].op_type == "Перевод на свой":
                txs[-1].op_type = "Перевод на свой счет"
            else:
                txs[-1].description = f"{txs[-1].description} {line}".strip()
        elif line.startswith(("- Сумма", "Раздел")):
            in_table = False
    return txs
