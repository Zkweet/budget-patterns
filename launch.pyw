"""Ярлык «Мой капитал»: тихо поднимает сервер Streamlit и открывает приложение отдельным окном.

    .venv\\Scripts\\pythonw.exe launch.pyw              — запуск (так работает ярлык; консоли нет)
    .venv\\Scripts\\python.exe launch.pyw --install     — нарисовать значок и создать ярлык на рабочем столе
                                                       (то же делает shortcut.bat)

Если сервер уже работает, окно открывается сразу. Если нет — сервер запускается в фоне (лог: data\\server.log),
пока он стартует, видна небольшая заставка. Сервер остаётся работать после закрытия окна, поэтому повторное
открытие мгновенное; останавливается он вместе с выходом из Windows.
Окно — режим приложения (--app) браузера по умолчанию, если он на Chromium (Chrome, Edge, Яндекс, Brave),
иначе Edge; если не нашлось ни того ни другого — обычная вкладка.
"""
from __future__ import annotations

import base64
import ctypes
import os
import subprocess
import sys
import time
import urllib.request
import winreg
from pathlib import Path

ROOT = Path(__file__).resolve().parent
URL = "http://127.0.0.1:8501"
HEALTH = URL + "/_stcore/health"
LOG = ROOT / "data" / "server.log"
LOCK = ROOT / "data" / "launch.lock"
PYTHONW = ROOT / ".venv" / "Scripts" / "pythonw.exe"
ICON_ICO = ROOT / "ui" / "icon.ico"
ICON_PNG = ROOT / "ui" / "icon.png"
APP_NAME = "Мой капитал"
START_TIMEOUT = 90          # секунд на первый запуск сервера (холодный старт после перезагрузки дольше)
CHROMIUM = {"chrome.exe", "msedge.exe", "browser.exe", "brave.exe", "vivaldi.exe"}
EDGE = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe"

# Цвета значка — слот 1 палитры (ui/common.py), сверху светлее, снизу темнее
ICON_TOP, ICON_BOTTOM = (0x39, 0x87, 0xE5), (0x1C, 0x5C, 0xAB)


# --- сервер ---------------------------------------------------------------------------

def server_up(timeout: float = 0.5) -> bool:
    # без прокси: системный прокси Windows иначе может перехватить запрос к 127.0.0.1
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(HEALTH, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def start_server() -> None:
    LOG.parent.mkdir(exist_ok=True)
    mode = "wb" if LOG.exists() and LOG.stat().st_size > 1_000_000 else "ab"   # лог не растёт бесконечно
    log = open(LOG, mode)
    log.write(f"\n=== запуск {time.strftime('%d.%m.%Y %H:%M:%S')} ===\n".encode("utf-8"))
    log.flush()
    subprocess.Popen(
        [str(PYTHONW), "-X", "utf8", "-m", "streamlit", "run", "app.py", "--server.port", "8501"],
        cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, close_fds=True,
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
    )


def starting_elsewhere() -> bool:
    """Другой экземпляр ярлыка уже запускает сервер (двойной щелчок дважды) — второй сервер не нужен."""
    return LOCK.exists() and time.time() - LOCK.stat().st_mtime < START_TIMEOUT


# --- окно приложения ------------------------------------------------------------------

def default_browser() -> Path | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\Shell\Associations"
                                                      r"\UrlAssociations\http\UserChoice") as k:
            prog_id = winreg.QueryValueEx(k, "ProgId")[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog_id + r"\shell\open\command") as k:
            cmd = winreg.QueryValueEx(k, "")[0]
    except OSError:
        return None
    exe = cmd.split('"')[1] if cmd.startswith('"') else cmd.split(" ")[0]
    return Path(exe)


def app_command(exe: Path | None, url: str, size: tuple[int, int] | None = None) -> list[str] | None:
    """Команда «открыть как приложение» для браузера на Chromium; None — браузер так не умеет."""
    if exe is None or exe.name.lower() not in CHROMIUM or not exe.exists():
        return None
    cmd = [str(exe), f"--app={url}"]
    if size:
        cmd.append(f"--window-size={size[0]},{size[1]}")
    return cmd


def window_size() -> tuple[int, int]:
    """Размер окна в логических пикселях: до 1440×940, но не больше 90 % экрана."""
    u = ctypes.windll.user32
    return min(1440, int(u.GetSystemMetrics(0) * 0.9)), min(940, int(u.GetSystemMetrics(1) * 0.9))


def open_window(size: tuple[int, int]) -> None:
    cmd = app_command(default_browser(), URL, size) or app_command(EDGE, URL, size)
    if cmd:
        subprocess.Popen(cmd, close_fds=True)
    else:
        os.startfile(URL)


# --- заставка на время запуска ----------------------------------------------------------

def windows_dark() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def wait_for_server(deadline: float) -> bool:
    """Ждёт сервер, показывая заставку. True — сервер ответил."""
    try:
        import tkinter as tk
    except ImportError:
        while time.time() < deadline:
            if server_up():
                return True
            time.sleep(0.4)
        return False

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)   # чёткий текст на экранах с масштабом 125–200 %
    except Exception:
        pass
    dark = windows_dark()
    bg, fg, muted, track = (("#1b1b1a", "#f0efec", "#a9a7a0", "#2f2f2c") if dark
                            else ("#ffffff", "#1f1e1c", "#6b6a65", "#ecebe7"))
    root = tk.Tk()
    k = root.winfo_fpixels("1i") / 96
    w, h = int(360 * k), int(118 * k)
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.configure(bg=bg, highlightthickness=1, highlightbackground=track)
    root.geometry(f"{w}x{h}+{(root.winfo_screenwidth() - w) // 2}+{(root.winfo_screenheight() - h) // 2}")
    root.title(APP_NAME)

    pad = int(22 * k)
    if ICON_PNG.exists():
        img = tk.PhotoImage(file=str(ICON_PNG))
        img = img.subsample(max(1, img.width() // int(44 * k)))
        tk.Label(root, image=img, bg=bg).place(x=pad, y=pad)
        root._img = img                                     # держим ссылку, иначе картинку соберёт GC
    tx = pad + int(58 * k)
    tk.Label(root, text=APP_NAME, bg=bg, fg=fg, font=("Segoe UI Semibold", 13)).place(x=tx, y=pad - int(3 * k))
    status = tk.Label(root, text="Запускаю…", bg=bg, fg=muted, font=("Segoe UI", 10))
    status.place(x=tx, y=pad + int(25 * k))
    bar_w, bar_h = w - 2 * pad, max(3, int(4 * k))
    bar = tk.Canvas(root, width=bar_w, height=bar_h, bg=track, highlightthickness=0, bd=0)
    bar.place(x=pad, y=h - pad - bar_h)
    seg = bar.create_rectangle(0, 0, bar_w // 3, bar_h, fill="#2a78d6", width=0)

    ok = {"value": False}
    pos = {"x": -bar_w // 3}

    def animate():
        pos["x"] = pos["x"] + bar_w // 60 if pos["x"] < bar_w else -bar_w // 3
        bar.coords(seg, pos["x"], 0, pos["x"] + bar_w // 3, bar_h)
        root.after(16, animate)

    def poll():
        if server_up(0.3):
            ok["value"] = True
            status.config(text="Открываю окно…")
            root.after(250, root.destroy)
        elif time.time() > deadline:
            root.destroy()
        else:
            root.after(350, poll)

    animate()
    poll()
    root.mainloop()
    return ok["value"]


def message(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x10)  # MB_ICONERROR


def run() -> None:
    if not PYTHONW.exists():
        message("Не найдено окружение Python (.venv). Сначала запусти setup.bat в папке приложения.")
        return
    size = window_size()   # до включения DPI-режима заставки: нужны логические пиксели
    if not server_up():
        if not starting_elsewhere():
            LOCK.parent.mkdir(exist_ok=True)
            LOCK.touch()
            start_server()
        try:
            ready = wait_for_server(time.time() + START_TIMEOUT)
        finally:
            LOCK.unlink(missing_ok=True)
        if not ready:
            message(f"Сервер не запустился за {START_TIMEOUT} с. Подробности — в файле\n{LOG}")
            return
    open_window(size)


# --- установка: значок и ярлык ----------------------------------------------------------

def draw_icon(size: int):
    """Знак ₸ в скруглённом квадрате — та же геометрия, что в ui/logo.svg (сетка 32×32)."""
    from PIL import Image, ImageDraw

    n = size * 4                     # рисуем крупно и уменьшаем: края получаются гладкими
    u = n / 32
    grad = Image.new("RGBA", (1, n))
    for y in range(n):
        t = y / (n - 1)
        grad.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(ICON_TOP, ICON_BOTTOM)) + (255,))
    grad = grad.resize((n, n))
    mask = Image.new("L", (n, n), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, n - 1, n - 1], radius=8 * u, fill=255)
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    stroke = 3.4 if size <= 24 else 2.8   # на крошечных размерах линии толще, иначе расплываются
    for x0, y0, bw, bh in ((9, 7.5, 14, stroke), (9, 12.4, 14, stroke), (16 - stroke / 2, 12.4, stroke, 12.1)):
        d.rounded_rectangle([x0 * u, y0 * u, (x0 + bw) * u, (y0 + bh) * u], radius=stroke / 2 * u, fill="white")
    return img.resize((size, size), Image.LANCZOS)


def make_icons() -> None:
    sizes = [256, 128, 96, 64, 48, 40, 32, 24, 20, 16]
    frames = [draw_icon(s) for s in sizes]
    frames[0].save(ICON_ICO, format="ICO", sizes=[(s, s) for s in sizes], append_images=frames[1:])
    draw_icon(256).save(ICON_PNG)


def install() -> Path:
    make_icons()
    ps = f"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$desktop = [Environment]::GetFolderPath('Desktop')
$path = Join-Path $desktop '{APP_NAME}.lnk'
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
$s.TargetPath = '{PYTHONW}'
$s.Arguments = '"{ROOT / "launch.pyw"}"'
$s.WorkingDirectory = '{ROOT}'
$s.IconLocation = '{ICON_ICO},0'
$s.Description = '{APP_NAME}: банки, акции, крипта и скины'
$s.Save()
Write-Output $path
"""
    # -EncodedCommand (UTF-16): кириллица в названии ярлыка доходит до PowerShell без искажений
    out = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
         base64.b64encode(ps.encode("utf-16-le")).decode()],
        capture_output=True, check=True,
    )
    return Path(out.stdout.decode("utf-8", errors="replace").strip() or "?")


if __name__ == "__main__":
    if "--install" in sys.argv:
        print(f"Значок: {ICON_ICO}")
        print(f"Ярлык: {install()}")
    else:
        run()
