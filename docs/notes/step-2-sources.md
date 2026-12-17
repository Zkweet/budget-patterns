# Шаг 2. Источники активов: Adapter + Strategy

Коммиты: `dbd8d11` (тесты без сети), `8c692c2` (Adapter), `60c4930` (Strategy). Тег: `step-2-sources`.
Показать на защите: `git diff step-1-parsers..step-2-sources -- budget`.

## Проблема

- `budget/sync.py` (181 строка) знал все коннекторы сразу: импортировал 10 модулей проекта и сам переводил
  ответы каждого в строки таблицы `holdings`. У коннекторов разные интерфейсы: класс `Binance` с балансами по
  кошелькам и ценами отдельно, функции `csfloat.my_inventory()` и `steam.fetch_inventory()`, котировки yfinance.
- `sync_skins()` — 77 строк, сложность 21: в одной функции два разных способа оценки скинов (инвентарь CSFloat
  с оценкой и запасной путь «Steam + цены листингов CSFloat») и переключение между ними.
- `run_all()` содержал особый случай `fn is sync_skins`, чтобы передать ход выполнения только скинам.
- Нарушения: **SRP** (sync.py и получает данные, и пересчитывает, и пишет в базу), **OCP** (новый источник или
  способ оценки — правка sync.py), **DIP** (порядок синхронизации зависит от конкретных коннекторов).

## Решение

**Adapter (структурный).** Общий интерфейс шага `SyncStep.run(conn, progress) -> str` (`budget/sources.py`).
Источник активов `AssetSource` — шаг с общим порядком «получить позиции → сохранить снимок → вернуть итог»;
подкласс реализует только `fetch()`, который переводит ответ своего коннектора в список `Holding`:

| Адаптер | Что адаптирует | Во что |
|---|---|---|
| `BinanceSource` | `Binance.balances()` (актив → кошелёк → количество) + `prices_usd()` | `list[Holding]` в тенге |
| `StocksSource` | `quotes.last_prices()` (yfinance) + ручные цены из `stock_positions` | `list[Holding]` |
| `SkinsSource` | стратегии оценки скинов (ниже) | `list[Holding]` |
| `FxRatesStep` | `fx_nbk.update()` | `SyncStep` (не активы, но тот же интерфейс шага) |

Коннекторы (`budget/connectors/*`) не менялись: адаптер оборачивает их, а не переписывает. Позиция `Holding` и
сохранение снимка вынесены в `budget/holdings.py`. «Пропущено: нет ключа» — исключение `Skipped`, а не особая
ветка в каждой функции. `sync.py` теперь — 50 строк: список `STEPS` и `run_all()`, который знает только `SyncStep`.

**Strategy (поведенческий).** Интерфейс `SkinValuation.value(conn, api_key, usd, progress)` и две стратегии
в `budget/skin_pricing.py`: `CSFloatInventoryValuation` (основная) и `SteamListingsValuation` (запасная, с
кешем цен на день). `SkinsSource` получает обе стратегии в конструкторе и только выбирает: основная сообщила
`ValuationUnavailable` — пробуем запасную. Магические числа стали константами (`LISTING_REQUEST_PAUSE = 1.2`,
`UNSELLABLE_TYPES`), получение цены с кешем — отдельный метод `_price()`.

## Диаграммы

До:

```mermaid
flowchart LR
    run_all -->|"fn is sync_skins ?"| sync_skins
    run_all --> sync_fx & sync_crypto & sync_stocks
    sync_crypto --> Binance
    sync_skins --> csfloat & steam
    sync_stocks --> quotes & analytics
    sync_crypto & sync_skins & sync_stocks --> _save_holdings
```

После:

```mermaid
classDiagram
    class SyncStep {
        <<abstract>>
        name
        run(conn, progress) str
    }
    class AssetSource {
        <<abstract>>
        asset_class
        run(conn, progress) str
        fetch(conn, progress)* list~Holding~, str
    }
    SyncStep <|-- FxRatesStep
    SyncStep <|-- AssetSource
    AssetSource <|-- BinanceSource
    AssetSource <|-- SkinsSource
    AssetSource <|-- StocksSource
    BinanceSource ..> Binance : адаптирует
    StocksSource ..> quotes : адаптирует
    class SkinValuation {
        <<abstract>>
        label
        value(conn, api_key, usd, progress)
    }
    SkinsSource o-- SkinValuation : primary, fallback
    SkinValuation <|-- CSFloatInventoryValuation
    SkinValuation <|-- SteamListingsValuation
    run_all ..> SyncStep
```

## Альтернативы и почему не они

- **Переписать коннекторы под общий интерфейс** вместо адаптеров. Коннекторы отражают внешние API (Binance,
  CSFloat, Steam) и их тестируют отдельно; если смешать с ними пересчёт в тенге и запись в базу, при смене
  формата ответа API пришлось бы править и бизнес-логику. Адаптер держит эти две причины изменений раздельно.
- **Наследование вместо Strategy для скинов** (`CSFloatSkinsSource`, `SteamSkinsSource`). Тогда запасной путь
  пришлось бы делать отдельным источником или флагом, а переключение «основная → запасная» осталось бы
  размазано. Со стратегиями источник один, а способы оценки меняются и подменяются в тестах без сети.
- **Chain of Responsibility для оценки** (основная → запасная → …). Для двух вариантов это лишний слой; если
  появится третий способ, `SkinsSource` можно перевести на список стратегий за пару строк.

## Цифры

| Метрика | До (`sync.py`) | После (`sync` + `sources` + `skin_pricing` + `holdings`) |
|---|---|---|
| Строк кода | 181 (один модуль) | 269 (четыре модуля; `sync.py` — 50) |
| Макс. сложность функции | 21 (`sync_skins`) | 9 (`SkinsSource.fetch`) |
| Средняя сложность | 7.50 | 3.88 |
| Функций со сложностью > 10 | 2 | 0 |
| Самая длинная функция | 77 строк | 32 (`run_all`, почти не менялась) |
| `sync.py` импортирует модулей проекта | 10 | 4 |
| MI (radon) `sync.py` | 41.43 | 78.19 |
| Чтобы добавить источник активов | новая функция в `sync.py` + `STEPS` (+ особый случай в `run_all`, если нужен ход) | новый класс `AssetSource` + строка в `STEPS` |
| Чтобы добавить способ оценки скинов | правка `sync_skins()` | новый класс `SkinValuation` |
| Тесты синхронизации | 1 (только порядок и колбэки) | 5 (+ все три источника без сети, запасной путь, подмена стратегий) |

## Вопросы на защите

1. **Где здесь адаптер, если коннекторы — ваш же код?** Коннекторы повторяют форму внешних API (Binance,
   CSFloat, Steam, Yahoo). Адаптер переводит эту форму в один интерфейс, который ждёт синхронизация. Если API
   поменяется, правится коннектор; если поменяется то, что хранится в базе, — адаптер.
2. **Чем Strategy здесь отличается от Template Method на шаге 1?** Template Method — наследование: порядок шагов
   в базовом классе, отличия в подклассе, выбор при написании кода. Strategy — композиция: алгоритм передаётся
   объекту и выбирается во время работы (основная не сработала — запасная).
3. **Зачем исключение `Skipped`, а не возврат строки?** Пропуск шага — не ошибка, но и не результат: так в
   базовом `AssetSource.run()` одна точка, где решается «сохранять снимок или нет».
4. **Не слишком ли много классов?** Строк кода стало больше на 88, но самая сложная функция упала с 21 до 9,
   и каждую часть можно прочитать и проверить отдельно (5 тестов без сети вместо одного).
