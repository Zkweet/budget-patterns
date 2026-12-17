"""Импорт выписки в базу: счета, остатки, операции (без дублей), категории, поиск своих переводов."""
from __future__ import annotations

import hashlib
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable

from .categorize import classify
from .money import account_key, file_hash
from .parsers import BANK_NAMES, CheckResult, parse_pdf, reconcile
from .parsers.base import ParsedStatement, ParsedTxn
from .repositories import AccountRepository, NewTransaction, StatementRepository, TransactionRepository
from .transfers import match_internal_transfers


IBAN = re.compile(r"\bKZ[0-9A-Z]{14,}\b")


def scrub(text: str) -> str:
    """Номера счетов в описаниях операций заменяем на «KZ…1234» — полные номера в базе не нужны."""
    return IBAN.sub(lambda m: "KZ…" + m.group(0)[-4:], text or "")


@dataclass
class ImportResult:
    filename: str
    bank: str = ""
    period: str = ""
    status: str = "ok"            # ok | duplicate | error
    new: int = 0
    duplicates: int = 0
    transfers_matched: int = 0
    checks: list[CheckResult] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    error: str = ""


def check_status(checks: list[CheckResult]) -> str:
    """Итог сверки выписки: mismatch, если не сошёлся хоть один счёт; ok, если сошлись все; иначе n/a."""
    statuses = {c.status for c in checks}
    if "mismatch" in statuses:
        return "mismatch"
    return "ok" if statuses == {"ok"} else "n/a"


def dedupe_keys(account_ids: dict[str, int], transactions: list[ParsedTxn]) -> list[str]:
    """Ключ операции: счёт, дата, сумма, описание и номер повтора. Две одинаковые покупки в один день —
    разные операции (номер 1 и 2), а повторная загрузка той же выписки даёт те же ключи."""
    seen: Counter = Counter()
    keys = []
    for t in transactions:
        base = f"{account_ids[t.account_number]}|{t.date.isoformat()}|{t.amount:.2f}|{' '.join(t.description.lower().split())}"
        seen[base] += 1
        keys.append(hashlib.sha256(f"{base}|{seen[base]}".encode()).hexdigest())
    return keys


class StatementImporter:
    """Facade: одна операция «загрузить выписку» поверх разбора PDF, сверки, репозиториев, категоризации и
    поиска своих переводов. Страница «Выписки» знает только import_pdf()."""

    def __init__(self, conn: sqlite3.Connection, parse: Callable[[bytes], ParsedStatement] | None = None) -> None:
        """parse — разбор файла в ParsedStatement; по умолчанию PDF-выписка (parse_pdf).
        Демо-база и тесты передают сюда готовые синтетические выписки."""
        self.conn = conn
        self.parse = parse or parse_pdf
        self.statements = StatementRepository(conn)
        self.accounts = AccountRepository(conn)
        self.transactions = TransactionRepository(conn)

    def import_pdf(self, data: bytes, filename: str) -> ImportResult:
        res = ImportResult(filename=filename)
        fh = file_hash(data)
        if self.statements.exists(fh):
            res.status = "duplicate"
            res.notes.append("Этот файл уже загружен")
            return res
        try:
            st = self.parse(data)
        except Exception as e:
            res.status, res.error = "error", str(e)
            return res

        res.bank = BANK_NAMES.get(st.bank, st.bank)
        res.period = f"{st.period_from:%d.%m.%Y} – {st.period_to:%d.%m.%Y}" if st.period_from else ""
        res.checks = reconcile(st)
        res.notes.extend(st.notes)

        account_ids = self._save_accounts(st)
        statement_id = self.statements.add(
            fh, st.bank, st.period_from and st.period_from.isoformat(), st.period_to and st.period_to.isoformat(),
            check_status(res.checks), "; ".join(f"{c.account}: {c.note}" for c in res.checks),
        )
        res.new, res.duplicates = self._save_transactions(st, account_ids, statement_id)
        self.statements.set_counts(statement_id, res.new, res.duplicates)
        res.transfers_matched = match_internal_transfers(self.conn)
        self.conn.commit()
        return res

    def _save_accounts(self, st: ParsedStatement) -> dict[str, int]:
        """Счета выписки (по хешу номера) и их остатки на конец периода → {номер счёта: id}."""
        ids = {}
        for a in st.accounts:
            ids[a.number] = self.accounts.get_or_create(account_key(a.number), st.bank, a.name, a.currency)
            if a.closing is not None and st.period_to:
                self.accounts.save_balance(ids[a.number], st.period_to.isoformat(), a.closing)
        return ids

    def _save_transactions(self, st: ParsedStatement, account_ids: dict[str, int], statement_id: int) -> tuple[int, int]:
        """Операции с категориями; дубли пропускаются по ключу. → (новых, дублей)."""
        for t in st.transactions:
            t.description, t.merchant = scrub(t.description), scrub(t.merchant)
        new = 0
        for t, key in zip(st.transactions, dedupe_keys(account_ids, st.transactions)):
            kind, category, source, review = classify(self.conn, t.op_type, t.description, t.merchant, t.amount)
            new += self.transactions.add(NewTransaction(
                account_ids[t.account_number], t.date.isoformat(), t.amount, t.currency, t.op_type, t.description,
                t.merchant, kind, category, source if category else None, review, key, statement_id,
            ))
        return new, len(st.transactions) - new


def import_pdf(conn: sqlite3.Connection, data: bytes, filename: str) -> ImportResult:
    return StatementImporter(conn).import_pdf(data, filename)
