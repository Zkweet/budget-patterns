"""Композиционный корень: здесь, и только здесь, решается, какие настоящие объекты получит приложение.

Остальной код получает зависимости параметрами: источники синхронизации — хранилище ключей,
категоризация и чат — клиент Claude, страницы — Services. Для тестов собирается свой Services
с ключами в памяти и временной базой; подменять глобальные переменные модулей не нужно.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

import anthropic

from . import ai, db
from .secrets import KeyringStore, KeyStore
from .sources import SyncStep, default_steps


@dataclass(frozen=True)
class Services:
    keys: KeyStore
    db_path: Path

    def connect(self) -> sqlite3.Connection:
        return db.connect(self.db_path)

    def claude(self) -> anthropic.Anthropic:
        """Новый клиент с текущим ключом: ключ, сохранённый в Настройках, работает сразу."""
        return ai.get_client(self.keys)

    def sync_steps(self) -> list[SyncStep]:
        return default_steps(self.keys)


def production() -> Services:
    """Настоящие ключи из keyring и база data/budget.db (или из переменной BUDGET_DB)."""
    return Services(keys=KeyringStore(), db_path=db.DB_PATH)
