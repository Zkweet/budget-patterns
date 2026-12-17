"""Тесты на синтетических данных (никаких настоящих выписок в репозитории)."""
import json
from datetime import date
from pathlib import Path

import pytest

from budget import analytics, db
from budget.categorize import classify, normalize_merchant
from budget.importer import scrub
from budget.money import parse_amount_en, parse_amount_ru, parse_date
from budget.parsers import detect, reconcile
from budget.secrets import MemoryKeyStore
from budget.services import Services
from budget.sources import default_steps
from budget.parsers.freedom import FreedomParser
from budget.parsers.halyk import HalykParser
from budget.parsers.kaspi import KaspiParser
from budget.parsers.kaspi_deposit import KaspiDepositParser
from budget.parsers.base import UnsupportedStatement
from budget.transfers import match_internal_transfers

FAKE_IBAN = "KZ00000A0000000000001"


@pytest.fixture
def conn(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    c = db.connect(path)
    yield c
    c.close()


def test_amounts_and_dates():
    assert parse_amount_ru("- 4 370,00 ₸") == -4370.0
    assert parse_amount_ru("52 372,00") == 52372.0
    assert parse_amount_en("+6,571.68 ₸") == 6571.68
    assert parse_date("13.11.26") == date(2026, 11, 13)
    assert parse_date("01.10.2026") == date(2026, 10, 1)


def test_detect_bank():
    assert isinstance(detect("Выписка по Kaspi Gold за период"), KaspiParser)
    assert isinstance(detect("БИК: HSBKKZKX"), HalykParser)
    assert isinstance(detect('АО "Фридом Банк Казахстан"'), FreedomParser)
    with pytest.raises(UnsupportedStatement):
        detect("какой-то другой банк")


KASPI_TEXT = f"""ВЫПИСКА
по Kaspi Gold за период с 01.11.26 по 05.11.26
Номер карты: *1111
Номер счета: {FAKE_IBAN}
Доступно на 05.11.26: + 1 500,00 ₸ Валюта счета: теңге
Доступно на 01.11.26 + 10 000,00 ₸ Остаток зарплатных денег 0,00 ₸
Доступно на 05.11.26 + 1 500,00 ₸
"""
KASPI_ROWS = [
    ["Дата", "Сумма", "Операция", "Детали"],
    ["05.11.26", "- 2 500,00 ₸", "Покупка", "TEST SHOP"],
    ["04.11.26", "+ 10,00 ₸", "Покупка", "Some* Service\nКурсовая разница"],
    ["03.11.26", "- 6 010,00 ₸", "Перевод на свой\nсчет", "На Kaspi Депозит"],
]


def test_kaspi_parse_and_reconcile():
    st = KaspiParser().parse(KASPI_TEXT, KASPI_ROWS)
    assert st.period_from == date(2026, 11, 1)
    acc = st.accounts[0]
    assert (acc.opening, acc.closing, acc.name) == (10000.0, 1500.0, "Kaspi Gold *1111")
    assert [t.amount for t in st.transactions] == [-2500.0, 10.0, -6010.0]
    assert st.transactions[2].op_type == "Перевод на свой счет"
    assert st.transactions[1].merchant == "SOME* SERVICE"
    assert reconcile(st)[0].status == "ok"


def test_kaspi_foreign_currency_and_summary():
    rows = KASPI_ROWS + [["02.11.26", "- 1 000,00 ₸\n(- 2,00 USD)", "Покупка", "Spotify AB"]]
    text = KASPI_TEXT.replace("+ 10 000,00 ₸ Остаток", "+ 11 000,00 ₸ Остаток") + \
        "Пополнения + 0,00 ₸\nПокупки - 3 490,00 ₸ Итого 0,00 ₸\nПереводы на свои счета - 6 010,00 ₸\n"
    st = KaspiParser().parse(text, rows)
    t = st.transactions[-1]
    assert (t.amount, t.description) == (-1000.0, "Spotify AB (- 2,00 USD)")
    assert st.accounts[0].summary_total == -9500.0
    assert reconcile(st)[0].status == "ok"
    # остаток в выписке не сходится, но все операции совпали со сводкой банка — это не ошибка разбора
    st.accounts[0].closing -= 100
    check = reconcile(st)[0]
    assert check.status == "ok" and "заблокированные" in check.note


def test_detect_uses_header_only():
    freedom_text = 'АО "Фридом Банк Казахстан"\nБИК KSNVKZKA\n' + "x" * 500 + "\nперевод на Kaspi Gold CASPKZKA"
    assert isinstance(detect(freedom_text), FreedomParser)
    assert isinstance(detect("DEPOSIT\nstatement balance for the period from 13.11.25 to 13.11.26"), KaspiDepositParser)


def test_kaspi_deposit_parse():
    text = (f"DEPOSIT\nstatement balance for the period from 01.11.26 to 30.11.26\nAccount number: {FAKE_IBAN}\n"
            "Deposit balance 30.11.26: 1 105,00 ₸\nCurrency: KZT\nDeposit balance 01.11.26 2 000,00 ₸\n")
    rows = [["Date", "Amount", "Transaction", "Details", "Deposit balance"],
            ["02.11.26", "-1 000,00 ₸", "Transfers", "Transfer on the card on kaspi.kz", "1 000,00 ₸"],
            ["30.11.26", "+105,00 ₸", "Interest", "Kaspi Deposit Interest", "1 105,00 ₸"]]
    st = KaspiDepositParser().parse(text, rows)
    assert st.accounts[0].name.startswith("Kaspi Депозит")
    assert [t.amount for t in st.transactions] == [-1000.0, 105.0]
    assert reconcile(st)[0].status == "ok"


def test_halyk_usd_card_purchase():
    text = HALYK_TEXT.replace("Исходящий остаток: 850,00 KZT; 0,00 USD", "Исходящий остаток: 850,00 KZT; 0,00 USD")
    rows = HALYK_ROWS + [
        ["23.10.2026", "23.10.2026", "Автоконвертация", "103,19", "USD", "103,19", "0,00", "0,00", "KZ00000A0000000000002\n(USD)"],
        ["23.10.2026", "24.10.2026", "Операция оплаты у\nкоммерсанта CSFLOAT", "-103,19", "USD", "0,00", "-103,19", "0,00", "400303******0000"],
    ]
    st = HalykParser().parse(text, rows)
    usd = [t for t in st.transactions if t.currency == "USD"]
    assert [t.amount for t in usd] == [103.19, -103.19]
    assert all(c.status == "ok" for c in reconcile(st))


def test_kaspi_text_fallback():
    text = KASPI_TEXT + "Дата Сумма Операция Детали\n05.11.26 - 2 500,00 ₸ Покупка TEST SHOP\n" \
        "03.11.26 - 5 000,00 ₸ Перевод на свой На Kaspi Депозит\nсчет\n- Сумма заблокирована.\n"
    st = KaspiParser().parse(text, [])
    assert [(t.op_type, t.amount) for t in st.transactions] == [("Покупка", -2500.0), ("Перевод на свой счет", -5000.0)]
    check = reconcile(st)[0]
    assert check.status == "mismatch" and "+1 000.00" in check.note  # 10 000 − 7 500 ≠ 1 500


HALYK_TEXT = f"""Период выписки: с 01.10.2026 по 31.10.2026
Номер счета KZT: {FAKE_IBAN} Входящий остаток: 1 000,00 KZT; 0,00 USD; 0,00 EUR;
Номер счета USD: KZ00000A0000000000002 Исходящий остаток: 850,00 KZT; 0,00 USD; 0,00 EUR;
Номер счета EUR: KZ00000A0000000000003
"""
HALYK_ROWS = [
    ["Всего:", "", "", "", "", "", "", "", ""],
    ["KZT", "", "", "", "", "500,00", "-600,00", "-50,00", ""],
    ["02.10.2026", "03.10.2026", "Операция оплаты у\nкоммерсанта TEST 123456", "-600,00", "KZT", "0,00", "-600,00", "0,00", "400303******0000"],
    ["10.10.2026", "10.10.2026", "Ежемесячная комиссия за\nобслуживание карточки", "0,00", "", "0,00", "0,00", "-50,00", "400303******0000"],
    ["20.10.2026", "20.10.2026", "Поступление на счет", "500,00", "KZT", "500,00", "0,00", "0,00", f"{FAKE_IBAN}\n(KZT)"],
]


def test_halyk_parse_and_reconcile():
    st = HalykParser().parse(HALYK_TEXT, HALYK_ROWS)
    assert [a.currency for a in st.accounts] == ["KZT"]  # пустые USD/EUR не создаём
    assert [t.amount for t in st.transactions] == [-600.0, -50.0, 500.0]
    assert st.transactions[0].merchant == "TEST"
    assert st.transactions[0].op_type == "Покупка"
    assert reconcile(st)[0].status == "ok"


FREEDOM_TEXT = "Выписка по карте Super Card\nза период с 01.09.2026 по 30.09.2026\nНомер карты: **2222\n"
FREEDOM_ROWS = [
    ["Номер счёта", "Валюта", "Остаток"],
    ["KZ00000A000000000USD", "USD", "1.50 $"],
    ["KZ00000A000000000KZT", "KZT", "2.56 ₸"],
    ["Дата", "Сумма", "Валюта", "Операция", "Детали"],
    ["23.09.2026", "-6,573.00 ₸", "KZT", "Платеж", 'ТОО "Arbuz Group (Арбуз Груп)" За\nоплату заказ 1 Arbuz'],
    ["04.09.2026", "-150,000.00 ₸", "KZT", "Перевод", "Покупка цифровых активов, в том\nчисле перевод"],
]


def test_freedom_parse():
    st = FreedomParser().parse(FREEDOM_TEXT, FREEDOM_ROWS)
    assert {a.currency: a.closing for a in st.accounts} == {"USD": 1.5, "KZT": 2.56}
    assert [t.amount for t in st.transactions] == [-6573.0, -150000.0]
    assert st.transactions[0].merchant == "ARBUZ GROUP"
    assert all(c.status == "n/a" for c in reconcile(st))


def test_classify(conn):
    assert classify(conn, "Перевод", "Покупка цифровых активов", "", -1)[:2] == ("invest", "Крипта")
    assert classify(conn, "Покупка", "STEAMGAMES.COM", "STEAMGAMES.COM", -1)[:2] == ("expense", "Игры")
    assert classify(conn, "Покупка", "CSFLOAT INC.", "CSFLOAT INC.", -1)[:2] == ("invest", "Скины")
    assert classify(conn, "Покупка", "GLOVO", "GLOVO", -1)[:2] == ("expense", "Доставка еды")
    assert classify(conn, "Перевод на свой счет", "На Kaspi Депозит", "", -1)[:2] == ("transfer", "Свои счета")
    kind, cat, _, review = classify(conn, "Пополнение", "С карты другого банка", "", 5)
    assert (kind, cat, review) == ("income", "Пополнение с карты", True)
    assert classify(conn, "Покупка", "UNKNOWN PLACE", "UNKNOWN PLACE", -1)[1] is None


def test_scrub_and_normalize():
    assert scrub(f"Перевод на счет {FAKE_IBAN}. По договору") == "Перевод на счет KZ…0001. По договору"
    assert normalize_merchant("STEAMGAMES.COM 4259522985") == "STEAMGAMES.COM"


def _add_tx(c, acc, d, amount, op, desc, category, kind):
    c.execute(
        "INSERT INTO transactions(account_id, date, amount, currency, op_type, description, merchant, kind, category, "
        "category_source, needs_review, dedupe_key) VALUES (?, ?, ?, 'KZT', ?, ?, ?, ?, ?, 'rule', 1, ?)",
        (acc, d, amount, op, desc, desc, kind, category, f"{acc}{d}{amount}{desc}"),
    )


def test_transfer_matching_and_cashflow(conn):
    conn.execute("INSERT INTO accounts(id, ext_key, bank, name, currency) VALUES (1,'a','halyk','H','KZT'), (2,'b','kaspi','K','KZT')")
    _add_tx(conn, 1, "2026-10-08", -39400, "Перевод", "Перевод на другую карту", "Переводы людям", "expense")
    _add_tx(conn, 2, "2026-10-09", 39400, "Пополнение", "С карты другого банка", "Пополнение с карты", "income")
    _add_tx(conn, 2, "2026-10-10", 39400, "Пополнение", "С карты другого банка", "Пополнение с карты", "income")
    _add_tx(conn, 2, "2026-10-11", -5000, "Покупка", "GLOVO", "Доставка еды", "expense")
    assert match_internal_transfers(conn) == 1
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM transactions ORDER BY id")]
    assert kinds == ["transfer", "transfer", "income", "expense"]
    cf = analytics.cashflow_by_month(conn)
    row = cf[cf["month"] == "2026-10"].iloc[0]
    assert (row["income"], row["expense"]) == (39400, 5000)


def test_csfloat_inventory_parse(monkeypatch):
    from budget.connectors import csfloat

    class Resp:
        status_code = 200

        def json(self):
            return [
                {"market_hash_name": "Case A", "type_name": "Container", "reference": {"predicted_price": 77, "base_price": 70}},
                {"market_hash_name": "Skin B", "type_name": "Skin", "reference": {"base_price": 1234}},
                {"market_hash_name": "Medal C", "type_name": "Collectible", "reference": None},
            ]

    monkeypatch.setattr(csfloat.requests, "get", lambda *a, **k: Resp())
    inv = csfloat.my_inventory("key")
    assert [(i["name"], i["price_cents"]) for i in inv] == [("Case A", 77.0), ("Skin B", 1234.0), ("Medal C", None)]


def _sec_html(rows: list[tuple[str, str, int]], as_of: str) -> bytes:
    body = "".join(
        f"<tr><td>{i}</td><td>{name}</td><td>адрес</td><td>{isin}</td><td>---</td><td>{q}</td><td>0</td>"
        f"<td>---</td><td>0</td><td>---</td><td>---</td></tr>"
        for i, (name, isin, q) in enumerate(rows, 1)
    )
    return (f"<html><title>Securities statement</title><p>Выписка с лицевого счета № 1 по состоянию на {as_of} 10:00:00</p>"
            f"<table><tr><td>Сведения о держателе</td><td>ТЕСТ ТЕСТОВ</td></tr></table>"
            f"<table><tbody>{body}</tbody></table></html>").encode()


def test_securities_import(conn):
    from budget import securities
    conn.execute("INSERT INTO isin_map VALUES ('US67066G1040', 'NVDA', 'US', 'USD', 'NVIDIA')")  # без сети
    first = _sec_html([("NVIDIA Corp.", "US67066G1040", 1), ('АО "Кселл"', "KZ1C00000876", 7)], "01.11.2026")
    r = securities.import_html(conn, first)
    assert r.status == "ok" and sorted(r.added) == ["KCEL × 7", "NVDA × 1"]
    assert r.need_price == ["KCEL"]
    assert securities.import_html(conn, first).status == "duplicate"

    # свежая выписка: Kcell докупили, NVIDIA продали
    r2 = securities.import_html(conn, _sec_html([('АО "Кселл"', "KZ1C00000876", 10)], "13.11.2026"))
    assert r2.updated == ["KCEL: 7 → 10"] and r2.removed == ["NVDA"]
    rows = conn.execute("SELECT ticker, market, currency, quantity FROM stock_positions").fetchall()
    assert [tuple(r) for r in rows] == [("KCEL", "KZ", "KZT", 10.0)]

    # старая выписка ничего не меняет
    assert securities.import_html(conn, _sec_html([("X", "KZ1C00000876", 1)], "01.10.2026")).status == "older"


def test_ai_tools_shape(conn):
    from budget import ai
    conn.execute("INSERT INTO accounts(id, ext_key, bank, name, currency) VALUES (1,'a','kaspi','Kaspi Gold *1','KZT')")
    conn.execute("INSERT INTO balance_snapshots VALUES (1, '2026-11-13', 1000, 'statement')")
    _add_tx(conn, 1, "2026-11-10", -500, "Покупка", "GLOVO", "Доставка еды", "expense")
    conn.commit()
    nw = ai.tool_get_net_worth({})
    assert nw["total_kzt"] == 1000
    found = ai.tool_find_transactions({"date_from": "", "date_to": "", "query": "glovo", "category": "", "kind": "", "limit": 10})
    assert found["count"] == 1 and found["rows"][0]["amount_kzt"] == -500
    spend = ai.tool_get_spending_by_category({"date_from": "2026-11-01", "date_to": "2026-11-30"})
    assert spend == [{"category": "Доставка еды", "spent_kzt": 500, "count": 1}]
    for tool in ai.TOOLS:  # схемы строгого режима: все поля обязательны, лишние запрещены
        schema = tool["input_schema"]
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])


def test_ui_formatting_helpers():
    import pandas as pd

    from ui.common import PALETTE, fmt_short, month_label, text_on, top_n

    assert fmt_short(1_983_419) == "1,98 млн ₸"
    assert fmt_short(2_000_000) == "2 млн ₸"
    assert fmt_short(450_400) == "450 тыс ₸"
    assert fmt_short(-12_600) == "-13 тыс ₸"
    assert fmt_short(None) == "—"
    assert month_label("2026-11") == "ноя 2026"
    # хвост сворачивается в «Остальное», сумма не теряется
    s = pd.Series({"a": 50, "b": 40, "c": 5, "d": 3, "e": 2})
    t = top_n(s, 2)
    assert list(t.index) == ["a", "b", "Остальное"] and t.sum() == s.sum()
    assert list(top_n(s, 4).index) == ["a", "b", "c", "d", "e"]  # одну строку не сворачиваем
    # палитры тем: одинаковое число слотов, на жёлтом — тёмная подпись
    assert len(PALETTE["light"]) == len(PALETTE["dark"]) == 8
    assert text_on(PALETTE["light"][3]) == text_on(PALETTE["dark"][3]) == "#0b0b0b"
    assert text_on(PALETTE["light"][0]) == "#ffffff"


def test_theme_config_matches_palette():
    """Цвета графиков в .streamlit/config.toml и в ui/common.py не должны разъезжаться."""
    import tomllib
    from pathlib import Path

    from ui.common import PALETTE

    cfg = tomllib.loads((Path(__file__).parent.parent / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
    for m in ("light", "dark"):
        assert cfg["theme"][m]["chartCategoricalColors"] == PALETTE[m]
        assert cfg["theme"][m]["primaryColor"] == PALETTE[m][0]


def test_motion_css_matches_scripts():
    """Классы и длительности в скриптах движения и в CSS не должны разъезжаться."""
    from ui import common as ui

    for cls in ("pf-out", "pf-in"):
        assert f'"{cls}"' in ui._PAGE_FADE and f"html.{cls} " in ui._CSS
    assert '"pf-ready"' in ui._PAGE_FADE and "html:not(.pf-ready) " in ui._CSS  # первая загрузка вкладки
    assert f"opacity {ui.FADE_OUT_MS}ms" in ui._CSS
    assert f"animation: pf-in {ui.FADE_IN_MS}ms" in ui._CSS
    assert f"* {ui.STAGGER_MS}ms)" in ui._CSS
    assert f":nth-child({ui.STAGGER_MAX}) {{ --pf-i: {ui.STAGGER_MAX - 1}; }}" in ui._CSS
    assert f"const OUT_MS = {ui.FADE_OUT_MS}," in ui._PAGE_FADE
    # класс pf-in живёт, пока не проявится последний блок страницы
    assert f"IN_TOTAL_MS = {ui._FADE_IN_TOTAL_MS};" in ui._PAGE_FADE
    assert ui._FADE_IN_TOTAL_MS >= ui.FADE_IN_MS + ui.STAGGER_MS * ui.STAGGER_MAX
    assert f"const DUR_MS = {ui.COUNT_UP_MS};" in ui._COUNT_UP
    for script, guard in ((ui._PAGE_FADE, "__pageFade"), (ui._COUNT_UP, "__countUp")):
        assert f"if (window.{guard}) return;" in script  # ставится один раз на вкладку
        assert "prefers-reduced-motion" in script
        assert script in ui._SCRIPTS
    assert "__" not in ui._CSS  # все метки шаблона подставлены
    # анимации есть только там, где движение разрешено; у каждого вида анимации графика есть правило по ключу
    head, _, motion = ui._CSS.partition("@media (prefers-reduced-motion: no-preference)")
    assert "animation:" not in head and "animation:" in motion
    for anim in ui.ANIMS:
        assert f'[class*="st-key-{anim}_"]' in ui._CSS


def test_ui_markup_helpers():
    import pandas as pd

    from ui.common import (
        BAD, GOOD, REF_GRAY, _fresh_state, fmt_signed, md_plain, merged_periods, plural, rgba, shade, sparkline,
    )

    assert fmt_signed(12_400) == "+12 400 ₸" and fmt_signed(-3_100.4) == "−3 100 ₸"
    # чужой текст в подписи кнопки: разметка и $-формулы экранируются
    assert md_plain("Сколько $ ушло на *Steam* [2026]?") == r"Сколько \$ ушло на \*Steam\* \[2026\]?"
    forms = ("счёт", "счёта", "счетов")
    assert [plural(n, forms) for n in (1, 3, 6, 11, 21)] == ["1 счёт", "3 счёта", "6 счетов", "11 счетов", "21 счёт"]
    assert rgba("#2a78d6", 0.3) == "rgba(42,120,214,0.3)"
    assert shade("#ffffff", 0.5) == "#808080" and shade("#2a78d6", 0) == "#2a78d6"
    # мини-график — маска в стиле элемента: встроенный SVG st.html вырезает
    assert sparkline([5]) == ""
    spark = sparkline([1, 3, 2], "good")
    assert 'class="kpi-spark good"' in spark and "mask-image:url('data:image/svg+xml," in spark
    assert "<svg" not in spark
    assert spark.count('"') == 4  # кавычки только у атрибутов class и style: рисунок маски закодирован в URL
    # свежесть: цвет точки всегда вместе с подписью словами
    today = date(2026, 11, 20)
    assert _fresh_state("2026-11-20", today) == (GOOD, "20.11 · сегодня")
    assert _fresh_state("2026-11-13", today) == (GOOD, "13.11 · 7 дн. назад")
    assert _fresh_state("2026-09-01", today)[0] == BAD
    assert _fresh_state(None, today) == (REF_GRAY, "нет данных")
    # периоды выписок: перекрытия и соседние дни склеиваются, разрыв остаётся разрывом
    spans = merged_periods(pd.DataFrame({
        "bank": ["Kaspi", "Kaspi", "Kaspi", "Halyk"],
        "period_from": ["2026-01-01", "2026-02-01", "2026-06-01", "2026-03-01"],
        "period_to": ["2026-01-31", "2026-03-15", "2026-06-30", "2026-03-31"],
    }))
    assert [(r.bank, f"{r.start:%d.%m}", f"{r.to:%d.%m}") for r in spans.itertuples()] == [
        ("Kaspi", "01.01", "15.03"), ("Kaspi", "01.06", "30.06"), ("Halyk", "01.03", "31.03")]


def test_sync_reports_steps(conn, monkeypatch):
    """run_all сообщает наблюдателям о начале, ходе и итоге каждого шага; упавший шаг не останавливает остальные."""
    from budget import sync
    from budget.sources import SyncStep

    class Step(SyncStep):
        def __init__(self, name, action):
            self.name, self.action = name, action

        def run(self, conn, progress=None):
            return self.action(progress)

    def boom(progress):
        raise RuntimeError("нет связи")

    def skins(progress):
        progress(0.5, "AK-47")
        return "ок"

    steps = [Step("Курсы", lambda p: "USD 500"), Step("Binance", boom), Step("Скины CS2", skins),
             Step("Акции", lambda p: "ок")]
    events = []
    results = sync.run_all(conn, steps, only=["Курсы", "Binance", "Скины CS2"], observers=[Recorder(events)])
    failed = ("Binance", False, "RuntimeError: нет связи")
    assert results == [("Курсы", True, "USD 500"), failed, ("Скины CS2", True, "ок")]
    assert events == [("started", "Курсы"), ("finished", ("Курсы", True, "USD 500")),
                      ("started", "Binance"), ("finished", failed),
                      ("started", "Скины CS2"), ("progress", (0.5, "AK-47")), ("finished", ("Скины CS2", True, "ок"))]
    assert conn.execute("SELECT COUNT(*) n FROM sync_log").fetchone()["n"] == 3
    assert [r[0] for r in sync.run_all(conn, steps)] == ["Курсы", "Binance", "Скины CS2", "Акции"]  # без наблюдателей

    class OnlyFinished(sync.SyncObserver):  # наблюдатель переопределяет только нужные события
        def step_finished(self, result):
            events.append(result.name)

    events.clear()
    sync.run_all(conn, steps, only=["Скины CS2"], observers=[OnlyFinished(), Recorder(events)])
    assert events == [("started", "Скины CS2"), ("progress", (0.5, "AK-47")),
                      "Скины CS2", ("finished", ("Скины CS2", True, "ок"))]


def test_console_report_prints_each_step(capsys):
    """Запуск по расписанию печатает итог каждого шага в том же виде, что и раньше."""
    from budget.sync import ConsoleReport, StepResult
    report = ConsoleReport()
    report.step_started("Курсы")
    report.progress(0.5, "AK-47")
    report.step_finished(StepResult("Курсы", True, "USD 500"))
    report.step_finished(StepResult("Binance", False, "RuntimeError: нет связи"))
    assert capsys.readouterr().out == "[OK] Курсы: USD 500\n[ОШИБКА] Binance: RuntimeError: нет связи\n"


class Recorder:
    """Наблюдатель для тестов: записывает события синхронизации по порядку."""

    def __init__(self, events):
        self.events = events

    def step_started(self, name):
        self.events.append(("started", name))

    def step_finished(self, result):
        self.events.append(("finished", tuple(result)))

    def progress(self, share, item):
        self.events.append(("progress", (share, item)))


def test_ai_streaming_turn(conn, monkeypatch):
    """Стриминг: текст отдаётся по кускам, черновик перед инструментами сбрасывается, история только дописывается."""
    from types import SimpleNamespace as NS

    from budget import ai
    from budget.ai_providers import ClaudeProvider

    class Stream:
        def __init__(self, chunks, final):
            self.chunks, self.final = chunks, final

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        @property
        def text_stream(self):
            return iter(self.chunks)

        def get_final_message(self):
            return self.final

    calls = []

    class Messages:
        def stream(self, **params):
            calls.append(params)
            if len(calls) == 1:  # реплика и вызов инструмента
                return Stream(["Сейчас ", "посмотрю."], NS(stop_reason="tool_use", content=[
                    NS(type="text", text="Сейчас посмотрю."),
                    NS(type="tool_use", id="t1", name="get_net_worth", input={})]))
            return Stream(["Капитал ", "1 000 ₸"],
                          NS(stop_reason="end_turn", content=[NS(type="text", text="Капитал 1 000 ₸")]))

        def create(self, **params):
            raise AssertionError("с on_text запрос должен стримиться")

    client = NS(beta=NS(messages=Messages()))
    old = [{"role": "user", "content": "старый вопрос"}, {"role": "assistant", "content": "старый ответ"}]
    history = [*old, {"role": "user", "content": "Сколько у меня денег?"}]
    seen, tools = [], []
    answer = ClaudeProvider(client).run_turn(history, "system", on_tool=lambda name, args: tools.append(name),
                                             on_text=seen.append)
    assert answer == "Капитал 1 000 ₸"
    # None — начало запроса к модели: черновик «Сейчас посмотрю.» в ответ не входит
    assert seen == [None, "Сейчас ", "посмотрю.", None, "Капитал ", "1 000 ₸"]
    assert tools == ["get_net_worth"]
    assert history[:2] == old and [m["role"] for m in history[2:]] == ["user", "assistant", "user", "assistant"]
    assert history[4]["content"][0]["type"] == "tool_result" and history[4]["content"][0]["tool_use_id"] == "t1"
    assert all(c["model"] == ClaudeProvider.MODEL and c["betas"] == ClaudeProvider.BETAS
               and c["fallbacks"] == ClaudeProvider.FALLBACKS for c in calls)

    # вызов инструмента, оборванный на лимите длины, не выполняется; незавершённый ход убирается из истории
    class Cut:
        def stream(self, **params):
            return Stream([], NS(stop_reason="max_tokens", content=[
                NS(type="tool_use", id="t9", name="get_net_worth", input={})]))

    client = NS(beta=NS(messages=Cut()))
    history = [*old, {"role": "user", "content": "вопрос"}]
    with pytest.raises(ai.AIUnavailable):
        ClaudeProvider(client).run_turn(history, "system", on_tool=lambda name, args: tools.append(name),
                                        on_text=seen.append)
    assert history == old and tools == ["get_net_worth"]

    # без on_text — обычный запрос, как раньше
    class Plain:
        def create(self, **params):
            return NS(stop_reason="end_turn", content=[NS(type="text", text="ок")])

    client = NS(beta=NS(messages=Plain()))
    assert ClaudeProvider(client).run_turn([{"role": "user", "content": "вопрос"}], "system") == "ок"


def test_ai_chat_survives_restart(conn, monkeypatch):
    """Диалог сохраняется и после перезапуска уходит в API тем же: системный промпт и история байт в байт,
    блоки размышлений с подписями на месте, новый вопрос только дописывается."""
    import json
    from datetime import datetime
    from types import SimpleNamespace as NS

    from anthropic.types.beta import BetaTextBlock, BetaThinkingBlock, BetaToolUseBlock

    from budget import ai, chats
    from budget.ai_providers import ClaudeProvider, GeminiProvider

    sent = []

    class Messages:
        def create(self, **params):
            sent.append(json.dumps({"system": params["system"], "messages": params["messages"]}, ensure_ascii=False))
            think = BetaThinkingBlock(type="thinking", thinking="", signature=f"sig{len(sent)}")
            if len(sent) == 1:
                return NS(stop_reason="tool_use", content=[
                    think, BetaToolUseBlock(type="tool_use", id="t1", name="get_net_worth", input={})])
            return NS(stop_reason="end_turn", content=[think, BetaTextBlock(type="text", text=f"Ответ {len(sent)}")])

    claude = ClaudeProvider(NS(beta=NS(messages=Messages())))
    day1, day2 = date(2026, 11, 19), date(2026, 11, 20)
    system = ai.build_system(day1)
    history = [ai.user_message(claude, "Сколько у меня денег?", day1, day1)]
    assert history == [{"role": "user", "content": "Сколько у меня денег?"}]   # в тот же день — без пометки
    assert claude.run_turn(history, system) == "Ответ 2"
    # ответы модели лежат в истории обычными словарями, подпись размышлений не тронута
    assert history[1]["content"] == [{"type": "thinking", "thinking": "", "signature": "sig1"},
                                      {"type": "tool_use", "id": "t1", "name": "get_net_worth", "input": {}}]
    display = [{"role": "user", "text": "Сколько у меня денег?"}, {"role": "assistant", "text": "Ответ 2", "tools": []}]
    cid = chats.save(conn, None, provider="claude", system=system, history=history, display=display,
                     now=datetime(2026, 11, 19, 21, 5))
    conn.commit()
    before = json.dumps(history, ensure_ascii=False)

    # «перезапуск»: беседа читается из базы и продолжается на следующий день
    chat = chats.load(conn, cid, claude)
    assert (chat["system"], chat["display"], chat["day"]) == (system, display, day1)
    restored = chat["history"]
    assert json.dumps(restored, ensure_ascii=False) == before
    restored.append(ai.user_message(claude, "А сегодня?", day2, chat["day"]))
    note, question = restored[-1]["content"]   # дата сменилась: перед вопросом — пометка приложения
    assert "20.11.2026" in note["text"] and question == {"type": "text", "text": "А сегодня?"}
    assert claude.run_turn(restored, chat["system"]) == "Ответ 3"
    first, third = json.loads(sent[0]), json.loads(sent[2])
    assert third["system"] == first["system"] == system
    assert json.dumps(third["messages"][:4], ensure_ascii=False) == before and len(third["messages"]) == 5

    display += [{"role": "user", "text": "А сегодня?"}, {"role": "assistant", "text": "Ответ 3", "tools": []}]
    assert chats.save(conn, cid, provider="claude", system=system, history=restored, display=display,
                      now=datetime(2026, 11, 20, 9)) == cid
    assert chats.recent(conn) == [{"id": cid, "title": "Сколько у меня денег?", "updated_at": "2026-11-20 09:00:00"}]

    # набор инструментов изменился — подписи старых размышлений к нему не подходят:
    # беседа продолжается с того, что видно на экране (вопросы и ответы текстом)
    monkeypatch.setattr(ai, "TOOLS", ai.TOOLS[::-1])   # порядок инструментов не в счёт
    assert chats.load(conn, cid, claude)["history"] == restored
    monkeypatch.setattr(ai, "TOOLS", ai.TOOLS[:-1])
    texts = ["Сколько у меня денег?", "Ответ 2", "А сегодня?", "Ответ 3"]
    assert chats.load(conn, cid, claude)["history"] == [
        {"role": role, "content": text} for role, text in zip(["user", "assistant"] * 2, texts)]
    monkeypatch.undo()

    # в Настройках выбран Gemini — та же беседа продолжается в его формате
    gemini = GeminiProvider(client=None)
    assert chats.load(conn, cid, gemini)["history"] == [
        {"role": role, "parts": [{"text": text}]} for role, text in zip(["user", "model"] * 2, texts)]

    # хранятся только последние KEEP диалогов; название — начало первого вопроса одной строкой
    for n in range(chats.KEEP + 1):
        chats.save(conn, None, provider="claude", system="s", history=[], now=datetime(2026, 11, 21, 10, n),
                   display=[{"role": "user", "text": f"  вопрос\n{n} " + "х" * 80}])
    newest = chats.recent(conn)
    assert len(newest) == chats.KEEP and chats.load(conn, cid, claude) is None
    top = newest[0]
    assert top["title"].startswith(f"вопрос {chats.KEEP} ххх") and top["title"].endswith("…")
    assert len(top["title"]) == chats.TITLE_LEN
    # диалог удалили (например, в другой вкладке), а открытая вкладка его сохраняет — он создаётся заново,
    # под новым номером: старый номер не переиспользуется
    chats.delete(conn, top["id"])
    assert chats.load(conn, top["id"], claude) is None
    again = chats.save(conn, top["id"], provider="claude", system="s", history=[],
                       display=[{"role": "user", "text": "снова"}])
    assert again > top["id"] and chats.load(conn, again, claude)["title"] == "снова"


def test_launcher_app_window_and_icon(tmp_path):
    """Ярлык открывает окно-приложение только у браузеров на Chromium; значок рисуется нужного размера."""
    import importlib.machinery
    import importlib.util
    from pathlib import Path

    loader = importlib.machinery.SourceFileLoader("launch", str(Path(__file__).parent.parent / "launch.pyw"))
    launch = importlib.util.module_from_spec(importlib.util.spec_from_loader("launch", loader))
    loader.exec_module(launch)
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")
    firefox = tmp_path / "firefox.exe"
    firefox.write_bytes(b"")
    url = "http://127.0.0.1:8501"
    assert launch.app_command(chrome, url, (1440, 900)) == [str(chrome), f"--app={url}", "--window-size=1440,900"]
    assert launch.app_command(chrome, url) == [str(chrome), f"--app={url}"]
    assert launch.app_command(firefox, url) is None          # Firefox режима --app не знает
    assert launch.app_command(tmp_path / "msedge.exe", url) is None   # браузера нет на диске
    assert launch.app_command(None, url) is None
    img = launch.draw_icon(48)
    assert img.size == (48, 48) and img.getpixel((0, 0))[3] == 0      # углы скруглены (прозрачные)
    assert min(img.getpixel((24, 30))[:3]) >= 245                     # ножка знака ₸ белая


def test_backup_roundtrip(tmp_path, monkeypatch):
    import sqlite3

    from budget import backup
    try:
        backup.find_7z()
    except backup.BackupError:
        pytest.skip("нет 7-Zip")
    src = tmp_path / "src.db"
    c = db.connect(src)
    c.execute("INSERT INTO settings(key, value) VALUES ('steam_id', 'секрет-123')")
    c.commit()
    c.close()
    arc = tmp_path / "b" / "budget.db.7z"
    pwd = "тестовый пароль 'с апострофом' & пробелами %PATH%"
    with pytest.raises(backup.BackupError, match="символа"):
        backup.create(src, arc, password='с "кавычкой"')
    backup.create(src, arc, password=pwd)
    raw = arc.read_bytes()
    assert raw[:6] == b"7z\xbc\xaf\x27\x1c"
    assert b"steam_id" not in raw and b"budget" not in raw       # содержимое и имена файлов зашифрованы
    with pytest.raises(backup.BackupError, match="Неверный пароль"):
        backup.extract(arc, tmp_path / "bad", password="wrong password!!")
    target = tmp_path / "data" / "budget.db"
    target.parent.mkdir()
    target.write_bytes(b"old")
    old = backup.restore(arc, target, password=pwd)
    assert old.read_bytes() == b"old"                            # прежняя база не потеряна
    c = sqlite3.connect(target)
    assert c.execute("SELECT value FROM settings WHERE key='steam_id'").fetchone()[0] == "секрет-123"
    c.close()
    monkeypatch.setattr(backup, "keys", MemoryKeyStore())
    with pytest.raises(backup.BackupError, match="не задан"):
        backup.create(src, arc)


# --- Снимок результатов парсеров (тест-характеристика) ----------------------------------------------------------
# Снят на точке before. Рефакторинг парсеров не должен менять ни одного поля ParsedStatement.

DEPOSIT_TEXT = (f"DEPOSIT\nstatement balance for the period from 01.11.26 to 30.11.26\nAccount number: {FAKE_IBAN}\n"
                "Deposit balance 30.11.26: 1 105,00 ₸\nCurrency: KZT\nDeposit balance 01.11.26 2 000,00 ₸\n")
DEPOSIT_ROWS = [["Date", "Amount", "Transaction", "Details", "Deposit balance"],
                ["02.11.26", "-1 000,00 ₸", "Transfers", "Transfer on the card on kaspi.kz", "1 000,00 ₸"],
                ["30.11.26", "+105,00 ₸", "Interest", "Kaspi Deposit Interest", "1 105,00 ₸"]]
KASPI_FALLBACK_TEXT = (KASPI_TEXT + "Дата Сумма Операция Детали\n05.11.26 - 2 500,00 ₸ Покупка TEST SHOP\n"
                       "03.11.26 - 5 000,00 ₸ Перевод на свой На Kaspi Депозит\nсчет\n- Сумма заблокирована.\n")
HALYK_USD_ROWS = HALYK_ROWS + [
    ["23.10.2026", "23.10.2026", "Автоконвертация", "103,19", "USD", "103,19", "0,00", "0,00", "KZ00000A0000000000002\n(USD)"],
    ["23.10.2026", "24.10.2026", "Операция оплаты у\nкоммерсанта CSFLOAT", "-103,19", "USD", "0,00", "-103,19", "0,00", "400303******0000"],
]
PARSER_CASES = {   # имя случая → (банк, текст, строки таблиц)
    "kaspi": ("kaspi", KASPI_TEXT, KASPI_ROWS),
    "kaspi_text_fallback": ("kaspi", KASPI_FALLBACK_TEXT, []),
    "kaspi_deposit": ("kaspi_deposit", DEPOSIT_TEXT, DEPOSIT_ROWS),
    "halyk": ("halyk", HALYK_TEXT, HALYK_ROWS),
    "halyk_usd": ("halyk", HALYK_TEXT, HALYK_USD_ROWS),
    "freedom": ("freedom", FREEDOM_TEXT, FREEDOM_ROWS),
}
SNAPSHOT = Path(__file__).parent / "data" / "parsers_before.json"


def parse_case(bank: str, text: str, rows: list) -> dict:
    from dataclasses import asdict
    parsers = {"kaspi": KaspiParser(), "kaspi_deposit": KaspiDepositParser(), "halyk": HalykParser(), "freedom": FreedomParser()}
    return json.loads(json.dumps(asdict(parsers[bank].parse(text, rows)), default=str, ensure_ascii=False))


def test_new_bank_needs_no_change_in_detect(monkeypatch):
    """Открытость/закрытость: новый банк — новый подкласс в реестре, detect() и parse_pdf() не меняются."""
    from budget import parsers
    from budget.parsers.base import StatementParser

    class TestBankParser(StatementParser):
        name = bank_name = "Test Bank"
        bank = "testbank"
        markers = ("TESTBANK",)
        date_pattern = r"\d{2}\.\d{2}\.\d{4}"
        period_pattern = r"с (\S+) по (\S+)"

        def find_accounts(self, text, rows, period_from, period_to):
            return []

        def parse_row(self, row, accounts):
            return None

    monkeypatch.setattr(parsers, "PARSERS", parsers.PARSERS + [TestBankParser()])
    assert isinstance(detect("TESTBANK, выписка с 01.01.2026 по 31.01.2026"), TestBankParser)
    assert detect("TESTBANK с 01.01.2026 по 31.01.2026").parse("с 01.01.2026 по 31.01.2026", []).bank == "testbank"


def test_bank_names_for_interface():
    from budget.parsers import BANK_NAMES
    assert BANK_NAMES == {"kaspi": "Kaspi", "halyk": "Halyk", "freedom": "Freedom"}


@pytest.mark.parametrize("case", sorted(PARSER_CASES))
def test_parsers_match_snapshot(case):
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))[case]
    assert parse_case(*PARSER_CASES[case]) == expected


# --- Источники активов: поведение шагов синхронизации без сети ----------------------------------------------------

@pytest.fixture
def offline_sources(conn, monkeypatch):
    """Ключи «есть», курс доллара 500 ₸, все сетевые вызовы подменены."""
    import time as time_module

    from budget.connectors import binance, csfloat, quotes, steam
    monkeypatch.setattr(time_module, "sleep", lambda s: None)
    conn.execute("INSERT INTO fx_rates(date, currency, rate_kzt) VALUES (?, 'USD', 500)", (date.today().isoformat(),))
    monkeypatch.setattr(binance.Binance, "balances",
                        lambda self: ({"BTC": {"Spot": 0.01, "Earn": 0.02}, "DUST": {"Spot": 1.0}, "USDT": {"Funding": 10.0}},
                                      ["Funding: тест"]))
    monkeypatch.setattr(binance.Binance, "prices_usd", lambda self, assets: {"BTC": 100000.0, "DUST": 0.000001, "USDT": 1.0})
    monkeypatch.setattr(csfloat, "my_inventory", lambda key: [
        {"name": "Case A", "type": "Container", "price_cents": 50.0},
        {"name": "Case A", "type": "Container", "price_cents": None},
        {"name": "Skin B", "type": "Skin", "price_cents": 1000.0},
        {"name": "Medal C", "type": "Collectible", "price_cents": None},
    ])
    monkeypatch.setattr(steam, "fetch_inventory", lambda steam_id: [
        {"market_hash_name": "Case A", "count": 3, "marketable": True, "tradable": True, "type": "Container"},
        {"market_hash_name": "Medal C", "count": 1, "marketable": False, "tradable": False, "type": "Collectible"},
        {"market_hash_name": "Skin B", "count": 1, "marketable": True, "tradable": False, "type": "Skin"},
    ])
    monkeypatch.setattr(csfloat, "lowest_price_usd", lambda name, key, http=None: {"Case A": 0.4, "Skin B": None}[name])
    monkeypatch.setattr(quotes, "last_prices", lambda tickers: {"AAPL": 200.0})
    conn.execute("INSERT INTO stock_positions(ticker, name, market, currency, quantity, avg_price) "
                 "VALUES ('AAPL', 'Apple', 'US', 'USD', 2, 150), ('MSFT', 'Microsoft', 'US', 'USD', 1, 300)")
    conn.execute("INSERT INTO stock_positions(ticker, name, market, currency, quantity, manual_price, price_date) "
                 "VALUES ('KZTK', 'Казахтелеком', 'KZ', 'KZT', 10, 40000, '2026-12-01')")
    return conn


OFFLINE_KEYS = {"binance_api_key": "k", "binance_api_secret": "s", "csfloat_api_key": "c"}


def offline_steps():
    """Настоящие шаги синхронизации с ключами в памяти: keyring не трогается."""
    return default_steps(MemoryKeyStore(OFFLINE_KEYS))


def holdings(conn, asset_class):
    rows = conn.execute("SELECT asset, quantity, price, price_ccy, value_kzt, extra FROM holdings "
                        "WHERE asset_class = ? ORDER BY asset", (asset_class,))
    return [(r["asset"], r["quantity"], r["price"], r["price_ccy"],
             None if r["value_kzt"] is None else round(r["value_kzt"], 2), json.loads(r["extra"])) for r in rows]


def test_sync_sources_offline(offline_sources):
    from budget import sync
    conn = offline_sources
    results = dict((name, (ok, msg)) for name, ok, msg in sync.run_all(conn, offline_steps(), only=["Binance", "Скины CS2", "Акции"]))
    assert results["Binance"] == (True, "активов: 2, всего 1 505 000 ₸ (не удалось: Funding: тест)")
    assert holdings(conn, "crypto") == [
        ("BTC", 0.03, 100000.0, "USD", 1500000.0, {"wallets": {"Spot": 0.01, "Earn": 0.02}}),
        ("USDT", 10.0, 1.0, "USD", 5000.0, {"wallets": {"Funding": 10.0}}),
    ]
    assert results["Скины CS2"] == (True, "CSFloat: предметов 4 (3 названий), всего 5 500 ₸, без оценки: 1")
    assert holdings(conn, "skins") == [
        ("Case A", 2.0, 0.5, "USD", 500.0, {"type": "Container", "source": "CSFloat"}),
        ("Skin B", 1.0, 10.0, "USD", 5000.0, {"type": "Skin", "source": "CSFloat"}),
    ]
    assert results["Акции"] == (True, "позиций: 3, всего 600 000 ₸; нет котировки: MSFT")
    assert [(a, q, p, v) for a, q, p, _, v, _ in holdings(conn, "stocks")] == [
        ("AAPL", 2.0, 200.0, 200000.0), ("KZTK", 10.0, 40000.0, 400000.0), ("MSFT", 1.0, None, None)]


def test_sync_skins_fallback_to_steam(offline_sources, monkeypatch):
    """CSFloat не отдал инвентарь — инвентарь из Steam и цены листингов CSFloat; ход выполнения сообщается."""
    from budget import sync
    from budget.connectors import csfloat
    from budget.db import set_setting
    conn = offline_sources

    def refused(key):
        raise csfloat.CSFloatError("CSFloat отклонил ключ (HTTP 403)")

    monkeypatch.setattr(csfloat, "my_inventory", refused)
    (name, ok, msg), = sync.run_all(conn, offline_steps(), only=["Скины CS2"])
    assert not ok and "SteamID для запасного пути не указан" in msg and "HTTP 403" in msg

    set_setting(conn, "steam_id", "76561190000000000")
    events = []
    (name, ok, msg), = sync.run_all(conn, offline_steps(), only=["Скины CS2"], observers=[Recorder(events)])
    progress = [payload for kind, payload in events if kind == "progress"]
    assert ok and msg == ("Steam + CSFloat (запасной путь: CSFloat отклонил ключ (HTTP 403)): с ценой 1, "
                          "без цены 2, всего 600 ₸")
    assert progress == [(0.0, "Case A"), (1 / 3, "Medal C"), (2 / 3, "Skin B")]
    assert holdings(conn, "skins") == [("Case A", 3.0, 0.4, "USD", 600.0,
                                        {"type": "Container", "tradable": True, "source": "Steam + листинги CSFloat"})]
    cached = conn.execute("SELECT market_hash_name, price_usd FROM skin_prices ORDER BY 1").fetchall()
    assert [tuple(r) for r in cached] == [("Case A", 0.4), ("Medal C", None), ("Skin B", None)]


def test_sync_skips_sources_without_keys(conn):
    from budget import sync
    results = sync.run_all(conn, default_steps(MemoryKeyStore()), only=["Binance", "Скины CS2"])
    assert results == [("Binance", True, "пропущено: нет ключа Binance"), ("Скины CS2", True, "пропущено: нет ключа CSFloat")]


def test_skins_source_uses_injected_strategies(conn, monkeypatch):
    """Strategy: SkinsSource не знает, как оценивать скины, — стратегии можно подменить без правки источника."""
    from budget.holdings import Holding
    from budget.skin_pricing import SkinValuation, ValuationUnavailable
    from budget.sources import SkinsSource
    keys = MemoryKeyStore({"csfloat_api_key": "key"})
    conn.execute("INSERT INTO fx_rates(date, currency, rate_kzt) VALUES (?, 'USD', 500)", (date.today().isoformat(),))

    class Broken(SkinValuation):
        label = "Основная"

        def value(self, conn, api_key, usd, progress):
            raise ValuationUnavailable("нет доступа")

    class Fixed(SkinValuation):
        label = "Запасная"

        def value(self, conn, api_key, usd, progress):
            return [Holding("Case", 2, 1.0, "USD", 2 * usd)], "1 позиция"

    assert SkinsSource(keys, Fixed(), Broken()).run(conn) == "Запасная: 1 позиция"
    assert SkinsSource(keys, Broken(), Fixed()).run(conn) == "Запасная (запасной путь: нет доступа): 1 позиция"
    assert holdings(conn, "skins") == [("Case", 2.0, 1.0, "USD", 1000.0, {})]
    with pytest.raises(RuntimeError, match="Основная не отдал инвентарь \\(нет доступа\\), а нет доступа"):
        SkinsSource(keys, Broken(), Broken()).run(conn)


# --- Категоризация: результат classify() для каждой ветки (снято на точке before) -----------------------------
# Порядок проверок важен: родные → системные правила → правила по мерчанту → ключевые слова → переводы людям.

CLASSIFY_CASES = [
    (("Перевод", "Перевод от Иванова А.", "", 5000), ("income", "Помощь от семьи", "rule", False)),
    (("Перевод", "Перевод Иванова А.", "", -5000), ("expense", "Переводы людям", "rule", True)),
    (("Перевод на свой счет", "На Kaspi Депозит", "", -1), ("transfer", "Свои счета", "rule", False)),
    (("Transfers", "Transfer on the card on kaspi.kz", "", -1000), ("transfer", "Свои счета", "rule", False)),
    (("Interest", "Kaspi Deposit Interest", "", 105), ("income", "Проценты и кешбэк", "rule", False)),
    (("Покупка", "Возврат ARBUZ", "ARBUZ", 300), ("expense", "Продукты", "rule", False)),
    (("Пополнение", "Возврат денег", "", 300), ("income", "Возвраты", "rule", False)),
    (("Пополнение", "Взнос наличных в Kaspi банкомате", "", 1000), ("expense", "Наличные", "rule", False)),
    (("Перевод", "Перевод валюты USD на счет", "", -100), ("transfer", "Обмен валют", "rule", False)),
    (("Перевод", "Покупка цифровых активов", "", -1), ("invest", "Крипта", "rule", False)),
    (("Покупка", "CSFLOAT INC.", "CSFLOAT INC.", -1), ("invest", "Скины", "rule", False)),
    (("Покупка", "STEAMGAMES.COM", "STEAMGAMES.COM", -1), ("expense", "Игры", "rule", False)),
    (("Комиссия", "Ежемесячная комиссия", "", -50), ("expense", "Комиссии банка", "rule", False)),
    (("Снятие", "Снятие наличных", "", -5000), ("expense", "Наличные", "rule", False)),
    (("Пополнение", "С карты другого банка", "", 5), ("income", "Пополнение с карты", "rule", True)),
    (("Перевод", "Перевод на другую карту", "", -5), ("expense", "Переводы людям", "rule", True)),
    (("Поступление", "Поступление на счет", "", 500), ("income", "Поступления", "rule", False)),
    (("Покупка", "MY CAFE", "MY CAFE", -1500), ("expense", "Кафе и рестораны", "user", False)),
    (("Покупка", "GLOVO", "GLOVO", -1500), ("expense", "Подарки", "ai", False)),       # правило мерчанта важнее слов
    (("Покупка", "WOLT", "WOLT", -1500), ("expense", "Доставка еды", "rule", False)),
    (("Платеж", "Beeline", "BEELINE", -2000), ("expense", "Связь и интернет", "rule", False)),
    (("Покупка", "Some Service Курсовая разница", "SOME SERVICE", 10), ("expense", None, "rule", False)),
    (("Покупка", "UNKNOWN PLACE", "UNKNOWN PLACE", -1), ("expense", None, "rule", False)),
    (("Перевод", "Алия Б.", "АЛИЯ Б.", -3000), ("expense", "Переводы людям", "rule", True)),
    (("Перевод", "Алия Б.", "АЛИЯ Б.", 3000), ("income", "Поступления", "rule", True)),
    (("Пополнение", "Пополнение.", "ПОПОЛНЕНИЕ.", 12), ("income", None, "rule", False)),
    (("Разное", "Magnum возврат", "MAGNUM", 200), ("income", None, "rule", False)),
    (("Разное", "Magnum", "MAGNUM", -200), ("expense", "Продукты", "rule", False)),
    (("Покупка", "Glovo", "", -100), ("expense", "Доставка еды", "rule", False)),
]


@pytest.mark.parametrize("operation, expected", CLASSIFY_CASES)
def test_classify_every_branch(conn, operation, expected):
    db.set_setting(conn, "family_senders", "Иванова А., Петров")
    conn.execute("INSERT INTO merchant_rules VALUES ('MY CAFE', 'Кафе и рестораны', 'expense', 'user')")
    conn.execute("INSERT INTO merchant_rules VALUES ('GLOVO', 'Подарки', 'expense', 'ai')")
    assert tuple(classify(conn, *operation)) == expected


def test_rule_chain_is_extensible():
    """Новое правило — новое звено; остальные звенья и порядок их вызова не меняются."""
    from budget.categorize import Classification, KeywordRule, Operation, Rule, UnrecognizedRule, build_chain

    class TaxRule(Rule):
        def check(self, op):
            return Classification("expense", "Налоги", "rule", False) if "налог" in op.text.lower() else None

    chain = build_chain(TaxRule(), KeywordRule(), UnrecognizedRule())
    assert chain.handle(Operation("Платеж", "Налог на имущество", "", -100)).category == "Налоги"
    assert chain.handle(Operation("Покупка", "WOLT", "WOLT", -100)).category == "Доставка еды"
    assert chain.handle(Operation("Покупка", "???", "", -100)).category is None
    with pytest.raises(LookupError):
        build_chain(TaxRule()).handle(Operation("Покупка", "???", "", -100))


def test_import_flow_matches_snapshot(monkeypatch):
    """Импорт, дубли, свои переводы, правила и перекатегоризация дают ту же базу, что в точке before."""
    from tests import import_flow
    expected = json.loads((Path(__file__).parent / "data" / "import_flow_before.json").read_text(encoding="utf-8"))
    actual = json.loads(json.dumps(import_flow.run(monkeypatch.setattr), ensure_ascii=False))
    assert actual == expected


def test_importer_takes_parser_without_patching(conn):
    """Разбор файла передаётся фасаду импорта параметром — так демо-база грузит синтетические выписки."""
    from budget.importer import StatementImporter
    from tests import import_flow
    statements = {b"halyk": import_flow.halyk(), b"kaspi": import_flow.kaspi()}
    importer = StatementImporter(conn, parse=statements.__getitem__)
    first, second = importer.import_pdf(b"halyk", "h.pdf"), importer.import_pdf(b"kaspi", "k.pdf")
    assert (first.status, first.new, second.new, second.transfers_matched) == ("ok", 4, 3, 1)
    assert importer.import_pdf(b"halyk", "h.pdf").status == "duplicate"


def test_fx_save_rates_replaces_day(conn):
    from datetime import date
    from budget.connectors import fx_nbk
    fx_nbk.save_rates(conn, date(2026, 10, 1), {"USD": 500.0, "EUR": 540.0})
    fx_nbk.save_rates(conn, date(2026, 10, 1), {"USD": 505.0})
    assert fx_nbk.rate(conn, "USD", "2026-10-02") == 505.0 and fx_nbk.rate(conn, "EUR") == 540.0


def test_transaction_repository_keeps_manual_and_private_rules(conn):
    """Правила не трогают ручные категории; Claude не получает входящие переводы от людей."""
    from budget.repositories import NewTransaction, TransactionRepository
    conn.execute("INSERT INTO accounts(id, ext_key, bank, name, currency) VALUES (1, 'a', 'kaspi', 'K', 'KZT')")
    repo = TransactionRepository(conn)

    def tx(n, amount, op, merchant, category=None, source=None):
        return NewTransaction(1, "2026-10-01", amount, "KZT", op, merchant, merchant, "expense",
                              category, source, False, f"k{n}", None)

    assert repo.add(tx(1, -500, "Покупка", "SHOP"))
    assert not repo.add(tx(1, -500, "Покупка", "SHOP"))           # тот же dedupe_key — дубль
    repo.add(tx(2, -700, "Покупка", "SHOP", "Еда", "user"))         # правка пользователя
    repo.add(tx(3, 9000, "Перевод", "Иван И."))                     # входящий перевод от человека
    repo.add(tx(4, 300, "Покупка", "REFUND SHOP"))                  # возврат по покупке — можно размечать
    assert repo.count() == 4 and repo.count_uncategorized() == 3
    assert sorted(r["merchant"] for r in repo.merchants_for_ai(10)) == ["REFUND SHOP", "SHOP"]
    assert repo.count_merchants_for_ai() == 2
    assert repo.set_category_for_merchant("SHOP", "expense", "Разное", "ai") == 1
    assert conn.execute("SELECT category FROM transactions WHERE dedupe_key = 'k2'").fetchone()[0] == "Еда"


def test_merchant_rule_works_with_any_repository():
    """Звено цепочки зависит от интерфейса репозитория, а не от SQLite: в тесте база не нужна."""
    from budget.categorize import MerchantRule, Operation

    class InMemoryRules:
        def get(self, merchant):
            return {"kind": "expense", "category": "Кафе", "source": "user"} if merchant == "COFFEE" else None

    rule = MerchantRule(InMemoryRules())
    assert rule.check(Operation("Покупка", "COFFEE", "COFFEE", -900)) == ("expense", "Кафе", "user", False)
    assert rule.check(Operation("Покупка", "OTHER", "OTHER", -900)) is None


@pytest.fixture
def memory_keyring():
    """Хранилище keyring в памяти: настоящие ключи не читаются и не пишутся."""
    import keyring
    from keyring.backend import KeyringBackend

    class Memory(KeyringBackend):
        priority = 1
        store: dict = {}

        def get_password(self, service, name):
            return self.store.get((service, name))

        def set_password(self, service, name, value):
            self.store[(service, name)] = value

        def delete_password(self, service, name):
            self.store.pop((service, name), None)

    previous = keyring.get_keyring()
    keyring.set_keyring(Memory())
    yield Memory.store
    keyring.set_keyring(previous)
    Memory.store.clear()


def test_ai_provider_choice_and_key_without_restart(tmp_path):
    """Провайдер ИИ выбирается в Настройках (по умолчанию бесплатный Gemini); ключ и выбор работают сразу,
    без ключа ИИ недоступен с понятным сообщением."""
    from budget import ai, db
    from budget.ai_providers import ClaudeProvider, GeminiProvider
    services = Services(keys=MemoryKeyStore(), db_path=tmp_path / "t.db")
    with pytest.raises(ai.AIUnavailable, match="Gemini"):
        services.ai()
    services.keys.set("gemini_api_key", "g-key")
    assert isinstance(services.ai(), GeminiProvider)

    with db.session(services.db_path) as conn:
        db.set_setting(conn, "ai_provider", "claude")
    with pytest.raises(ai.AIUnavailable, match="Anthropic"):
        services.ai()
    services.keys.set("anthropic_api_key", "test-key-1 ")
    assert services.ai().client.api_key == "test-key-1"
    services.keys.set("anthropic_api_key", "test-key-2")
    assert services.ai().client.api_key == "test-key-2"
    assert isinstance(services.ai(), ClaudeProvider)


def test_gemini_turn_with_tools(conn):
    """Gemini: тот же ход беседы через адаптер — текст потоком, инструмент из общей таблицы,
    история в формате Gemini, её можно сохранить в JSON и отправить обратно."""
    import json
    from types import SimpleNamespace as NS

    from google.genai import types

    from budget import ai
    from budget.ai_providers import GeminiProvider

    def chunk(*parts, finish=None):
        return types.GenerateContentResponse(candidates=[types.Candidate(
            content=types.Content(role="model", parts=list(parts)), finish_reason=finish)])

    sent = []

    class Models:
        def generate_content_stream(self, model, contents, config):
            sent.append(json.dumps(contents, ensure_ascii=False))   # история — обычные словари
            assert model == GeminiProvider.MODEL and config.automatic_function_calling.disable
            assert [f.name for f in config.tools[0].function_declarations] == [t["name"] for t in ai.TOOLS]
            if len(sent) == 1:   # реплика и вызов инструмента с подписью размышлений
                return iter([chunk(types.Part(text="Сейчас посмотрю.")),
                             chunk(types.Part(function_call=types.FunctionCall(id="c1", name="get_net_worth", args={}),
                                              thought_signature=b"\x01sig"), finish="STOP")])
            return iter([chunk(types.Part(text="Капитал ")), chunk(types.Part(text="1 000 ₸"), finish="STOP")])

    gemini = GeminiProvider(NS(models=Models()))
    history = [ai.user_message(gemini, "Сколько у меня денег?")]
    seen, tools = [], []
    answer = gemini.run_turn(history, "system", on_tool=lambda name, args: tools.append(name), on_text=seen.append)
    assert answer == "Капитал 1 000 ₸"
    assert seen == [None, "Сейчас посмотрю.", None, "Капитал ", "1 000 ₸"]
    assert tools == ["get_net_worth"]
    assert [m["role"] for m in history] == ["user", "model", "user", "model"]
    call, result = history[1]["parts"][1], history[2]["parts"][0]["function_response"]
    assert call["function_call"]["name"] == "get_net_worth" and call["thought_signature"]   # подпись на месте
    assert result["id"] == "c1" and "total_kzt" in json.loads(result["response"]["result"])
    assert json.loads(sent[1])[:2] == json.loads(json.dumps(history[:2], ensure_ascii=False))


def test_gemini_errors_and_refusal():
    """Ошибки SDK Google переводятся в сообщения приложения; заблокированный ответ — отказ, ход убирается."""
    from types import SimpleNamespace as NS

    from google.genai import errors, types

    from budget import ai
    from budget.ai_providers import GeminiProvider

    def failing(code, message):
        def stream(**_):
            raise errors.ClientError(code, {"error": {"code": code, "message": message, "status": "X"}})
        return GeminiProvider(NS(models=NS(generate_content_stream=stream)))

    history = [{"role": "user", "parts": [{"text": "вопрос"}]}]
    with pytest.raises(ai.AIUnavailable, match="Лимит бесплатного тарифа"):
        failing(429, "Resource exhausted").run_turn(history, "system")
    with pytest.raises(ai.AIUnavailable, match="Ключ Gemini не подошёл"):
        failing(400, "API key not valid. Please pass a valid API key.").run_turn(history, "system")

    blocked = types.GenerateContentResponse(candidates=[types.Candidate(finish_reason="SAFETY")])
    gemini = GeminiProvider(NS(models=NS(generate_content_stream=lambda **_: iter([blocked]))))
    old = [{"role": "user", "parts": [{"text": "старый"}]}, {"role": "model", "parts": [{"text": "ответ"}]}]
    history = [*old, {"role": "user", "parts": [{"text": "вопрос"}]}]
    with pytest.raises(ai.AIRefusal):
        gemini.run_turn(history, "system")
    assert history == old


def test_categorize_with_any_provider(conn):
    """Разметка не зависит от провайдера: что вернул ИИ, проверяется и записывается одинаково."""
    from types import SimpleNamespace as NS

    from budget import ai
    from budget.ai import CategorizationResult, MerchantCategory
    from budget.ai_providers import GeminiProvider
    from budget.demo import build
    from budget.repositories import TransactionRepository

    build(conn, today=date(2026, 12, 17))   # в демо-базе правила не знают нескольких магазинов
    merchants = [r["merchant"] for r in TransactionRepository(conn).merchants_for_ai(150)]
    assert merchants
    prompts = []

    def generate_content(model, contents, config):
        prompts.append(contents)
        assert config.response_mime_type == "application/json"
        items = [MerchantCategory(merchant=m, kind="expense", category="Нет такой категории") for m in merchants]
        items.append(MerchantCategory(merchant="Чужой мерчант", kind="expense", category="Продукты"))
        return NS(text=CategorizationResult(items=items).model_dump_json())

    gemini = GeminiProvider(NS(models=NS(generate_content=generate_content)))
    assert ai.categorize_merchants(conn, gemini) == len(merchants)   # чужой мерчант не записан
    assert all(m in prompts[0] for m in merchants)
    assert TransactionRepository(conn).merchants_for_ai(150) == []
    cats = {r["category"] for r in conn.execute("SELECT category FROM transactions WHERE category_source = 'ai'")}
    assert cats == {"Другое"}   # категория не из списка заменена на «Другое»


def test_keyring_store_and_production_services(memory_keyring, monkeypatch, tmp_path):
    """Настоящее хранилище пишет в keyring (здесь — в памяти); production() собирает его и путь к базе."""
    from budget import db, services as services_module
    from budget.secrets import KeyringStore
    store = KeyringStore()
    store.set("csfloat_api_key", " c-key ")
    assert store.get("csfloat_api_key") == "c-key" and memory_keyring[("budget-app", "csfloat_api_key")] == "c-key"
    store.delete("csfloat_api_key")
    assert not store.is_set("csfloat_api_key")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "prod.db")
    prod = services_module.production()
    assert isinstance(prod.keys, KeyringStore) and prod.db_path == tmp_path / "prod.db"
    assert [step.name for step in prod.sync_steps()] == ["Курсы Нацбанка", "Binance", "Скины CS2", "Акции"]


def test_dedupe_keys_match_before(monkeypatch, tmp_path):
    """Ключи дублей те же, что в точке before: иначе повторная загрузка старых выписок дала бы дубли."""
    from budget import importer
    from tests import import_flow
    import_flow.run(monkeypatch.setattr)  # подставляет синтетические выписки вместо разбора PDF
    c = db.connect(tmp_path / "k.db")
    for name in (b"halyk", b"kaspi"):
        importer.import_pdf(c, name, "x.pdf")
    keys = [r[0][:12] for r in c.execute("SELECT dedupe_key FROM transactions ORDER BY id")]
    assert keys == ["2d72578a97b5", "f5aad6e289bd", "c71436d42751", "8feac9068b7c",  # сняты в точке before
                    "79358afd02c8", "94226e0fc615", "45855d2fadcb"]
    c.close()


def test_demo_database_is_synthetic_and_complete(tmp_path):
    """Демо-база: полгода выписок сходятся с остатками, свои переводы найдены, часть мерчантов ждёт Claude,
    история капитала по месяцам. При той же дате база одна и та же."""
    from datetime import date
    from budget import db, demo
    today = date(2026, 12, 17)
    dumps = []
    for name in ("a.db", "b.db"):
        with db.session(tmp_path / name) as conn:
            demo.build(conn, today)
            q = lambda sql: [tuple(r) for r in conn.execute(sql)]
            dumps.append(q("SELECT date, amount, description, category FROM transactions ORDER BY id"))
            statements = q("SELECT bank, period_from, period_to, check_status FROM statements")
            assert len(statements) == 18 and {s[3] for s in statements} == {"ok"}
            assert statements[-1][1:3] == ("2026-12-01", "2026-12-17")
            assert q("SELECT COUNT(*) FROM transactions WHERE category = 'Свои счета'") == [(12,)]
            assert {m for (m,) in q("SELECT DISTINCT merchant FROM transactions WHERE category IS NULL")} <= set(demo.UNKNOWN_SHOPS)
            assert q("SELECT category_source FROM transactions WHERE merchant = 'KINOPARK' GROUP BY 1") == [("user",)]
            assert [d for (d,) in q("SELECT DISTINCT date FROM networth_snapshots ORDER BY 1")] == [
                "2026-07-31", "2026-08-31", "2026-09-30", "2026-10-31", "2026-11-30", "2026-12-17"]
            assert all("DEMO" not in key for (key,) in q("SELECT ext_key FROM accounts"))  # номер счёта — только хешем
    assert dumps[0] == dumps[1]


def test_demo_script_never_overwrites_other_database(tmp_path, capsys):
    from budget import db, demo
    real = tmp_path / "budget.db"
    with db.session(real) as conn:
        conn.execute("INSERT INTO manual_assets(name, currency, amount) VALUES ('Наличные', 'KZT', 1)")
    assert demo.main([str(real), "--force"]) == 1 and "не демо-база" in capsys.readouterr().out
    assert real.exists()
    path = tmp_path / "demo.db"
    assert demo.main([str(path)]) == 0
    assert demo.main([str(path)]) == 1          # уже есть — без --force не пересоздаёт
    assert demo.main([str(path), "--force"]) == 0
