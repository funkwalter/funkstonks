"""Yearly pot for the co-payers of a subscription (repay.pool_repayments):
everything the senders of a pooled rule transfer in a calendar year is one
sum, spread over that year's expenses of the series - whenever the money
arrives. Checked: the sums to the cent, idempotence, re-distribution when a
month is added, money waiting for expenses that do not exist yet, years kept
apart, taking over links made the old way, undo, and that unpooled rules
behave as before. Pooling never changes the sum of everything that counts:
what waits stays a credit in the category of the series."""

import json
import re

from _import_common import check, finish, fresh_db, m, one, q


def add(con, day, partner, amount, cat=None):
    n = con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    return con.execute(
        "INSERT INTO transactions(source,booking_date,partner,description,amount,currency,raw_hash,category_id) "
        "VALUES('bank',?,?,'x',?,'EUR',?,?)",
        (day, partner, amount, f"pool-{n}", cat),
    ).lastrowid


def counting():
    """Sum of everything that counts - a pot may move money, never lose it."""
    return one("SELECT ROUND(SUM(COALESCE(effective_amount, amount)),2) s FROM transactions WHERE status='active'")["s"]


def run():
    con = m.db()
    n = m.auto_link_repayments(con)
    con.commit()
    con.close()
    return n


def effs(pattern, year):
    return [
        r["e"]
        for r in q(
            "SELECT COALESCE(effective_amount, amount) e FROM transactions WHERE amount<0 AND partner LIKE ? "
            "AND substr(booking_date,1,4)=? ORDER BY booking_date",
            pattern,
            year,
        )
    ]


def linked_sum(year):
    return one(
        "SELECT ROUND(COALESCE(SUM(mt.amount),0),2) s FROM matches mt JOIN transactions t ON t.id=mt.other_tx "
        "WHERE mt.kind='repayment' AND substr(t.booking_date,1,4)=?",
        year,
    )["s"]


def summary(pattern, year):
    con = m.db()
    out = next((y for y in m.pot_summary(con, pattern) if y["year"] == year), None)
    con.close()
    return out


def test_repay_pool():
    tmp, c = fresh_db()
    con = m.db()
    con.execute("INSERT OR IGNORE INTO categories(name) VALUES('Abos')")
    abos = con.execute("SELECT id FROM categories WHERE name='Abos'").fetchone()[0]
    for month in range(1, 7):
        add(con, f"2026-{month:02d}-28", "Spotify AB", -20.0, abos)
    for month in (2, 3, 4):  # two friends pay monthly, so far three times each
        add(con, f"2026-{month:02d}-02", "Freund A", 5.0)
        add(con, f"2026-{month:02d}-03", "Freund B", 5.0)
    yearly = add(con, "2026-02-10", "Jahr C", 30.0)  # one pays the whole year at once
    for sender in ("Freund A", "Freund B", "Jahr C"):
        con.execute(
            "INSERT INTO repay_rules(in_pattern,out_pattern,window_days,pool) VALUES(?,?,45,1)", (sender, "Spotify")
        )
    con.commit()
    con.close()

    print("1) One pot per year: 60 in, six debits of 20")
    total = counting()
    n = run()
    check("seven transfers entered the pot", n == 7, n)
    check("the sum of everything that counts is unchanged (-60.00)", counting() == total == -60.0, counting())
    e = effs("Spotify%", "2026")
    check("every debit counts 10.00", e == [-10.0] * 6, e)
    check("links add up to what came in", linked_sum("2026") == 60.0, linked_sum("2026"))
    inc = q("SELECT t.*, c.name cat FROM transactions t LEFT JOIN categories c ON c.id=t.category_id WHERE t.amount>0")
    check(
        "all transfers excluded as Rückzahlung",
        all(t["status"] == "excluded" and t["cat"] == "Rückzahlung" for t in inc),
    )
    check(
        "each transfer is used up exactly",
        all(
            abs(one("SELECT COALESCE(SUM(amount),0) s FROM matches WHERE other_tx=?", t["id"])["s"] - t["amount"])
            < 0.005
            for t in inc
        ),
    )
    check("nothing waits", not any("warten" in (t["note"] or "") for t in inc))
    s = summary("Spotify", "2026")
    check(
        "summary: 120 cost, 60 in, 0 waiting, 60 own",
        (s["cost"], s["received"], s["waiting"], s["own"]) == (120.0, 60.0, 0.0, 60.0),
        s,
    )

    print("2) Running again changes nothing")
    before = q("SELECT id, bank_tx, other_tx, amount FROM matches ORDER BY id")
    check(
        "no transfer newly pooled, same rows",
        run() == 0 and q("SELECT id, bank_tx, other_tx, amount FROM matches ORDER BY id") == before,
    )

    print("3) A month later: the pot is spread again")
    con = m.db()
    add(con, "2026-07-28", "Spotify AB", -20.0, abos)
    add(con, "2026-07-02", "Freund A", 5.0)
    con.commit()
    con.close()
    check("one new transfer", run() == 1)
    check("sum of everything that counts: -75.00", counting() == -75.0, counting())
    e = effs("Spotify%", "2026")
    check("own share 75.00 in total, to the cent", round(sum(e), 2) == -75.0, sum(e))
    check("spread evenly: every debit between 10.71 and 10.72", all(-10.72 <= x <= -10.71 for x in e), e)
    check("links add up to 65", linked_sum("2026") == 65.0, linked_sum("2026"))
    check("earlier months changed with it (was 10.00)", e[0] != -10.0, e[0])

    print("4) Money before its expenses: it waits in the pot")
    con = m.db()
    add(con, "2027-01-28", "Spotify AB", -20.0, abos)
    early = add(con, "2027-01-05", "Jahr C", 30.0)
    con.commit()
    con.close()
    total = counting()
    run()
    check("the one debit of 2027 is fully covered", effs("Spotify%", "2027") == [0.0], effs("Spotify%", "2027"))
    t = one("SELECT * FROM transactions WHERE id=?", early)
    check(
        "20.00 used, 10.00 wait and keep counting as a credit of the series",
        (t["status"], t["effective_amount"], t["category_id"]) == ("active", 10.0, abos)
        and "10.00 € warten" in t["note"],
        (t["status"], t["effective_amount"], t["note"]),
    )
    check("no money lost: the sum is unchanged (-65.00)", counting() == total == -65.0, (total, counting()))
    s = summary("Spotify", "2027")
    check("summary 2027: 30 in, 10 waiting, own 0", (s["received"], s["waiting"], s["own"]) == (30.0, 10.0, 0.0), s)
    check("2026 untouched by 2027", round(sum(effs("Spotify%", "2026")), 2) == -75.0 and linked_sum("2026") == 65.0)
    con = m.db()
    add(con, "2027-02-28", "Spotify AB", -20.0, abos)
    con.commit()
    con.close()
    run()
    check(
        "next debit arrives: 30 over two debits, 5.00 own each",
        effs("Spotify%", "2027") == [-5.0, -5.0],
        effs("Spotify%", "2027"),
    )
    t = one("SELECT * FROM transactions WHERE id=?", early)
    check(
        "nothing waits any more: the transfer is used up and excluded",
        "warten" not in t["note"]
        and (t["status"], t["effective_amount"]) == ("excluded", None)
        and summary("Spotify", "2027")["waiting"] == 0.0,
        (t["status"], t["effective_amount"], t["note"]),
    )
    check("sum of everything that counts: -85.00", counting() == -85.0, counting())

    print("5) A link made the old way is taken into the pot")
    con = m.db()
    netflix = add(con, "2026-03-15", "Netflix", -15.0)
    friend = add(con, "2026-03-20", "Freund D", 7.5)
    m.link_repayment(con, friend, [netflix])
    con.commit()
    check(
        "linked by hand: 7.50 own", one("SELECT effective_amount e FROM transactions WHERE id=?", netflix)["e"] == -7.5
    )
    con.execute("INSERT INTO repay_rules(in_pattern,out_pattern,window_days,pool) VALUES('Freund D','Netflix',45,1)")
    con.commit()
    con.close()
    run()
    t = one("SELECT * FROM transactions WHERE id=?", friend)
    check(
        "now marked as part of the pot",
        json.loads(t["extra"]).get(m.POOL_KEY) == "netflix" and t["status"] == "excluded",
        t["extra"],
    )
    check(
        "same result: 7.50 own, one link",
        one("SELECT effective_amount e FROM transactions WHERE id=?", netflix)["e"] == -7.5
        and one("SELECT COUNT(*) n FROM matches WHERE other_tx=?", friend)["n"] == 1,
    )

    print("6) Taking a transfer out again")
    con = m.db()
    con.execute("DELETE FROM repay_rules WHERE out_pattern='Netflix'")
    m.release_repayment(con, friend)
    con.commit()
    con.close()
    t = one("SELECT * FROM transactions WHERE id=?", friend)
    check(
        "transfer counts again, marker gone",
        t["status"] == "active" and m.POOL_KEY not in json.loads(t["extra"]),
        t["extra"],
    )
    check(
        "debit costs 15.00 again",
        one("SELECT COALESCE(effective_amount, amount) e FROM transactions WHERE id=?", netflix)["e"] == -15.0,
    )
    check(
        "and stays out without a rule",
        run() == 0 and one("SELECT status FROM transactions WHERE id=?", friend)["status"] == "active",
    )
    con = m.db()
    lone = add(con, "2028-03-01", "Jahr C", 30.0)  # a year without any debit yet
    con.commit()
    con.close()
    total = counting()
    run()
    t = one("SELECT * FROM transactions WHERE id=?", lone)
    check(
        "waits entirely: counts in full, in the category of the series",
        (t["status"], t["effective_amount"], t["category_id"]) == ("active", None, abos)
        and "30.00 € warten" in t["note"],
        (t["status"], t["effective_amount"], t["note"]),
    )
    check("sum unchanged", counting() == total, (total, counting()))
    r = c.post(f"/tx/{lone}/repay/unlink", data={"back": "/transactions"}, follow_redirects=True)
    t = one("SELECT * FROM transactions WHERE id=?", lone)
    check(
        "released from the list although it had no link: as it was imported",
        (t["status"], t["effective_amount"], t["category_id"], t["note"]) == ("active", None, None, "")
        and m.POOL_KEY not in t["extra"]
        and "Rückzahlung aufgehoben" in r.get_data(as_text=True),
        (t["status"], t["category_id"], t["note"], t["extra"]),
    )

    print("7) A rule without the pot links transfer to expense as before")
    con = m.db()
    ship = add(con, "2026-05-10", "Versandhaus", -30.0)
    refund = add(con, "2026-05-20", "Erstattung Versandhaus GmbH", 10.0)
    con.execute("DELETE FROM repay_rules WHERE in_pattern='Jahr C'")  # so the lone transfer above stays out
    con.execute("INSERT INTO repay_rules(in_pattern,out_pattern,window_days) VALUES('Erstattung','Versandhaus',45)")
    con.commit()
    con.close()
    run()
    t = one("SELECT * FROM transactions WHERE id=?", ship)
    check(
        "linked to the one expense, 20.00 left",
        t["effective_amount"] == -20.0 and "(automatisch, −10.00 €)" in t["note"],
        t["note"],
    )
    check(
        "not marked as pot",
        m.POOL_KEY not in json.loads(one("SELECT extra FROM transactions WHERE id=?", refund)["extra"] or "{}"),
    )

    print("8) Pages")
    page = c.get("/rules").get_data(as_text=True)
    check(
        "rules page: pooled rules marked, checkbox in the form",
        "Topf pro Jahr</span>" in page and 'name="pool"' in page,
    )
    c.post(
        "/rules",
        data={"repay_add": "1", "in_pattern": "Freund E", "out_pattern": "Spotify", "window_days": "45", "pool": "1"},
    )
    check(
        "rule with the pot from the form", one("SELECT pool FROM repay_rules WHERE in_pattern='Freund E'")["pool"] == 1
    )
    for p in ("/", "/transactions", "/fixkosten", "/rules"):
        check(f"GET {p}", c.get(p).status_code == 200)

    print("9) The series page: ticking senders puts them into the pot, older rules are moved into it")
    tmp, c = fresh_db()
    con = m.db()
    con.execute("INSERT OR IGNORE INTO categories(name) VALUES('Abos')")
    abos = con.execute("SELECT id FROM categories WHERE name='Abos'").fetchone()[0]
    for month in range(5, 12):
        add(con, f"2026-{month:02d}-28", "Spotify AB", -20.0, abos)
        add(con, f"2026-{month:02d}-02", "Freund A", 5.0)
    add(con, "2026-06-10", "Jahr C", 30.0)
    con.commit()
    entry = next((x for x in m.detect_recurring(con) if "spotify" in x["partner"].lower()), None)
    key, term = (entry["key"], m._series_term(entry)) if entry else ("", "")
    check("series found", bool(key), key)
    con.execute("INSERT INTO repay_rules(in_pattern,out_pattern,window_days) VALUES('Freund A',?,45)", (term,))
    con.commit()
    con.close()
    n = run()
    check("the rule from before the pot links six transfers to the debit before (May has none)", n == 6, n)
    page = c.get("/fixkosten/serie?key=" + key).get_data(as_text=True)
    check("no pot yet", 'id="pot"' not in page)
    senders = re.findall(r'name="partners" value="([^"]+)"', page)
    check("both senders are offered", len(senders) == 2, senders)
    total = counting()
    r = c.post("/fixkosten/serie", data={"key": key, "partners": senders}, follow_redirects=True)
    check("saved", "Eingänge für" in r.get_data(as_text=True))
    pools = [r["pool"] for r in q("SELECT pool FROM repay_rules")]
    check("two rules, both pooled - the old one was moved", pools == [1, 1], pools)
    check("saving moved money, lost none", counting() == total == -75.0, (total, counting()))
    s = summary(term, "2026")
    check(
        "140 cost, 65 in (35 monthly + 30 yearly), 75 own",
        (s["cost"], s["received"], s["waiting"], s["own"]) == (140.0, 65.0, 0.0, 75.0),
        s,
    )
    page = c.get("/fixkosten/serie?key=" + key).get_data(as_text=True)
    check("pot table with the year", page.count('class="pot-row"') == 1 and 'data-year="2026"' in page)

    print("10) A subscription the pot covers completely stays in Laufende Kosten")
    con = m.db()
    add(con, "2026-07-10", "Jahr C", 170.0)
    con.commit()
    con.close()
    total = counting()
    run()
    s = summary(term, "2026")
    check("own share 0.00, 95.00 wait", (s["own"], s["waiting"]) == (0.0, 95.0), s)
    check("nothing lost", counting() == total == 95.0, (total, counting()))
    con = m.db()
    entry = next((x for x in m.detect_recurring(con) if x["key"] == key), None)
    con.close()
    check("still a series, 0.00 a month", entry is not None and entry["monthly"] == 0, entry and entry["monthly"])
    page = c.get("/fixkosten").get_data(as_text=True)
    check("listed, and never as -0.00", "/fixkosten/serie?key=" in page and "-0.00" not in page)
    check("its page opens", 'id="pot"' in c.get("/fixkosten/serie?key=" + key).get_data(as_text=True))
    finish()
