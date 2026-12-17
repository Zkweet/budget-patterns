"""Категории операций: системные правила → твои правила по мерчанту → встроенные ключевые слова.
Что не распознано, отдаётся Claude (budget.ai.categorize_with_claude)."""
from __future__ import annotations

import re
import sqlite3
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import NamedTuple

from .db import get_setting

# kind: expense — расход, income — доход, transfer — между своими счетами, invest — вложения (крипта, акции, скины)
EXPENSE_CATEGORIES = [
    "Продукты", "Доставка еды", "Кафе и рестораны", "Такси и транспорт", "Подписки и сервисы",
    "Игры", "Одежда и обувь", "Здоровье и аптеки", "Красота и уход", "Связь и интернет",
    "Образование", "Развлечения", "Дом и техника", "Подарки", "Путешествия",
    "Переводы людям", "Наличные", "Комиссии банка", "Свои проекты", "Другое",
]
INCOME_CATEGORIES = ["Зарплата / стипендия", "Помощь от семьи", "Поступления", "Пополнение с карты",
                     "Проценты и кешбэк", "Возвраты", "Другой доход"]
INVEST_CATEGORIES = ["Крипта", "Акции", "Скины"]
TRANSFER_CATEGORIES = ["Свои счета", "Обмен валют"]
KINDS = ["expense", "income", "transfer", "invest"]
KIND_LABELS = {"expense": "Расход", "income": "Доход", "transfer": "Свои счета", "invest": "Вложения"}

# (regex по «операция + описание», kind, category, needs_review)
SYSTEM_RULES: list[tuple[re.Pattern, str, str, bool]] = [
    (re.compile(r"перевод на свой сч|со своего сч|со своих сч", re.I), "transfer", "Свои счета", False),
    # Kaspi Депозит ↔ Kaspi Gold (выписка депозита бывает на английском)
    (re.compile(r"transfer on the card|deposit received|withdrawal|пополнение депозита|с депозита", re.I),
     "transfer", "Свои счета", False),
    (re.compile(r"\binterest\b|вознагражден|капитализац|выплата процентов|процент\w* по вклад", re.I),
     "income", "Проценты и кешбэк", False),
    # Возврат за продукты уменьшает траты на продукты, а не считается доходом
    (re.compile(r"возврат.*arbuz|arbuz.*возврат", re.I), "expense", "Продукты", False),
    (re.compile(r"возврат денег|возврат средств|\brefund", re.I), "income", "Возвраты", False),
    # Взнос наличных уменьшает расход «Наличные» (снятые и обратно внесённые деньги — не трата)
    (re.compile(r"в kaspi банкомате|через банкомат|взнос наличных|пополнение наличными", re.I),
     "expense", "Наличные", False),
    (re.compile(r"перевод валюты .* на сч", re.I), "transfer", "Обмен валют", False),
    (re.compile(r"обмен валют|конвертац", re.I), "transfer", "Обмен валют", False),
    (re.compile(r"цифровых активов|binance", re.I), "invest", "Крипта", False),
    # Скины покупаются только на CSFloat (и подобных площадках); оплаты в Steam — это игры, а не вложения
    (re.compile(r"csfloat|skinport|buff163", re.I), "invest", "Скины", False),
    (re.compile(r"steam", re.I), "expense", "Игры", False),   # STEAMGAMES.COM, WL *STEAM PURCHASE…
    (re.compile(r"halyk invest|halyk finance|брокерск", re.I), "invest", "Акции", False),
    (re.compile(r"комиссия|regular charge", re.I), "expense", "Комиссии банка", False),
    (re.compile(r"снятие", re.I), "expense", "Наличные", False),
    # Кандидаты на «свои счета»: подтверждаются, если найдётся парная операция в другом банке
    (re.compile(r"с карты другого банка|перевод с карты на карту", re.I), "income", "Пополнение с карты", True),
    (re.compile(r"перевод на другую карту", re.I), "expense", "Переводы людям", True),
    (re.compile(r"поступление на сч", re.I), "income", "Поступления", False),
]

KEYWORD_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"glovo|wolt|yandex ?eda|яндекс ?еда|chocofood", re.I), "Доставка еды"),
    (re.compile(r"yandex\.?go|uber|indrive|onay|яндекс ?go", re.I), "Такси и транспорт"),
    (re.compile(r"arbuz|magnum|small|galmart|anvar|green ?sm|супермаркет|магазин", re.I), "Продукты"),
    (re.compile(r"patreon|spotify|netflix|youtube|apple\.com|google|openai|anthropic|claude", re.I), "Подписки и сервисы"),
    (re.compile(r"аптек|pharm|medical|клиник", re.I), "Здоровье и аптеки"),
    (re.compile(r"beeline|kcell|activ|tele2|altel|kazakhtelecom", re.I), "Связь и интернет"),
]

_NOISE = re.compile(r"\b\d{4,}\b|[*#№]+$")


def normalize_merchant(text: str) -> str:
    t = (text or "").upper()
    t = t.replace("КУРСОВАЯ РАЗНИЦА", "")
    t = _NOISE.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip(" .,-*")
    return t[:60]


# --- Цепочка правил (Chain of Responsibility) ---------------------------------------------------------------

class Classification(NamedTuple):
    kind: str
    category: str | None      # None — правила не узнали операцию, её разметит Claude или пользователь
    source: str               # rule | ai | user
    needs_review: bool


@dataclass
class Operation:
    """Операция, которую нужно отнести к категории."""
    op_type: str
    description: str
    merchant: str
    amount: float

    @property
    def text(self) -> str:
        """По этому тексту ищут регулярные выражения правил."""
        return f"{self.op_type} {self.description}"

    @property
    def default_kind(self) -> str:
        """Списание или покупка/оплата — расход, остальное — доход."""
        return "expense" if self.amount < 0 or re.search(r"покупка|оплат|платеж", self.op_type or "", re.I) else "income"


class Rule(ABC):
    """Звено цепочки: узнаёт операцию — отвечает, не узнаёт — передаёт следующему звену."""

    def __init__(self) -> None:
        self.next_rule: Rule | None = None

    def handle(self, op: Operation) -> Classification:
        result = self.check(op)
        if result is not None:
            return result
        if self.next_rule is None:
            raise LookupError("цепочка правил должна заканчиваться звеном, которое отвечает всегда")
        return self.next_rule.handle(op)

    @abstractmethod
    def check(self, op: Operation) -> Classification | None:
        """Классификация, если правило узнало операцию, иначе None."""


class FamilyRule(Rule):
    """Входящие переводы от родных (имена задаются в Настройках) — «Помощь от семьи»."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        super().__init__()
        self.conn = conn

    def check(self, op):
        if op.amount <= 0:
            return None
        names = [s.strip().lower() for s in (get_setting(self.conn, "family_senders", "") or "").split(",") if s.strip()]
        if any(name in op.text.lower() for name in names):
            return Classification("income", "Помощь от семьи", "rule", False)
        return None


class SystemRegexRule(Rule):
    """Встроенные правила по тексту операции (SYSTEM_RULES): свои счета, проценты, возвраты, крипта…"""

    def check(self, op):
        for pattern, kind, category, review in SYSTEM_RULES:
            if pattern.search(op.text):
                return Classification(kind, category, "rule", review)
        return None


class MerchantRule(Rule):
    """Правила, сохранённые для мерчанта пользователем или Claude (таблица merchant_rules)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        super().__init__()
        self.conn = conn

    def check(self, op):
        if not op.merchant:
            return None
        row = self.conn.execute("SELECT category, kind, source FROM merchant_rules WHERE merchant = ?",
                                (op.merchant,)).fetchone()
        return Classification(row["kind"], row["category"], row["source"], False) if row else None


class KeywordRule(Rule):
    """Расходы по ключевым словам (KEYWORD_RULES): доставка, такси, продукты, подписки…"""

    def check(self, op):
        if op.default_kind != "expense":
            return None
        for pattern, category in KEYWORD_RULES:
            if pattern.search(op.text):
                return Classification("expense", category, "rule", False)
        return None


class IncomingPurchaseRule(Rule):
    """Плюс по покупке — возврат или курсовая разница: это расход без категории."""

    def check(self, op):
        if op.default_kind == "income" and re.search(r"покупка", op.op_type or "", re.I):
            return Classification("expense", None, "rule", False)
        return None


class PersonTransferRule(Rule):
    """Переводы людям в Kaspi: это может быть и P2P-покупка крипты — пусть человек посмотрит."""

    def check(self, op):
        if not re.fullmatch(r"\s*перевод\s*", op.op_type or "", re.I):
            return None
        if op.amount < 0:
            return Classification("expense", "Переводы людям", "rule", True)
        return Classification("income", "Поступления", "rule", True)


class UnrecognizedRule(Rule):
    """Последнее звено: правила не узнали операцию — без категории (дальше её разметит Claude)."""

    def check(self, op):
        return Classification(op.default_kind, None, "rule", False)


def build_chain(*rules: Rule) -> Rule:
    """Связывает звенья по порядку и возвращает первое."""
    for current, following in zip(rules, rules[1:]):
        current.next_rule = following
    return rules[0]


def default_chain(conn: sqlite3.Connection) -> Rule:
    """Цепочка собирается здесь и только здесь. Порядок звеньев = порядок проверок, от него зависят результаты."""
    return build_chain(
        FamilyRule(conn),
        SystemRegexRule(),
        MerchantRule(conn),
        KeywordRule(),
        IncomingPurchaseRule(),
        PersonTransferRule(),
        UnrecognizedRule(),
    )


def classify(conn: sqlite3.Connection, op_type: str, description: str, merchant: str, amount: float) -> Classification:
    """→ (kind, category | None, source, needs_review)"""
    return default_chain(conn).handle(Operation(op_type, description, merchant, amount))


def reclassify_uncategorized(conn: sqlite3.Connection) -> int:
    """Прогнать правила заново по операциям без категории (например, после добавления новых правил)."""
    done = 0
    for r in conn.execute(
        "SELECT id, op_type, description, merchant, amount FROM transactions "
        "WHERE category IS NULL AND COALESCE(category_source, '') NOT IN ('user', 'match')"
    ).fetchall():
        kind, cat, source, review = classify(conn, r["op_type"], r["description"], r["merchant"], r["amount"])
        if cat:
            conn.execute(
                "UPDATE transactions SET kind = ?, category = ?, category_source = ?, needs_review = ? WHERE id = ?",
                (kind, cat, source, int(review), r["id"]),
            )
            done += 1
    return done


def apply_rule_to_merchant(conn: sqlite3.Connection, merchant: str, kind: str, category: str, source: str) -> int:
    """Сохранить правило и применить его ко всем операциям этого мерчанта (кроме правленых вручную)."""
    conn.execute(
        "INSERT INTO merchant_rules(merchant, category, kind, source) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(merchant) DO UPDATE SET category = excluded.category, kind = excluded.kind, source = excluded.source",
        (merchant, category, kind, source),
    )
    cur = conn.execute(
        "UPDATE transactions SET category = ?, kind = ?, category_source = ?, needs_review = 0 "
        "WHERE merchant = ? AND COALESCE(category_source, '') NOT IN ('user', 'match')",
        (category, kind, source, merchant),
    )
    return cur.rowcount
