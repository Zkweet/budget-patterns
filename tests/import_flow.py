"""Сценарий импорта на синтетических выписках: два банка, повтор файла, битый файл, правило мерчанта, перекатегоризация.
Печатает JSON-снимок базы; запуск из корня репозитория: python tests/import_flow.py"""
import json, sys, tempfile
from datetime import date
from pathlib import Path
sys.path.insert(0, ".")
from budget import db, importer, categorize
from budget.parsers.base import ParsedAccount, ParsedTxn, ParsedStatement

FAKE_H = "KZ00000A0000000000001"
FAKE_K = "4400000000000002"

def halyk():
    a = ParsedAccount(FAKE_H, "KZT", "Halyk *0001", opening=100000, closing=55600)
    t = [ParsedTxn(FAKE_H, date(2026, 10, 8), -39400, "KZT", "Перевод", f"Перевод на карту, счёт {FAKE_H}", ""),
         ParsedTxn(FAKE_H, date(2026, 10, 9), -5000, "KZT", "Покупка", "GLOVO", "GLOVO"),
         ParsedTxn(FAKE_H, date(2026, 10, 9), -5000, "KZT", "Покупка", "GLOVO", "GLOVO"),
         ParsedTxn(FAKE_H, date(2026, 10, 10), 0, "KZT", "Покупка", "TEST", "UNKNOWN SHOP")]
    return ParsedStatement("halyk", date(2026, 10, 1), date(2026, 10, 31), [a], t)

def kaspi():
    a = ParsedAccount(FAKE_K, "KZT", "Kaspi Gold *0002", opening=0, closing=39400 - 1200)
    t = [ParsedTxn(FAKE_K, date(2026, 10, 9), 39400, "KZT", "Пополнение", "С карты другого банка", ""),
         ParsedTxn(FAKE_K, date(2026, 10, 12), -1200, "KZT", "Покупка", "COFFEE POINT", "COFFEE POINT"),
         ParsedTxn(FAKE_K, date(2026, 10, 13), -800, "KZT", "Покупка", "UNKNOWN SHOP", "UNKNOWN SHOP")]
    return ParsedStatement("kaspi", date(2026, 10, 1), date(2026, 10, 31), [a], t)

def dump(conn):
    q = lambda sql: [dict(r) for r in conn.execute(sql)]
    return {
        "accounts": q("SELECT id, bank, name, currency FROM accounts ORDER BY id"),
        "balances": q("SELECT * FROM balance_snapshots ORDER BY account_id"),
        "statements": q("SELECT id, bank, period_from, period_to, tx_new, tx_dup, check_status, check_note FROM statements ORDER BY id"),
        "transactions": q("SELECT id, account_id, date, amount, op_type, description, merchant, kind, category, "
                          "category_source, needs_review, transfer_group IS NOT NULL AS paired FROM transactions ORDER BY id"),
        "rules": q("SELECT * FROM merchant_rules ORDER BY merchant"),
    }

def result(r):
    return {"status": r.status, "bank": r.bank, "period": r.period, "new": r.new, "dup": r.duplicates,
            "matched": r.transfers_matched, "notes": r.notes, "checks": [c.status for c in r.checks]}

def run(patch=setattr):
    path = Path(tempfile.mkdtemp()) / "t.db"
    conn = db.connect(path)
    out = {}
    statements = {b"halyk": halyk, b"kaspi": kaspi, b"broken": None}
    def fake_parse(data):
        if statements[data] is None:
            raise ValueError("не выписка")
        return statements[data]()
    patch(importer, "parse_pdf", fake_parse)
    out["import"] = [result(importer.import_pdf(conn, b, b.decode() + ".pdf")) for b in (b"halyk", b"kaspi", b"halyk", b"broken")]
    out["after_import"] = dump(conn)
    out["applied"] = categorize.apply_rule_to_merchant(conn, "UNKNOWN SHOP", "expense", "Разное", "user")
    conn.execute("UPDATE transactions SET category = NULL, category_source = NULL WHERE merchant = 'COFFEE POINT'")
    conn.execute("INSERT INTO merchant_rules(merchant, category, kind, source) VALUES ('COFFEE POINT', 'Кафе', 'expense', 'ai')")
    out["reclassified"] = categorize.reclassify_uncategorized(conn)
    out["final"] = dump(conn)
    return out

if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=1, sort_keys=True))
