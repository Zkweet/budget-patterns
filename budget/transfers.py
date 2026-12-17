"""Поиск переводов между своими счетами в разных банках, чтобы не считать их доходом и расходом."""
from __future__ import annotations

import sqlite3
import uuid
from datetime import date

from .repositories import TransactionRepository

CANDIDATE_IN = ("Пополнение с карты", "Поступления")
TRANSFER_WORDS = ("перевод", "пополнение")


def match_internal_transfers(conn: sqlite3.Connection, max_days: int = 3) -> int:
    """Пара «минус X в одном банке» + «плюс X в другом» в пределах max_days дней → «Свои счета».
    Возвращает число найденных пар."""
    transactions = TransactionRepository(conn)
    incoming = transactions.incoming_transfer_candidates(CANDIDATE_IN)
    found = 0
    for inc in incoming:
        d0 = date.fromisoformat(inc["date"])
        rows = transactions.outgoing_without_pair(inc["amount"], inc["currency"], inc["account_id"])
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
            transactions.mark_transfer_pair(inc["id"], best[1]["id"], group)
            found += 1
    return found
