"""Импорт выписки в базу: счета, остатки, операции (без дублей), категории, поиск своих переводов."""
from __future__ import annotations

import hashlib
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field

from .categorize import classify
from .money import account_key, file_hash
from .parsers import BANK_NAMES, CheckResult, parse_pdf, reconcile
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


def import_pdf(conn: sqlite3.Connection, data: bytes, filename: str) -> ImportResult:
    res = ImportResult(filename=filename)
    fh = file_hash(data)
    if conn.execute("SELECT 1 FROM statements WHERE file_hash = ?", (fh,)).fetchone():
        res.status = "duplicate"
        res.notes.append("Этот файл уже загружен")
        return res
    try:
        st = parse_pdf(data)
    except Exception as e:
        res.status, res.error = "error", str(e)
        return res

    res.bank = BANK_NAMES.get(st.bank, st.bank)
    res.period = f"{st.period_from:%d.%m.%Y} – {st.period_to:%d.%m.%Y}" if st.period_from else ""
    res.checks = reconcile(st)
    res.notes.extend(st.notes)
    statuses = {c.status for c in res.checks}
    overall = "mismatch" if "mismatch" in statuses else ("ok" if statuses == {"ok"} else "n/a")

    acc_ids: dict[str, int] = {}
    for a in st.accounts:
        key = account_key(a.number)
        row = conn.execute("SELECT id FROM accounts WHERE ext_key = ?", (key,)).fetchone()
        if row:
            acc_ids[a.number] = row["id"]
        else:
            cur = conn.execute(
                "INSERT INTO accounts(ext_key, bank, name, currency) VALUES (?, ?, ?, ?)",
                (key, st.bank, a.name, a.currency),
            )
            acc_ids[a.number] = cur.lastrowid
        if a.closing is not None and st.period_to:
            conn.execute(
                "INSERT OR REPLACE INTO balance_snapshots(account_id, date, balance, source) VALUES (?, ?, ?, 'statement')",
                (acc_ids[a.number], st.period_to.isoformat(), a.closing),
            )

    cur = conn.execute(
        "INSERT INTO statements(file_hash, bank, period_from, period_to, check_status, check_note) VALUES (?, ?, ?, ?, ?, ?)",
        (fh, st.bank, st.period_from and st.period_from.isoformat(), st.period_to and st.period_to.isoformat(),
         overall, "; ".join(f"{c.account}: {c.note}" for c in res.checks)),
    )
    statement_id = cur.lastrowid

    seen: Counter = Counter()
    for t in st.transactions:
        t.description, t.merchant = scrub(t.description), scrub(t.merchant)
        acc_id = acc_ids[t.account_number]
        base = f"{acc_id}|{t.date.isoformat()}|{t.amount:.2f}|{' '.join(t.description.lower().split())}"
        seen[base] += 1  # две одинаковые покупки в один день — разные операции
        dedupe = hashlib.sha256(f"{base}|{seen[base]}".encode()).hexdigest()
        kind, category, source, review = classify(conn, t.op_type, t.description, t.merchant, t.amount)
        cur = conn.execute(
            """INSERT OR IGNORE INTO transactions
               (account_id, date, amount, currency, op_type, description, merchant, kind, category,
                category_source, needs_review, dedupe_key, statement_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (acc_id, t.date.isoformat(), t.amount, t.currency, t.op_type, t.description, t.merchant,
             kind, category, source if category else None, int(review), dedupe, statement_id),
        )
        if cur.rowcount:
            res.new += 1
        else:
            res.duplicates += 1

    conn.execute("UPDATE statements SET tx_new = ?, tx_dup = ? WHERE id = ?", (res.new, res.duplicates, statement_id))
    res.transfers_matched = match_internal_transfers(conn)
    conn.commit()
    return res
