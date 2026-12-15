"""Yearly pot for the co-payers of a subscription (repay.pool_repayments):
everything the senders of a pooled rule transfer in a calendar year is one
sum, spread over that year's expenses of the series - whenever the money
arrives. Checked: the sums to the cent, idempotence, re-distribution when a
month is added, money waiting for expenses that do not exist yet, years kept
apart, taking over links made the old way, undo, and that unpooled rules
behave as before. Pooling never changes the sum of everything that counts:
what waits stays a credit in the category of the series. And what enters a
pot by itself: only a transfer no larger than one debit or one that names
the series - a large transfer about something else from the same sender is
left alone, the owner can put it in or take any transfer out for good. A
single transfer goes into a pot without a rule for its sender, and the
sender list knows one person under both orders of his name."""

import json
import re

from _import_common import check, finish, fresh_db, m, one, q

YEARLY = "Spotify AB Jahresbeitrag"  # a yearly payer names the subscription - larger than one debit, still his share


def add(con, day, partner, amount, cat=None, text="x"):
    n = con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    return con.execute(
        "INSERT INTO transactions(source,booking_date,partner,description,amount,currency,raw_hash,category_id) "
        "VALUES('bank',?,?,?,?,'EUR',?,?)",
        (day, partner, text, amount, f"pool-{n}", cat),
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
    add(con, "2026-02-10", "Jahr C", 30.0, text=YEARLY)  # one pays the whole year at once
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
    early = add(con, "2027-01-05", "Jahr C", 30.0, text=YEARLY)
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
    lone = add(con, "2028-03-01", "Jahr C", 30.0, text=YEARLY)  # a year without any debit yet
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
    add(con, "2026-06-10", "Jahr C", 30.0, text=YEARLY)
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
    add(con, "2026-07-10", "Jahr C", 170.0, text=YEARLY)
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

    print("11) A large transfer about something else from a ticked sender stays out of the pot")

    def tx(i):
        return one("SELECT * FROM transactions WHERE id=?", i)

    def state(i):
        html = c.get("/fixkosten/serie?key=" + key).get_data(as_text=True)
        found = re.search(rf'class="pot-tx" data-id="{i}" data-state="(\w+)"', html)
        return found.group(1) if found else None

    con = m.db()
    other = add(con, "2026-08-15", "Freund A", 70.0)  # no word about the subscription, larger than a debit
    con.commit()
    con.close()
    total, received = counting(), summary(term, "2026")["received"]
    check("the automation does not take it", run() == 0)
    t = tx(other)
    check(
        "it counts as before: active, in full, unmarked",
        (t["status"], t["effective_amount"]) == ("active", None) and m.POOL_KEY not in (t["extra"] or ""),
        (t["status"], t["effective_amount"], t["extra"]),
    )
    check("the pot received nothing more", summary(term, "2026")["received"] == received, summary(term, "2026"))
    page = c.get("/fixkosten/serie?key=" + key).get_data(as_text=True)
    check("the page lists it as not in the pot, list open", state(other) == "big" and 'id="pot-left"' in page)
    check("its small transfers are in the pot", page.count('data-state="in"') == 9, page.count('data-state="in"'))

    r = c.post("/fixkosten/serie/topf", data={"key": key, "pot_in": other}, follow_redirects=True)
    check("put in by hand", "in den Topf genommen" in r.get_data(as_text=True) and state(other) == "in")
    check(
        "the pot has 70.00 more, nothing lost",
        summary(term, "2026")["received"] == received + 70.0 and counting() == total,
        (summary(term, "2026"), counting()),
    )
    r = c.post("/fixkosten/serie/topf", data={"key": key, "pot_out": other}, follow_redirects=True)
    t = tx(other)
    check(
        "taken out: counts for itself again",
        "aus dem Topf genommen" in r.get_data(as_text=True)
        and (t["status"], t["effective_amount"], t["note"]) == ("active", None, "")
        and m.POOL_KEY not in t["extra"],
        (t["status"], t["effective_amount"], t["note"], t["extra"]),
    )
    check(
        "and stays out when the automation runs again",
        run() == 0 and state(other) == "out" and summary(term, "2026")["received"] == received,
    )
    check("nothing lost", counting() == total, (total, counting()))

    small = one("SELECT id FROM transactions WHERE partner='Freund A' AND amount=5.0 ORDER BY booking_date LIMIT 1")[
        "id"
    ]
    c.post(f"/tx/{small}/repay/unlink", data={"back": "/transactions"})
    check(
        "Rückzahlung aufheben in the list takes a transfer out for good",
        run() == 0 and state(small) == "out" and tx(small)["status"] == "active",
        state(small),
    )
    check(
        "the pot has 5.00 less, nothing lost",
        summary(term, "2026")["received"] == received - 5.0 and counting() == total,
    )

    print("12) A pot filled by the first version repairs itself")
    con = m.db()
    m.set_pot_choice(con, other, term, True)
    m.auto_link_repayments(con)
    ex = json.loads(con.execute("SELECT extra FROM transactions WHERE id=?", (other,)).fetchone()["extra"])
    ex.pop(m.HAND_KEY)  # as version 1.2.5 left it: in the pot without anybody having decided so
    con.execute("UPDATE transactions SET extra=? WHERE id=?", (json.dumps(ex), other))
    con.commit()
    con.close()
    t = tx(other)
    check(
        "marked as part of the pot, although nothing says it belongs there",
        json.loads(t["extra"]).get(m.POOL_KEY) == term.lower() and m.HAND_KEY not in t["extra"],
        t["extra"],
    )
    run()
    t = tx(other)
    check(
        "the next run takes it out again",
        (t["status"], t["effective_amount"]) == ("active", None) and m.POOL_KEY not in t["extra"],
        (t["status"], t["effective_amount"], t["extra"]),
    )
    check("pot and balance as before", summary(term, "2026")["received"] == received - 5.0 and counting() == total)

    print("13) A single transfer into the pot, without a rule for its sender")
    con = m.db()
    lone = add(con, "2026-09-20", "Bob Einmal", 30.0)  # pays once, larger than a debit, no word about the series
    con.commit()
    con.close()
    total, received = counting(), summary(term, "2026")["received"]
    n_rules = len(q("SELECT * FROM repay_rules"))
    check("the automation leaves it alone", run() == 0 and tx(lone)["status"] == "active")
    page = c.get(f"/tx/{lone}/repay?back=/transactions").get_data(as_text=True)
    check("the repayment page offers the pot of the series", f'name="pot" value="{term.lower()}"' in page)
    r = c.post(f"/tx/{lone}/repay", data={"pot": term.lower(), "back": "/transactions"}, follow_redirects=True)
    check(
        "taken into the pot",
        "in den Jahrestopf genommen" in r.get_data(as_text=True)
        and json.loads(tx(lone)["extra"]).get(m.POOL_KEY) == term.lower(),
        tx(lone)["extra"],
    )
    check(
        "the pot has 30.00 more, nothing lost, no rule made",
        summary(term, "2026")["received"] == received + 30.0
        and counting() == total
        and len(q("SELECT * FROM repay_rules")) == n_rules,
        (summary(term, "2026"), counting()),
    )
    check("it stays when the automation runs again", run() == 0 and state(lone) == "in", state(lone))
    page = c.get(f"/tx/{lone}/repay?back=/transactions").get_data(as_text=True)
    check("the repayment page shows where it is", "im Topf „" in page)
    c.post(f"/tx/{lone}/repay/unlink", data={"back": "/transactions"})
    check(
        "taken out again: counts for itself, the pot forgets it",
        run() == 0
        and tx(lone)["status"] == "active"
        and state(lone) is None
        and summary(term, "2026")["received"] == received
        and counting() == total,
        (tx(lone)["status"], state(lone), summary(term, "2026")),
    )
    r = c.post(f"/tx/{lone}/repay", data={"pot": "gibt es nicht", "back": "/transactions"}, follow_redirects=True)
    check("a series without a pot is refused", "FEHLER" in r.get_data(as_text=True) and tx(lone)["status"] == "active")

    print("14) One sender under both orders of his name; a transfer that is about something else")
    tmp, c = fresh_db()
    con = m.db()
    con.execute("INSERT OR IGNORE INTO categories(name) VALUES('Abos')")
    abos = con.execute("SELECT id FROM categories WHERE name='Abos'").fetchone()[0]
    for month in range(1, 7):
        add(con, f"2026-{month:02d}-28", "Spotify AB", -20.0, abos)
        add(con, f"2026-{month:02d}-02", "Muster Anna", 5.0)  # the standing order
    other = add(con, "2026-03-15", "Anna Muster", 70.0)  # a single transfer about something else
    con.commit()
    entry = next((x for x in m.detect_recurring(con) if "spotify" in x["partner"].lower()), None)
    key, term = entry["key"], m._series_term(entry)
    con.execute("INSERT INTO repay_rules(in_pattern,out_pattern,window_days,pool) VALUES('Muster',?,45,1)", (term,))
    con.commit()
    con.close()
    run()
    total = counting()
    page = c.get("/fixkosten/serie?key=" + key).get_data(as_text=True)
    senders = re.findall(r'name="partners" value="([^"]+)"', page)
    check("one sender, not two", senders == ["Muster Anna"], senders)
    check("the large transfer waits for a decision, list open", state(other) == "big" and 'id="pot-left"' in page)
    check("it can be sent away", page.count("gehört nicht dazu</button>") == 1)
    r = c.post("/fixkosten/serie/topf", data={"key": key, "pot_out": other}, follow_redirects=True)
    page = r.get_data(as_text=True)
    check("sent away", "bleibt draußen" in page and state(other) == "out")
    check(
        "nothing left to decide, list closed",
        'id="pot-left"' not in page
        and 'id="pot-transfers" open' not in page
        and "gehört nicht dazu</button>" not in page,
    )
    row = re.search(r'data-partner="Muster Anna">.*?</tr>', page, re.S)
    check(
        "the sender counts six transfers of 5.00 - the other one is not listed any more",
        row is not None and '<td class="num">6</td>' in row.group(0) and "70.00" not in row.group(0),
        row and row.group(0),
    )
    t = tx(other)
    check(
        "it counts for itself, untouched",
        (t["status"], t["effective_amount"]) == ("active", None) and counting() == total and run() == 0,
        (t["status"], t["effective_amount"]),
    )

    print("15) Ticking a sender: a rule per spelling of his name, and a word about a yearly payer")
    con = m.db()
    both = [add(con, "2026-04-05", "Beispiel Bob", 4.0), add(con, "2026-05-05", "Bob Beispiel", 4.0)]
    yearly = add(con, "2026-02-20", "Carla Jahr", 60.0)  # the whole year at once, no word about the series
    con.commit()
    con.close()
    total = counting()
    r = c.post(
        "/fixkosten/serie", data={"key": key, "partners": ["Muster Anna", "Bob Beispiel"]}, follow_redirects=True
    )
    pats = sorted(x["in_pattern"] for x in q("SELECT in_pattern FROM repay_rules WHERE pool=1"))
    check("both spellings got a rule", pats == ["Beispiel Bob", "Bob Beispiel", "Muster"], pats)
    check(
        "both his transfers are in the pot, nothing lost",
        all(tx(i)["status"] == "excluded" for i in both) and counting() == total,
        [tx(i)["status"] for i in both],
    )
    check("no word about large transfers - there is none of his", "größer als eine Abbuchung" not in r.get_data(True))
    r = c.post("/fixkosten/serie", data={"key": key, "partners": ["Muster Anna"]}, follow_redirects=True)
    check(
        "unticked: both rules gone, both transfers count for themselves",
        len(q("SELECT * FROM repay_rules")) == 1 and all(tx(i)["status"] == "active" for i in both),
        [tx(i)["status"] for i in both],
    )
    r = c.post("/fixkosten/serie", data={"key": key, "partners": ["Muster Anna", "Carla Jahr"]}, follow_redirects=True)
    page = r.get_data(as_text=True)
    check(
        "a yearly payer ticked: the page stays and says what is open",
        "größer als eine Abbuchung" in page and 'id="pot-left"' in page and state(yearly) == "big",
        state(yearly),
    )
    c.post("/fixkosten/serie/topf", data={"key": key, "pot_in": yearly})
    check(
        "put in: in the pot, nothing lost", state(yearly) == "in" and counting() == total, (state(yearly), counting())
    )
    finish()
