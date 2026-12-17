# Замеры «до и после»

Как мерить: `python tools/metrics.py` (таблица по модулям) и `python tools/metrics.py --functions <путь>`
(сложность каждой функции). Скрипт написан на стандартной библиотеке, чтобы не ставить пакеты:
цикломатическая сложность (CC) считается по McCabe так же, как `radon cc` (1 + каждое `if`, цикл, `except`,
`with`, условие в генераторе и каждая лишняя ветка `and`/`or`). «Строк кода» — без пустых строк и
комментариев. «Импортирует / импортируют его» — связи только между модулями проекта. «SQL-вызовов» —
сколько раз модуль сам вызывает `execute`.

Цифры CC совпадают с `radon cc` 6.0.1 (вложенные функции считаются отдельно, как в radon).
Индекс сопровождаемости (MI, 0–100, больше — лучше) берётся из `radon mi -s`; radon записан в
`requirements-dev.txt` и в приложение не входит.

## Как снять цифры на любом теге

```
git worktree add ../bp-before before        # копия кода на нужном теге
cd ../bp-before && python ../budget-patterns/tools/metrics.py budget/parsers
```

## Точка `before` (тег `before`, коммит a16736c)

### Общие цифры

| Метрика | `before` |
|---|---|
| Строк кода в `budget/` и `ui/` | 3940 |
| Функций | 173 |
| Средняя сложность функции | 4.84 |
| Функций со сложностью > 10 | 21 |
| Модулей, которые сами пишут SQL | 16 |
| Вызовов SQL в коде | 67 |
| Классов в `budget/` (без dataclass-ов данных) | 4 (`Binance` и три класса ошибок) |
| Тестов | 25: на Windows все зелёные; в облаке (Linux) 23 зелёных, `test_launcher…` требует Windows (`winreg`), `test_backup…` пропущен без 7-Zip |

### Самые сложные функции

| Функция | CC | Строк | Чем плоха |
|---|---|---|---|
| `categorize.classify` | 24 | 35 | пять разных проверок подряд в одной функции; новая проверка — правка этой функции |
| `sync.sync_skins` | 21 | 77 | два способа оценки скинов (CSFloat и Steam) и переключение между ними в одной функции |
| `importer.import_pdf` | 17 | 70 | проверка дубля файла, разбор, счета, остатки, операции и переводы в одной функции |
| `connectors.steam.fetch_inventory` | 17 | 51 | постраничная загрузка и группировка в одной функции |
| `ai.run_turn` | 17 | 41 | |
| `parsers.kaspi.parse` | 15 | 47 | шаги «период → счёт → операции» повторяются во всех парсерах |
| `parsers.halyk.parse` | 16 | 55 | то же |
| `analytics.net_worth` | 16 | 39 | |
| `parsers.freedom.parse` | 13 | 41 | то же |
| `parsers.detect` | 12 | 14 | цепочка `if` по банкам; новый банк — правка этой функции |

### Индекс сопровождаемости (radon mi) модулей, которые будем менять

| Модуль | MI |
|---|---|
| `budget/parsers/kaspi.py` | 47.35 |
| `budget/parsers/base.py` | 58.71 |
| `budget/parsers/__init__.py` | 63.45 |
| `budget/parsers/halyk.py` | 50.57 |
| `budget/parsers/freedom.py` | 60.79 |
| `budget/parsers/kaspi_deposit.py` | 56.44 |
| `budget/connectors/csfloat.py` | 61.43 |
| `budget/connectors/binance.py` | 42.88 |
| `budget/connectors/quotes.py` | 74.66 |
| `budget/connectors/steam.py` | 52.08 |
| `budget/connectors/fx_nbk.py` | 53.76 |
| `budget/categorize.py` | 60.06 |
| `budget/sync.py` | 41.43 |
| `budget/importer.py` | 48.32 |
| `budget/db.py` | 52.03 |
| `budget/ai.py` | 40.87 |
| `budget/analytics.py` | 34.72 |

### По модулям

| Модуль | Строк кода | Классов | Функций | Самая длинная функция | CC средн. | CC макс. | Импортирует | Импортируют его | SQL-вызовов |
|---|---|---|---|---|---|---|---|---|---|
| budget | 1 | 0 | 0 |  (0) | 0.0 | 0 | 0 | 11 | 0 |
| budget.ai | 308 | 4 | 15 | categorize_with_claude (56) | 5.8 | 17 | 5 | 4 | 1 |
| budget.analytics | 161 | 0 | 11 | net_worth (39) | 4.9 | 16 | 2 | 5 | 6 |
| budget.backup | 162 | 1 | 11 | main (27) | 4.3 | 7 | 3 | 0 | 1 |
| budget.categorize | 111 | 0 | 4 | classify (35) | 7.5 | 24 | 1 | 7 | 5 |
| budget.chats | 75 | 0 | 7 | save (23) | 2.9 | 7 | 2 | 1 | 6 |
| budget.connectors | 2 | 0 | 0 |  (0) | 0.0 | 0 | 0 | 6 | 0 |
| budget.connectors.binance | 111 | 2 | 8 | balances (21) | 5.6 | 11 | 1 | 2 | 0 |
| budget.connectors.csfloat | 62 | 1 | 3 | lowest_price_usd (23) | 9.0 | 15 | 1 | 2 | 0 |
| budget.connectors.fx_nbk | 53 | 0 | 4 | rate (17) | 5.0 | 9 | 1 | 2 | 3 |
| budget.connectors.quotes | 23 | 0 | 1 | last_prices (22) | 8.0 | 8 | 0 | 1 | 0 |
| budget.connectors.steam | 58 | 1 | 1 | fetch_inventory (51) | 17.0 | 17 | 1 | 1 | 0 |
| budget.db | 176 | 0 | 6 | connect (9) | 1.8 | 3 | 0 | 9 | 7 |
| budget.importer | 92 | 1 | 2 | import_pdf (70) | 9.5 | 17 | 4 | 1 | 7 |
| budget.money | 30 | 0 | 6 | parse_date (5) | 1.3 | 2 | 0 | 6 | 0 |
| budget.parsers | 35 | 0 | 3 | detect (14) | 7.3 | 12 | 5 | 3 | 0 |
| budget.parsers.base | 57 | 5 | 2 | reconcile (21) | 6.0 | 10 | 0 | 5 | 0 |
| budget.parsers.freedom | 52 | 0 | 2 | parse (41) | 7.5 | 13 | 3 | 1 | 0 |
| budget.parsers.halyk | 84 | 0 | 5 | parse (55) | 6.2 | 16 | 3 | 1 | 0 |
| budget.parsers.kaspi | 89 | 0 | 5 | parse (47) | 7.0 | 15 | 3 | 1 | 0 |
| budget.parsers.kaspi_deposit | 42 | 0 | 4 | parse (32) | 4.2 | 9 | 3 | 1 | 0 |
| budget.secrets | 25 | 0 | 4 | get (5) | 1.8 | 3 | 0 | 7 | 0 |
| budget.securities | 168 | 4 | 9 | import_html (53) | 5.3 | 15 | 1 | 1 | 11 |
| budget.sync | 181 | 0 | 8 | sync_skins (77) | 7.5 | 21 | 10 | 2 | 5 |
| budget.transfers | 45 | 0 | 1 | match_internal_transfers (38) | 9.0 | 9 | 0 | 1 | 3 |
| ui | 0 | 0 | 0 |  (0) | 0.0 | 0 | 0 | 0 | 0 |
| ui.ai_chat | 207 | 0 | 9 | on_text (14) | 3.1 | 6 | 6 | 0 | 1 |
| ui.assets | 256 | 0 | 4 | ranked_bars (9) | 3.0 | 4 | 5 | 0 | 5 |
| ui.common | 640 | 0 | 33 | run_sync (26) | 3.5 | 11 | 3 | 6 | 0 |
| ui.home | 255 | 0 | 4 | capital_tree (27) | 5.0 | 13 | 3 | 0 | 4 |
| ui.imports | 145 | 0 | 1 | show_securities_result (25) | 12.0 | 12 | 8 | 0 | 1 |
| ui.settings | 96 | 0 | 0 |  (0) | 0.0 | 0 | 8 | 0 | 0 |
| ui.transactions | 138 | 0 | 0 |  (0) | 0.0 | 0 | 5 | 0 | 1 |

Итого: 3940 строк кода, 173 функций, средняя сложность 4.84, функций со сложностью > 10: 21, модулей с SQL: 16, SQL-вызовов: 67

### Сколько мест правится, чтобы добавить новое (открытость/закрытость)

| Что добавляем | Файлов | Мест в существующем коде |
|---|---|---|
| Новый банк | 2 (новый модуль + `parsers/__init__.py`) | 3: импорт, ветка в `detect()`, запись в `PARSERS` (+ `BANK_NAMES`, если новый банк) |
| Новый источник активов | 2 (новый модуль + `sync.py`) | 2: новая функция `sync_*` и запись в `STEPS` (+ особый случай в `run_all`, если шагу нужен ход выполнения) |
| Новый способ оценки скинов | 1 (`sync.py`) | правка `sync_skins()` (CC 21) |
| Новый вид проверки в категоризации | 1 (`categorize.py`) | правка `classify()` (CC 24) |

## Шаг 1. Парсеры (тег `step-1-parsers`)

| Метрика | До | После |
|---|---|---|
| Строк кода в `budget/parsers` | 359 | 401 |
| Функций / классов в `budget/parsers` | 21 / 5 | 38 / 10 |
| Средняя сложность функции | 6.29 | 3.50 |
| Функций со сложностью > 10 | 5 | 1 (`kaspi._from_text`, 14, не менялась) |
| Сложность `detect()` | 12 | 4 |
| Самая длинная функция | 55 (`halyk.parse`) | 25 (`kaspi._from_text`) |
| MI (radon) `parsers/__init__.py` | 63.45 | 75.82 |
| MI `parsers/freedom.py` | 60.79 | 68.69 |
| MI `parsers/halyk.py` | 50.57 | 51.39 |
| MI `parsers/kaspi.py` | 47.35 | 49.42 |
| MI `parsers/base.py` | 58.71 | 53.46 (в него переехала общая логика) |
| Мест в существующем коде, чтобы добавить банк | 3 | 1 (строка в `PARSERS`) |
| Тестов (всего) | 25 | 33; в облаке зелёные все, кроме Windows-only `test_launcher…` |

## Шаг 2. Источники активов (тег `step-2-sources`)

| Метрика | До (`sync.py`) | После (`sync`, `sources`, `skin_pricing`, `holdings`) |
|---|---|---|
| Строк кода | 181 | 269 (`sync.py` — 50) |
| Функций / классов | 8 / 0 | 17 / 12 |
| Средняя сложность функции | 7.50 | 3.88 |
| Макс. сложность | 21 (`sync_skins`) | 9 (`SkinsSource.fetch`) |
| Функций со сложностью > 10 | 2 | 0 |
| Самая длинная функция | 77 | 32 |
| `sync.py` импортирует модулей проекта | 10 | 4 |
| MI (radon) `sync.py` | 41.43 | 78.19 |
| Мест в существующем коде, чтобы добавить источник активов | 2 (+ особый случай в `run_all`) | 1 (строка в `STEPS`) |
| Мест, чтобы добавить способ оценки скинов | правка `sync_skins()` | 0 (новый класс `SkinValuation`) |
| Тестов (всего) | 33 | 37 |

## Шаг 3. Категоризация (тег `step-3-categorize`)

| Метрика | До | После |
|---|---|---|
| Строк кода в `categorize.py` | 111 | 189 |
| Функций / классов | 4 / 0 | 19 / 9 |
| Сложность `classify()` | 24 | 1 |
| Макс. сложность функции | 24 | 7 |
| Средняя сложность функции | 7.50 | 2.32 |
| MI (radon) `categorize.py` | 60.06 | 46.34 (штраф за объём модуля) |
| Мест в существующем коде, чтобы добавить вид проверки | правка `classify()` | 1 (строка в `default_chain()`) |
| Мёртвый код | проверка «плюс по покупке» | удалена (`simplify:`) |
| Тестов (всего) | 37 | 67 |
