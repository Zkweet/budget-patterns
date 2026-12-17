"""Определяем банк по тексту PDF и разбираем выписку."""
from __future__ import annotations

import io

import pdfplumber

from .base import CheckResult, ParsedStatement, StatementParser, UnsupportedStatement, reconcile
from .freedom import FreedomParser
from .halyk import HalykParser
from .kaspi import KaspiParser
from .kaspi_deposit import KaspiDepositParser

__all__ = ["parse_pdf", "detect", "reconcile", "ParsedStatement", "CheckResult", "UnsupportedStatement", "BANK_NAMES"]

# Реестр парсеров. Новый банк — новый подкласс StatementParser и одна строка здесь; detect() не меняется.
# Порядок важен: Депозит раньше Kaspi Gold — в шапке выписки депозита тоже встречается «Kaspi».
PARSERS: list[StatementParser] = [KaspiDepositParser(), KaspiParser(), HalykParser(), FreedomParser()]

BANK_NAMES = {parser.bank: parser.bank_name for parser in PARSERS}

# Halyk печатает без пробелов между словами — уменьшенный допуск их восстанавливает
TEXT_TOL = 1

# Сколько первых символов считать шапкой. В операциях могут встречаться реквизиты других банков
# (например, перевод на Kaspi в выписке Freedom содержит БИК Kaspi), поэтому сначала смотрим только самое начало.
HEADER_SIZES = (400, 1500)


def extract(data: bytes) -> tuple[str, list[list[str]]]:
    texts, rows = [], []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            texts.append(page.extract_text(x_tolerance=TEXT_TOL) or "")
            for table in page.extract_tables(table_settings={"text_x_tolerance": TEXT_TOL}):
                rows.extend([c or "" for c in row] for row in table)
    return "\n".join(texts), rows


def detect(text: str) -> StatementParser:
    """Фабрика: по шапке выписки выбирает и возвращает нужный парсер."""
    for size in HEADER_SIZES:
        head = text[:size]
        for parser in PARSERS:
            if parser.recognizes(head):
                return parser
    raise UnsupportedStatement("Не узнал банк. Поддерживаются выписки Kaspi Gold, Kaspi Депозит, Halyk и Freedom Super Card.")


def parse_pdf(data: bytes) -> ParsedStatement:
    text, rows = extract(data)
    if not text.strip():
        raise UnsupportedStatement("В PDF нет текста (скан?). Скачай выписку из приложения банка заново.")
    return detect(text).parse(text, rows)
