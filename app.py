"""Точка входа: streamlit run app.py"""
import streamlit as st

from ui.common import apply_style

st.set_page_config(
    # Значок вкладки и окна-приложения — тот же, что у ярлыка на рабочем столе (launch.pyw --install)
    page_title="Мой капитал", page_icon="ui/icon.png", layout="wide",
    # Пункт меню нужен, чтобы в режиме toolbarMode=minimal меню ⋮ показывалось: в нём переключатель темы
    menu_items={"About": "**Мой капитал** — личный учёт денег. Данные хранятся локально на этом компьютере.\n\n"
                         "Тема: System (как в Windows), Light или Dark — здесь же, в этом меню."},
)
apply_style()

pages = [
    st.Page("ui/home.py", title="Обзор", icon=":material/dashboard:", default=True),
    st.Page("ui/imports.py", title="Выписки", icon=":material/upload_file:"),
    st.Page("ui/transactions.py", title="Операции", icon=":material/receipt_long:"),
    st.Page("ui/assets.py", title="Активы", icon=":material/account_balance:"),
    st.Page("ui/ai_chat.py", title="AI-аналитик", icon=":material/insights:"),
    st.Page("ui/settings.py", title="Настройки", icon=":material/settings:"),
]
st.navigation(pages).run()
