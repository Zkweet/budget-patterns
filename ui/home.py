from datetime import date, timedelta

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from budget import analytics
from ui.common import (
    CLASS_ORDER, MONTHS_RU_FULL, REF_GRAY, STRONG, class_color, conn, fmt_kzt, fmt_short, fmt_signed, fresh_list,
    hbar_layout, hero_card, kind_color, mode, month_label, rgba, run_sync, shade, share_list, show,
    show_sync_flash, style, text_on,
)

c = conn()
nw = analytics.net_worth(c)
has_tx = c.execute("SELECT COUNT(*) n FROM transactions").fetchone()["n"]

head, action = st.columns([3, 1], vertical_alignment="bottom")
head.title("Обзор")
if action.button("Обновить данные", icon=":material/sync:", width="stretch",
                 help="Курсы Нацбанка, Binance, скины (CSFloat), котировки акций"):
    run_sync(c)  # перезапускает страницу: цифры ниже уже новые
show_sync_flash()

if not nw["total_kzt"] and not has_tx:
    st.info("Данных пока нет. Начни с **Выписок** (PDF из Kaspi, Halyk, Freedom), "
            "потом добавь ключи в **Настройках** и нажми «Обновить данные».")
    st.stop()

today = date.today()

# --- Ключевые цифры ----------------------------------------------------------------
hist = analytics.networth_history(c)
totals = hist.sum(axis=1) if not hist.empty else pd.Series(dtype=float)
prev = c.execute(
    "SELECT date, SUM(value_kzt) v FROM networth_snapshots WHERE date < ? GROUP BY date ORDER BY date DESC LIMIT 1",
    (today.isoformat(),),
).fetchone()
cf = analytics.cashflow_by_month(c, 12)

cur_from, prev_from = today - timedelta(days=29), today - timedelta(days=59)
tx60 = analytics.transactions_df(c, prev_from.isoformat(), today.isoformat())


def spend_income(a: date, b: date) -> tuple[float, float]:
    if tx60.empty:
        return 0.0, 0.0
    m = (tx60["date"] >= a.isoformat()) & (tx60["date"] <= b.isoformat())
    g = tx60[m].groupby("kind")["amount_kzt"].sum()
    return float(-g.get("expense", 0.0)), float(g.get("income", 0.0))


def savings_rate(spent: float, income: float) -> float | None:
    return (income - spent) / income if income > 0 else None


exp_now, inc_now = spend_income(cur_from, today)
exp_prev, inc_prev = spend_income(prev_from, cur_from - timedelta(days=1))
rate_now, rate_prev = savings_rate(exp_now, inc_now), savings_rate(exp_prev, inc_prev)

k1, k2, k3, k4 = st.columns(4)
card = dict(border=True, height="stretch")
with k1:
    usd = None if nw["total_usd"] is None else f"${nw['total_usd']:,.0f}".replace(",", " ")
    hero_card(
        "Капитал", nw["total_kzt"],
        sub=f"{usd} · курс {nw['usd_rate']:.2f} ₸".replace(".", ",") if usd else "Курса доллара ещё нет",
        delta=None if not prev else nw["total_kzt"] - prev["v"],
        delta_note=None if not prev else f"с {prev['date'][8:]}.{prev['date'][5:7]}",
        spark=totals.tolist(),
        help="Банки, акции, крипта и скины в тенге и в долларах по курсу Нацбанка",
    )
k2.metric(
    "Доходы, 30 дн.", fmt_kzt(inc_now), icon=":material/payments:", **card,
    delta=fmt_signed(inc_now - inc_prev) if inc_prev else None,
    chart_data=cf["income"].tolist() if len(cf) >= 2 else None, chart_type="bar",
    help="Доходы за последние 30 дней; изменение — к предыдущим 30 дням. Без переводов между своими счетами. "
         "Столбики — доходы по месяцам за год.",
)
k3.metric(
    "Расходы, 30 дн.", fmt_kzt(exp_now), icon=":material/shopping_bag:", **card,
    delta=fmt_signed(exp_now - exp_prev) if exp_prev else None,
    delta_color="inverse",
    chart_data=cf["expense"].tolist() if len(cf) >= 2 else None, chart_type="bar",
    help="Расходы за последние 30 дней; изменение — к предыдущим 30 дням. Без переводов между своими счетами "
         "и вложений. Столбики — расходы по месяцам за год.",
)
monthly_rate = [max(-1.0, min(1.0, (r.income - r.expense) / r.income)) * 100 if r.income > 0 else 0.0
                for r in cf.itertuples()]
k4.metric(
    "Сбережения", "—" if rate_now is None else f"{rate_now:.0%}", icon=":material/savings:", **card,
    delta=None if rate_now is None or rate_prev is None else f"{(rate_now - rate_prev) * 100:+.0f} п.п.",
    chart_data=monthly_rate if len(monthly_rate) >= 2 else None,
    help="Норма сбережений: какая доля доходов за 30 дней не ушла на расходы, (доходы − расходы) / доходы. "
         "Изменение — в процентных пунктах к предыдущим 30 дням. "
         "Вложения в крипту, скины и акции считаются сбережениями. Линия — по месяцам за год.",
)

# --- Структура и свежесть ------------------------------------------------------------
left, right = st.columns(2)
with left:
    with st.container(border=True, key="card_structure", height="stretch"):
        st.subheader("Из чего состоит")
        note = None
        if nw["skins_liquidation_kzt"]:
            note = (f"Если продать скины сегодня (со скидкой из Настроек): капитал "
                    f"{fmt_kzt(nw['total_kzt'] - nw['by_class']['skins'] + nw['skins_liquidation_kzt'])}")
        share_list([(analytics.ASSET_CLASSES[k], nw["by_class"][k], class_color(k)) for k in CLASS_ORDER], note)

with right:
    with st.container(border=True, key="card_fresh", height="stretch"):
        st.subheader("Свежесть данных")
        fresh: list = []
        if nw["banks"]:
            fresh.append(("Банковские выписки", [(b["name"], b["date"]) for b in nw["banks"]]))
        fresh += [(label, nw["freshness"].get(key)) for key, label in
                  (("crypto", "Binance"), ("skins", "Скины"), ("stocks", "Акции"))]
        fresh += [(m["name"] + " (вручную)", m["updated_at"]) for m in nw["manual"]]
        fresh_list(fresh, today)

# --- Где лежат деньги: классы → счета, бумаги, монеты, предметы ---------------------


def capital_tree() -> pd.DataFrame:
    rows = []

    def add(cls: str, name: str, value: float | None):
        if value and value > 0:
            rows.append({"cls": cls, "name": name, "value": value})

    for b in nw["banks"]:
        add("bank", b["name"], b["value_kzt"])
    for m in nw["manual"]:
        add(m["asset_class"] if m["asset_class"] in CLASS_ORDER else "bank", m["name"], m["value_kzt"])
    _, stocks = analytics.latest_holdings(c, "stocks")
    if stocks:
        for i in stocks:
            add("stocks", i["asset"], i["value_kzt"])
    else:
        for s in analytics.stocks_valuation(c):
            add("stocks", s["ticker"], s["value_kzt"])
    for i in analytics.latest_holdings(c, "crypto")[1]:
        add("crypto", i["asset"], i["value_kzt"])
    skins = sorted((i for i in analytics.latest_holdings(c, "skins")[1] if i["value_kzt"]),
                   key=lambda i: -i["value_kzt"])
    for i in skins[:10]:
        add("skins", i["asset"], i["value_kzt"])
    if len(skins) > 10:
        add("skins", f"Остальные скины ({len(skins) - 10})", sum(i["value_kzt"] for i in skins[10:]))
    return pd.DataFrame(rows, columns=["cls", "name", "value"])


tree = capital_tree()
if not tree.empty:
    with st.container(border=True, key="card_tree"):
        st.subheader("Где лежат деньги")
        # Класс — мягкая подложка своего цвета с подписью, внутри неё плотные плитки счетов, бумаг и предметов
        whole = tree["value"].sum()
        ids, labels, parents, values, fills, inks, texts, tips = [], [], [], [], [], [], [], []
        for cls in CLASS_ORDER:
            part = tree[tree["cls"] == cls]
            if part.empty:
                continue
            col, name, v = class_color(cls), analytics.ASSET_CLASSES[cls], part["value"].sum()
            ids.append(cls); labels.append(name); parents.append(""); values.append(v)
            fills.append(rgba(col, 0.16))
            inks.append(shade(col, 0.35) if mode() == "light" else col)
            texts.append(f"<b>{name}</b>  {fmt_short(v)} · {v / whole:.0%}")
            tips.append(f"<b>{name}</b><br>{fmt_kzt(v)} · {v / whole:.1%} капитала")
            for r in part.itertuples():
                ids.append(f"{cls}/{r.name}"); labels.append(r.name); parents.append(cls); values.append(r.value)
                fills.append(col); inks.append(text_on(col))
                # на мелкой плитке помещается только название; сумма и доля остаются в подсказке
                texts.append(f"<b>{r.name}</b>" + (f"<br>{fmt_kzt(r.value)} · {r.value / whole:.0%}"
                                                   if r.value / whole >= 0.03 else ""))
                tips.append(f"<b>{r.name}</b><br>{fmt_kzt(r.value)} · {r.value / whole:.1%} капитала")
        fig = go.Figure(go.Treemap(
            ids=ids, labels=labels, parents=parents, values=values, branchvalues="total", maxdepth=2,
            marker=dict(colors=fills, line=dict(width=0), cornerradius=6),
            text=texts, textinfo="text", textfont=dict(color=inks, size=13),
            customdata=tips, hovertemplate="%{customdata}<extra></extra>",
            tiling=dict(pad=3), pathbar=dict(visible=True, thickness=22, textfont=dict(size=12)),
            root=dict(color="rgba(0,0,0,0)"),
        ))
        style(fig, height=430)
        # подпись, которой не хватает места, не сжимается до нечитаемой, а прячется (она есть в подсказке)
        fig.update_layout(margin=dict(l=0, r=0, t=4, b=0), uniformtext=dict(minsize=10, mode="hide"))
        show(fig, key="capital", anim="tree")
        st.caption("Нажми на плитку, чтобы раскрыть класс целиком; назад — по строке пути сверху. "
                   "Скины — 10 самых дорогих, остальные одной плиткой.")

# --- История капитала -----------------------------------------------------------------
with st.container(border=True, key="card_history"):
    st.subheader("Как менялся капитал")
    if len(hist) >= 2:
        days = pd.to_datetime(hist.index)
        shown = [cls for cls in CLASS_ORDER if cls in hist.columns and hist[cls].abs().sum() > 0]
        fig = go.Figure()
        for cls in shown:
            fig.add_scatter(
                x=days, y=hist[cls], name=analytics.ASSET_CLASSES[cls], stackgroup="nw",
                mode="lines", line=dict(width=1.5, color=class_color(cls)), fillcolor=rgba(class_color(cls), 0.3),
                hovertemplate=f"{analytics.ASSET_CLASSES[cls]}: %{{y:,.0f}} ₸<extra></extra>",
            )
        total = hist[shown].sum(axis=1)
        # Итог идёт последним: CSS по ключу графика перекрашивает последнюю линию в цвет текста активной темы
        fig.add_scatter(x=days, y=total, name="Всего", mode="lines",
                        line=dict(width=2.5, color=STRONG[mode()]),
                        hovertemplate="Всего: %{y:,.0f} ₸<extra></extra>")
        fig.add_annotation(x=days[-1], y=total.iloc[-1], text=f"<b>{fmt_short(total.iloc[-1])}</b>",
                           showarrow=False, xanchor="left", xshift=8, font=dict(size=13, color=STRONG[mode()]))
        fig.update_layout(hovermode="x unified", legend=dict(traceorder="normal"))
        style(fig, height=300)
        fig.update_layout(margin=dict(r=96))
        fig.update_xaxes(tickformat="%d.%m", hoverformat="%d.%m.%Y")
        fig.update_yaxes(tickformat=",.0f")
        show(fig, key="history", anim="line")
    else:
        first = hist.index[0] if len(hist) else today.isoformat()
        st.caption(f"История копится с {date.fromisoformat(first):%d.%m.%Y}: график появится после синхронизации "
                   "в другой день. Регулярное «Обновить данные» (или sync.bat по расписанию) наполняет её.")

# --- Денежный поток -------------------------------------------------------------------
with st.container(border=True, key="card_cashflow"):
    st.subheader("Денежный поток по месяцам")
    if cf.empty:
        st.caption("Загрузи выписки, чтобы увидеть доходы и расходы.")
    else:
        labels_m = [month_label(m) for m in cf["month"]]
        fig = go.Figure()
        for col, name in (("income", "Доходы"), ("expense", "Расходы"), ("invest", "Вложения")):
            fig.add_bar(x=labels_m, y=cf[col], name=name, marker=dict(color=kind_color(col), cornerradius=4),
                        hovertemplate=f"{name}: %{{y:,.0f}} ₸<extra></extra>")
        fig.update_layout(barmode="group", hovermode="x unified", bargap=0.28, bargroupgap=0.08)
        style(fig, height=320)
        fig.update_xaxes(type="category")
        fig.update_yaxes(tickformat=",.0f")
        show(fig, key="cashflow", anim="vbar")
        st.caption("Переводы между своими счетами не учитываются. Вложения — крипта, скины (CSFloat), акции. "
                   f"{MONTHS_RU_FULL[today.month - 1].capitalize()} — неполный месяц.")

# --- Расходы по категориям: этот месяц против прошлого -----------------------------
if not cf.empty:
    month_start = today.replace(day=1)
    last_end = month_start - timedelta(days=1)
    last_start = last_end.replace(day=1)
    cats_now = analytics.spending_by_category(c, month_start.isoformat(), today.isoformat())
    cats_prev = analytics.spending_by_category(c, last_start.isoformat(), last_end.isoformat())
    with st.container(border=True, key="card_spending"):
        st.subheader("Куда уходят деньги")
        if cats_now.empty and cats_prev.empty:
            st.caption("Нет расходов за этот и прошлый месяц.")
        else:
            both = pd.concat([cats_now.set_index("category")["spent_kzt"].rename("now"),
                              cats_prev.set_index("category")["spent_kzt"].rename("prev")], axis=1).fillna(0)
            order = (both["now"] + both["prev"]).sort_values(ascending=False).index
            keep, rest = list(order[:8]), list(order[8:])
            shown = both.loc[keep].sort_values("now", ascending=False)
            if rest:
                shown.loc["Остальное"] = both.loc[rest].sum()
            name_now = f"{MONTHS_RU_FULL[today.month - 1].capitalize()} (1–{today.day})"
            name_prev = MONTHS_RU_FULL[last_start.month - 1].capitalize()
            # Прошлый месяц — широкая бледная «тень», текущий — узкий плотный столбец поверх неё
            fig = go.Figure()
            fig.add_bar(y=shown.index, x=shown["prev"], name=name_prev, orientation="h", width=0.62,
                        marker=dict(color=rgba(REF_GRAY, 0.32), cornerradius=4),
                        hovertemplate=f"{name_prev}: %{{x:,.0f}} ₸<extra>%{{y}}</extra>")
            fig.add_bar(y=shown.index, x=shown["now"], name=name_now, orientation="h", width=0.3,
                        marker=dict(color=kind_color("expense"), cornerradius=3),
                        text=[fmt_short(v) if v else "" for v in shown["now"]], textposition="outside",
                        textfont=dict(size=13), cliponaxis=False,
                        hovertemplate=f"{name_now}: %{{x:,.0f}} ₸<extra>%{{y}}</extra>")
            fig.update_layout(barmode="overlay", legend=dict(traceorder="reversed"))
            hbar_layout(fig, height=44 * len(shown) + 56)
            show(fig, key="spending", anim="hbar")
            with st.expander("Таблицей"):
                a, b = st.columns(2)
                for col, title, df in ((a, name_now, cats_now), (b, name_prev, cats_prev)):
                    with col:
                        st.markdown(f"**{title}**")
                        if df.empty:
                            st.caption("Нет операций за период")
                        else:
                            st.dataframe(
                                df.rename(columns={"category": "Категория", "spent_kzt": "Сумма",
                                                   "count": "Операций"}).style.format({"Сумма": fmt_kzt}),
                                hide_index=True, width="stretch",
                            )

review = c.execute("SELECT COUNT(*) n FROM transactions WHERE needs_review = 1").fetchone()["n"]
uncat = c.execute("SELECT COUNT(*) n FROM transactions WHERE category IS NULL").fetchone()["n"]
if review or uncat:
    st.warning(f"Переводов на проверку (свои счета или нет?): {review}. Операций без категории: {uncat}. "
               "Открой **Операции** → «Проверить» или разметь их с Claude на странице **Выписки**.")
