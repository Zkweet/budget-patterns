"""Прогон каждой страницы через streamlit AppTest на синтетической базе (ключей нет, сети нет).
Проверяет, что страницы открываются без ошибок, а сохранение таблиц на «Активах» не меняет данные.
Запуск из корня репозитория: python tools/smoke_pages.py [ui/home.py ...]"""
import os, sys, tempfile
from pathlib import Path
db_path = Path(tempfile.mkdtemp()) / "smoke.db"
os.environ["BUDGET_DB"] = str(db_path)
sys.path.insert(0, ".")
import keyring
from keyring.backend import KeyringBackend
class Empty(KeyringBackend):
    priority = 1
    def get_password(self, s, u): return None
    def set_password(self, s, u, p): pass
    def delete_password(self, s, u): pass
keyring.set_keyring(Empty())
from budget import db
from tests import import_flow
import_flow.run()  # подменяет разбор PDF синтетическими выписками; сам сценарий идёт во временной базе
from budget import importer
conn = db.connect(db_path)
for name in (b"halyk", b"kaspi"):
    importer.import_pdf(conn, name, name.decode() + ".pdf")
conn.execute("INSERT INTO stock_positions(ticker, name, market, currency, quantity) VALUES ('KCEL', 'Kcell', 'KZ', 'KZT', 3)")
conn.execute("INSERT INTO manual_assets(name, asset_class, currency, amount, updated_at) VALUES ('Наличные', 'bank', 'KZT', 1000, '2026-10-01')")
conn.commit()
from streamlit.testing.v1 import AppTest
pages = sys.argv[1:] or ["ui/home.py", "ui/imports.py", "ui/transactions.py", "ui/assets.py", "ui/ai_chat.py", "ui/settings.py"]
for page in pages:
    at = AppTest.from_file(str(Path(page).resolve()), default_timeout=60).run()
    errs = [e.value for e in at.exception]
    print(page, "OK" if not errs else f"ERR {errs[0][:300]}")

# Сохранение таблиц на странице «Активы» не должно менять данные
def dump():
    c = db.connect(db_path)
    out = ([tuple(r) for r in c.execute("SELECT ticker, name, market, currency, quantity, avg_price, manual_price, price_date, isin FROM stock_positions")],
           [tuple(r) for r in c.execute("SELECT name, asset_class, currency, amount, updated_at FROM manual_assets")])
    c.close(); return out
before = dump()
at = AppTest.from_file(str(Path("ui/assets.py").resolve()), default_timeout=60).run()
[b for b in at.button if b.label == "Сохранить позиции"][0].click().run()
print("save positions", "OK" if not at.exception else at.exception[0].value[:300])
groups = at.get("button_group")
print("button groups:", len(groups))
if groups:
    groups[0].set_value("Другие активы").run()
    btn = [b for b in at.button if b.label == "Сохранить"]
    print("other assets buttons:", len(btn))
    if btn:
        btn[0].click().run()
        print("save manual", "OK" if not at.exception else at.exception[0].value[:300])
after = dump()
print("same data after save:", before == after, after)

# «Проверить подключения → Anthropic» без ключа: предупреждение, без сетевого запроса
at = AppTest.from_file(str(Path("ui/settings.py").resolve()), default_timeout=60).run()
[b for b in at.button if b.label == "Anthropic"][0].click().run()
print("settings check without key:", "OK" if not at.exception else "ERR", [w.value for w in at.warning])
