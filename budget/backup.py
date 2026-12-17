"""Зашифрованная резервная копия базы для хранения в git.

Архив — 7-Zip, AES-256, имена файлов тоже скрыты (-mhe=on). Открывается любым 7-Zip по паролю.
Пароль лежит в Диспетчере учётных данных Windows (keyring, сервис budget-app, ключ backup_password).

    python -m budget.backup set-password    задать пароль (вводится скрыто)
    python -m budget.backup create          сделать backup/budget.db.7z
    python -m budget.backup push            create + git commit + git push (backup.bat)
    python -m budget.backup restore         развернуть архив в data/budget.db (старая база сохраняется рядом)
"""
from __future__ import annotations

import argparse
import getpass
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from budget import db
from budget.secrets import KeyringStore

PASSWORD_KEY = "backup_password"
keys = KeyringStore()  # отдельный скрипт: здесь же его корень, тесты подставляют MemoryKeyStore
ARCHIVE = db.ROOT / "backup" / "budget.db.7z"
INNER_NAME = "budget.db"
MIN_PASSWORD = 12


class BackupError(RuntimeError):
    pass


def find_7z() -> str:
    for p in (
        shutil.which("7z"),
        r"C:\Program Files\7-Zip\7z.exe",
        r"C:\Program Files (x86)\7-Zip\7z.exe",
    ):
        if p and Path(p).exists():
            return p
    raise BackupError("Не найден 7-Zip (7z.exe). Установите его с 7-zip.org.")


def _password(password: str | None) -> str:
    pwd = password or keys.get(PASSWORD_KEY)
    if not pwd:
        raise BackupError("Пароль копии не задан: python -m budget.backup set-password")
    if '"' in pwd:  # 7z разбирает свою командную строку сам и не понимает экранированных кавычек
        raise BackupError('В пароле не должно быть символа ".')
    return pwd


def snapshot(src: Path, dst: Path) -> None:
    """Целостная копия SQLite через backup API: безопасно, даже если сервер сейчас пишет в базу."""
    if not Path(src).exists():
        raise BackupError(f"Нет базы: {src}")
    s = sqlite3.connect(f"file:{Path(src).as_posix()}?mode=ro", uri=True)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def _run_7z(args: list[str]) -> None:
    # Пароль передаётся аргументом -p: он виден только локальным процессам и только на время работы 7z.
    r = subprocess.run([find_7z(), "-sccUTF-8", *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip().splitlines()
        tail = next((m for m in reversed(msg) if m.strip()), "") if msg else ""
        if "Wrong password" in (r.stderr + r.stdout):
            raise BackupError("Неверный пароль архива.")
        raise BackupError(f"7-Zip завершился с ошибкой {r.returncode}: {tail}")


def create(src: Path | None = None, out: Path | None = None, password: str | None = None) -> Path:
    src = Path(src or db.DB_PATH)
    out = Path(out or ARCHIVE)
    pwd = _password(password)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / INNER_NAME
        snapshot(src, copy)
        new = Path(tmp) / "out.7z"
        _run_7z(["a", "-t7z", "-mx=9", "-mhe=on", f"-p{pwd}", "-y", str(new), str(copy)])
        shutil.move(str(new), str(out))  # архив пишется заново целиком, а не дополняется
    return out


def extract(archive: Path | None = None, dest_dir: Path | None = None,
            password: str | None = None) -> Path:
    archive = Path(archive or ARCHIVE)
    if not archive.exists():
        raise BackupError(f"Нет архива: {archive}")
    dest_dir = Path(dest_dir or tempfile.mkdtemp())
    _run_7z(["x", f"-p{_password(password)}", "-y", f"-o{dest_dir}", str(archive)])
    out = dest_dir / INNER_NAME
    con = sqlite3.connect(out)
    try:
        ok = con.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        con.close()
    if ok != "ok":
        raise BackupError(f"База в архиве повреждена: {ok}")
    return out


def restore(archive: Path | None = None, target: Path | None = None,
            password: str | None = None) -> Path | None:
    """Разворачивает архив в target. Прежняя база переименовывается в *.before-restore-<время>."""
    target = Path(target or db.DB_PATH)
    with tempfile.TemporaryDirectory() as tmp:
        restored = extract(archive, Path(tmp), password)
        old = None
        if target.exists():
            old = target.with_name(f"{target.name}.before-restore-{datetime.now():%Y%m%d-%H%M%S}")
            os.replace(target, old)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(restored), str(target))
    return old


def set_password() -> None:
    pwd = getpass.getpass("Пароль для архива базы (не показывается): ")
    if len(pwd) < MIN_PASSWORD:
        raise BackupError(f"Нужно не меньше {MIN_PASSWORD} символов.")
    if '"' in pwd:
        raise BackupError('В пароле не должно быть символа ".')
    if getpass.getpass("Ещё раз: ") != pwd:
        raise BackupError("Пароли не совпали.")
    keys.set(PASSWORD_KEY, pwd)
    print("Пароль сохранён в Диспетчере учётных данных Windows.")
    print("Запишите его ещё и в менеджер паролей: без него архив не открыть на другом компьютере.")


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=db.ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def push() -> str:
    """create + коммит архива + push. Коммит делается, только если архив изменился."""
    out = create()
    rel = out.relative_to(db.ROOT).as_posix()
    r = _git("add", "--", rel)
    if r.returncode != 0:
        raise BackupError(f"git add: {r.stderr.strip()}")
    if _git("diff", "--cached", "--quiet", "--", rel).returncode == 0:
        return "Архив не изменился, коммит не нужен."
    r = _git("commit", "-m", f"Резервная копия базы {datetime.now():%d.%m.%Y %H:%M}", "--", rel)
    if r.returncode != 0:
        raise BackupError(f"git commit: {(r.stderr or r.stdout).strip()}")
    r = _git("push")
    if r.returncode != 0:
        raise BackupError(f"Коммит сделан, но git push не прошёл: {r.stderr.strip()}")
    return "Архив закоммичен и отправлен на GitHub."


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m budget.backup")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("set-password")
    sub.add_parser("create")
    sub.add_parser("push")
    r = sub.add_parser("restore")
    r.add_argument("--archive", type=Path, default=None)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "set-password":
            set_password()
        elif a.cmd == "create":
            out = create()
            print(f"Готово: {out.relative_to(db.ROOT)} ({out.stat().st_size // 1024} КБ)")
        elif a.cmd == "push":
            print(push())
        else:
            old = restore(a.archive)
            print(f"База восстановлена: {db.DB_PATH}")
            if old:
                print(f"Прежняя база сохранена как {old.name}")
            print("Перезапустите сервер Streamlit, если он запущен.")
    except BackupError as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
