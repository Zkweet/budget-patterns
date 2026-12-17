"""Ключи API хранятся в Диспетчере учётных данных Windows (через keyring), не в файлах.

Хранилище ключей передаётся тем, кому оно нужно (внедрение зависимостей): источникам синхронизации,
провайдеру ИИ, страницам. Настоящее хранилище — KeyringStore, в тестах — MemoryKeyStore.
Кто какое хранилище получит, решается в одном месте: budget/services.py.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

import keyring
from keyring.errors import PasswordDeleteError

SERVICE = "budget-app"

KEYS = {
    "gemini_api_key": "Gemini API key (Google AI Studio)",
    "anthropic_api_key": "Anthropic API key",
    "binance_api_key": "Binance API key (только чтение)",
    "binance_api_secret": "Binance API secret",
    "csfloat_api_key": "CSFloat API key",
}


class KeyStore(ABC):
    @abstractmethod
    def get(self, name: str) -> str | None: ...

    @abstractmethod
    def set(self, name: str, value: str) -> None: ...  # noqa: A003 - короткое имя удобнее в вызовах

    @abstractmethod
    def delete(self, name: str) -> None: ...

    def is_set(self, name: str) -> bool:
        return bool(self.get(name))


class KeyringStore(KeyStore):
    """Диспетчер учётных данных Windows (на других системах — их хранилище ключей)."""

    def __init__(self, service: str = SERVICE) -> None:
        self.service = service

    def get(self, name):
        try:
            return keyring.get_password(self.service, name) or None
        except Exception:
            return None

    def set(self, name, value):
        keyring.set_password(self.service, name, value.strip())

    def delete(self, name):
        try:
            keyring.delete_password(self.service, name)
        except PasswordDeleteError:
            pass


class MemoryKeyStore(KeyStore):
    """Ключи в памяти: для тестов и проверки страниц без настоящих ключей."""

    def __init__(self, keys: dict[str, str] | None = None) -> None:
        self.keys = dict(keys or {})

    def get(self, name):
        return self.keys.get(name) or None

    def set(self, name, value):
        self.keys[name] = value.strip()

    def delete(self, name):
        self.keys.pop(name, None)
