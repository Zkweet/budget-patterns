"""Определяем банк по тексту PDF и разбираем выписку."""
from __future__ import annotations

import io

import pdfplumber

from . import kaspi_deposit
from .freedom import FreedomParser
from .halyk import HalykParser
from .kaspi import KaspiParser
from .kaspi_deposit import KaspiDepositParser
from .base import CheckResult, ParsedStatement, UnsupportedStatement, reconcile

__all__ = ["parse_pdf", "reconcile", "ParsedStatement", "CheckResult", "UnsupportedStatement", "BANK_NAMES"]

BANK_NAMES = {"kaspi": "Kaspi", "halyk": "Halyk", "freedom": "Freedom"}

# Halyk печатает без пробелов между словами — уменьшенный допуск их восстанавливает
TEXT_TOL = 1


def extract(data: bytes) -> tuple[str, list[list[str]]]:
    texts, rows = [], []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            texts.append(page.extract_text(x_tolerance=TEXT_TOL) or "")
            for table in page.extract_tables(table_settings={"text_x_tolerance": TEXT_TOL}):
                rows.extend([c or "" for c in row] for row in table)
    return "\n".join(texts), rows


def detect(text: str) -> str:
    # Смотрим только начало документа: в операциях могут встречаться реквизиты других банков
    # (например, перевод на Kaspi в выписке Freedom содержит БИК Kaspi)
    for size in (400, 1500):
        head = text[:size]
        if kaspi_deposit.is_deposit(head):
            return "kaspi_deposit"
        if "Kaspi Bank" in head or "Kaspi Gold" in head or "CASPKZKA" in head:
            return "kaspi"
        if "HSBKKZKX" in head or "Народный Банк" in head or "halykbank" in head:
            return "halyk"
        if "KSNVKZKA" in head or "Фридом Банк" in head or "bankffin" in head:
            return "freedom"
    raise UnsupportedStatement("Не узнал банк. Поддерживаются выписки Kaspi Gold, Kaspi Депозит, Halyk и Freedom Super Card.")


PARSERS = {"kaspi": KaspiParser(), "kaspi_deposit": KaspiDepositParser(), "halyk": HalykParser(), "freedom": FreedomParser()}


def parse_pdf(data: bytes) -> ParsedStatement:
    text, rows = extract(data)
    if not text.strip():
        raise UnsupportedStatement("В PDF нет текста (скан?). Скачай выписку из приложения банка заново.")
    return PARSERS[detect(text)].parse(text, rows)
