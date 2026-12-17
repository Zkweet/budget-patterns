"""Общие помощники интерфейса: подключение к базе, форматирование, стиль страниц, анимации и графики."""
from __future__ import annotations

import re
from datetime import date
from html import escape
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from budget import db, sync
from budget.services import Services, production

# Категориальная палитра в фиксированном порядке; у тёмной темы свои шаги тех же оттенков.
# Слоты 1–4 — классы активов (банки, акции, крипта, скины) и типы операций (доходы, расходы, вложения).
# Те же цвета записаны в .streamlit/config.toml (chartCategoricalColors).
PALETTE = {
    "light": ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"],
    "dark": ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300", "#9085e9", "#e66767"],
}
# Подписи внутри заливки: белые, на жёлтом — тёмные
ON_FILL = {"#eda100": "#0b0b0b", "#c98500": "#0b0b0b"}
# Серый для «фона сравнения» (прошлый период) — читается на обеих темах
REF_GRAY = "#8f8d86"
# Статусы (хорошо / плохо): только когда цвет означает знак результата, всегда вместе с «+» / «−»
GOOD, BAD = "#0ca30c", "#d03b3b"
# Тему Streamlit сообщает не сразу (при первой загрузке и сразу после переключения она может быть неточной),
# поэтому оси и сетка — полупрозрачные нейтральные: они одинаково спокойно смотрятся на обоих фонах
_NEUTRAL = {"text": "#898781", "muted": "#898781", "grid": "rgba(137,135,129,0.22)", "axis": "rgba(137,135,129,0.45)"}
INK = {"light": _NEUTRAL, "dark": _NEUTRAL}
# Основной цвет текста: им рисуются линия итога и её подпись на графике капитала (CSS перекрашивает их по теме)
STRONG = {"light": "#1f1e1c", "dark": "#f0efec"}
# Подсказка при наведении несёт свой фон, поэтому читается даже при неточно определённой теме
HOVER = {
    "light": dict(bgcolor="#ffffff", bordercolor="#e1e0d9", font=dict(color="#1f1e1c")),
    "dark": dict(bgcolor="#262624", bordercolor="#3a3a37", font=dict(color="#f0efec")),
}
CLASS_ORDER = ["bank", "stocks", "crypto", "skins"]
KIND_ORDER = ["income", "expense", "invest"]
MONTHS_RU = ["янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
MONTHS_RU_FULL = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь",
                  "ноябрь", "декабрь"]

_LOGO = Path(__file__).with_name("logo.svg")

# --- Движение: все длительности в одном месте (CSS и скрипты собираются из них, это сверяет тест) -------------
FADE_OUT_MS = 150    # старая страница гаснет перед переходом
FADE_IN_MS = 320     # блок новой страницы проявляется
STAGGER_MS = 40      # блоки страницы появляются по очереди с таким шагом
STAGGER_MAX = 12     # блоки после 12-го появляются вместе с 12-м
COUNT_UP_MS = 900    # число в главной карточке «набегает»
# Сколько живёт класс pf-in: пока не закончит появляться последний блок
_FADE_IN_TOTAL_MS = FADE_IN_MS + STAGGER_MS * STAGGER_MAX + 300


def _nth(selector: str, n: int, var: str = "--i") -> str:
    """CSS: n-й по счёту потомок получает свой номер в переменной — из неё считается задержка анимации."""
    return "\n".join(f"  {selector}:nth-child({i}) {{ {var}: {i - 1}; }}" for i in range(1, n + 1))


# Наведение на строку списка долей приглушает остальные сегменты полосы, наведение на сегмент подсвечивает строку
_SHARE_LINK = "\n".join(
    f".share:has(.share-rows .row:nth-child({i}):hover) .share-bar .seg:not(:nth-child({i})),\n"
    f".share:has(.share-bar .seg:nth-child({i}):hover) .share-bar .seg:not(:nth-child({i})) {{ opacity: 0.3; }}\n"
    f".share:has(.share-bar .seg:nth-child({i}):hover) .share-rows .row:nth-child({i}) {{ background: var(--hover); }}"
    for i in range(1, 9)
)

_MAIN_BLOCKS = '[data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] > *'

# Карточки (метрики, контейнеры с рамкой) лежат на поверхности чуть светлее фона страницы.
# light-dark() выбирает цвет по color-scheme, который Streamlit ставит на .stApp для активной темы,
# так что стиль сам следует за переключателем темы без перезапуска страницы.
_CSS = """
<style>
.stApp {
  --card: light-dark(#ffffff, #1b1b1a);
  --line: light-dark(#e1e0d9, #2f2f2c);
  --line-strong: light-dark(#cbcac2, #484843);
  --line-soft: light-dark(#ecebe7, #262624);
  --hover: light-dark(#f3f2ee, #242422);
  --ink-2: light-dark(#52514e, #b5b3ab);
  --ink-3: light-dark(#6b6a65, #9d9b94);
  --good: light-dark(#158237, #5ce488);
  --good-bg: light-dark(#e3f6e8, #173b28);
  --bad: light-dark(#bd4043, #f2919a);
  --bad-bg: light-dark(#fbe7e7, #412023);
  --shadow: 0 1px 2px light-dark(rgba(31, 30, 28, 0.05), rgba(0, 0, 0, 0.35));
  --shadow-up: 0 8px 22px light-dark(rgba(31, 30, 28, 0.10), rgba(0, 0, 0, 0.45));
  --ease: cubic-bezier(0.2, 0.7, 0.3, 1);
  transition: background-color 200ms ease, color 200ms ease;
}
[data-testid="stSidebar"], [data-testid="stHeader"] { transition: background-color 200ms ease, color 200ms ease; }
.stMainBlockContainer { padding-top: 2.5rem; padding-bottom: 4rem; max-width: 1320px; }
h1 { letter-spacing: -0.02em; }
h2, h3 { letter-spacing: -0.01em; }

/* --- Карточки ------------------------------------------------------------------------------------- */
[data-testid="stMetric"] {
  background: var(--card);
  border-color: var(--line) !important;
  box-shadow: var(--shadow);
  padding: 1rem 1.15rem 0.9rem;
}
[data-testid="stMetricLabel"] { color: var(--ink-2); }
[data-testid="stMetricLabel"] p { font-size: 0.9rem; }
[data-testid="stMetricValue"] { font-variant-numeric: tabular-nums; }

div[class*="st-key-card"] { background: var(--card); box-shadow: var(--shadow); }
div[class*="st-key-card_kpi"] { padding: 1rem 1.15rem 0.9rem; }
[data-testid="stMetric"], div[class*="st-key-card"] {
  transition: box-shadow 180ms ease, border-color 180ms ease, background-color 200ms ease;
}
[data-testid="stMetric"]:hover, div[class*="st-key-card"]:hover { border-color: var(--line-strong) !important; }

[data-testid="stExpander"] details { background: var(--card); }
/* Streamlit дополнительно гасит подписи прозрачностью — на тёмном фоне они почти не читались */
[data-testid="stCaptionContainer"] { color: var(--ink-3); opacity: 1; }
[data-testid="stSidebarNavLink"] { transition: background-color 160ms ease, color 160ms ease; }

/* --- Главная карточка (hero_card): тот же вид, что у st.metric, плюс вторая строка и свой график ------- */
.ms {
  font-family: "Material Symbols Rounded"; font-weight: 400; font-style: normal; font-size: 1.25rem; line-height: 1;
  letter-spacing: normal; text-transform: none; white-space: nowrap; direction: ltr; flex: none;
  font-feature-settings: "liga"; user-select: none;
}
/* отступ сверху и размеры мини-графика подогнаны под st.metric: подписи и низ графиков стоят на одной линии */
.kpi { display: flex; flex-direction: column; padding-top: 15px; }
.kpi-label { display: flex; align-items: center; gap: 0.25rem; color: var(--ink-2); font-size: 0.9rem; line-height: 1.6; }
.kpi-help {
  width: 1rem; height: 1rem; border: 1.5px solid currentColor; border-radius: 50%; opacity: 0.7; cursor: help;
  display: inline-flex; align-items: center; justify-content: center; font-size: 0.68rem; font-weight: 700;
}
.kpi-value { font-size: 1.75rem; line-height: 1.3; font-variant-numeric: tabular-nums; white-space: nowrap; }
.kpi-sub { color: var(--ink-3); font-size: 0.9rem; font-variant-numeric: tabular-nums; }
.kpi-delta { display: flex; align-items: center; gap: 0.5rem; margin-top: 0.45rem; font-size: 0.875rem; }
.kpi-note { color: var(--ink-3); }
.chip {
  display: inline-flex; align-items: center; gap: 0.1rem; padding: 2px 7px 2px 4px; border-radius: 999px;
  font-variant-numeric: tabular-nums; white-space: nowrap; line-height: 1.35;
}
.chip .ms { font-size: 1rem; }
.chip.good { color: var(--good); background: var(--good-bg); }
.chip.bad { color: var(--bad); background: var(--bad-bg); }
.kpi-spark {
  width: 100%; height: 42px; margin-top: 8px; background: var(--ink-3);
  -webkit-mask-size: 100% 100%; mask-size: 100% 100%; -webkit-mask-repeat: no-repeat; mask-repeat: no-repeat;
}
.kpi-spark.good { background: var(--good); }
.kpi-spark.bad { background: var(--bad); }

/* --- Доли: сегментированная полоса + строки с цветной меткой ------------------------------------------ */
.share { display: flex; flex-direction: column; }
.share-bar { display: flex; gap: 3px; height: 14px; border-radius: 7px; overflow: hidden; margin: 0.3rem 0 0.7rem; }
.share-bar .seg { min-width: 3px; flex-basis: 0; transition: opacity 160ms ease; }
.share-bar .seg.zero { display: none; }
.share .row, .fresh .row {
  display: grid; align-items: center; gap: 0.7rem; padding: 0.42rem 0.5rem; margin: 0 -0.5rem;
  border-bottom: 1px solid var(--line-soft); border-radius: 6px; font-size: 0.95rem;
  transition: background-color 140ms ease;
}
.share .row:hover, .fresh .row:hover { background: var(--hover); }
.share .row { grid-template-columns: 11px 1fr auto 3.2rem; }
.share-rows .row:last-child, .fresh > .row:last-child, .fresh > details:last-child:not([open]) .row,
.fresh .sub .row:last-child { border-bottom-color: transparent; }
.share .dot, .fresh .dot { width: 10px; height: 10px; border-radius: 3px; }
.share .val { font-weight: 600; font-variant-numeric: tabular-nums; }
.share .pct, .fresh .when { color: var(--ink-3); font-variant-numeric: tabular-nums; text-align: right; }
.share .note { margin-top: 0.6rem; font-size: 0.85rem; color: var(--ink-3); }
__SHARE_LINK__

/* --- Свежесть данных: строки и раскрывающаяся группа счетов ------------------------------------------- */
.fresh .row { grid-template-columns: 10px 1fr auto; }
.fresh .dot { border-radius: 50%; }
.fresh .name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fresh .cnt { color: var(--ink-3); margin-left: 0.35rem; }
.fresh summary.row { grid-template-columns: 10px 1fr auto 1.1rem; cursor: pointer; list-style: none; }
.fresh summary::-webkit-details-marker { display: none; }
.fresh .chev { font-size: 1.1rem; color: var(--ink-3); }
.fresh details[open] .chev { transform: rotate(90deg); }
.fresh .sub .row { padding-left: 1.7rem; font-size: 0.9rem; color: var(--ink-2); }
/* высота списка счетов: 0 → auto; сам плавный ход — ниже, в блоке движения */
.fresh details { interpolate-size: allow-keywords; }
.fresh details::details-content { block-size: 0; overflow: clip; }
.fresh details[open]::details-content { block-size: auto; }

/* --- Пустой экран AI-аналитика -------------------------------------------------------------------------- */
.ai-hello { text-align: center; padding: 2.2rem 0 0.6rem; }
.ai-hello .mark {
  width: 3rem; height: 3rem; margin: 0 auto 0.9rem; border-radius: 0.9rem; color: #ffffff;
  display: flex; align-items: center; justify-content: center;
  background: linear-gradient(180deg, #3987e5, #1c5cab); box-shadow: var(--shadow-up);
}
.ai-hello .mark .ms { font-size: 1.7rem; }
.ai-hello h2 { font-size: 1.6rem; font-weight: 650; margin: 0 0 0.3rem; padding: 0; }
.ai-hello p { color: var(--ink-3); margin: 0; }
.ai-q { display: flex; align-items: center; gap: 0.45rem; font-weight: 600; }
.ai-q .ms { color: light-dark(#2a78d6, #3987e5); }
.ai-q-text { color: var(--ink-3); font-size: 0.9rem; line-height: 1.45; margin-top: 0.3rem; min-height: 3.9em; }
/* «Недавние диалоги»: строки плотным списком, как в остальных списках — с подсветкой под курсором */
.st-key-card_ai_recent, .st-key-card_ai_recent [data-testid="stVerticalBlock"] { gap: 0.25rem; }
.st-key-card_ai_recent [data-testid="stHorizontalBlock"] {
  width: calc(100% + 1rem); margin: 0 -0.5rem; padding: 0 0.5rem; border-radius: 6px;
  transition: background-color 140ms ease;
}
.st-key-card_ai_recent [data-testid="stHorizontalBlock"]:hover { background: var(--hover); }
.st-key-card_ai_recent [data-testid="stHorizontalBlock"] [data-testid="stCaptionContainer"] {
  text-align: right; font-variant-numeric: tabular-nums;
}
.st-key-card_ai_recent > [data-testid="stElementContainer"]:last-child { margin-top: 0.5rem; }
.ai-typing { display: inline-flex; gap: 4px; padding: 0.55rem 0; }
.ai-typing i { width: 6px; height: 6px; border-radius: 50%; background: var(--ink-3); opacity: 0.35; }

/* --- Plotly: подписи осей, легенда, подписи у столбцов и подсказки следуют за темой сразу, без перезапуска
   скрипта (тему Streamlit сообщает серверу с опозданием). !important перекрывает inline-стили Plotly ---- */
.stPlotlyChart .xtick text, .stPlotlyChart .ytick text { fill: light-dark(#6b6a65, #a9a7a0) !important; }
.stPlotlyChart .legendtext, .stPlotlyChart text.bartext { fill: light-dark(#52514e, #c3c2b7) !important; }
.stPlotlyChart .annotation-text { fill: light-dark(#1f1e1c, #f0efec) !important; }
/* линия «Всего» на графике капитала — последняя из линий (ui/home.py) */
.st-key-line_history .scatterlayer .trace:last-child path.js-line { stroke: light-dark(#1f1e1c, #f0efec) !important; }
.stPlotlyChart .hoverlayer .hovertext > path,
.stPlotlyChart .hoverlayer .legend rect.bg {
  fill: light-dark(#ffffff, #262624) !important; stroke: light-dark(#e1e0d9, #3a3a37) !important;
}
.stPlotlyChart .hoverlayer .hovertext text, .stPlotlyChart .hoverlayer .hovertext tspan,
.stPlotlyChart .hoverlayer .legend text { fill: light-dark(#1f1e1c, #f0efec) !important; }

/* --- Движение. Всё — только если в системе не включено «уменьшить движение» --------------------------- */
@media (prefers-reduced-motion: no-preference) {
  /* Переходы между страницами: старая затухает (pf-out), блоки новой проявляются по очереди (pf-in).
     Классы ставит _PAGE_FADE; до pf-ready (первая загрузка вкладки) блоки появляются так же.
     stBottom — поле ввода чата на странице AI-аналитика, оно лежит вне stMainBlockContainer */
  html.pf-out [data-testid="stMainBlockContainer"], html.pf-out [data-testid="stBottom"] {
    opacity: 0; transition: opacity __OUT__ms ease-in;
  }
  html.pf-in __BLOCKS__, html:not(.pf-ready) __BLOCKS__, html.pf-in [data-testid="stBottom"] {
    animation: pf-in __IN__ms var(--ease) both;
    animation-delay: calc(var(--pf-i, __MAX__) * __STEP__ms);
  }
__BLOCK_NTH__
  html.pf-in [data-testid="stBottom"] { --pf-i: 2; }

  /* Карточки с цифрами приподнимаются под курсором, кнопки «нажимаются» */
  [data-testid="stMetric"], div[class*="st-key-card_kpi"] {
    transition: transform 180ms var(--ease), box-shadow 180ms ease, border-color 180ms ease,
                background-color 200ms ease;
  }
  [data-testid="stMetric"]:hover, div[class*="st-key-card_kpi"]:hover {
    transform: translateY(-2px); box-shadow: var(--shadow-up);
  }
  [data-testid^="stBaseButton"] {
    transition: transform 120ms ease, background-color 150ms ease, border-color 150ms ease, color 150ms ease;
  }
  [data-testid^="stBaseButton"]:active { transform: scale(0.97); }

  /* Полоса долей раскрывается слева, строки списков проявляются по очереди */
  .share-bar, .kpi-spark { animation: wipe-x 700ms var(--ease) 120ms both; }
  .share-rows .row, .fresh > .row, .fresh > details {
    animation: rise 360ms var(--ease) both; animation-delay: calc(var(--i, 8) * 45ms + 120ms);
  }
  /* Группа счетов в «Свежести данных» раскрывается плавно, стрелка поворачивается */
  .fresh .chev { transition: transform 200ms var(--ease); }
  .fresh details::details-content {
    transition: block-size 220ms var(--ease), content-visibility 220ms allow-discrete;
  }
__ROW_NTH__

  /* Графики. Вид анимации задаёт ключ графика (show(..., anim=…)): столбцы растут от оси, линии раскрываются
     слева направо, плитки и столбцы «в обе стороны» проявляются */
  [class*="st-key-vbar_"] .barlayer .point > path {
    transform-box: fill-box; transform-origin: 50% 100%; animation: grow-y 560ms var(--ease) both;
  }
  [class*="st-key-hbar_"] .barlayer .point > path {
    transform-box: fill-box; transform-origin: 0 50%; animation: grow-x 560ms var(--ease) both;
  }
  [class*="st-key-dbar_"] .barlayer .point > path { animation: fade 420ms ease-out both; }
  .stPlotlyChart .barlayer .point > path { animation-delay: calc(var(--i, 12) * 22ms + 80ms); }
  [class*="st-key-vbar_"] .barlayer .point > text, [class*="st-key-hbar_"] .barlayer .point > text,
  [class*="st-key-dbar_"] .barlayer .point > text {
    animation: fade 320ms ease-out both; animation-delay: calc(var(--i, 12) * 22ms + 380ms);
  }
__BAR_NTH__
  [class*="st-key-line_"] .scatterlayer { animation: wipe-x 900ms var(--ease) 80ms both; }
  [class*="st-key-tree_"] .treemaplayer .slice {
    animation: fade 420ms ease-out both; animation-delay: calc(var(--i, 20) * 16ms);
  }
__TREE_NTH__

  /* Смена раздела внутри страницы (контейнер с ключом sec_…) и «печатает…» в чате */
  [class*="st-key-sec_"] { animation: rise 280ms var(--ease) both; }
  .ai-typing i { animation: typing 1100ms ease-in-out infinite; }
  .ai-typing i:nth-child(2) { animation-delay: 160ms; }
  .ai-typing i:nth-child(3) { animation-delay: 320ms; }
}
@keyframes pf-in { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: none; } }
@keyframes rise { from { opacity: 0; transform: translateY(4px); } }
@keyframes fade { from { opacity: 0; } }
@keyframes grow-x { from { transform: scaleX(0); } }
@keyframes grow-y { from { transform: scaleY(0); } }
@keyframes wipe-x { from { clip-path: inset(0 100% 0 0); } to { clip-path: inset(0 0 0 0); } }
@keyframes typing { 0%, 60%, 100% { opacity: 0.3; transform: none; } 30% { opacity: 1; transform: translateY(-3px); } }
/* Элемент со скриптами места на странице не занимает */
.stElementContainer:has(.stHtml #page-fade) { display: none; }
</style>
"""
for _token, _value in {
    "__SHARE_LINK__": _SHARE_LINK,
    "__BLOCK_NTH__": _nth(f"html {_MAIN_BLOCKS}", STAGGER_MAX, "--pf-i"),
    "__ROW_NTH__": "\n".join(_nth(s, 8) for s in (".share-rows .row", ".fresh > *")),
    "__BAR_NTH__": _nth(".stPlotlyChart .barlayer .point", 12),
    "__TREE_NTH__": _nth('[class*="st-key-tree_"] .treemaplayer .slice', 20),
    "__BLOCKS__": _MAIN_BLOCKS,
    "__OUT__": FADE_OUT_MS, "__IN__": FADE_IN_MS, "__STEP__": STAGGER_MS, "__MAX__": STAGGER_MAX,
}.items():
    _CSS = _CSS.replace(_token, str(_value))

# Streamlit стирает старую страницу сразу при клике по меню, поэтому для затухания клик перехватывается:
# сначала старая страница гаснет (FADE_OUT_MS), потом клик пропускается дальше. Блоки новой страницы проявляются,
# когда меняется путь в адресе (pushState/popstate) — так же срабатывает и st.switch_page. Перезапуски той же
# страницы (виджеты, st.rerun) путь не меняют и не анимируются. Скрипт ставится один раз на вкладку браузера.
# При первой загрузке вкладки блоки проявляются сами (CSS, пока нет класса pf-ready).
_PAGE_FADE = """
(() => {
  if (window.__pageFade) return;
  window.__pageFade = true;
  const OUT_MS = __OUT__, IN_TOTAL_MS = __IN_TOTAL__;
  const root = document.documentElement;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)");
  let path = location.pathname, timer = 0, pending = null, passing = false;
  setTimeout(() => root.classList.add("pf-ready"), IN_TOTAL_MS);

  const fadeIn = () => {
    clearTimeout(timer);
    root.classList.remove("pf-out", "pf-in");
    void root.offsetWidth;  // перезапуск анимации
    root.classList.add("pf-in", "pf-ready");
    timer = setTimeout(() => root.classList.remove("pf-in"), IN_TOTAL_MS);
  };
  const onUrl = () => {
    if (location.pathname === path) return;
    path = location.pathname;
    if (reduce.matches) root.classList.remove("pf-out"); else fadeIn();
  };
  for (const m of ["pushState", "replaceState"]) {
    const orig = history[m];
    history[m] = function (...args) { const r = orig.apply(this, args); onUrl(); return r; };
  }
  addEventListener("popstate", onUrl);

  addEventListener("click", (e) => {
    if (passing || reduce.matches) return;
    if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    const a = e.target.closest && e.target.closest('[data-testid="stSidebarNav"] a[href]');
    if (!a || a.getAttribute("aria-current") === "page") return;
    e.preventDefault();
    e.stopImmediatePropagation();
    const first = !pending;
    pending = a;
    if (!first) return;  // второй клик во время затухания просто меняет цель
    clearTimeout(timer);
    root.classList.remove("pf-in");
    root.classList.add("pf-out");
    setTimeout(() => {
      const href = pending.getAttribute("href");
      const target = pending.isConnected ? pending
        : document.querySelector('[data-testid="stSidebarNav"] a[href="' + CSS.escape(href) + '"]');
      pending = null;
      passing = true;
      try { target && target.click(); } finally { passing = false; }
      // если переход не состоялся, страница не должна остаться невидимой
      timer = setTimeout(() => { if (root.classList.contains("pf-out")) fadeIn(); }, 1500);
    }, OUT_MS);
  }, true);
})();
""".replace("__OUT__", str(FADE_OUT_MS)).replace("__IN_TOTAL__", str(_FADE_IN_TOTAL_MS))

# Число в элементе с data-countup «набегает» от прошлого показанного значения к новому (в первый раз — от нуля).
# Прошлое значение помнится по data-countup-key, пока открыта вкладка: возврат на страницу и перезапуски
# с тем же числом ничего не анимируют, а после синхронизации видно, как сумма изменилась.
_COUNT_UP = """
(() => {
  if (window.__countUp) return;
  window.__countUp = true;
  const DUR_MS = __DUR__;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)");
  const last = {};
  const fmt = (v, el) => String(Math.round(v)).replace(/\\B(?=(\\d{3})+(?!\\d))/g, " ")
    + (el.dataset.unit ? " " + el.dataset.unit : "");
  const run = (el) => {
    const key = el.dataset.countupKey || "", to = Number(el.dataset.countup);
    if (!Number.isFinite(to)) return;
    const from = key in last ? last[key] : 0;
    last[key] = to;
    if (from === to || reduce.matches || document.hidden) return;
    const final = el.textContent, t0 = performance.now();
    const step = (now) => {
      if (!el.isConnected || done) return;
      // метка кадра бывает чуть раньше t0, поэтому долю зажимаем в [0, 1]
      const p = Math.min(1, Math.max(0, (now - t0) / DUR_MS));
      el.textContent = p < 1 ? fmt(from + (to - from) * (1 - Math.pow(1 - p, 4)), el) : final;
      if (p < 1) requestAnimationFrame(step);
    };
    // во вкладке на заднем плане кадры не рисуются: итоговое число всё равно должно встать на место
    let done = false;
    setTimeout(() => { done = true; if (el.isConnected) el.textContent = final; }, DUR_MS + 250);
    requestAnimationFrame(step);
  };
  const scan = (node) => {
    if (node.nodeType !== 1) return;
    if (node.matches("[data-countup]")) run(node);
    node.querySelectorAll("[data-countup]").forEach(run);
  };
  new MutationObserver((muts) => { for (const m of muts) m.addedNodes.forEach(scan); })
    .observe(document.body, { childList: true, subtree: true });
  scan(document.body);
})();
""".replace("__DUR__", str(COUNT_UP_MS))

_SCRIPTS = f'<span id="page-fade"></span>\n<script>{_PAGE_FADE}{_COUNT_UP}</script>'


def apply_style() -> None:
    """Общий стиль, скрипты движения и логотип — вызывается из app.py на каждом прогоне."""
    st.html(_CSS)
    st.html(_SCRIPTS, unsafe_allow_javascript=True)
    if _LOGO.exists():
        st.logo(str(_LOGO), size="large")


@st.cache_resource
def services() -> Services:
    """Композиционный корень интерфейса. Страницы Streamlit — отдельные скрипты (и в тестах открываются
    по одной), поэтому настоящие зависимости собираются здесь один раз и берутся отсюда."""
    return production()


def conn():
    """Новое соединение на каждый прогон страницы — SQLite это дёшево и безопасно для потоков Streamlit."""
    return services().connect()


def mode() -> str:
    try:
        return "dark" if st.context.theme.type == "dark" else "light"
    except Exception:
        return "light"


def colors() -> list[str]:
    return PALETTE[mode()]


def class_color(cls: str) -> str:
    return colors()[CLASS_ORDER.index(cls)] if cls in CLASS_ORDER else colors()[0]


def kind_color(kind: str) -> str:
    """Доходы, расходы, вложения — везде одни и те же цвета."""
    return colors()[KIND_ORDER.index(kind)] if kind in KIND_ORDER else REF_GRAY


def text_on(fill: str) -> str:
    return ON_FILL.get(fill, "#ffffff")


def rgba(hex_color: str, alpha: float) -> str:
    """'#2a78d6', 0.3 → 'rgba(42,120,214,0.3)': полупрозрачная заливка одинаково ложится на обе темы."""
    h = hex_color.lstrip("#")
    return f"rgba({int(h[0:2], 16)},{int(h[2:4], 16)},{int(h[4:6], 16)},{alpha:g})"


def shade(hex_color: str, k: float) -> str:
    """Затемнить цвет: k=0 — как есть, k=1 — чёрный."""
    h = hex_color.lstrip("#")
    return "#" + "".join(f"{round(int(h[i:i + 2], 16) * (1 - k)):02x}" for i in (0, 2, 4))


def fmt_kzt(x: float | None, digits: int = 0) -> str:
    if x is None:
        return "—"
    return f"{x:,.{digits}f}".replace(",", " ") + " ₸"


def fmt_signed(x: float) -> str:
    """Изменение со знаком: «+12 400 ₸», «−3 100 ₸» (минус — типографский)."""
    return ("+" if x >= 0 else "−") + fmt_kzt(abs(x))


def fmt_short(x: float | None, unit: str = " ₸") -> str:
    """Короткая подпись для графиков: 1,98 млн ₸, 450 тыс ₸."""
    if x is None:
        return "—"
    a = abs(x)
    if a >= 1e6:
        s = f"{x / 1e6:.2f}".rstrip("0").rstrip(".").replace(".", ",") + " млн"
    elif a >= 1e3:
        s = f"{x / 1e3:.0f} тыс"
    else:
        s = f"{x:.0f}"
    return s + unit


def fmt_money(x: float | None, ccy: str, digits: int = 2) -> str:
    if x is None:
        return "—"
    sym = {"KZT": "₸", "USD": "$", "EUR": "€", "USDT": "USDT"}.get(ccy, ccy)
    s = f"{x:,.{digits}f}".replace(",", " ")
    return f"${s}" if sym == "$" else f"{s} {sym}"


def month_label(ym: str) -> str:
    """'2026-11' → 'ноя 2026'."""
    return f"{MONTHS_RU[int(ym[5:7]) - 1]} {ym[:4]}"


def plural(n: int, forms: tuple[str, str, str]) -> str:
    """plural(6, ("счёт", "счёта", "счетов")) → «6 счетов»."""
    if n % 10 == 1 and n % 100 != 11:
        form = forms[0]
    elif n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        form = forms[1]
    else:
        form = forms[2]
    return f"{n} {form}"


def md_plain(text: str) -> str:
    """Чужой текст для подписи кнопки или st.write: разметка Markdown и $-формулы в нём не сработают."""
    return re.sub(r"([\\`*_\[\]$~#<>|])", r"\\\1", text)


def top_n(series, n: int, other: str = "Остальное"):
    """Первые n значений по убыванию, хвост сворачивается в одну строку «Остальное»."""
    s = series.sort_values(ascending=False)
    if len(s) <= n + 1:
        return s
    head = s.iloc[:n].copy()
    head[other] = s.iloc[n:].sum()
    return head


def merged_periods(part: pd.DataFrame) -> pd.DataFrame:
    """Периоды выписок (колонки bank, period_from, period_to), склеенные по банку в непрерывные отрезки
    (bank, start, to). Соседние дни считаются непрерывными.

    Выписки часто перекрываются, а полосы на графике покрытия полупрозрачные: без склейки
    перекрытия выглядели бы пятнами другой плотности.
    """
    out = []
    for bank, g in part.groupby("bank", sort=False):
        spans = sorted(zip(pd.to_datetime(g["period_from"]), pd.to_datetime(g["period_to"])))
        cur_from, cur_to = spans[0]
        for start, to in spans[1:]:
            if start <= cur_to + pd.Timedelta(days=1):
                cur_to = max(cur_to, to)
            else:
                out.append((bank, cur_from, cur_to))
                cur_from, cur_to = start, to
        out.append((bank, cur_from, cur_to))
    return pd.DataFrame(out, columns=["bank", "start", "to"]).astype(
        {"start": "datetime64[ns]", "to": "datetime64[ns]"})


# --- Карточки и списки ------------------------------------------------------------------------------------

def icon(name: str, cls: str = "") -> str:
    """Значок Material Symbols для своей вёрстки в st.html — тем же шрифтом, каким их рисует сам Streamlit.
    Встроенный SVG не годится: st.html вырезает его при очистке разметки."""
    return f'<span class="ms {cls}" aria-hidden="true">{name}</span>'


def sparkline(values: list[float], tone: str = "") -> str:
    """Мини-график для карточки: линия и мягкая заливка под ней, цвет — по знаку изменения (tone).

    Рисунок — SVG-маска в стиле элемента (сам SVG st.html вырезает), а цвет даёт CSS, поэтому он следует за темой.
    """
    if len(values) < 2:
        return ""
    lo, hi = min(values), max(values)
    n = len(values) - 1
    pts = [(100 * i / n, 17.0 if hi == lo else 31 - 28 * (v - lo) / (hi - lo)) for i, v in enumerate(values)]
    line = " ".join(f"{'M' if i == 0 else 'L'}{x:.2f},{y:.2f}" for i, (x, y) in enumerate(pts))
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 34' preserveAspectRatio='none'>"
        "<defs><linearGradient id='g' x1='0' y1='0' x2='0' y2='1'><stop offset='0' stop-opacity='.26'/>"
        "<stop offset='1' stop-opacity='0'/></linearGradient></defs>"
        f"<path d='{line} L100,34 L0,34 Z' fill='url(#g)'/>"
        f"<path d='{line}' fill='none' stroke='#000' stroke-width='2' stroke-linejoin='round' "
        "stroke-linecap='round' vector-effect='non-scaling-stroke'/></svg>"
    )
    url = f"url('data:image/svg+xml,{quote(svg, safe='')}')"
    return f'<div class="kpi-spark {tone}" style="-webkit-mask-image:{url};mask-image:{url}"></div>'


def hero_card(label: str, value: float, *, sub: str | None = None, delta: float | None = None,
              delta_note: str | None = None, spark: list[float] | None = None, help: str | None = None,
              key: str = "capital") -> None:
    """Главная цифра страницы: сумма в тенге, под ней вторая строка, изменение и мини-график.

    Выглядит как st.metric, но свёрстана сама: у st.metric нет второй строки, а сумма здесь «набегает»
    (_COUNT_UP) при первом входе и после синхронизации.
    """
    tone = "" if delta is None else ("good" if delta >= 0 else "bad")
    parts = [
        f'<div class="kpi-label">{icon("account_balance_wallet")}<span>{escape(label)}</span>'
        + (f'<span class="kpi-help" title="{escape(help)}">?</span>' if help else "") + "</div>",
        f'<div class="kpi-value" data-countup="{round(value)}" data-countup-key="{escape(key)}" '
        f'data-unit="₸">{fmt_kzt(value)}</div>',
    ]
    if sub:
        parts.append(f'<div class="kpi-sub">{escape(sub)}</div>')
    if delta is not None:
        note = f'<span class="kpi-note">{escape(delta_note)}</span>' if delta_note else ""
        parts.append(f'<div class="kpi-delta"><span class="chip {tone}">'
                     f'{icon("arrow_upward" if delta >= 0 else "arrow_downward")}'
                     f'{fmt_signed(delta)}</span>{note}</div>')
    if spark:
        parts.append(sparkline(spark, tone))
    with st.container(border=True, key=f"card_kpi_{key}", height="stretch"):
        st.html(f'<div class="kpi">{"".join(parts)}</div>')


def share_list(items: list[tuple[str, float, str]], note: str | None = None) -> None:
    """Доли целого: тонкая сегментированная полоса и под ней строки «метка · название · сумма · доля».

    items — (название, сумма в тенге, цвет); порядок сохраняется (цвет следует за сущностью, не за рангом).
    Сегмент и строка стоят на одном и том же месте по счёту — на этом держится подсветка при наведении.
    """
    total = sum(max(v or 0, 0) for _, v, _ in items) or 1
    segs = "".join(
        f'<span class="seg{"" if (v or 0) > 0 else " zero"}" style="flex-grow:{max(v or 0, 0) / total:.6f};'
        f'background:{col}" title="{escape(label)}: {fmt_kzt(v)}"></span>'
        for label, v, col in items
    )
    rows = "".join(
        f'<div class="row"><span class="dot" style="background:{col}"></span><span>{escape(label)}</span>'
        f'<span class="val">{fmt_kzt(v)}</span><span class="pct">{max(v or 0, 0) / total:.0%}</span></div>'
        for label, v, col in items
    )
    extra = f'<div class="note">{escape(note)}</div>' if note else ""
    st.html(f'<div class="share"><div class="share-bar">{segs}</div><div class="share-rows">{rows}</div>{extra}</div>')


def _fresh_state(d: str | None, today: date) -> tuple[str, str]:
    """Дата последнего обновления → (цвет точки, подпись словами): цвет никогда не единственный признак."""
    if not d:
        return REF_GRAY, "нет данных"
    days = (today - date.fromisoformat(d)).days
    dot = GOOD if days <= 7 else ("#fab219" if days <= 31 else BAD)
    ago = "сегодня" if days == 0 else ("вчера" if days == 1 else f"{days} дн. назад")
    return dot, f"{date.fromisoformat(d):%d.%m} · {ago}"


def fresh_list(items: list[tuple[str, str | None | list]], today: date | None = None) -> None:
    """Свежесть источников: точка-статус и подпись словами.

    items — (название, дата) или (название, [(счёт, дата), …]): группа показывается одной строкой
    по самой старой дате и раскрывается по клику.
    """
    today = today or date.today()

    def row(name: str, d: str | None, tag: str = "div", extra: str = "") -> str:
        dot, when = _fresh_state(d, today)
        return (f'<{tag} class="row"><span class="dot" style="background:{dot}"></span>'
                f'<span class="name">{name}</span><span class="when">{when}</span>{extra}</{tag}>')

    out = []
    for name, value in items:
        if not isinstance(value, list):
            out.append(row(escape(name), value))
            continue
        dates = [d for _, d in value]
        oldest = None if not dates or any(d is None for d in dates) else min(dates)
        count = f'<span class="cnt">{plural(len(value), ("счёт", "счёта", "счетов"))}</span>'
        inner = "".join(row(escape(n), d) for n, d in value)
        out.append(f'<details>{row(escape(name) + count, oldest, "summary", icon("chevron_right", "chev"))}'
                   f'<div class="sub">{inner}</div></details>')
    st.html(f'<div class="fresh">{"".join(out)}</div>')


# --- Синхронизация с пошаговым статусом ---------------------------------------------------------------------

_FLASH_KEY = "sync_flash"


class SyncStatusPanel(sync.SyncObserver):
    """Живой список шагов внутри st.status: серый кружок → крутилка → галочка или ошибка."""

    def __init__(self, names: list[str]):
        self.slots = {name: st.empty() for name in names}
        for name in names:
            self.slots[name].markdown(f":gray[:material/radio_button_unchecked: {name}]")
        self.current = ""

    def step_started(self, name: str) -> None:
        self.current = name
        self.slots[name].markdown(f":material/progress_activity: **{name}**…")

    def step_finished(self, result: sync.StepResult) -> None:
        icon = ":green[:material/check_circle:]" if result.ok else ":red[:material/error:]"
        self.slots[result.name].markdown(f"{icon} **{result.name}:** {result.message}")

    def progress(self, share: float, item: str) -> None:  # запасной путь скинов: цена по каждому названию
        self.slots[self.current].markdown(f":material/progress_activity: **{self.current}** · {share:.0%} · {item}")


def run_sync(c, only: list[str] | None = None, label: str = "Обновляю данные") -> None:
    """Синхронизация с живым списком шагов. Итог показывается после перезапуска страницы (show_sync_flash):
    так цифры на странице сразу новые, а сообщения не сдвигают вёрстку."""
    steps = services().sync_steps()
    names = [step.name for step in steps if not only or step.name in only]
    with st.status(f"{label}…", expanded=True) as status:
        results = sync.run_all(c, steps, only=only, observers=[SyncStatusPanel(names)])
        failed = sum(not ok for _, ok, _ in results)
        status.update(label="Готово" if not failed else f"Готово, с ошибками: {failed}",
                      state="error" if failed else "complete")
    st.session_state[_FLASH_KEY] = results
    st.rerun()


def show_sync_flash() -> None:
    """Итог последней синхронизации: успех — всплывающим сообщением, ошибки остаются на странице."""
    results = st.session_state.pop(_FLASH_KEY, None)
    if not results:
        return
    done = [f"**{name}:** {msg}" for name, ok, msg in results if ok]
    if done:
        st.toast("  \n".join(done), icon=":material/check_circle:", duration="long")
    for name, ok, msg in results:
        if not ok:
            st.error(f"**{name}:** {msg}", icon=":material/error:")


# --- Графики ------------------------------------------------------------------------------------------------

def style(fig: go.Figure, height: int = 320) -> go.Figure:
    ink = INK[mode()]
    fig.update_layout(
        height=height,
        margin=dict(l=8, r=8, t=8, b=8),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        bargap=0.35,
        bargroupgap=0.12,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0, title=None, font=dict(color=ink["text"])),
        hoverlabel=dict(namelength=-1, **HOVER[mode()]),
        separators=", ",  # 1 234 567,8 — как принято в русском
        font=dict(size=13, color=ink["text"], family='"Source Sans", sans-serif'),  # шрифт Streamlit
    )
    # automargin: иначе подписи осей обрезаются (без темы Streamlit Plotly сам поля не расширяет)
    fig.update_xaxes(showgrid=False, linecolor=ink["axis"], tickfont=dict(color=ink["muted"]), title=None,
                     automargin=True)
    fig.update_yaxes(gridcolor=ink["grid"], zeroline=True, zerolinecolor=ink["axis"],
                     tickfont=dict(color=ink["muted"]), title=None, separatethousands=True, automargin=True)
    fig.update_traces(selector=dict(type="bar"), marker_line_width=0)
    return fig


def hbar_layout(fig: go.Figure, height: int | None = None, n: int = 6, labeled: bool = True) -> go.Figure:
    """Горизонтальные столбцы: категории сверху вниз.

    labeled=True — у концов столбцов стоят подписи значений, они заменяют ось: ось значений скрыта,
    справа оставлено поле под подписи (иначе в узкой колонке они обрезаются).
    """
    style(fig, height=height or max(160, 34 * n + 40))
    fig.update_yaxes(autorange="reversed", showgrid=False, zeroline=False, ticklabelstandoff=8)
    if labeled:
        longest = max((len(str(t)) for tr in fig.data for t in (getattr(tr, "text", None) or [])), default=8)
        fig.update_xaxes(visible=False)
        fig.update_layout(margin=dict(r=min(180, 7.5 * longest + 18)))
    else:
        fig.update_xaxes(showgrid=True, gridcolor=INK[mode()]["grid"], zeroline=False, tickformat=",.0f")
    return fig


ANIMS = ("vbar", "hbar", "dbar", "line", "tree")


def show(fig: go.Figure, key: str | None = None, anim: str | None = None) -> None:
    """Показать график. anim — как он появляется (CSS в _CSS ловит ключ элемента):
    vbar — вертикальные столбцы растут от оси, hbar — горизонтальные, dbar — столбцы в обе стороны от нуля
    проявляются, line — линии и области раскрываются слева направо, tree — плитки проявляются по очереди."""
    if anim:
        assert anim in ANIMS and key, "анимация задаётся ключом графика"
        key = f"{anim}_{key}"
    # theme=None: оставляем свою палитру и сетку, а не тему Streamlit
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False}, theme=None, key=key)
