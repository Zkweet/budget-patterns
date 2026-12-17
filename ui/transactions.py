from datetime import date, timedelta

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from budget import analytics
from budget.categorize import (
    EXPENSE_CATEGORIES, INCOME_CATEGORIES, INVEST_CATEGORIES, KIND_LABELS, TRANSFER_CATEGORIES,
    apply_rule_to_merchant,
)
from budget.parsers import BANK_NAMES
from ui.common import (
    KIND_ORDER, conn, fmt_kzt, fmt_short, hbar_layout, kind_color, show, style, top_n,
)

PLURAL = {"income": "Доходы", "expense": "Расходы", "invest": "Вложения"}

c = conn()
st.title("Операции")

today = date.today()
f1, f2, f3, f4, f5 = st.columns([1.8, 1, 1, 1.6, 1.2], vertical_alignment="bottom")
period = f1.date_input("Период", value=(today - timedelta(days=90), today), format="DD.MM.YYYY")
bank = f2.selectbox("Банк", ["Все"] + list(BANK_NAMES.values()))
kind_label = f3.selectbox("Тип", ["Все"] + list(KIND_LABELS.values()))
query = f4.text_input("Поиск", placeholder="glovo, перевод…")
only_review = f5.toggle("Проверить", help="Только операции, которые стоит проверить")

d_from, d_to = (period if isinstance(period, tuple) and len(period) == 2 else (period, period))
df = analytics.transactions_df(c, d_from.isoformat(), d_to.isoformat())
if df.empty:
    st.info("Операций за период нет. Загрузи выписки на странице «Выписки».")
    st.stop()

if bank != "Все":
    df = df[df["bank"] == {v: k for k, v in BANK_NAMES.items()}[bank]]
if kind_label != "Все":
    df = df[df["kind"] == {v: k for k, v in KIND_LABELS.items()}[kind_label]]
if query:
    q = query.lower()
    df = df[df["description"].str.lower().str.contains(q, regex=False) | df["merchant"].fillna("").str.lower().str.contains(q, regex=False)]
if only_review:
    df = df[(df["needs_review"] == 1) | df["category"].isna()]

sums = df.groupby("kind")["amount_kzt"].sum()
m1, m2, m3 = st.columns(3)
m1.metric("Доходы", fmt_kzt(sums.get("income", 0)), icon=":material/south_west:", border=True)
m2.metric("Расходы", fmt_kzt(-sums.get("expense", 0)), icon=":material/north_east:", border=True)
m3.metric("Вложения", fmt_kzt(-sums.get("invest", 0)), icon=":material/trending_up:", border=True)
st.caption(f"Операций: {len(df)}. Переводы между своими счетами в суммы не входят.")

# --- Графики по выбранным операциям ------------------------------------------------
flow = df[df["kind"].isin(KIND_ORDER)]
if not flow.empty:
    span = (d_to - d_from).days
    dates = pd.to_datetime(flow["date"])
    if span <= 45:
        bucket, how, tick, hover = dates.dt.normalize(), "по дням", "%d.%m", "%d.%m.%Y"
    elif span <= 200:
        bucket, how, tick, hover = dates.dt.to_period("W-SUN").dt.start_time, "по неделям", "%d.%m", "неделя с %d.%m.%Y"
    else:
        bucket, how, tick, hover = dates.dt.to_period("M").dt.start_time, "по месяцам", "%m.%Y", "%m.%Y"
    g = flow.assign(bucket=bucket).groupby(["bucket", "kind"])["amount_kzt"].sum().unstack(fill_value=0)
    focus = {v: k for k, v in KIND_LABELS.items()}.get(kind_label, "expense")
    focus = focus if focus in KIND_ORDER else "expense"
    left, right = st.columns([1.4, 1])
    with left, st.container(border=True, key="card_tx_flow", height="stretch"):
        st.markdown(f"**Деньги {how}**")
        fig = go.Figure()
        for kind in KIND_ORDER:
            if kind in g.columns and g[kind].abs().sum() > 0:
                y = g[kind] if kind == "income" else -g[kind]
                fig.add_bar(x=g.index, y=y, name=PLURAL[kind],
                            marker=dict(color=kind_color(kind), cornerradius=3),
                            hovertemplate=f"{PLURAL[kind]}: %{{y:,.0f}} ₸<extra></extra>")
        fig.update_layout(barmode="group", hovermode="x unified", bargap=0.25, bargroupgap=0.05)
        style(fig, height=280)
        fig.update_xaxes(type="date", tickformat=tick, hoverformat=hover)
        fig.update_yaxes(tickformat=",.0f")
        show(fig, key="tx_flow", anim="vbar")
    with right, st.container(border=True, key="card_tx_cats", height="stretch"):
        part = flow[flow["kind"] == focus]
        st.markdown(f"**{PLURAL[focus]} по категориям**")
        if part.empty:
            st.caption("Нет таких операций за период.")
        else:
            sign = 1 if focus == "income" else -1
            cats = top_n(part.assign(category=part["category"].fillna("Без категории"))
                         .groupby("category")["amount_kzt"].sum() * sign, 7)
            fig = go.Figure(go.Bar(
                y=cats.index, x=cats.values, orientation="h",
                marker=dict(color=kind_color(focus), cornerradius=3),
                text=[fmt_short(v) for v in cats.values], textposition="outside", cliponaxis=False,
                hovertemplate="%{y}: %{x:,.0f} ₸<extra></extra>",
            ))
            hbar_layout(fig, height=max(280, 34 * len(cats) + 40))
            show(fig, key="tx_cats", anim="hbar")

ALL_CATS = EXPENSE_CATEGORIES + INCOME_CATEGORIES + INVEST_CATEGORIES + TRANSFER_CATEGORIES
view = pd.DataFrame({
    "id": df["id"],
    "Дата": pd.to_datetime(df["date"]).dt.date,
    "Банк": df["bank"].map(BANK_NAMES),
    "Сумма": df["amount"],
    "Валюта": df["currency"],
    "Операция": df["op_type"],
    "Описание": df["description"],
    "Тип": df["kind"].map(KIND_LABELS),
    "Категория": df["category"],
    "Проверить": df["needs_review"].astype(bool),
}).set_index("id")

edited = st.data_editor(
    view,
    width="stretch",
    height=520,
    hide_index=True,
    disabled=["Дата", "Банк", "Сумма", "Валюта", "Операция", "Описание"],
    column_config={
        "Дата": st.column_config.DateColumn(format="DD.MM.YYYY"),
        "Сумма": st.column_config.NumberColumn(format="%.2f"),
        "Тип": st.column_config.SelectboxColumn(options=list(KIND_LABELS.values()), required=True),
        "Категория": st.column_config.SelectboxColumn(options=ALL_CATS),
        "Описание": st.column_config.TextColumn(width="large"),
    },
    key="tx_editor",
)

apply_all = st.checkbox("Применить новую категорию ко всем операциям этого мерчанта (и к будущим)", value=True)
if st.button("Сохранить изменения", type="primary"):
    kind_rev = {v: k for k, v in KIND_LABELS.items()}
    changed = 0
    for tx_id, row in edited.iterrows():
        before = view.loc[tx_id]
        if (row["Тип"], row["Категория"], row["Проверить"]) == (before["Тип"], before["Категория"], before["Проверить"]):
            continue
        kind = kind_rev[row["Тип"]]
        c.execute(
            "UPDATE transactions SET kind = ?, category = ?, needs_review = ?, category_source = 'user' WHERE id = ?",
            (kind, row["Категория"], int(row["Проверить"]), int(tx_id)),
        )
        merchant = df.loc[df["id"] == tx_id, "merchant"].iloc[0]
        if apply_all and merchant and row["Категория"] and kind != "transfer":
            apply_rule_to_merchant(c, merchant, kind, row["Категория"], "user")
        changed += 1
    c.commit()
    st.success(f"Сохранено: {changed}")
    st.rerun()

st.caption("«Свои счета» — переводы между твоими картами: они не считаются ни доходом, ни расходом. "
           "Покупка крипты, скинов на CSFloat и акций — «Вложения».")
