import anthropic
import streamlit as st

from budget import ai, secrets
from budget.connectors import csfloat
from budget.connectors.binance import DEFAULT_BASE, Binance
from budget.db import DB_PATH, get_setting, set_setting
from ui.common import conn, services

c = conn()
st.title("Настройки")

# --- Оформление ----------------------------------------------------------------
st.subheader("Оформление")
st.caption("Тема переключается в меню **⋮** справа вверху: **System** — как в Windows, **Light** — светлая, "
           "**Dark** — тёмная. Выбор запоминается в этом браузере.")

# --- Ключи ---------------------------------------------------------------------
st.subheader("Ключи API")
st.caption("Ключи хранятся в Диспетчере учётных данных Windows (раздел «Учётные данные Windows», "
           "запись budget-app), не в файлах проекта. После сохранения ключ здесь больше не показывается.")

HELP = {
    "anthropic_api_key": "platform.claude.com/settings/keys → Create key. Баланс: пополнение в Settings → Billing или API-кредиты подписки Max (привязываются в claude.ai → Настройки → Оплата).",
    "binance_api_key": "Binance → Профиль → Управление API → Создать API (тип System generated). "
                       "Оставь только «Включить чтение». Торговлю и вывод НЕ включай.",
    "binance_api_secret": "Показывается один раз при создании ключа Binance.",
    "csfloat_api_key": "csfloat.com → профиль → вкладка Developers → New key.",
}

keys = services().keys
for name, label in secrets.KEYS.items():
    with st.container(border=True):
        a, b, d = st.columns([3, 1, 1], vertical_alignment="bottom")
        state = ":green[:material/check_circle: сохранён]" if keys.is_set(name) else ":gray[не задан]"
        value = a.text_input(f"{label} · {state}", type="password", key=f"in_{name}", help=HELP.get(name))
        if b.button("Сохранить", key=f"save_{name}", width="stretch", disabled=not value):
            keys.set(name, value)
            st.rerun()
        if d.button("Удалить", key=f"del_{name}", width="stretch", disabled=not keys.is_set(name)):
            keys.delete(name)
            st.rerun()

# --- Источники ----------------------------------------------------------------
st.subheader("Источники")
with st.form("sources"):
    steam_id = st.text_input("SteamID64", value=get_setting(c, "steam_id", ""),
                             help="17 цифр. Нужен только как запасной путь, если CSFloat не отдаст инвентарь: тогда он читается из Steam.")
    base = st.text_input("Адрес API Binance", value=get_setting(c, "binance_base_url", DEFAULT_BASE),
                         help="Обычно менять не нужно.")
    discount = st.slider("Скидка к цене скинов при продаже", 0, 30, int(float(get_setting(c, "skins_discount", "0.10")) * 100),
                         format="%d%%", help="Насколько ниже оценки CSFloat реально получится продать.")
    family = st.text_input("Родные (через запятую)", value=get_setting(c, "family_senders", ""),
                           help="Как имена отправителей выглядят в выписках, например «Эля К, Татьяна К». "
                                "Входящие переводы от них размечаются как «Помощь от семьи».")
    if st.form_submit_button("Сохранить", type="primary"):
        set_setting(c, "steam_id", steam_id.strip())
        set_setting(c, "binance_base_url", base.strip() or DEFAULT_BASE)
        set_setting(c, "skins_discount", str(discount / 100))
        set_setting(c, "family_senders", ", ".join(s.strip() for s in family.split(",") if s.strip()))
        c.commit()
        st.success("Сохранено")

# --- Проверка подключений ------------------------------------------------------
st.subheader("Проверить подключения")
p1, p2, p3 = st.columns(3)
if p1.button("Anthropic", width="stretch"):
    try:
        model = services().claude().models.retrieve(ai.MODEL)  # бесплатный запрос: только проверяет ключ
        st.success(f"Ключ работает, модель {model.display_name} доступна")
    except ai.AIUnavailable as e:
        st.warning(str(e))
    except anthropic.APIError as e:
        st.error(f"Ошибка: {e}")
if p2.button("Binance", width="stretch"):
    k, s = keys.get("binance_api_key"), keys.get("binance_api_secret")
    if not (k and s):
        st.warning("Нужны и ключ, и секрет Binance")
    else:
        try:
            balances, warns = Binance(k, s, get_setting(c, "binance_base_url", DEFAULT_BASE)).balances()
            st.success(f"Работает: активов с ненулевым балансом — {len(balances)}")
            for w in warns:
                st.warning(w)
        except Exception as e:
            st.error(f"Ошибка: {e}")
if p3.button("CSFloat", width="stretch"):
    k = keys.get("csfloat_api_key")
    if not k:
        st.warning("Нет ключа CSFloat")
    else:
        try:
            price = csfloat.lowest_price_usd("AK-47 | Redline (Field-Tested)", k)
            st.success(f"Работает: AK-47 | Redline (FT) от ${price:.2f}" if price else "Работает, но предложений нет")
        except Exception as e:
            st.error(f"Ошибка: {e}")

# --- Данные --------------------------------------------------------------------
st.subheader("Данные")
st.caption(f"База: `{DB_PATH}`")
if DB_PATH.exists():
    st.download_button("Скачать резервную копию базы", DB_PATH.read_bytes(), file_name="budget-backup.db",
                       mime="application/octet-stream")

with st.expander("Доступ с телефона"):
    st.markdown("""
Приложение слушает только `127.0.0.1` — из сети его не видно. Для телефона:

1. Установи **Tailscale** на ПК и на телефон, войди в один аккаунт.
2. На ПК в терминале: `tailscale serve --bg 8501`
3. Tailscale покажет адрес вида `https://<имя-пк>.<tailnet>.ts.net` — открой его на телефоне.

Адрес доступен только твоим устройствам в Tailscale. ПК должен быть включён.
""")
