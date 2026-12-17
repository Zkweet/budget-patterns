"""Сохранённые диалоги с AI-аналитиком (таблица ai_chats).

Беседа хранится целиком: то, что видно на экране (display), история для API (history) в формате провайдера,
с которым шла беседа (provider), и системный промпт, с которым она началась. Чтобы диалог можно было продолжить
после перезапуска, промпт и история должны вернуться в API ровно такими, какими уходили: блоки размышлений модели
подписаны, и подпись привязана к системному промпту, набору инструментов и всем предыдущим сообщениям. Поэтому
здесь ничего не правится — история только дописывается и целиком перезаписывается после каждого хода.

Если отправить историю как есть нельзя (в Настройках выбран другой провайдер или изменился набор инструментов),
беседа продолжается с того, что видно на экране: вопросы и ответы без вызовов инструментов и размышлений.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date, datetime

from typing import TYPE_CHECKING

from . import ai

if TYPE_CHECKING:
    from .ai_providers import AIProvider

KEEP = 20        # сколько последних диалогов хранится; более старые удаляются при создании нового
TITLE_LEN = 70


def title_of(question: str) -> str:
    """Название диалога — начало первого вопроса одной строкой."""
    text = " ".join(question.split())
    return text if len(text) <= TITLE_LEN else text[:TITLE_LEN - 1].rstrip() + "…"


def tools_key() -> str:
    """Отпечаток набора инструментов аналитика. Порядок инструментов не важен — важны имена, описания и схемы."""
    canon = json.dumps(sorted(ai.TOOLS, key=lambda t: t["name"]), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canon.encode()).hexdigest()[:16]


def from_display(display: list, provider: AIProvider) -> list:
    """История для API, собранная из того, что видно на экране: текст вопросов и ответов в формате провайдера."""
    return [provider.message(m["role"], [m["text"]]) for m in display]


def save(conn: sqlite3.Connection, chat_id: int | None, *, provider: str, system: str, history: list,
         display: list, now: datetime | None = None) -> int:
    """Записать беседу после завершённого хода: новую — создать, открытую — обновить. Возвращает её id."""
    stamp = (now or datetime.now()).isoformat(sep=" ", timespec="seconds")
    body = (provider, json.dumps(history, ensure_ascii=False), json.dumps(display, ensure_ascii=False), tools_key(),
            stamp)
    if chat_id is not None:
        cur = conn.execute(
            "UPDATE ai_chats SET provider = ?, history = ?, display = ?, tools_key = ?, updated_at = ? WHERE id = ?",
            (*body, chat_id),
        )
        if cur.rowcount:
            return chat_id
    # Новая беседа — или открытую тем временем удалили (например, в другой вкладке)
    cur = conn.execute(
        "INSERT INTO ai_chats(title, system, provider, history, display, tools_key, updated_at, created_at) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
        (title_of(display[0]["text"]), system, *body, stamp),
    )
    conn.execute(
        "DELETE FROM ai_chats WHERE id NOT IN (SELECT id FROM ai_chats ORDER BY updated_at DESC, id DESC LIMIT ?)",
        (KEEP,),
    )
    return cur.lastrowid


def load(conn: sqlite3.Connection, chat_id: int, provider: AIProvider) -> dict | None:
    """Беседа для продолжения с этим провайдером: day — день последнего хода (тогда модель в последний раз знала дату)."""
    row = conn.execute("SELECT * FROM ai_chats WHERE id = ?", (chat_id,)).fetchone()
    if not row:
        return None
    display = json.loads(row["display"])
    if row["provider"] == provider.name and row["tools_key"] == tools_key():
        history = json.loads(row["history"])
    else:
        history = from_display(display, provider)
    return {"id": row["id"], "title": row["title"], "system": row["system"], "provider": provider.name,
            "history": history, "display": display, "day": date.fromisoformat(row["updated_at"][:10])}


def recent(conn: sqlite3.Connection, limit: int = KEEP) -> list[dict]:
    """Последние диалоги, свежие сверху: id, title, updated_at."""
    rows = conn.execute(
        "SELECT id, title, updated_at FROM ai_chats ORDER BY updated_at DESC, id DESC LIMIT ?", (limit,)
    ).fetchall()
    return [dict(r) for r in rows]


def delete(conn: sqlite3.Connection, chat_id: int) -> None:
    conn.execute("DELETE FROM ai_chats WHERE id = ?", (chat_id,))
