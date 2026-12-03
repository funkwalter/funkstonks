"""Hand-entered payments with a counter booking and with a repetition
(manual.add_manual_entry / manual_series): a voucher is one entry that
shows as income AND as expense and leaves the balance alone; both rows go
together when one is deleted. A repetition creates every due entry exactly
once - on the same day of the month, clamped to the month's end -, a deleted
entry does not come back, an ended repetition creates nothing more, and a
deleted category sends new entries to the review queue instead of dropping
half of the pair."""

import json
from datetime import date, timedelta

from _harness import check, finish
from _ui_common import post as _post
from _ui_common import setup


def _body(r):
    return r.get_data(as_text=True) if hasattr(r, "get_data") else str(r)


def test_manual_series():
    m, c, tmp = setup()
    c.post("/setup", data={"src_bank": "1", "theme": "auto", "income_pattern": "Firma AG", "income_category": "Gehalt"})

    def post(url, data, follow=True):
        return _body(_post(c, url, data, follow))

    def cid(name):
        con = m.db()
        r = con.execute("SELECT id FROM categories WHERE name=?", (name,)).fetchone()
        con.close()
        return r["id"]

    def rows(where="source='manual'"):
        con = m.db()
        out = [dict(r) for r in con.execute(f"SELECT * FROM transactions WHERE {where} ORDER BY booking_date, id")]
        con.close()
        return out

    def apply(today):
        con = m.db()
        n = m.apply_manual_series(con, today)
        con.commit()
        con.close()
        return n

    income, food, gifts = cid("Sonstige Einnahmen"), cid("Lebensmittel"), cid("Geschenke")
    voucher = {"kind": "income", "partner": "Essensgutschein", "category_id": income, "counter_category_id": food}

    print("\n1) One entry, two rows: income and its counter booking")
    html = c.get("/transactions?all=1").get_data(as_text=True)
    check(
        "form offers counter booking and repetition", 'name="counter_category_id"' in html and 'name="repeat"' in html
    )
    check("no list of repetitions yet", 'id="tx-series"' not in html)
    page = post("/tx/new", dict(voucher, date="2026-06-15", amount="220"))
    check("flash names the counter booking", "Zahlung mit Gegenbuchung erfasst" in page, page[:200])
    man = rows()
    check("two rows", len(man) == 2, len(man))
    check(
        "income +220 and expense -220 in the chosen categories",
        [(t["amount"], t["category_id"]) for t in man] == [(220.0, income), (-220.0, food)],
        [(t["amount"], t["category_id"]) for t in man],
    )
    pairs = [json.loads(t["extra"]).get(m.PAIR_KEY) for t in man]
    check("both carry the same pair id", pairs[0] and pairs[0] == pairs[1], pairs)
    check("the counter row says what it is", man[1]["note"] == "Gegenbuchung" and man[0]["note"] == "", man[1]["note"])
    tiles = c.get("/api/period?month=2026-06").get_json()["tiles"]
    check(
        "June: income 220, expenses 220",
        abs(tiles["inc"]["value"] - 220) < 0.005 and abs(tiles["exp"]["value"] - 220) < 0.005,
        (tiles["inc"]["value"], tiles["exp"]["value"]),
    )
    check("the balance stays: both rows add up to 0", sum(t["amount"] for t in man) == 0)
    page = post("/tx/new", dict(voucher, date="2026-06-16", amount="50", counter_category_id=income))
    check("same category on both sides refused, nothing written", "FEHLER" in page and len(rows()) == 2, page[:200])
    page = post("/tx/new", dict(voucher, date="2026-06-16", amount="50", counter_category_id=9999))
    check("unknown counter category refused", "FEHLER" in page and len(rows()) == 2, page[:200])

    print("\n2) Deleting one row deletes its counter booking")
    page = post(f"/tx/{man[1]['id']}/delete", {"back": "/transactions"})
    check("both gone, flash says so", len(rows()) == 0 and "und ihre Gegenbuchung gelöscht" in page, page[:200])
    post("/tx/new", {"date": "2026-06-20", "kind": "expense", "amount": "5", "partner": "Kiosk", "category_id": food})
    single = rows()
    page = post(f"/tx/{single[0]['id']}/delete", {"back": "/transactions"})
    check("a plain row is deleted alone", len(rows()) == 0 and "Zahlung gelöscht" in page)

    print("\n3) A repetition: every due entry once, day clamped to the month's end")
    con = m.db()
    sid = m.add_manual_series(con, "2026-01-31", 1, "Garage", "", -40.0, food)
    con.commit()
    con.close()
    check("nothing before it is applied", len(rows()) == 0)
    check("four entries up to the end of April", apply(date(2026, 4, 30)) == 4)
    days = [t["booking_date"] for t in rows()]
    check("31 Jan, 28 Feb, 31 Mar, 30 Apr", days == ["2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30"], days)
    check("the rows name the repetition", all(t["note"] == "wiederholt sich monatlich" for t in rows()))
    check("running again creates nothing", apply(date(2026, 4, 30)) == 0 and len(rows()) == 4)
    check("30 May: not due yet", apply(date(2026, 5, 30)) == 0)
    check("31 May: one more", apply(date(2026, 5, 31)) == 1 and len(rows()) == 5)
    may = rows("source='manual' AND booking_date='2026-05-31'")[0]
    post(f"/tx/{may['id']}/delete", {"back": "/transactions"})
    check("a deleted entry does not come back", apply(date(2026, 6, 10)) == 0 and len(rows()) == 4)
    con = m.db()
    s = con.execute("SELECT * FROM manual_series WHERE id=?", (sid,)).fetchone()
    check("next one: 30 June", m.next_occurrence(s) == "2026-06-30", m.next_occurrence(s))
    con.close()

    print("\n4) Ending a repetition")
    page = post(f"/tx/series/{sid}/end", {"back": "/transactions"})
    check("flash", "Wiederholung beendet" in page, page[:200])
    check("nothing more, the four rows stay", apply(date(2027, 1, 1)) == 0 and len(rows()) == 4)
    check("ending it twice is refused", "FEHLER" in post(f"/tx/series/{sid}/end", {"back": "/transactions"}))
    con = m.db()
    con.execute("DELETE FROM transactions WHERE source='manual'")
    con.commit()
    con.close()

    print("\n5) From the form: quarterly voucher that started 100 days ago")
    start = date.today() - timedelta(days=100)
    page = post("/tx/new", dict(voucher, date=start.isoformat(), amount="110", repeat="3"))
    check("two entries created at once", "2 Zahlungen erfasst, wiederholt sich alle 3 Monate" in page, page[:300])
    man = rows()
    check("four rows: two pairs", len(man) == 4 and sum(t["amount"] for t in man) == 0, len(man))
    check(
        "income 220 in total, groceries 220",
        sum(t["amount"] for t in man if t["category_id"] == income) == 220.0
        and sum(t["amount"] for t in man if t["category_id"] == food) == -220.0,
    )
    check("each pair has its own id", len({json.loads(t["extra"])[m.PAIR_KEY] for t in man}) == 2)
    html = c.get("/transactions?all=1").get_data(as_text=True)
    check("list shows the repetition with 2 entries so far", html.count('class="series-row"') == 1 and "2×" in html)
    con = m.db()
    s = con.execute("SELECT * FROM manual_series WHERE ended=0").fetchone()
    check("the next date is in the future", m.next_occurrence(s) > date.today().isoformat(), m.next_occurrence(s))
    check("and stands in the flash", m.next_occurrence(s) in page)
    con.close()
    check("a later start changes nothing today", apply(date.today()) == 0 and len(rows()) == 4)

    print("\n6) A repetition that starts in the future, and bad input")
    future = (date.today() + timedelta(days=10)).isoformat()
    page = post(
        "/tx/new",
        {"date": future, "kind": "income", "amount": "186", "partner": "Jahresgutschein", "category_id": income}
        | {"counter_category_id": gifts, "repeat": "12"},
    )
    check(
        "created without an entry yet", "Wiederholung angelegt, wiederholt sich jährlich" in page and len(rows()) == 4
    )
    check(
        "on its day: one pair, 186 as income and as gifts",
        apply(date.today() + timedelta(days=10)) == 1
        and [(t["amount"], t["category_id"]) for t in rows(f"booking_date='{future}'")]
        == [(186.0, income), (-186.0, gifts)],
    )
    before = len(rows())
    page = post("/tx/new", dict(voucher, date="2026-06-15", amount="10", repeat="5"))
    check("unknown rhythm refused, nothing written", "FEHLER" in page and len(rows()) == before, page[:200])
    con = m.db()
    check("still two running repetitions", con.execute("SELECT COUNT(*) FROM manual_series").fetchone()[0] == 3)
    con.close()

    print("\n7) A deleted category: the entry still comes with both rows, the open one waits in review")
    post("/categories", {"delete": gifts})
    con = m.db()
    s = con.execute("SELECT * FROM manual_series WHERE partner='Jahresgutschein'").fetchone()
    check("repetition kept, counter category empty", s["paired"] == 1 and s["counter_category_id"] is None)
    con.close()
    year_later = date.today() + timedelta(days=10 + 366)
    check("next year: one more entry", apply(year_later) >= 1)
    newest = rows("source='manual' AND partner='Jahresgutschein'")[-2:]
    check(
        "both rows exist, the counter row without category",
        sorted((t["amount"], t["category_id"]) for t in newest) == [(-186.0, None), (186.0, income)],
        [(t["amount"], t["category_id"]) for t in newest],
    )
    for p in ("/", "/transactions?all=1", "/review"):
        check(f"GET {p}", c.get(p).status_code == 200)
    finish()
