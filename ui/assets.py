from datetime import date

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from budget import analytics, secrets
from budget.db import get_setting
from ui.common import (
    BAD, CLASS_ORDER, GOOD, class_color, conn, fmt_kzt, fmt_money, fmt_short, hbar_layout, run_sync, show,
    show_sync_flash, top_n,
)

# Раздел → ключ контейнера: у каждого раздела свой контейнер, поэтому при переключении он мягко проявляется
SECTIONS = {"Акции": "stocks", "Крипта": "crypto", "Скины CS2": "skins", "Другие активы": "other"}
SHARE = st.column_config.ProgressColumn("Доля", format="%.0f%%", min_value=0, max_value=100, width="small")


def ranked_bars(labels, values, color, key, texts=None, height=None) -> None:
    """Горизонтальные столбцы одного цвета, по убыванию; подписи справа от столбца."""
    fig = go.Figure(go.Bar(
        y=list(labels), x=list(values), orientation="h", marker=dict(color=color, cornerradius=3),
        text=texts if texts is not None else [fmt_short(v) for v in values], textposition="outside",
        cliponaxis=False, hovertemplate="%{y}: %{x:,.0f} ₸<extra></extra>",
    ))
    hbar_layout(fig, height=height or max(200, 32 * len(values) + 40))
    show(fig, key=key, anim="hbar")


def short(name: str, n: int = 34) -> str:
    return name if len(name) <= n else name[: n - 1] + "…"


def iso_date(s: str | None) -> date | None:
    return date.fromisoformat(s[:10]) if s else None


c = conn()
st.title("Активы")
show_sync_flash()
nw = analytics.net_worth(c)
total = nw["total_kzt"] or 1
icons = {"bank": ":material/account_balance:", "stocks": ":material/candlestick_chart:",
         "crypto": ":material/currency_bitcoin:", "skins": ":material/sports_esports:"}
for col, cls in zip(st.columns(4), CLASS_ORDER):
    v = nw["by_class"][cls]
    col.metric(analytics.ASSET_CLASSES[cls], fmt_kzt(v), icon=icons[cls], border=True,
               help=f"{v / total:.0%} капитала")
# Переключатель вместо st.tabs: таблицы в скрытых вкладках Streamlit рисует с нулевой шириной
section = st.segmented_control("Раздел", list(SECTIONS), default="Акции", label_visibility="collapsed") or "Акции"
body = st.container(key=f"sec_{SECTIONS[section]}")

# --- Акции --------------------------------------------------------------------
if section == "Акции":
    with body:
        top_txt, top_btn = st.columns([3, 1], vertical_alignment="center")
        if top_btn.button("Обновить котировки", icon=":material/sync:", width="stretch"):
            run_sync(c, only=["Курсы Нацбанка", "Акции"], label="Обновляю котировки")

        d, items = analytics.latest_holdings(c, "stocks")
        if items:
            top_txt.markdown(
                f"**Оценка на {date.fromisoformat(d):%d.%m.%Y}:** {fmt_kzt(sum(i['value_kzt'] or 0 for i in items))}")

            def pnl(i):
                avg, price = i["extra"].get("avg_price"), i["price"]
                if not avg or price is None:
                    return "—", None
                diff = (price - avg) * i["quantity"]
                return f"{'+' if diff >= 0 else '−'}{fmt_money(abs(diff), i['price_ccy'])}", price / avg - 1

            valued = [i for i in items if i["value_kzt"]]
            port = sum(i["value_kzt"] for i in valued) or 1
            g1, g2 = st.columns(2)
            with g1, st.container(border=True, key="card_stocks_share", height="stretch"):
                st.markdown("**Доли в портфеле**")
                ranked_bars([i["asset"] for i in valued], [i["value_kzt"] for i in valued], class_color("stocks"),
                            "stocks_share", texts=[f"{fmt_short(i['value_kzt'])} · {i['value_kzt'] / port:.0%}"
                                                   for i in valued])
            with g2, st.container(border=True, key="card_stocks_pnl", height="stretch"):
                st.markdown("**Прибыль от средней цены покупки**")
                perf = sorted(((i["asset"], pnl(i)[1]) for i in items if pnl(i)[1] is not None), key=lambda t: -t[1])
                if not perf:
                    st.caption("Нет средней цены покупки — добавь её в позициях ниже.")
                else:
                    vals = [p * 100 for _, p in perf]
                    fig = go.Figure(go.Bar(
                        y=[t for t, _ in perf], x=vals, orientation="h",
                        marker=dict(color=[GOOD if v >= 0 else BAD for v in vals], cornerradius=3),
                        text=[f"{v:+.1f} %".replace(".", ",").replace("-", "−") for v in vals],
                        textposition="outside", cliponaxis=False,
                        hovertemplate="%{y}: %{x:+.1f} %<extra></extra>",
                    ))
                    hbar_layout(fig, height=max(200, 32 * len(vals) + 40), labeled=False)
                    lo, hi = min(min(vals), 0), max(max(vals), 0)
                    pad = (hi - lo) * 0.35 or 5
                    fig.update_xaxes(range=[lo - (pad if lo < 0 else 0), hi + pad], showticklabels=False,
                                     showgrid=False, zeroline=True, zerolinecolor="rgba(137,135,129,0.45)")
                    show(fig, key="stocks_pnl", anim="dbar")

            rows = []
            for i in items:
                text, pct = pnl(i)
                rows.append({
                    "Тикер": i["asset"], "Кол-во": i["quantity"], "Цена": fmt_money(i["price"], i["price_ccy"]),
                    "Дата цены": iso_date(i["extra"].get("price_date")), "Стоимость": i["value_kzt"],
                    "Доля": (i["value_kzt"] or 0) / port * 100,
                    "Прибыль": text, "%": None if pct is None else round(pct * 100, 1),
                })
            st.dataframe(
                pd.DataFrame(rows).style.format({"Стоимость": fmt_kzt}, na_rep="—"),
                hide_index=True, width="stretch",
                column_config={"%": st.column_config.NumberColumn("%", format="%+.1f%%"),
                               "Кол-во": st.column_config.NumberColumn(format="%g"),
                               "Дата цены": st.column_config.DateColumn(format="DD.MM.YYYY"),
                               "Доля": SHARE})
            st.caption("Прибыль — от средней цены покупки до текущей цены, в валюте бумаги. "
                       "Цены KZ-бумаг введены вручную — обновляй их раз в месяц.")

        st.subheader("Позиции")
        st.caption("Позиции обновляются из выписки с лицевого счёта Halyk (страница «Выписки», файл HTML) или вручную. "
                   "Цены иностранных акций (US) подтягиваются автоматически, казахстанских (KZ) — вводи сам: "
                   "у KASE нет бесплатного API.")
        pos = pd.read_sql_query(
            "SELECT ticker, name, market, currency, quantity, avg_price, manual_price, price_date, isin "
            "FROM stock_positions ORDER BY market, ticker", c)
        pos["price_date"] = pd.to_datetime(pos["price_date"]).dt.date
        missing = pos[(pos["market"] == "KZ") & pos["manual_price"].isna()]["ticker"].tolist()
        if missing:
            st.warning("Нет цены у казахстанских бумаг: " + ", ".join(missing) +
                       ". Возьми текущую цену в Halyk Invest и впиши в колонку «Цена (для KZ)».")
        edited = st.data_editor(
            pos, num_rows="dynamic", width="stretch", key="stocks_editor",
            column_config={
                "isin": st.column_config.TextColumn(
                    "ISIN", disabled=True,
                    help="Заполняется из выписки; по нему позиции обновляются при следующей загрузке"),
                "ticker": st.column_config.TextColumn("Тикер", required=True, help="Для US — как на бирже: AAPL, KSPI"),
                "name": "Название",
                "market": st.column_config.SelectboxColumn("Рынок", options=["US", "KZ"], required=True, default="US"),
                "currency": st.column_config.SelectboxColumn("Валюта", options=["USD", "KZT"], required=True,
                                                             default="USD"),
                "quantity": st.column_config.NumberColumn("Кол-во", min_value=0.0, required=True, format="%.4f"),
                "avg_price": st.column_config.NumberColumn("Ср. цена покупки", format="%.2f"),
                "manual_price": st.column_config.NumberColumn("Цена (для KZ)", format="%.2f"),
                "price_date": st.column_config.DateColumn("Дата цены", format="DD.MM.YYYY"),
            },
        )
        if st.button("Сохранить позиции", type="primary"):
            rows = edited.dropna(subset=["ticker", "quantity"])
            c.execute("DELETE FROM stock_positions")
            for r in rows.to_dict("records"):
                pdate = r.get("price_date")
                if r.get("manual_price") and (pdate is None or pd.isna(pdate)):
                    pdate = date.today()
                isin = r.get("isin")
                c.execute(
                    "INSERT INTO stock_positions(ticker, name, market, currency, quantity, avg_price, manual_price, "
                    "price_date, isin) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (str(r["ticker"]).strip().upper(), r.get("name"), r["market"], r["currency"], float(r["quantity"]),
                     None if pd.isna(r.get("avg_price")) else r.get("avg_price"),
                     None if pd.isna(r.get("manual_price")) else r.get("manual_price"),
                     None if pdate is None or pd.isna(pdate) else str(pdate),
                     None if isin is None or pd.isna(isin) or not str(isin).strip() else str(isin)),
                )
                if isin and not pd.isna(isin):
                    # исправленный вручную тикер запоминаем для этого ISIN
                    c.execute("INSERT OR REPLACE INTO isin_map(isin, ticker, market, currency, name) VALUES (?, ?, ?, ?, ?)",
                              (str(isin), str(r["ticker"]).strip().upper(), r["market"], r["currency"], r.get("name")))
            c.commit()
            st.toast("Позиции сохранены", icon=":material/check_circle:")
            st.rerun()

# --- Крипта -------------------------------------------------------------------
if section == "Крипта":
    with body:
        if not secrets.is_set("binance_api_key"):
            st.info("Добавь API-ключ Binance (только чтение) в Настройках.")
        elif st.button("Обновить Binance", icon=":material/sync:"):
            run_sync(c, only=["Курсы Нацбанка", "Binance"], label="Запрашиваю балансы Binance")
        d, items = analytics.latest_holdings(c, "crypto")
        if items:
            worth = sum(i["value_kzt"] or 0 for i in items)
            st.markdown(f"**Binance на {date.fromisoformat(d):%d.%m.%Y}:** {fmt_kzt(worth)}")
            # По кошелькам: стоимость делится пропорционально количеству в каждом кошельке
            wallets: dict[str, float] = {}
            for i in items:
                unit = (i["value_kzt"] or 0) / i["quantity"] if i["quantity"] else 0
                for w, q in (i["extra"].get("wallets") or {}).items():
                    wallets[w] = wallets.get(w, 0) + q * unit
            coins = [i for i in items if i["value_kzt"]]
            # график из одного столбца не рисуем — хватает таблицы
            charts = [(t, k) for t, k, n in (("Монеты", "coins", len(coins)), ("Кошельки", "wallets", len(wallets)))
                      if n >= 2]
            for col, (title, slug) in zip(st.columns(2) if charts else [], charts):
                with col, st.container(border=True, key=f"card_crypto_{slug}", height="stretch"):
                    st.markdown(f"**{title}**")
                    if slug == "coins":
                        s_ = top_n(pd.Series({i["asset"]: i["value_kzt"] for i in coins}), 7)
                    else:
                        s_ = pd.Series(wallets).sort_values(ascending=False)
                    ranked_bars(s_.index, s_.values, class_color("crypto"), f"crypto_{slug}")
            st.dataframe(
                pd.DataFrame([{
                    "Актив": i["asset"], "Количество": i["quantity"], "Цена": i["price"],
                    "Стоимость": i["value_kzt"], "Доля": (i["value_kzt"] or 0) / (worth or 1) * 100,
                    "Кошельки": ", ".join(f"{w}: {q:g}" for w, q in (i["extra"].get("wallets") or {}).items()),
                } for i in items]).style.format(
                    {"Цена": lambda v: fmt_money(v, "USD", 4), "Стоимость": fmt_kzt}, na_rep="—"),
                hide_index=True, width="stretch",
                column_config={"Количество": st.column_config.NumberColumn(format="%g"), "Доля": SHARE})

# --- Скины --------------------------------------------------------------------
if section == "Скины CS2":
    with body:
        if not secrets.is_set("csfloat_api_key"):
            st.info("Добавь ключ CSFloat в Настройках.")
        elif st.button("Обновить скины", icon=":material/sync:"):
            run_sync(c, only=["Курсы Нацбанка", "Скины CS2"], label="Запрашиваю инвентарь у CSFloat")
        d, items = analytics.latest_holdings(c, "skins")
        if items:
            worth = sum(i["value_kzt"] or 0 for i in items)
            discount = float(get_setting(c, "skins_discount", "0.10"))
            k1, k2, k3 = st.columns(3)
            k1.metric(f"По CSFloat на {date.fromisoformat(d):%d.%m}", fmt_kzt(worth), border=True)
            k2.metric("Если продавать", fmt_kzt(worth * (1 - discount)),
                      help=f"Минус {discount:.0%} к оценке CSFloat", border=True)
            k3.metric("Предметов", f"{sum(i['quantity'] or 0 for i in items):g}", border=True)
            g1, g2 = st.columns([1.3, 1])
            with g1, st.container(border=True, key="card_skins_top", height="stretch"):
                st.markdown("**Самые дорогие**")
                top = sorted((i for i in items if i["value_kzt"]), key=lambda i: -i["value_kzt"])[:10]
                ranked_bars([short(i["asset"]) for i in top], [i["value_kzt"] for i in top], class_color("skins"),
                            "skins_top")
            with g2, st.container(border=True, key="card_skins_types", height="stretch"):
                st.markdown("**По типам**")
                by_type = pd.Series([i["value_kzt"] or 0 for i in items],
                                    index=[i["extra"].get("type") or "Другое" for i in items]).groupby(level=0).sum()
                by_type = top_n(by_type[by_type > 0], 7)
                ranked_bars(by_type.index, by_type.values, class_color("skins"), "skins_types",
                            texts=[f"{fmt_short(v)} · {v / (worth or 1):.0%}" for v in by_type.values])
            st.dataframe(
                pd.DataFrame([{
                    "Предмет": i["asset"], "Тип": i["extra"].get("type", ""), "Шт.": i["quantity"],
                    "Цена": i["price"], "Стоимость": i["value_kzt"],
                    "Доля": (i["value_kzt"] or 0) / (worth or 1) * 100,
                } for i in items]).style.format(
                    {"Цена": lambda v: fmt_money(v, "USD"), "Стоимость": fmt_kzt}, na_rep="—"),
                hide_index=True, width="stretch",
                column_config={"Шт.": st.column_config.NumberColumn(format="%g"), "Доля": SHARE})
            st.caption("Цена — оценка CSFloat для каждого предмета с учётом float (для одинаковых предметов — средняя). "
                       "Наклейки и редкие паттерны в оценку не входят — такие предметы оценивай отдельно.")

# --- Другие активы ------------------------------------------------------------
if section == "Другие активы":
    with body:
        st.caption("То, чего нет в выписках: Kaspi Депозит, наличные, деньги на брокерском счёте и т.п.")
        man = pd.read_sql_query(
            "SELECT name, asset_class, currency, amount, updated_at FROM manual_assets ORDER BY name", c)
        man["updated_at"] = pd.to_datetime(man["updated_at"]).dt.date
        edited_m = st.data_editor(
            man, num_rows="dynamic", width="stretch", key="manual_editor",
            column_config={
                "name": st.column_config.TextColumn("Название", required=True),
                "asset_class": st.column_config.SelectboxColumn(
                    "Класс", options=list(analytics.ASSET_CLASSES), default="bank", required=True,
                    help="bank — банки и депозиты, stocks — брокерский счёт, crypto — крипта вне Binance, skins — скины"),
                "currency": st.column_config.SelectboxColumn("Валюта", options=["KZT", "USD", "EUR", "RUB"],
                                                             default="KZT", required=True),
                "amount": st.column_config.NumberColumn("Сумма", required=True, format="%.2f"),
                "updated_at": st.column_config.DateColumn("Обновлено", format="DD.MM.YYYY"),
            },
        )
        if st.button("Сохранить", type="primary", key="save_manual"):
            c.execute("DELETE FROM manual_assets")
            for r in edited_m.dropna(subset=["name", "amount"]).to_dict("records"):
                upd = r.get("updated_at")
                c.execute(
                    "INSERT INTO manual_assets(name, asset_class, currency, amount, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (r["name"], r.get("asset_class") or "bank", r.get("currency") or "KZT", float(r["amount"]),
                     str(upd) if upd is not None and not pd.isna(upd) else date.today().isoformat()),
                )
            c.commit()
            st.toast("Сохранено", icon=":material/check_circle:")
            st.rerun()
