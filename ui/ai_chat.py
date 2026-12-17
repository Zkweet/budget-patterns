import sqlite3
import time
from datetime import date, datetime, timedelta

import anthropic
import streamlit as st

from budget import ai, chats, db
from budget.repositories import TransactionRepository
from ui.common import conn, icon, md_plain, services

TOOL_LABELS = {
    "get_net_worth": "капитал и остатки",
    "get_cashflow": "денежный поток по месяцам",
    "get_spending_by_category": "расходы по категориям",
    "find_transactions": "поиск операций",
    "get_holdings": "состав активов",
    "get_networth_history": "история капитала",
}
AVATAR = ":material/insights:"
TYPING = '<div class="ai-typing"><i></i><i></i><i></i></div>'
SHOWN = 5   # столько недавних диалогов видно сразу, остальные — под «Ещё»

ss = st.session_state
key_ok = services().keys.is_set("anthropic_api_key")
c = conn()
today = date.today()


def open_chat(chat: dict | None = None) -> None:
    """Беседа в сессии: сохранённая — какой была, новая — пустая (системный промпт появится с первым вопросом)."""
    ss.ai_id = chat["id"] if chat else None
    ss.ai_history = chat["history"] if chat else []     # сообщения для API — только дописываются
    ss.ai_display = chat["display"] if chat else []     # что показываем на экране
    ss.ai_system = chat["system"] if chat else None
    ss.ai_day = chat["day"] if chat else None           # день последнего ответа: тогда модель знала дату


def pick_chat(chat_id: int) -> None:
    """Строка «Недавних диалогов»: колбэк срабатывает до перезапуска страницы, пустой экран уже не рисуется."""
    with db.session(services().db_path) as s:
        open_chat(chats.load(s, chat_id))


def ask(text: str) -> None:
    """Готовый вопрос: тоже колбэк, по той же причине."""
    ss.ai_pending = text


def sync_url() -> None:
    """Номер открытого диалога держим в адресе (?chat=…): по нему он вернётся после перезагрузки страницы."""
    want = str(ss.ai_id) if ss.ai_id else None
    if st.query_params.get("chat") != want:
        if want:
            st.query_params["chat"] = want
        else:
            st.query_params.pop("chat", None)


def when_label(stamp: str) -> str:
    at = datetime.fromisoformat(stamp)
    days = (today - at.date()).days
    if days <= 1:
        return f"{'сегодня' if days <= 0 else 'вчера'}, {at:%H:%M}"
    return f"{at:%d.%m.%Y}"


@st.dialog("Удалить диалог?")
def confirm_delete(chat_id: int, title: str) -> None:
    st.write(f"«{md_plain(title)}» — вернуть его будет нельзя.")
    yes, no = st.columns(2)
    if yes.button("Удалить", type="primary", width="stretch"):
        with db.session(services().db_path) as s:
            chats.delete(s, chat_id)
        st.rerun()
    if no.button("Отмена", width="stretch"):
        st.rerun()


def chat_row(chat: dict) -> None:
    title, when, remove = st.columns([10, 3, 1], vertical_alignment="center")
    title.button(md_plain(chat["title"]), key=f"ai_open_{chat['id']}", type="tertiary", icon=":material/chat:",
                 on_click=pick_chat, args=(chat["id"],))
    when.caption(when_label(chat["updated_at"]))
    if remove.button(":material/delete:", key=f"ai_del_{chat['id']}", type="tertiary", help="Удалить диалог"):
        confirm_delete(chat["id"], chat["title"])


if "ai_history" not in ss:
    # Новая вкладка или перезапуск сервера: открытый диалог возвращается по номеру из адреса
    cid = st.query_params.get("chat", "")
    open_chat(chats.load(c, int(cid)) if cid.isascii() and cid.isdigit() and len(cid) < 10 else None)
sync_url()

# Поле ввода закреплено внизу страницы, где бы его ни вызвали. Вызываем до шапки: от того, есть ли вопрос,
# зависит она и то, рисовать ли пустой экран
prompt = (st.chat_input("Спроси про свои деньги…") or ss.pop("ai_pending", None)) if key_ok else None
has_chat = bool(ss.ai_display) or bool(prompt)


head, reset = st.columns([3, 1], vertical_alignment="bottom")
head.title("AI-аналитик")
if has_chat:
    reset.button("Новый диалог", width="stretch", icon=":material/refresh:", on_click=open_chat)
if not key_ok:
    st.info("Добавь ключ Anthropic на странице «Настройки». Ключ создаётся на platform.claude.com/settings/keys.")
    st.stop()

prev_month = (today.replace(day=1) - timedelta(days=1))
QUICK = [
    ("calendar_month", "Отчёт за прошлый месяц",
     "Доходы, расходы и вложения, топ категорий и что изменилось к месяцу до него",
     f"Сделай отчёт за {prev_month:%m.%Y}: доходы, расходы, вложения, топ категорий и мерчантов, "
     "что выросло или упало по сравнению с месяцем до него, необычные операции. В конце — 2–3 наблюдения."),
    ("account_balance_wallet", "Как дела с капиталом?",
     "Структура по классам активов, концентрация, ликвидность и динамика",
     "Оцени мой капитал: структура по классам активов, концентрация и ликвидность "
     "(особенно скины и крипта), как он менялся. Что бросается в глаза?"),
    ("shopping_bag", "Куда уходят деньги?",
     "Расходы за последние три месяца и где можно сократить без боли",
     "Куда уходят деньги за последние 3 месяца? Где можно сократить без боли?"),
]

if has_chat:
    # Диалог идёт: готовые вопросы — компактным рядом кнопок
    for col, (_, title, _, text) in zip(st.columns(3), QUICK):
        col.button(title, width="stretch", on_click=ask, args=(text,))
else:
    # Пустой экран: приветствие и три готовых вопроса карточками
    st.html(f'<div class="ai-hello"><div class="mark">{icon("insights")}</div>'
            "<h2>Спроси про свои деньги</h2>"
            "<p>Считает код, Claude объясняет: все цифры берутся из твоих данных.</p></div>")
    for n, (col, (ic, title, about, text)) in enumerate(zip(st.columns(3), QUICK)):
        with col, st.container(border=True, key=f"card_ai_q{n}"):
            st.html(f'<div class="ai-q">{icon(ic)}<span>{title}</span></div><div class="ai-q-text">{about}</div>')
            st.button("Спросить", key=f"ai_q{n}", width="stretch", on_click=ask, args=(text,))
    recent = chats.recent(c)
    if recent:
        with st.container(border=True, key="card_ai_recent"):
            st.markdown("**Недавние диалоги**")
            for chat in recent[:SHOWN]:
                chat_row(chat)
            if len(recent) > SHOWN:
                with st.expander(f"Ещё {len(recent) - SHOWN}"):
                    for chat in recent[SHOWN:]:
                        chat_row(chat)
            st.caption(f"Хранятся последние {chats.KEEP} — в базе на этом компьютере. Открой диалог, чтобы продолжить.")

uncat = TransactionRepository(c).count_merchants_for_ai()
if uncat:
    col1, col2 = st.columns([3, 1], vertical_alignment="center")
    col1.caption(f"Мерчантов без категории: {uncat} — анализ расходов будет точнее после разметки.")
    if col2.button("Разметить", width="stretch"):
        with st.spinner("Claude размечает…"):
            try:
                st.success(f"Размечено: {ai.categorize_with_claude(c, services().claude())}")
            except Exception as e:
                st.error(str(e))

for m in ss.ai_display:
    with st.chat_message(m["role"], avatar=AVATAR if m["role"] == "assistant" else None):
        if m.get("tools"):
            st.caption("Посмотрел: " + ", ".join(m["tools"]))
        st.markdown(m["text"])

if prompt:
    if not ss.ai_history:
        # Системный промпт (с сегодняшней датой) фиксируется на первом вопросе и дальше не меняется
        ss.ai_system, ss.ai_day = ai.build_system(today), today
    ss.ai_display.append({"role": "user", "text": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)
    n_before = len(ss.ai_history)
    ss.ai_history.append(ai.user_message(prompt, today, ss.ai_day))
    used: list[str] = []
    ok = False
    with st.chat_message("assistant", avatar=AVATAR):
        status = st.status("Смотрю данные…", expanded=False)
        tools_line = st.empty()
        body = st.empty()
        body.html(TYPING)
        draft: list[str] = []
        shown = {"at": 0.0}

        def on_tool(name, args):
            used.append(TOOL_LABELS.get(name, name))
            status.write(f"• {TOOL_LABELS.get(name, name)}")

        def on_text(delta):
            """Ответ печатается по мере генерации. None — новый запрос к модели: прошлый черновик убираем."""
            if delta is None:
                if draft:
                    draft.clear()
                    body.html(TYPING)
                    status.update(label="Смотрю данные…")
                return
            if not draft:
                status.update(label="Пишу ответ…")
            draft.append(delta)
            if time.monotonic() - shown["at"] > 0.05:  # не чаще 20 раз в секунду: текст перерисовывается целиком
                shown["at"] = time.monotonic()
                body.markdown("".join(draft) + " ▌")

        try:
            answer = ai.run_turn(ss.ai_history, ss.ai_system, services().claude(), on_tool=on_tool, on_text=on_text)
            ok = True
            status.update(label="Готово", state="complete")
            tools = list(dict.fromkeys(used))
            if tools:
                tools_line.caption("Посмотрел: " + ", ".join(tools))
            body.markdown(answer)
            ss.ai_display.append({"role": "assistant", "text": answer, "tools": tools})
        except ai.AIRefusal as e:
            status.update(label="Отказ", state="error")
            st.warning(str(e))
        except ai.AIUnavailable as e:
            status.update(label="Не получилось", state="error")
            st.warning(str(e))
        except anthropic.AuthenticationError:
            status.update(label="Ошибка", state="error")
            st.error("Ключ Anthropic не подошёл — проверь его в Настройках.")
        except anthropic.RateLimitError:
            status.update(label="Ошибка", state="error")
            st.error("Слишком много запросов к Claude — подожди минуту.")
        except anthropic.APIConnectionError:
            status.update(label="Ошибка", state="error")
            st.error("Нет связи с API Anthropic.")
        except anthropic.APIStatusError as e:
            status.update(label="Ошибка", state="error")
            st.error(f"Ошибка API ({e.status_code}): {e.message}")
        finally:
            if not ok:
                # Незавершённый ход убираем с конца целиком: история остаётся валидной, прошлые ходы не трогаем
                del ss.ai_history[n_before:]
                ss.ai_display.pop()
                body.empty()
    if ok:
        # Сохраняем после каждого завершённого хода: диалог переживёт перезапуск и появится в «Недавних»
        try:
            ss.ai_id = chats.save(c, ss.ai_id, system=ss.ai_system, history=ss.ai_history, display=ss.ai_display)
            c.commit()
        except sqlite3.Error as e:
            st.warning(f"Диалог не сохранился в базе: {e}")
        ss.ai_day = today
        sync_url()

st.caption("Claude видит только то, что возвращают инструменты: суммы, категории, названия мерчантов и остатки. "
           "Номеров счетов, ИИН и ФИО из выписок у него нет.")
