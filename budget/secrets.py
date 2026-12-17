"""Ключи API хранятся в Диспетчере учётных данных Windows (через keyring), не в файлах.

Вариант Singleton: хранилище ключей — единственный объект KeyStore на всё приложение,
его достают через KeyStore.instance(). Функции модуля — короткий доступ к нему.
"""
from __future__ import annotations

import threading

import keyring
from keyring.errors import PasswordDeleteError

SERVICE = "budget-app"

KEYS = {
    "anthropic_api_key": "Anthropic API key",
    "binance_api_key": "Binance API key (только чтение)",
    "binance_api_secret": "Binance API secret",
    "csfloat_api_key": "CSFloat API key",
}


class KeyStore:
    """Singleton: один экземпляр на процесс. Страницы Streamlit работают в разных потоках — отсюда блокировка."""
    _instance: KeyStore | None = None
    _lock = threading.Lock()

    @classmethod
    def instance(cls) -> KeyStore:
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset(cls) -> None:
        """Только для тестов: следующий instance() создаст новый объект."""
        cls._instance = None

    def __init__(self, service: str = SERVICE) -> None:
        self.service = service

    def get(self, name: str) -> str | None:
        try:
            return keyring.get_password(self.service, name) or None
        except Exception:
            return None

    def set(self, name: str, value: str) -> None:  # noqa: A003 - короткое имя удобнее в вызовах
        keyring.set_password(self.service, name, value.strip())

    def delete(self, name: str) -> None:
        try:
            keyring.delete_password(self.service, name)
        except PasswordDeleteError:
            pass

    def is_set(self, name: str) -> bool:
        return bool(self.get(name))


def get(name: str) -> str | None:
    return KeyStore.instance().get(name)


def set(name: str, value: str) -> None:  # noqa: A001
    KeyStore.instance().set(name, value)


def delete(name: str) -> None:
    KeyStore.instance().delete(name)


def is_set(name: str) -> bool:
    return KeyStore.instance().is_set(name)
