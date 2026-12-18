# Шаг 1. Парсеры выписок

- **Паттерны:** Template Method (поведенческий), фабрика с реестром (порождающий)
- **Тег:** `step-1-parsers`
- **Коммиты:** `eeb4d97` тест-снимок, `0bbb565` Template Method, `8ff3f5c` фабрика
- **Показать:** `git diff before..step-1-parsers -- budget/parsers`

## Проблема

- Четыре функции `parse()` повторяли одни шаги: найти период, счета и операции, собрать `ParsedStatement`. Отличались только регулярные выражения и разбор строки.
- `detect()` знала признаки всех банков: цепочка `if`, сложность 12.
- Новый банк требовал правки трёх мест.

Нарушены SRP (функция на 40–55 строк делает всё), OCP (новый банк меняет `detect()`) и DIP (`parse_pdf()` знает конкретные модули).

## Решение

**Template Method.** Класс `StatementParser` в `budget/parsers/base.py` задаёт порядок шагов в методе `parse()`:

```
parse(text, rows):
    период   = find_period(text)                      # общий шаг
    счета    = find_accounts(text, rows, период)      # свой у каждого банка
    операции = find_transactions(text, rows, счета)   # общий, вызывает parse_row() банка
    вернуть ParsedStatement(...)
```

Подкласс описывает только отличия банка. Часть шагов можно переопределить:

- Kaspi — `find_transactions()`: запасной разбор по тексту;
- Halyk — `keep_accounts()`: не создаёт пустые валютные счета;
- Freedom — `notes()`.

**Фабрика с реестром.** Каждый парсер сам говорит, узнаёт ли он шапку (`recognizes()`). `detect()` перебирает список `PARSERS` и возвращает подходящий объект. `parse_pdf()` не знает ни одного банка, а `BANK_NAMES` собирается из самих парсеров.

Это не классический Factory Method из GoF, где создающий метод переопределяют подклассы. Здесь параметризованная фабрика (Simple Factory): объект выбирается по входным данным.

## Диаграммы

До:

```mermaid
flowchart LR
    parse_pdf --> detect
    detect -->|цепочка if| name["имя парсера"]
    parse_pdf --> PARSERS["PARSERS: словарь функций"]
    PARSERS --> kaspi.parse
    PARSERS --> kaspi_deposit.parse
    PARSERS --> halyk.parse
    PARSERS --> freedom.parse
```

После:

```mermaid
classDiagram
    class StatementParser {
        <<abstract>>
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

## Альтернативы

- **Strategy.** У банка меняется сразу несколько связанных шагов. Проще держать их в одном подклассе, чем передавать набор функций.
- **Общие вспомогательные функции.** Убрали бы копипаст, но порядок шагов каждая функция задавала бы сама, а `detect()` по-прежнему знала бы все банки.
- **Автоматическая регистрация подклассов.** Порядок проверки зависел бы от порядка импортов, а он важен: Депозит проверяется раньше Kaspi Gold.

## Что упрощено

- `detect()`: девять условий заменены перебором реестра.
- Поиск периода, фильтр строк, текст ошибки и знак суммы теперь общие.
- Самая длинная функция парсеров: 55 → 25 строк.

## Цифры

| Метрика | До | После |
|---|---|---|
| Сложность `detect()` | 12 | 4 |
| Макс. сложность функции | 16 | 14 (`kaspi._from_text`, не менялась), без неё 8 |
| Средняя сложность функции | 6.29 | 3.50 |
| Строк кода | 359 | 401 |
| Мест для правки при добавлении банка | 3 | 1 |
| Тестов парсеров | 9 | 17 |

Строк стало больше из-за явного интерфейса, зато функции проще. Все цифры шага — в [замерах](../metrics.md).

## Вопросы на защите

**Почему Template Method, а не Strategy?** Порядок шагов общий, а отличаются сразу несколько связанных шагов. Strategy подходит, когда меняется один независимый шаг, как оценка скинов в шаге 2.

**Это Factory Method?** Не в строгом смысле GoF. Это параметризованная фабрика с реестром, но задача та же: скрыть конкретные классы от вызывающего кода.

**Как доказать, что поведение не изменилось?** Результаты шести случаев сняты до рефакторинга в `tests/data/parsers_before.json`. Тест сравнивает все поля.

**Что, если шапку узнают два парсера?** Победит первый в списке `PARSERS`. Поэтому порядок в нём явный.
