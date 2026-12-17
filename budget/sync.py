"""Синхронизация рыночных данных: курсы → крипта → скины → акции → снимок капитала.

Каждый шаг — объект-команда SyncStep (sources.py): run_all() выполняет очередь шагов, пишет итог каждого
в журнал sync_log и сообщает о ходе работы наблюдателям (SyncObserver). Кто показывает ход — страница
Streamlit, консоль или тест, — run_all не знает.

Запуск по расписанию:  .venv\\Scripts\\python.exe -m budget.sync
"""
from __future__ import annotations

import sqlite3
import sys
from typing import Iterable, NamedTuple

from . import analytics
from .db import log_sync, session
from .sources import SyncStep


class StepResult(NamedTuple):
    name: str
    ok: bool
    message: str


class SyncObserver:
    """Наблюдатель за синхронизацией. Методы по умолчанию ничего не делают:
    наблюдатель переопределяет только те события, которые ему нужны."""

    def step_started(self, name: str) -> None: ...

    def step_finished(self, result: StepResult) -> None: ...

    def progress(self, share: float, item: str) -> None:
        """Ход внутри шага (сейчас его сообщает только запасной путь оценки скинов)."""


def run_all(
    conn: sqlite3.Connection,
    steps: list[SyncStep],
    only: list[str] | None = None,
    observers: Iterable[SyncObserver] = (),
) -> list[StepResult]:
    """Шаги по порядку (или только названные в only); упавший шаг не останавливает остальные.
    Список шагов собирает services.default_steps."""
    observers = list(observers)

    def progress(share: float, item: str) -> None:
        for observer in observers:
            observer.progress(share, item)

    results = []
    for step in steps:
        if only and step.name not in only:
            continue
        for observer in observers:
            observer.step_started(step.name)
        result = _run_step(conn, step, progress)
        results.append(result)
        for observer in observers:
            observer.step_finished(result)
    analytics.record_networth_snapshot(conn)
    conn.commit()
    return results


def _run_step(conn: sqlite3.Connection, step: SyncStep, progress) -> StepResult:
    try:
        result = StepResult(step.name, True, step.run(conn, progress))
    except Exception as e:  # одна упавшая интеграция не должна ронять остальные
        result = StepResult(step.name, False, f"{type(e).__name__}: {e}")
    log_sync(conn, *result)
    conn.commit()
    return result


class ConsoleReport(SyncObserver):
    """Итог каждого шага — строкой в консоль (запуск по расписанию)."""

    def step_finished(self, result: StepResult) -> None:
        print(f"[{'OK' if result.ok else 'ОШИБКА'}] {result.name}: {result.message}")


def main() -> int:
    from .services import production  # композиционный корень для запуска по расписанию
    services = production()
    with session(services.db_path) as conn:
        results = run_all(conn, services.sync_steps(), observers=[ConsoleReport()])
    return 0 if all(result.ok for result in results) else 1


if __name__ == "__main__":
    sys.exit(main())
