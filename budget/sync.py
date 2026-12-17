"""Синхронизация рыночных данных: курсы → крипта → скины → акции → снимок капитала.

Запуск по расписанию:  .venv\\Scripts\\python.exe -m budget.sync
"""
from __future__ import annotations

import sqlite3
import sys
from typing import Callable

from . import analytics
from .db import log_sync, session
from .sources import SyncStep


def run_all(
    conn: sqlite3.Connection,
    steps: list[SyncStep],
    only: list[str] | None = None,
    on_step: Callable[[str, bool | None, str], None] | None = None,
    on_progress: Callable[[float, str], None] | None = None,
) -> list[tuple[str, bool, str]]:
    """Шаги по порядку (или только названные в only). Список шагов собирает services.default_steps.

    on_step(шаг, ok, сообщение) вызывается дважды на шаг: перед началом (ok=None) и с итогом (True/False) —
    по нему интерфейс показывает ход синхронизации. on_progress(доля, предмет) передаётся каждому шагу
    (сейчас его вызывает только запасной путь оценки скинов).
    """
    results = []
    for step in steps:
        name = step.name
        if only and name not in only:
            continue
        if on_step:
            on_step(name, None, "")
        try:
            msg = step.run(conn, on_progress)
            ok = True
        except Exception as e:  # одна упавшая интеграция не должна ронять остальные
            msg, ok = f"{type(e).__name__}: {e}", False
        log_sync(conn, name, ok, msg)
        conn.commit()
        results.append((name, ok, msg))
        if on_step:
            on_step(name, ok, msg)
    analytics.record_networth_snapshot(conn)
    conn.commit()
    return results


def main() -> int:
    from .services import production  # композиционный корень для запуска по расписанию
    services = production()
    with session(services.db_path) as conn:
        results = run_all(conn, services.sync_steps())
    for name, ok, msg in results:
        print(f"[{'OK' if ok else 'ОШИБКА'}] {name}: {msg}")
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
