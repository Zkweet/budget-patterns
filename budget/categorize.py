"""Категории операций: системные правила → твои правила по мерчанту → встроенные ключевые слова.
Что не распознано, отдаётся Claude (budget.ai.categorize_with_claude)."""
from __future__ import annotations

import re
import sqlite3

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


def classify(conn: sqlite3.Connection, op_type: str, description: str, merchant: str, amount: float):
    """→ (kind, category | None, source, needs_review)"""
    text = f"{op_type} {description}"
    # Переводы от родных (список имён задаётся в Настройках) — «Помощь от семьи»
    if amount > 0:
        family = [s.strip().lower() for s in (get_setting(conn, "family_senders", "") or "").split(",") if s.strip()]
        if any(name in text.lower() for name in family):
            return "income", "Помощь от семьи", "rule", False
    for rx, kind, cat, review in SYSTEM_RULES:
        if rx.search(text):
            return kind, cat, "rule", review

    default_kind = "expense" if amount < 0 or re.search(r"покупка|оплат|платеж", op_type or "", re.I) else "income"

    if merchant:
        row = conn.execute(
            "SELECT category, kind, source FROM merchant_rules WHERE merchant = ?", (merchant,)
        ).fetchone()
        if row:
            return row["kind"], row["category"], row["source"], False

    if default_kind == "expense":
        for rx, cat in KEYWORD_RULES:
            if rx.search(text):
                return "expense", cat, "rule", False
    if default_kind == "income" and re.search(r"покупка", op_type or "", re.I):
        # плюс по покупке — возврат или курсовая разница
        return "expense", None, "rule", False

    # Переводы людям в Kaspi: это может быть и P2P-покупка крипты — пусть человек посмотрит
    if re.fullmatch(r"\s*перевод\s*", op_type or "", re.I):
        return ("expense" if amount < 0 else "income"), (
            "Переводы людям" if amount < 0 else "Поступления"
        ), "rule", True
    return default_kind, None, "rule", False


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
