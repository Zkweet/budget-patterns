"""Ключи API хранятся в Диспетчере учётных данных Windows (через keyring), не в файлах."""
from __future__ import annotations

import keyring
from keyring.errors import PasswordDeleteError

SERVICE = "budget-app"

KEYS = {
    "anthropic_api_key": "Anthropic API key",
    "binance_api_key": "Binance API key (только чтение)",
    "binance_api_secret": "Binance API secret",
    "csfloat_api_key": "CSFloat API key",
}


def get(name: str) -> str | None:
    try:
        return keyring.get_password(SERVICE, name) or None
    except Exception:
        return None


def set(name: str, value: str) -> None:  # noqa: A001 - короткое имя удобнее в вызовах
    keyring.set_password(SERVICE, name, value.strip())


def delete(name: str) -> None:
    try:
        keyring.delete_password(SERVICE, name)
    except PasswordDeleteError:
        pass


def is_set(name: str) -> bool:
    return bool(get(name))
