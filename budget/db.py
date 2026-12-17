"""SQLite: схема и доступ к базе. Все данные лежат локально в data/budget.db."""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("BUDGET_DB", ROOT / "data" / "budget.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id          INTEGER PRIMARY KEY,
    ext_key     TEXT UNIQUE NOT NULL,      -- sha256 от номера счёта: сам номер не храним
    bank        TEXT NOT NULL,             -- kaspi | halyk | freedom
    name        TEXT NOT NULL,             -- «Kaspi Gold *0002»
    currency    TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'card'
);

CREATE TABLE IF NOT EXISTS statements (
    id           INTEGER PRIMARY KEY,
    file_hash    TEXT UNIQUE NOT NULL,
    bank         TEXT NOT NULL,
    period_from  TEXT,
    period_to    TEXT,
    imported_at  TEXT NOT NULL DEFAULT (datetime('now')),
    tx_new       INTEGER NOT NULL DEFAULT 0,
    tx_dup       INTEGER NOT NULL DEFAULT 0,
    check_status TEXT NOT NULL,            -- ok | mismatch | n/a
    check_note   TEXT
);

CREATE TABLE IF NOT EXISTS transactions (
    id              INTEGER PRIMARY KEY,
    account_id      INTEGER NOT NULL REFERENCES accounts(id),
    date            TEXT NOT NULL,         -- YYYY-MM-DD
    amount          REAL NOT NULL,         -- со знаком, в валюте счёта
    currency        TEXT NOT NULL,
    op_type         TEXT,                  -- как в выписке: «Покупка», «Перевод»…
    description     TEXT NOT NULL,
    merchant        TEXT,
    kind            TEXT,                  -- expense | income | transfer | invest
    category        TEXT,
    category_source TEXT,                  -- rule | ai | user | match
    needs_review    INTEGER NOT NULL DEFAULT 0,
    transfer_group  TEXT,                  -- пара внутренних переводов
    dedupe_key      TEXT UNIQUE NOT NULL,
    statement_id    INTEGER REFERENCES statements(id)
);
CREATE INDEX IF NOT EXISTS ix_tx_date ON transactions(date);

CREATE TABLE IF NOT EXISTS balance_snapshots (
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    date       TEXT NOT NULL,
    balance    REAL NOT NULL,
    source     TEXT NOT NULL,
    PRIMARY KEY (account_id, date)
);

CREATE TABLE IF NOT EXISTS merchant_rules (
    merchant TEXT PRIMARY KEY,             -- нормализованное имя мерчанта
    category TEXT NOT NULL,
    kind     TEXT NOT NULL,
    source   TEXT NOT NULL                 -- ai | user
);

CREATE TABLE IF NOT EXISTS fx_rates (
    date     TEXT NOT NULL,
    currency TEXT NOT NULL,
    rate_kzt REAL NOT NULL,                -- сколько тенге за 1 единицу валюты
    PRIMARY KEY (date, currency)
);

CREATE TABLE IF NOT EXISTS stock_positions (
    id           INTEGER PRIMARY KEY,
    ticker       TEXT NOT NULL,
    name         TEXT,
    market       TEXT NOT NULL,            -- US | KZ
    currency     TEXT NOT NULL,            -- USD | KZT
    quantity     REAL NOT NULL,
    avg_price    REAL,
    manual_price REAL,                     -- для KASE/AIX: цена вводится руками
    price_date   TEXT
);

CREATE TABLE IF NOT EXISTS manual_assets (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,              -- «Kaspi Депозит», «Наличные»…
    asset_class TEXT NOT NULL DEFAULT 'bank',
    currency   TEXT NOT NULL,
    amount     REAL NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (date('now'))
);

-- Снимки рыночных активов (крипта, скины, акции) после каждой синхронизации
CREATE TABLE IF NOT EXISTS holdings (
    date        TEXT NOT NULL,
    asset_class TEXT NOT NULL,             -- crypto | skins | stocks
    asset       TEXT NOT NULL,
    quantity    REAL NOT NULL,
    price       REAL,                      -- в price_ccy
    price_ccy   TEXT,
    value_kzt   REAL,
    extra       TEXT,                      -- JSON с деталями
    PRIMARY KEY (date, asset_class, asset)
);

CREATE TABLE IF NOT EXISTS skin_prices (
    market_hash_name TEXT NOT NULL,
    date             TEXT NOT NULL,
    price_usd        REAL,                 -- NULL: на CSFloat нет предложений
    PRIMARY KEY (market_hash_name, date)
);

CREATE TABLE IF NOT EXISTS networth_snapshots (
    date        TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    value_kzt   REAL NOT NULL,
    PRIMARY KEY (date, asset_class)
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS sync_log (
    id      INTEGER PRIMARY KEY,
    ts      TEXT NOT NULL DEFAULT (datetime('now')),
    source  TEXT NOT NULL,
    ok      INTEGER NOT NULL,
    message TEXT
);

-- ISIN → тикер (для бумаг из выписки с лицевого счёта)
CREATE TABLE IF NOT EXISTS isin_map (
    isin     TEXT PRIMARY KEY,
    ticker   TEXT NOT NULL,
    market   TEXT NOT NULL,
    currency TEXT NOT NULL,
    name     TEXT
);

-- Диалоги с AI-аналитиком (budget/chats.py): хранятся последние, чтобы пережить перезапуск
CREATE TABLE IF NOT EXISTS ai_chats (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,  -- номера не переиспользуются: по ним диалог открывается из адреса
    title      TEXT NOT NULL,              -- начало первого вопроса
    created_at TEXT NOT NULL,              -- местное время, YYYY-MM-DD HH:MM:SS
    updated_at TEXT NOT NULL,
    system     TEXT NOT NULL,              -- системный промпт беседы: фиксируется при её начале
    tools_key  TEXT NOT NULL,              -- отпечаток набора инструментов, с которым шла беседа
    history    TEXT NOT NULL,              -- JSON: сообщения для API, без правок
    display    TEXT NOT NULL               -- JSON: что показано на экране
);
"""


def _migrate(conn: sqlite3.Connection) -> None:
    """Добавляет колонки, которых не было в ранних версиях базы."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(stock_positions)")}
    if "isin" not in cols:
        conn.execute("ALTER TABLE stock_positions ADD COLUMN isin TEXT")
        conn.commit()
    # Провайдер ИИ, с которым шла беседа: до появления Gemini все беседы были с Claude
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(ai_chats)")}
    if "provider" not in cols:
        conn.execute("ALTER TABLE ai_chats ADD COLUMN provider TEXT NOT NULL DEFAULT 'claude'")
        conn.commit()


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    p = Path(path) if path else DB_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


@contextmanager
def session(path: Path | str | None = None):
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row and row["value"] not in (None, "") else default


def set_setting(conn: sqlite3.Connection, key: str, value: str | None) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def log_sync(conn: sqlite3.Connection, source: str, ok: bool, message: str = "") -> None:
    conn.execute(
        "INSERT INTO sync_log(source, ok, message) VALUES(?, ?, ?)", (source, int(ok), message[:500])
    )
