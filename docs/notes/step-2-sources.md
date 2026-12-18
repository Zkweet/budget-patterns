# Шаг 2. Источники активов

- **Паттерны:** Adapter (структурный), Strategy (поведенческий)
- **Тег:** `step-2-sources`
- **Коммиты:** `9777256` тесты без сети, `0e3e7e0` Adapter, `340c62e` Strategy
- **Показать:** `git diff step-1-parsers..step-2-sources -- budget`

## Проблема

- `sync.py` импортировал 10 модулей и сам переводил ответы всех коннекторов в строки таблицы `holdings`.
- У коннекторов разные интерфейсы: класс `Binance`, функции CSFloat и Steam, котировки yfinance.
- `sync_skins()` — 77 строк, сложность 21: два способа оценки скинов и переключение между ними.
- В `run_all()` был особый случай для скинов: `fn is sync_skins`.

Нарушены SRP (модуль получает, пересчитывает и сохраняет данные), OCP (новый источник меняет `sync.py`) и DIP (синхронизация зависит от конкретных коннекторов).

## Решение

**Adapter.** У всех шагов один интерфейс: `SyncStep.run(conn, progress)`. Класс `AssetSource` задаёт общий порядок: получить позиции, сохранить снимок, вернуть итог. Адаптер переводит ответ коннектора в список `Holding`.

| Адаптер | Что адаптирует |
|---|---|
| `BinanceSource` | балансы и цены Binance |
| `StocksSource` | котировки yfinance и цены, введённые вручную |
| `SkinsSource` | способы оценки скинов |
| `FxRatesStep` | курсы Нацбанка: шаг синхронизации, но не источник активов |

Сами коннекторы не менялись. Если ключа нет, шаг сообщает об этом исключением `Skipped`.

**Strategy.** Интерфейс `SkinValuation` и два способа оценки в `budget/skin_pricing.py`:

- `CSFloatInventoryValuation` — основной;
- `SteamListingsValuation` — запасной, с кешем цен на день.

`SkinsSource` получает оба способа в конструкторе. Если основной сообщил `ValuationUnavailable`, используется запасной.

## Диаграммы

До:

```mermaid
flowchart LR
    run_all -->|особый случай| sync_skins
    run_all --> sync_fx
    run_all --> sync_crypto
    run_all --> sync_stocks
    sync_crypto --> Binance
    sync_skins --> csfloat
    sync_skins --> steam
    sync_stocks --> quotes
    sync_stocks --> analytics
    sync_crypto --> save["_save_holdings"]
    sync_skins --> save
    sync_stocks --> save
```

После:

```mermaid
classDiagram
    class SyncStep {
        <<abstract>>
        run(conn, progress) str
    }
    class AssetSource {
        <<abstract>>
        run(conn, progress) str
        fetch(conn, progress)*
    }
    class SkinValuation {
        <<abstract>>
        value(conn, api_key, usd, progress)
    }
    run_all ..> SyncStep
    SyncStep <|-- FxRatesStep
    SyncStep <|-- AssetSource
    AssetSource <|-- BinanceSource
    AssetSource <|-- SkinsSource
    AssetSource <|-- StocksSource
    BinanceSource ..> Binance : адаптирует
    StocksSource ..> quotes : адаптирует
    SkinsSource o-- SkinValuation : основная и запасная
    SkinValuation <|-- CSFloatInventoryValuation
    SkinValuation <|-- SteamListingsValuation
```

## Альтернативы

- **Переписать коннекторы под общий интерфейс.** Тогда запросы к API смешались бы с пересчётом в тенге и записью в базу. Адаптер держит их отдельно.
- **Наследование для скинов.** Переключение на запасной способ пришлось бы делать флагом или отдельным источником. Стратегии проще заменить, в том числе в тестах.
- **Chain of Responsibility для оценки.** Для двух вариантов это лишний слой.

## Что упрощено

- `sync.py`: 181 → 50 строк, остались порядок шагов и их запуск.
- Магические числа стали константами, получение цены с кешем — отдельным методом.

## Цифры

| Метрика | До | После |
|---|---|---|
| Макс. сложность функции | 21 | 9 |
| Средняя сложность функции | 7.50 | 3.88 |
| Самая длинная функция, строк | 77 | 32 |
| Строк кода | 181 | 269 в четырёх модулях |
| Модулей проекта, которые импортирует `sync.py` | 10 | 4 |
| Тестов синхронизации | 1 | 5 |

Новый источник теперь — класс и строка в списке шагов, новый способ оценки — только класс. Все цифры шага — в [замерах](../metrics.md).

## Вопросы на защите

**Где здесь адаптер, если коннекторы — свой код?** Коннекторы повторяют форму внешних API. Адаптер переводит её в интерфейс, который ждёт синхронизация. Меняется API — правим коннектор, меняется хранение — правим адаптер.

**Чем Strategy отличается от Template Method?** Template Method — наследование: отличия заданы в подклассе. Strategy — композиция: способ передаётся объекту и выбирается во время работы.

**Зачем исключение `Skipped`?** Пропуск шага — не ошибка и не результат. С исключением решение, сохранять ли снимок, принимается в одном месте.

**Не слишком ли много классов?** Строк стало больше на 88, зато сложность самой трудной функции упала с 21 до 9, а части проверяются отдельно.
