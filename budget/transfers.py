"""Поиск переводов между своими счетами в разных банках, чтобы не считать их доходом и расходом."""
from __future__ import annotations

import sqlite3
import uuid
from datetime import date

CANDIDATE_IN = ("Пополнение с карты", "Поступления")
TRANSFER_WORDS = ("перевод", "пополнение")


def match_internal_transfers(conn: sqlite3.Connection, max_days: int = 3) -> int:
    """Пара «минус X в одном банке» + «плюс X в другом» в пределах max_days дней → «Свои счета».
    Возвращает число найденных пар."""
    incoming = conn.execute(
        f"""SELECT t.id, t.account_id, t.date, t.amount, t.currency, a.bank
            FROM transactions t JOIN accounts a ON a.id = t.account_id
            WHERE t.amount > 0 AND t.transfer_group IS NULL
              AND COALESCE(t.category_source, '') != 'user'
              AND t.category IN ({','.join('?' * len(CANDIDATE_IN))})""",
        CANDIDATE_IN,
    ).fetchall()
    found = 0
    for inc in incoming:
        d0 = date.fromisoformat(inc["date"])
        rows = conn.execute(
            """SELECT t.id, t.date, t.op_type, t.description, a.bank
               FROM transactions t JOIN accounts a ON a.id = t.account_id
               WHERE t.amount = ? AND t.currency = ? AND t.account_id != ?
                 AND t.transfer_group IS NULL AND COALESCE(t.category_source, '') != 'user'""",
            (-inc["amount"], inc["currency"], inc["account_id"]),
        ).fetchall()
        best = None
        for r in rows:
            text = f"{r['op_type']} {r['description']}".lower()
            if not any(w in text for w in TRANSFER_WORDS):
                continue  # покупки на ту же сумму не считаем переводом
            gap = abs((date.fromisoformat(r["date"]) - d0).days)
            if gap <= max_days and (best is None or gap < best[0]):
                best = (gap, r)
        if best:
            group = uuid.uuid4().hex[:12]
            conn.execute(
                "UPDATE transactions SET kind = 'transfer', category = 'Свои счета', category_source = 'match', "
                "needs_review = 0, transfer_group = ? WHERE id IN (?, ?)",
                (group, inc["id"], best[1]["id"]),
            )
            found += 1
    return found
