# Шаг 1. Парсеры выписок: Template Method + фабрика с реестром

Коммиты: `2c8909e` (тест-снимок), `58c9839` (Template Method), `2d1ffec` (фабрика). Тег: `step-1-parsers`.
Показать на защите: `git diff before..step-1-parsers -- budget/parsers`.

## Проблема

- Четыре функции `parse(text, rows)` (Kaspi, Kaspi Депозит, Halyk, Freedom) повторяли одни и те же шаги:
  найти период → найти счета → пройти строки таблицы, начинающиеся с даты → собрать `ParsedStatement`.
  Отличались только регулярные выражения и разбор строки. Копипаст: поиск периода с одинаковой ошибкой,
  фильтр строк по дате, `_signed()` в двух модулях.
- `detect()` знал признаки всех банков (цепочка `if`, сложность 12). Словари `PARSERS` и `BANK_NAMES` жили
  отдельно. Чтобы добавить банк, нужно было править три места в чужом коде.
- Нарушения: **SRP** (функция `parse` на 40–55 строк делает всё сразу), **OCP** (новый банк — правка `detect()`),
  **DIP** (`parse_pdf()` знает конкретные модули банков).

## Решение

**Template Method (поведенческий).** Абстрактный класс `StatementParser` (`budget/parsers/base.py`).
Метод `parse()` — шаблонный: порядок шагов зафиксирован в одном месте и не переопределяется.

```
parse(text, rows):
    period_from, period_to = find_period(text)            # общий шаг, regex берётся из period_pattern
    accounts = find_accounts(text, rows, period)          # абстрактный: у каждого банка свой
    transactions = find_transactions(text, rows, accounts) # общий: operation_rows() + parse_row()
    return ParsedStatement(..., keep_accounts(...), notes())  # «крючки» (hooks) с поведением по умолчанию
```

Подкласс задаёт только отличия: `date_pattern`, `period_pattern`, `min_cells`, `find_accounts()`,
`parse_row()`. Крючки: Kaspi переопределяет `find_transactions()` (запасной разбор по тексту), Halyk —
`keep_accounts()` (не создаёт пустые валютные счета), Freedom — `notes()`.

**Фабрика с реестром (порождающий).** Каждый парсер сам отвечает, узнаёт ли он шапку (`recognizes()`,
по умолчанию — по кортежу `markers`). `detect(text)` перебирает реестр `PARSERS` и **возвращает объект-парсер**.
`parse_pdf()` вызывает `detect(text).parse(text, rows)` и не знает ни одного банка. `BANK_NAMES` для интерфейса
собирается из самих парсеров.

Честно о названии: в классическом Factory Method (GoF) создающий метод переопределяют подклассы «создателя».
Здесь — параметризованная фабрика (Simple Factory) с реестром: решение «какой объект вернуть» принимается по
входным данным. Это ближе к тому, как фабрики выглядят в реальных Python-проектах; на защите стоит назвать её
именно так. Полноценные порождающие паттерны курса — на шаге 5 (Singleton и внедрение зависимостей).

## Диаграммы

До:

```mermaid
flowchart LR
    parse_pdf --> detect
    detect -->|"if ... 'Kaspi Gold' ..."| s1["'kaspi'"]
    parse_pdf --> PARSERS["PARSERS: dict[str, function]"]
    PARSERS --> kp[kaspi.parse] & dp[kaspi_deposit.parse] & hp[halyk.parse] & fp[freedom.parse]
```

После:

```mermaid
classDiagram
    class StatementParser {
        <<abstract>>
        name, bank, bank_name, markers
        date_pattern, period_pattern, min_cells
        recognizes(head) bool
        parse(text, rows) ParsedStatement
        find_period(text)
        find_accounts(text, rows, from, to)*
        find_transactions(text, rows, accounts)
        parse_row(row, accounts)*
        keep_accounts(accounts, txs)
        notes()
    }
    StatementParser <|-- KaspiParser
    StatementParser <|-- KaspiDepositParser
    StatementParser <|-- HalykParser
    StatementParser <|-- FreedomParser
    class detect {
        PARSERS: list~StatementParser~
        detect(text) StatementParser
    }
    detect ..> StatementParser
```

## Альтернативы и почему не они

- **Strategy вместо Template Method.** Можно было передавать в общий парсер набор функций-стратегий
  (`find_accounts`, `parse_row`). Но шаги жёстко связаны (строка операции нуждается в счетах, Kaspi нужен
  запасной путь), и у каждого банка их меняется сразу несколько. Наследование с шаблонным методом держит
  все отличия банка в одном классе — его проще читать и объяснять.
- **Оставить функции и вынести общие помощники.** Убрало бы копипаст, но не сам порядок шагов: каждая функция
  по-прежнему сама решала бы, что за чем идёт, и `detect()` всё так же знал бы все банки.
- **Автоматическая регистрация подклассов** (`__init_subclass__`) вместо явного списка `PARSERS`. Тогда
  порядок проверки зависел бы от порядка импортов, а он важен (Депозит раньше Kaspi Gold). Явный список проще.

## Что упрощено

- `detect()`: 14 строк с девятью условиями → два цикла по реестру.
- Общие шаги в базовом классе: поиск периода, фильтр строк операций, текст ошибки, `signed_amount()`.
- Самые длинные функции парсеров: 41–55 строк → не больше 25 (`_from_text` у Kaspi).

## Цифры

| Метрика | До | После |
|---|---|---|
| Сложность `detect()` | 12 | 4 |
| Макс. сложность функции в парсерах банков | 16 (`halyk.parse`) | 14 (`kaspi._from_text`, не менялась), без неё 8 |
| Функций со сложностью > 10 в `budget/parsers` | 5 | 1 |
| Средняя сложность функции в `budget/parsers` | 6.29 | 3.50 |
| Самая длинная функция | 55 строк (`halyk.parse`) | 25 (`_from_text`) |
| Строк кода в `budget/parsers` | 359 | 401 (+42: базовый класс с пояснениями) |
| Мест в чужом коде, чтобы добавить банк | 3 (`detect`, `PARSERS`, `BANK_NAMES`) | 1 строка в реестре |
| Тесты парсеров | 9 | 17 (+6 снимков, +фабрика, +BANK_NAMES) |

Строк стало больше — это цена явного интерфейса. Сложность каждой функции и число мест для правки — меньше.

## Вопросы на защите

1. **Почему Template Method, а не Strategy?** Отличаются сразу несколько связанных шагов, и порядок шагов
   общий для всех банков. Шаблонный метод фиксирует порядок в базовом классе, а все отличия банка лежат в
   одном подклассе. Strategy подошла бы, если бы менялся один независимый шаг (см. шаг 2, оценка скинов).
2. **Это Factory Method?** Не в строгом смысле GoF: это параметризованная фабрика с реестром. Её задача та же —
   убрать из вызывающего кода знание о конкретных классах (`parse_pdf` знает только `StatementParser`).
3. **Как доказать, что поведение не изменилось?** До рефакторинга снят «снимок» результатов всех шести
   случаев (`tests/data/parsers_before.json`) — тест сравнивает все поля, не только суммы.
4. **Что будет, если два парсера узнают одну шапку?** Победит первый в списке `PARSERS`; поэтому порядок
   явный и прокомментирован (Депозит раньше Kaspi Gold).
