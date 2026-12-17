import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from budget import ai, secrets, securities, sync
from budget.importer import import_pdf
from budget.parsers import BANK_NAMES
from ui.common import BAD, GOOD, REF_GRAY, conn, merged_periods, rgba, show, style

SOURCE_NAMES = {**BANK_NAMES, "halyk_invest": "Halyk Invest (бумаги)"}


def show_securities_result(name: str, r: securities.SecuritiesImportResult) -> None:
    if r.status == "duplicate":
        st.info(f"**{name}:** эта выписка уже загружена")
        return
    if r.status == "older":
        st.info(f"**{name}:** выписка на {r.as_of} старше уже загруженной — позиции не меняю")
        return
    if r.status == "error":
        st.error(f"**{name}:** {r.error}")
        return
    lines = [f"**Halyk Invest**, бумаги на {r.as_of}"]
    if r.added:
        lines.append("- Добавлены: " + ", ".join(r.added))
    if r.updated:
        lines.append("- Изменилось количество: " + ", ".join(r.updated))
    if r.removed:
        lines.append("- Больше нет в выписке (удалены): " + ", ".join(r.removed))
    if not (r.added or r.updated or r.removed):
        lines.append("- Позиции не изменились")
    if r.unresolved:
        lines.append("- Не нашёл тикер (поправь в «Активы → Акции»): " + ", ".join(r.unresolved))
    st.success("\n".join(lines), icon=":material/check_circle:")
    if r.need_price:
        st.warning("Для казахстанских бумаг KASE не даёт бесплатных котировок — введи цену из Halyk Invest "
                   "в «Активы → Акции», колонка «Цена (для KZ)»: " + ", ".join(r.need_price))


c = conn()
st.title("Выписки")
st.caption("PDF из Kaspi (Kaspi Gold), Halyk и Freedom (Super Card), а также выписка с лицевого счёта ценных "
           "бумаг Halyk (HTML). Пересекающиеся периоды можно загружать — повторы отбрасываются.")

files = st.file_uploader("Перетащи файлы или выбери их", type=["pdf", "html", "htm"], accept_multiple_files=True)
if files and st.button("Загрузить", type="primary", icon=":material/upload:"):
    securities_loaded = False
    for f in files:
        data = f.getvalue()
        if f.name.lower().endswith((".html", ".htm")):
            if not securities.is_securities_statement(data.decode("utf-8", errors="replace")):
                st.error(f"**{f.name}:** это не выписка с лицевого счёта ценных бумаг")
                continue
            res = securities.import_html(c, data)
            show_securities_result(f.name, res)
            securities_loaded |= res.status == "ok"
            continue
        r = import_pdf(c, data, f.name)
        if r.status == "error":
            st.error(f"**{f.name}:** {r.error}")
            continue
        if r.status == "duplicate":
            st.info(f"**{f.name}:** этот файл уже загружен")
            continue
        # сверка сошлась — зелёная галочка; расхождение — предупреждение; сверки нет (Freedom) — нейтральный значок
        mismatch = any(ch.status == "mismatch" for ch in r.checks)
        all_ok = all(ch.status == "ok" for ch in r.checks)
        lines = [f"**{r.bank}**, {r.period}: новых операций {r.new}, повторов {r.duplicates}"]
        if r.transfers_matched:
            lines.append(f"Найдено переводов между своими счетами: {r.transfers_matched}")
        lines += [f"- {ch.account}: {ch.note}" for ch in r.checks]
        lines += [f"- {n}" for n in r.notes]
        if mismatch:
            st.warning("\n".join(lines), icon=":material/warning:")
        else:
            st.success("\n".join(lines), icon=":material/check_circle:" if all_ok else ":material/info:")
    if securities_loaded:
        with st.spinner("Обновляю котировки иностранных акций…"):
            for name, ok, msg in sync.run_all(c, only=["Курсы Нацбанка", "Акции"]):
                (st.caption if ok else st.error)(f"{name}: {msg}")

uncat = c.execute(
    "SELECT COUNT(DISTINCT merchant) n FROM transactions WHERE category IS NULL AND COALESCE(merchant,'') != '' AND (amount < 0 OR op_type LIKE '%окупк%')"
).fetchone()["n"]
if uncat:
    st.divider()
    st.markdown(f"**Мерчантов без категории: {uncat}.** Claude разметит их один раз, дальше правило применяется само.")
    if not secrets.is_set("anthropic_api_key"):
        st.caption("Добавь ключ Anthropic в Настройках, чтобы включить разметку.")
    elif st.button("Разметить с Claude", icon=":material/auto_awesome:"):
        with st.spinner("Claude размечает…"):
            try:
                n = ai.categorize_with_claude(c)
                st.success(f"Размечено мерчантов: {n}. Проверить и поправить можно в «Операциях».")
            except Exception as e:
                st.error(f"Не получилось: {e}")

st.divider()
st.subheader("Загруженные выписки")
hist = pd.read_sql_query(
    "SELECT bank, period_from, period_to, imported_at, tx_new, tx_dup, check_status, check_note "
    "FROM statements ORDER BY imported_at DESC", c)
if hist.empty:
    st.caption("Пока ничего не загружено.")
else:
    hist["bank"] = hist["bank"].map(SOURCE_NAMES).fillna(hist["bank"])
    # Покрытие: какие периоды каждого банка уже загружены — дыры видно сразу.
    # «Сходится» — спокойная заливка (это норма), расхождение — плотная: оно должно бросаться в глаза
    with st.container(border=True, key="card_coverage"):
        st.markdown("**Какие периоды загружены**")
        fig = go.Figure()
        for status, name, color, alpha in (("ok", "остатки сходятся", GOOD, 0.5), ("mismatch", "расхождение", BAD, 0.9),
                                           ("n/a", "без сверки", REF_GRAY, 0.5)):
            part = merged_periods(hist[hist["check_status"] == status])
            if part.empty:
                continue
            start = part["start"]
            # однодневная выписка (бумаги Halyk) иначе не видна: рисуем её не уже 4 дней
            end = (part["to"] + pd.Timedelta(days=1)).combine(start + pd.Timedelta(days=4), max)
            fig.add_bar(
                y=part["bank"], base=start, x=(end - start).dt.total_seconds() * 1000, orientation="h", name=name,
                marker=dict(color=rgba(color, alpha), cornerradius=4),
                customdata=list(zip(start.dt.strftime("%d.%m.%Y"), part["to"].dt.strftime("%d.%m.%Y"))),
                hovertemplate="%{y}: %{customdata[0]} – %{customdata[1]}<extra>" + name + "</extra>",
            )
        fig.update_layout(barmode="overlay", bargap=0.62)
        style(fig, height=70 + 46 * hist["bank"].nunique())
        fig.update_xaxes(type="date", tickformat="%m.%Y", showgrid=True, gridcolor="rgba(137,135,129,0.22)")
        fig.update_yaxes(showgrid=False, zeroline=False, ticklabelstandoff=8)
        show(fig, key="coverage", anim="hbar")

    # Статус сверки — словами и знаком, цвет только усиливает
    status_text = {"ok": "✓ сходится", "mismatch": "✕ расхождение", "n/a": "— без сверки"}
    status_color = {status_text["ok"]: GOOD, status_text["mismatch"]: BAD}
    for col in ("period_from", "period_to"):
        hist[col] = pd.to_datetime(hist[col]).dt.date
    hist["imported_at"] = pd.to_datetime(hist["imported_at"])
    hist["check_status"] = hist["check_status"].map(status_text).fillna(hist["check_status"])
    table = hist.rename(columns={
        "bank": "Банк", "period_from": "С", "period_to": "По", "imported_at": "Загружено",
        "tx_new": "Новых", "tx_dup": "Повторов", "check_status": "Сверка остатков", "check_note": "Детали"})
    st.dataframe(
        table.style.map(lambda v: f"color: {status_color[v]}; font-weight: 600" if v in status_color else "",
                        subset=["Сверка остатков"]),
        hide_index=True, width="stretch",
        column_config={"С": st.column_config.DateColumn(format="DD.MM.YYYY"),
                       "По": st.column_config.DateColumn(format="DD.MM.YYYY"),
                       "Загружено": st.column_config.DatetimeColumn(format="DD.MM.YYYY HH:mm")})

with st.expander("Где взять выписку"):
    st.markdown("""
- **Kaspi:** Kaspi Gold → «Выписка» → выбери период → PDF. Kaspi Депозит в эту выписку не попадает —
  его остаток добавь вручную на странице «Активы» → «Другие активы».
- **Halyk:** карта → «Выписка» → период → PDF.
- **Freedom:** Super Card → «Выписка» → период → PDF. Freedom не печатает входящий остаток,
  поэтому сверка сумм для него не делается, но остаток на конец периода сохраняется.
- **Halyk Invest (акции):** выписка с лицевого счёта ценных бумаг в формате HTML. В ней только количество
  бумаг: иностранные акции дальше оцениваются автоматически, для казахстанских цену вводишь сам.
  Загружай свежую выписку после покупок и продаж — позиции обновятся, проданные исчезнут.

Удобно раз в месяц выгружать выписки за прошлый месяц из всех трёх банков.
""")
