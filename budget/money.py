"""Разбор сумм и дат из банковских выписок."""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime

_SPACES = re.compile(r"[\s  ]")


def parse_amount_ru(text: str) -> float:
    """«- 4 370,00 ₸» / «52 372,00» / «-11 923,90» → float. Пробелы — разделитель тысяч, запятая — дробная часть."""
    t = _SPACES.sub("", text).replace("₸", "").replace("$", "").replace("€", "")
    t = t.replace(",", ".")
    return float(t)


def parse_amount_en(text: str) -> float:
    """«+6,571.68 ₸» / «-150,000.00» → float. Запятая — разделитель тысяч, точка — дробная часть."""
    t = _SPACES.sub("", text).replace("₸", "").replace("$", "").replace("€", "")
    t = t.replace(",", "")
    return float(t)


def parse_date(text: str) -> date:
    """«13.11.26» или «13.11.2026» → date."""
    text = text.strip()
    fmt = "%d.%m.%y" if len(text) == 8 else "%d.%m.%Y"
    return datetime.strptime(text, fmt).date()


def account_key(number: str) -> str:
    """Номер счёта не храним в базе: вместо него — хеш (для сопоставления между выписками)."""
    return hashlib.sha256(number.strip().upper().encode()).hexdigest()


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def mask(number: str) -> str:
    """KZ…0001 → *0001"""
    digits = re.sub(r"\W", "", number)
    return "*" + digits[-4:] if digits else ""
