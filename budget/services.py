"""Композиционный корень: здесь, и только здесь, решается, какие настоящие объекты получит приложение.

Остальной код получает зависимости параметрами: источники синхронизации — хранилище ключей,
категоризация и чат — провайдера ИИ (Claude или Gemini, см. budget/ai_providers.py), страницы — Services. Для тестов собирается свой Services
с ключами в памяти и временной базой; подменять глобальные переменные модулей не нужно.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import db
from .ai_providers import DEFAULT, PROVIDERS, AIProvider
from .secrets import KeyringStore, KeyStore
from .sources import SyncStep, default_steps


@dataclass(frozen=True)
class Services:
    keys: KeyStore
    db_path: Path

    def connect(self) -> sqlite3.Connection:
        return db.connect(self.db_path)

    def ai(self) -> AIProvider:
        """Провайдер ИИ, выбранный в Настройках (по умолчанию бесплатный Gemini), с текущим ключом:
        ключ и выбор, сохранённые в Настройках, работают сразу."""
        with db.session(self.db_path) as conn:
            choice = db.get_setting(conn, "ai_provider", DEFAULT)
        return PROVIDERS.get(choice, PROVIDERS[DEFAULT]).from_keys(self.keys)

    def sync_steps(self) -> list[SyncStep]:
        return default_steps(self.keys)


def production() -> Services:
    """Настоящие ключи из keyring и база data/budget.db (или из переменной BUDGET_DB)."""
    return Services(keys=KeyringStore(), db_path=db.DB_PATH)
