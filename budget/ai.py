"""Claude в приложении: категоризация мерчантов и чат-аналитик.

Принципы:
- считает код, Claude объясняет: у аналитика есть только инструменты на чтение;
- в Claude уходят названия мерчантов, суммы и категории — без номеров счетов, ИИН и ФИО из шапки выписок;
- история чата только дописывается (append-only), её нельзя править задним числом — так требует API
  для сохранения «мыслей» модели между ходами и так лучше работает кеш промпта;
- в истории лежат обычные словари, а не объекты SDK: её можно сохранить (budget/chats.py) и после перезапуска
  отправить в API байт в байт той же.
"""
from __future__ import annotations

import json
import threading
from datetime import date
from typing import Callable

import anthropic
from pydantic import BaseModel

from . import analytics, secrets
from .categorize import (
    EXPENSE_CATEGORIES, INCOME_CATEGORIES, INVEST_CATEGORIES, apply_rule_to_merchant,
)
from .db import session
from .repositories import TransactionRepository

MODEL = "claude-opus-5-5"
# Если классификаторы безопасности по ошибке отклонят запрос, API сам повторит его на запасной модели.
BETAS = ["server-side-fallback-2026-07-01"]
FALLBACKS = "default"


class AIUnavailable(RuntimeError):
    pass


class AIRefusal(RuntimeError):
    pass


class ClaudeClient:
    """Singleton: один клиент Anthropic на процесс (у клиента свой пул соединений, создавать его на каждый
    вопрос незачем). Ключ могут поменять в Настройках — тогда клиент пересоздаётся с новым ключом."""
    _instance: ClaudeClient | None = None
    _lock = threading.Lock()

    @classmethod
    def instance(cls) -> ClaudeClient:
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset(cls) -> None:
        """Только для тестов."""
        cls._instance = None

    def __init__(self) -> None:
        self._client: anthropic.Anthropic | None = None
        self._key: str | None = None

    def client(self) -> anthropic.Anthropic:
        key = secrets.KeyStore.instance().get("anthropic_api_key")
        if not key:
            raise AIUnavailable("Нет ключа Anthropic — добавь его на странице «Настройки».")
        with self._lock:
            if self._client is None or key != self._key:
                self._client, self._key = anthropic.Anthropic(api_key=key), key
            return self._client


def get_client() -> anthropic.Anthropic:
    return ClaudeClient.instance().client()


# --- Категоризация ---------------------------------------------------------------

class MerchantCategory(BaseModel):
    merchant: str
    kind: str
    category: str


class CategorizationResult(BaseModel):
    items: list[MerchantCategory]


def categorize_with_claude(conn, limit: int = 150) -> int:
    """Разметить мерчантов без категории. Каждый мерчант размечается один раз — дальше работает правило."""
    rows = TransactionRepository(conn).merchants_for_ai(limit)  # без входящих переводов от людей
    if not rows:
        return 0
    lines = "\n".join(
        f"- {r['merchant']} | операция: {r['op_type']} | {'списание' if r['outgoing'] else 'зачисление'} | {r['n']} шт."
        for r in rows
    )
    prompt = f"""Разметь операции из банковских выписок (Казахстан) по категориям.

Для каждого мерчанта верни kind и category:
- kind "expense" (расход) — категория из: {", ".join(EXPENSE_CATEGORIES)}
- kind "income" (доход) — категория из: {", ".join(INCOME_CATEGORIES)}
- kind "invest" (вложения) — категория из: {", ".join(INVEST_CATEGORIES)}

Используй только категории из списков. Если не уверен — "Другое" (для расходов) или "Другой доход".
Казахстанские подсказки: Magnum, Small, Galmart, Arbuz — продукты; Kaspi Магазин — смотря что;
Wolt, Glovo — доставка еды; Onay — транспорт; «Пополнение.» с маленькой суммой — обычно проценты или кешбэк (Другой доход).

Мерчанты:
{lines}"""
    client = get_client()
    resp = client.beta.messages.parse(
        model=MODEL,
        max_tokens=16000,
        betas=BETAS,
        fallbacks=FALLBACKS,
        output_config={"effort": "low"},
        output_format=CategorizationResult,
        messages=[{"role": "user", "content": prompt}],
    )
    if resp.stop_reason == "refusal":
        raise AIRefusal("Claude не стал размечать операции")
    allowed = {
        "expense": set(EXPENSE_CATEGORIES), "income": set(INCOME_CATEGORIES), "invest": set(INVEST_CATEGORIES),
    }
    known = {r["merchant"] for r in rows}
    done = 0
    for item in resp.parsed_output.items:
        if item.merchant not in known:
            continue
        kind = item.kind if item.kind in allowed else "expense"
        category = item.category if item.category in allowed[kind] else ("Другое" if kind == "expense" else "Другой доход")
        apply_rule_to_merchant(conn, item.merchant, kind, category, "ai")
        done += 1
    conn.commit()
    return done


# --- Инструменты аналитика (только чтение) ---------------------------------------

def _r(x):
    return None if x is None else round(float(x))


def tool_get_net_worth(_: dict) -> dict:
    with session() as conn:
        nw = analytics.net_worth(conn)
        return {
            "total_kzt": _r(nw["total_kzt"]),
            "total_usd": _r(nw["total_usd"]),
            "usd_rate_kzt": nw["usd_rate"],
            "by_class_kzt": {analytics.ASSET_CLASSES[k]: _r(v) for k, v in nw["by_class"].items()},
            "skins_liquidation_estimate_kzt": _r(nw["skins_liquidation_kzt"]),
            "bank_accounts": [
                {"account": b["name"], "balance": round(b["balance"], 2), "currency": b["currency"],
                 "as_of": b["date"]} for b in nw["banks"]
            ],
            "manual_assets": [
                {"name": m["name"], "amount": m["amount"], "currency": m["currency"], "updated": m["updated_at"]}
                for m in nw["manual"]
            ],
            "data_as_of": {k: v for k, v in nw["freshness"].items() if k != "banks"},
        }


def tool_get_cashflow(args: dict) -> list:
    with session() as conn:
        df = analytics.cashflow_by_month(conn, int(args.get("months") or 6))
        return [{k: (_r(v) if k != "month" else v) for k, v in row.items()} for row in df.to_dict("records")]


def tool_get_spending_by_category(args: dict) -> list:
    with session() as conn:
        df = analytics.spending_by_category(conn, args["date_from"], args["date_to"])
        return [{"category": r["category"], "spent_kzt": _r(r["spent_kzt"]), "count": int(r["count"])}
                for r in df.to_dict("records")]


def tool_find_transactions(args: dict) -> dict:
    with session() as conn:
        df = analytics.transactions_df(conn, args.get("date_from") or None, args.get("date_to") or None)
    if df.empty:
        return {"count": 0, "rows": []}
    q = (args.get("query") or "").lower()
    if q:
        df = df[df["description"].str.lower().str.contains(q, regex=False)
                | df["merchant"].fillna("").str.lower().str.contains(q, regex=False)]
    if args.get("category"):
        df = df[df["category"] == args["category"]]
    if args.get("kind"):
        df = df[df["kind"] == args["kind"]]
    limit = max(1, min(int(args.get("limit") or 50), 200))
    rows = [
        {"date": r["date"], "amount_kzt": _r(r["amount_kzt"]), "amount": r["amount"], "currency": r["currency"],
         "bank": r["bank"], "what": r["merchant"] or r["description"], "kind": r["kind"],
         "category": r["category"]}
        for r in df.head(limit).to_dict("records")
    ]
    return {"count": int(len(df)), "total_kzt": _r(df["amount_kzt"].sum()), "rows": rows}


def tool_get_holdings(args: dict) -> dict:
    cls = args["asset_class"]
    with session() as conn:
        d, items = analytics.latest_holdings(conn, cls)
        if cls == "stocks":
            # берём снимок последней синхронизации: в нём есть свежие цены US-бумаг
            if not items:
                items = [{"asset": v["ticker"], "quantity": v["quantity"], "price": v["price"],
                          "price_ccy": v["currency"], "value_kzt": v["value_kzt"],
                          "extra": {"name": v["name"], "market": v["market"], "price_date": v["price_date"],
                                    "avg_price": v["avg_price"]}} for v in analytics.stocks_valuation(conn)]
            return {"as_of": d, "positions": [
                {"ticker": i["asset"], "name": i["extra"].get("name"), "market": i["extra"].get("market"),
                 "quantity": i["quantity"], "price": i["price"], "currency": i["price_ccy"],
                 "price_date": i["extra"].get("price_date"), "avg_price": i["extra"].get("avg_price"),
                 "value_kzt": _r(i["value_kzt"])} for i in items]}
        return {"as_of": d, "items": [
            {"asset": i["asset"], "quantity": i["quantity"], "price": i["price"], "price_ccy": i["price_ccy"],
             "value_kzt": _r(i["value_kzt"]), **({"wallets": i["extra"].get("wallets")} if cls == "crypto" else {})}
            for i in items[:100]]}


def tool_get_networth_history(_: dict) -> list:
    with session() as conn:
        df = analytics.networth_history(conn)
    if df.empty:
        return []
    df["total"] = df.sum(axis=1)
    return [{"date": d, **{k: _r(v) for k, v in row.items()}} for d, row in df.iterrows()]


def _schema(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required if required is not None else list(props),
            "additionalProperties": False}


TOOLS = [
    {"name": "get_net_worth", "strict": True,
     "description": "Текущий капитал: итог в тенге и долларах, разбивка по классам (банки, акции, крипта, скины), "
                    "остатки по счетам с датой выписки, ручные активы и даты последнего обновления данных.",
     "input_schema": _schema({})},
    {"name": "get_cashflow", "strict": True,
     "description": "Доходы, расходы и вложения по месяцам в тенге (переводы между своими счетами исключены). "
                    "expense и invest — положительные числа, net = income − expense − invest.",
     "input_schema": _schema({"months": {"type": "integer", "description": "Сколько последних месяцев"}})},
    {"name": "get_spending_by_category", "strict": True,
     "description": "Расходы по категориям за период (только kind=expense), в тенге.",
     "input_schema": _schema({"date_from": {"type": "string", "description": "YYYY-MM-DD"},
                              "date_to": {"type": "string", "description": "YYYY-MM-DD"}})},
    {"name": "find_transactions", "strict": True,
     "description": "Поиск операций. Пустая строка в фильтре = без фильтра. Суммы со знаком: минус — списание.",
     "input_schema": _schema({
         "date_from": {"type": "string", "description": "YYYY-MM-DD или пусто"},
         "date_to": {"type": "string", "description": "YYYY-MM-DD или пусто"},
         "query": {"type": "string", "description": "Подстрока в названии мерчанта/описании или пусто"},
         "category": {"type": "string", "description": "Точное название категории или пусто"},
         "kind": {"type": "string", "enum": ["", "expense", "income", "transfer", "invest"]},
         "limit": {"type": "integer", "description": "До 200"},
     })},
    {"name": "get_holdings", "strict": True,
     "description": "Состав класса активов: crypto (Binance, по кошелькам), skins (CS2, цена CSFloat), "
                    "stocks (позиции Halyk Invest).",
     "input_schema": _schema({"asset_class": {"type": "string", "enum": ["crypto", "skins", "stocks"]}})},
    {"name": "get_networth_history", "strict": True,
     "description": "История капитала по дням синхронизации, по классам активов, в тенге.",
     "input_schema": _schema({})},
]

DISPATCH: dict[str, Callable[[dict], object]] = {
    "get_net_worth": tool_get_net_worth,
    "get_cashflow": tool_get_cashflow,
    "get_spending_by_category": tool_get_spending_by_category,
    "find_transactions": tool_find_transactions,
    "get_holdings": tool_get_holdings,
    "get_networth_history": tool_get_networth_history,
}


def build_system(today: date | None = None) -> str:
    """Системный промпт фиксируется на всю беседу (дата — на момент её начала)."""
    today = today or date.today()
    return f"""Ты — личный финансовый аналитик внутри приложения учёта бюджета. Сегодня {today:%d.%m.%Y}.
Пользователь живёт в Казахстане, базовая валюта — тенге (₸). Деньги лежат в Kaspi, Halyk, Freedom,
акции — в Halyk Invest (казахстанские в тенге, иностранные в долларах), крипта — на Binance, скины CS2 — в Steam.

Как устроены данные:
- Операции приходят из PDF-выписок банков; выписки загружаются вручную, поэтому за часть периода данных может не быть —
  смотри даты остатков (as_of) и прямо говори о пробелах.
- kind: expense — расход, income — доход, transfer — между своими счетами (не доход и не расход),
  invest — вложения (покупка крипты, скинов на CSFloat, акций). Вложения — не траты. Оплаты в Steam — это игры (расход).
- Скины оценены по оценке CSFloat для каждого предмета (с учётом float); реально продать можно дешевле — есть «ликвидационная» оценка.
- Казахстанские акции оцениваются по цене, которую пользователь ввёл вручную; смотри price_date.

Правила:
- Все цифры бери из инструментов. Ничего не придумывай. Если данных не хватает — скажи, чего именно, и как это получить.
- Считает код: не пересчитывай суммы в уме, если инструмент уже дал итог.
- Отвечай по-русски, кратко: сначала вывод, потом цифры. Для сравнений — небольшие таблицы markdown. Суммы — с пробелами
  между разрядами и знаком ₸.
- Про инвестиции разбирай концентрацию, риски, ликвидность и сценарии; решение о покупке или продаже остаётся за пользователем.
- У тебя нет доступа к деньгам и нет инструментов, которые что-то меняют.
- Беседу можно продолжить в другой день: тогда перед вопросом будет пометка приложения с новой датой — ориентируйся на неё."""


def user_message(text: str, today: date | None = None, last_day: date | None = None) -> dict:
    """Вопрос пользователя в виде сообщения для истории.

    Если беседа продолжается в другой день, перед вопросом ставится пометка с сегодняшней датой:
    системный промпт (в нём дата начала беседы) задним числом менять нельзя, историю — тоже, можно только дописывать.
    """
    today = today or date.today()
    if last_day is None or last_day == today:
        return {"role": "user", "content": text}
    note = (f"[Пометка приложения, не от пользователя: сегодня {today:%d.%m.%Y}, беседа продолжается после перерыва — "
            f"прошлый ответ был {last_day:%d.%m.%Y}. Данные в прежних ответах инструментов могли устареть: "
            "если нужны актуальные цифры, запроси их заново.]")
    return {"role": "user", "content": [{"type": "text", "text": note}, {"type": "text", "text": text}]}


def _plain(block) -> dict:
    """Блок ответа модели → обычный словарь, в том же виде, в каком SDK сам отправил бы его обратно в API
    (только поля, пришедшие от API, под их именами). Блоки размышлений с подписью остаются нетронутыми."""
    if isinstance(block, BaseModel):
        return block.model_dump(mode="json", by_alias=True, exclude_unset=True,
                                exclude=getattr(block, "__api_exclude__", None), warnings=False)
    return block


def _request(client: anthropic.Anthropic, history: list, system: str, on_text: Callable[[str | None], None] | None):
    """Один запрос к модели. С on_text ответ стримится: текст отдаётся по мере генерации,
    а готовое сообщение собирает SDK (get_final_message) — дальше оно обрабатывается так же, как без стрима.

    Инструменты остаются strict и без eager_input_streaming: их входы — пара коротких полей,
    а проверка входов по схеме на стороне API здесь важнее, чем их потоковая передача.
    """
    params = dict(
        model=MODEL,
        max_tokens=16000,
        system=system,
        tools=TOOLS,
        messages=history,
        betas=BETAS,
        fallbacks=FALLBACKS,
        output_config={"effort": "medium"},
        cache_control={"type": "ephemeral"},
    )
    if on_text is None:
        return client.beta.messages.create(**params)
    with client.beta.messages.stream(**params) as stream:
        for delta in stream.text_stream:
            on_text(delta)
        return stream.get_final_message()


def run_turn(history: list, system: str, on_tool: Callable[[str, dict], None] | None = None,
             max_rounds: int = 12, on_text: Callable[[str | None], None] | None = None) -> str:
    """Один ход беседы. history дописывается на месте (append-only). Возвращает текст ответа.

    on_text включает стриминг: on_text(кусок) — очередная часть текста, on_text(None) — начался новый запрос
    к модели, и показанный черновик надо убрать (реплика перед вызовом инструментов в ответ не входит).
    """
    client = get_client()
    start_len = len(history) - 1  # длина до последнего сообщения пользователя
    for _ in range(max_rounds):
        if on_text:
            on_text(None)
        resp = _request(client, history, system, on_text)
        if resp.stop_reason == "refusal":
            # Убираем незавершённый ход целиком (с конца истории — это не ломает предыдущие ходы)
            del history[start_len:]
            raise AIRefusal("Claude отказался отвечать на этот запрос. Попробуй переформулировать.")
        tool_uses = [b for b in resp.content if b.type == "tool_use"]
        if resp.stop_reason == "max_tokens" and tool_uses:
            # Вызов инструмента оборвался на лимите длины: выполнять его нельзя, а без результата история
            # стала бы невалидной — убираем незавершённый ход, как при отказе
            del history[start_len:]
            raise AIUnavailable("Ответ не поместился в лимит длины — попробуй задать вопрос конкретнее.")
        history.append({"role": "assistant", "content": [_plain(b) for b in resp.content]})
        if resp.stop_reason == "pause_turn":
            continue
        if not tool_uses:
            return "\n\n".join(b.text for b in resp.content if b.type == "text").strip()
        results = []
        for tu in tool_uses:
            if on_tool:
                on_tool(tu.name, tu.input)
            try:
                out = DISPATCH[tu.name](tu.input or {})
                results.append({"type": "tool_result", "tool_use_id": tu.id,
                                "content": json.dumps(out, ensure_ascii=False, default=str)})
            except Exception as e:
                results.append({"type": "tool_result", "tool_use_id": tu.id,
                                "content": f"Ошибка: {e}", "is_error": True})
        history.append({"role": "user", "content": results})
    return "Анализ занял слишком много шагов — попробуй задать вопрос конкретнее."
