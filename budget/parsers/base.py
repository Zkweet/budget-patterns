from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date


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
