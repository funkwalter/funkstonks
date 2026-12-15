"""Deleting imported payments for good (deletion.delete_tx): the row is
gone, its hash is remembered so that importing the same file again does not
bring it back, and the settings let it in again. What was attached to a
deleted row is undone first: a repayment gives its expense back, an expense
in a yearly pot lets the pot spread over what is left, a PayPal receipt
makes its account debit count again, a Splitwise position leaves the balance
of its group and the booking it lowered. Hand-entered rows go as before."""

import io

from _import_common import check, count, finish, fresh_db, george_bank, m, one, paypal_akt, q, upload

HEAD = "Datum,Beschreibung,Kategorien,Kosten,Waehrung,Anna Muster,Bob\n"
R_KINO = "2026-06-05,kino,Unterhaltung,20.00,EUR,-10.00,10.00\n"
R_PIZZA = "2026-06-07,pizza,Restaurant,30.00,EUR,-15.00,15.00\n"


def sw_csv(rows):
    return (HEAD + "".join(rows)).encode("utf-8")


def add(con, day, partner, amount, source="bank", text="x"):
    n = con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    return con.execute(
        "INSERT INTO transactions(source,booking_date,partner,description,amount,currency,raw_hash) "
        "VALUES(?,?,?,?,?,'EUR',?)",
        (source, day, partner, text, amount, f"del-{n}-{day}"),
    ).lastrowid


def tx(i):
    return one("SELECT * FROM transactions WHERE id=?", i)


def test_delete_tx():
    tmp, c = fresh_db()
    bank = george_bank(
        [
            ("01.06.2026", "Start GmbH", "Lohn", "1000,00"),
            ("03.06.2026", "Baeckerei Muster", "Semmeln", "-4,20"),
            ("04.06.2026", "Markt Beispiel", "Einkauf", "-31,50"),
        ]
    )

    print("1) An imported row is deleted and stays deleted")
    upload(c, (bank, "bank.csv"))
    check("three rows imported", count("source='bank'") == 3, count("source='bank'"))
    bakery = one("SELECT * FROM transactions WHERE partner LIKE 'Baeckerei%'")
    page = c.get("/transactions?month=2026-06").get_data(as_text=True)
    check("every imported row has a delete button", page.count("tx-delete") == 3, page.count("tx-delete"))
    check("the question names what happens", "kommt auch beim nächsten Import nicht zurück" in page)
    r = c.post(f"/tx/{bakery['id']}/delete", data={"back": "/transactions"}, follow_redirects=True)
    check("deleted, with a hint where to undo it", "Gelöschte Zahlungen" in r.get_data(as_text=True))
    check("the row is gone", count("source='bank'") == 2 and tx(bakery["id"]) is None)
    gone = q("SELECT * FROM deleted_tx")
    check(
        "its hash is remembered with what it was",
        len(gone) == 1 and gone[0]["raw_hash"] == bakery["raw_hash"] and gone[0]["amount"] == -4.2,
        gone,
    )
    upload(c, (bank, "bank.csv"))
    check("importing the same file again does not bring it back", count("source='bank'") == 2, count("source='bank'"))

    print("\n2) The settings let it in again")
    page = c.get("/einstellungen").get_data(as_text=True)
    check("listed under settings", page.count('class="deleted-row"') == 1 and "Baeckerei Muster" in page)
    r = c.post("/einstellungen", data={"action": "restore_deleted", "hash": bakery["raw_hash"]}, follow_redirects=True)
    check("let in again", "wieder zugelassen" in r.get_data(as_text=True) and not q("SELECT * FROM deleted_tx"))
    check("the list is gone with its last entry", 'class="deleted-row"' not in r.get_data(as_text=True))
    upload(c, (bank, "bank.csv"))
    check("the next import creates it again", count("source='bank'") == 3 and count("partner LIKE 'Baeckerei%'") == 1)

    print("\n3) A deleted repayment gives its expense back - and a deleted expense its repayment")
    con = m.db()
    exp = add(con, "2026-06-10", "Kino Muster", -24.0)
    inc = add(con, "2026-06-12", "Bob", 12.0)
    m.link_repayment(con, inc, [exp])
    con.commit()
    con.close()
    check("expense lowered to 12.00", tx(exp)["effective_amount"] == -12.0 and tx(inc)["status"] == "excluded")
    c.post(f"/tx/{inc}/delete", data={})
    check(
        "repayment deleted: the expense counts in full again", tx(inc) is None and tx(exp)["effective_amount"] is None
    )
    check("no link left behind", one("SELECT COUNT(*) n FROM matches WHERE kind='repayment'")["n"] == 0)
    con = m.db()
    inc = add(con, "2026-06-13", "Bob", 12.0)
    m.link_repayment(con, inc, [exp])
    con.commit()
    con.close()
    c.post(f"/tx/{exp}/delete", data={})
    t = tx(inc)
    check(
        "expense deleted: its repayment is an ordinary credit again",
        tx(exp) is None and (t["status"], t["effective_amount"]) == ("active", None),
        (t["status"], t["effective_amount"]),
    )

    print("\n4) A debit of a yearly pot is deleted: the pot spreads over what is left")
    con = m.db()
    con.execute("INSERT OR IGNORE INTO categories(name) VALUES('Abos')")
    abos = con.execute("SELECT id FROM categories WHERE name='Abos'").fetchone()[0]
    debits = [add(con, f"2026-{mon:02d}-28", "Musik AB", -20.0) for mon in (1, 2, 3)]
    con.execute("UPDATE transactions SET category_id=? WHERE partner='Musik AB'", (abos,))
    payers = [add(con, f"2026-{mon:02d}-02", "Carla Beispiel", 5.0) for mon in (1, 2, 3)]
    con.execute("INSERT INTO repay_rules(in_pattern,out_pattern,window_days,pool) VALUES('Carla','Musik',45,1)")
    m.auto_link_repayments(con)
    con.commit()
    con.close()
    check("three debits count 15.00 each", [tx(d)["effective_amount"] for d in debits] == [-15.0] * 3)
    c.post(f"/tx/{debits[0]}/delete", data={})
    left = [tx(d)["effective_amount"] for d in debits[1:]]
    check("two debits left carry the 15.00 of the year: 12.50 each", left == [-12.5, -12.5], left)
    check("the transfers are still in the pot", all(tx(p)["status"] == "excluded" for p in payers))
    c.post(f"/tx/{payers[0]}/delete", data={})
    left = [tx(d)["effective_amount"] for d in debits[1:]]
    check("a transfer of the pot deleted: 10.00 over two debits", left == [-15.0, -15.0], left)

    print("\n5) A deleted PayPal receipt makes its account debit count again")
    pp = paypal_akt([("15.06.2026", "Shop Muster", "Zahlung im Einzugsverfahren", "EUR", "-49,90", "PPCODE1")])
    debit = george_bank([("16.06.2026", "PayPal Europe S.a.r.l.", "PP.1234.PP Shop Muster", "-49,90")])
    upload(c, (pp, "paypal.csv"), (debit, "bank2.csv"))
    b = one("SELECT * FROM transactions WHERE partner LIKE 'PayPal%' AND source='bank'")
    p = one("SELECT * FROM transactions WHERE source='paypal'")
    check("netted: the debit is hidden, the receipt counts", b["status"] == "excluded" and p["status"] == "active", b)
    c.post(f"/tx/{p['id']}/delete", data={})
    b = tx(b["id"])
    check(
        "receipt deleted: the debit is an open expense again",
        (b["status"], b["category_id"], b["note"]) == ("active", None, ""),
        (b["status"], b["category_id"], b["note"]),
    )
    upload(c, (pp, "paypal.csv"))
    check("and the receipt does not come back", count("source='paypal'") == 0 and tx(b["id"])["status"] == "active")

    print("\n6) A Splitwise position: out of the balance, not back with the next export")
    new, _, _, _ = m.import_splitwise(io.BytesIO(sw_csv([R_KINO, R_PIZZA])), "wg")
    con = m.db()
    m.promote_splitwise_shares(con)
    con.commit()
    saldo = m.splitwise_overview(con)["wg"]["saldo"]
    con.close()
    check("two positions, balance -25.00", new == 2 and saldo == -25.0, (new, saldo))
    kino = one("SELECT * FROM transactions WHERE source='splitwise' AND description='kino'")
    page = c.get("/splitwise").get_data(as_text=True)
    check("every position has a delete button", page.count("tx-delete") == 2, page.count("tx-delete"))
    r = c.post(f"/tx/{kino['id']}/delete", data={"back": "/splitwise#g-wg"})
    check("back to the group", r.status_code == 302 and r.headers["Location"].endswith("/splitwise#g-wg"))
    con = m.db()
    saldo = m.splitwise_overview(con)["wg"]["saldo"]
    con.close()
    check("balance without it: -15.00", saldo == -15.0 and count("source='splitwise'") == 1, saldo)
    new, skipped, _, removed = m.import_splitwise(io.BytesIO(sw_csv([R_KINO, R_PIZZA])), "wg")
    check(
        "the same export again: nothing new, nothing removed",
        (new, removed) == (0, 0) and count("source='splitwise'") == 1,
        (new, skipped, removed),
    )

    print("\n7) A Splitwise position that lowered a booking gives it back")
    con = m.db()
    booking = add(con, "2026-06-20", "Wirt Beispiel", -60.0)
    pos = con.execute(
        "INSERT INTO transactions(source,booking_date,partner,description,amount,currency,status,raw_hash,extra) "
        "VALUES('splitwise','2026-06-20','wg','essen',30.0,'EUR','info','sw-own','{\"cost\": 60.0, \"bal\": 30.0}')"
    ).lastrowid
    con.execute("INSERT INTO matches(bank_tx,other_tx,kind,amount) VALUES(?,?,'splitwise_share',30.0)", (booking, pos))
    con.execute("UPDATE transactions SET effective_amount=-30.0, note='Splitwise' WHERE id=?", (booking,))
    con.commit()
    con.close()
    c.post(f"/tx/{pos}/delete", data={})
    b = tx(booking)
    check("the booking counts in full again", tx(pos) is None and b["effective_amount"] is None, b["effective_amount"])

    print("\n8) Hand-entered rows and unknown ids")
    c.post(
        "/tx/new",
        data={"date": "2026-06-25", "kind": "expense", "amount": "7", "partner": "Flohmarkt", "category_id": ""},
    )
    hand = one("SELECT id FROM transactions WHERE source='manual'")["id"]
    n_gone = len(q("SELECT * FROM deleted_tx"))
    r = c.post(f"/tx/{hand}/delete", data={}, follow_redirects=True)
    check(
        "a hand-entered row goes without a trace in deleted_tx",
        tx(hand) is None and len(q("SELECT * FROM deleted_tx")) == n_gone and "Zahlung gelöscht" in r.get_data(True),
    )
    r = c.post("/tx/999999/delete", data={}, follow_redirects=True)
    check("unknown id refused", "FEHLER" in r.get_data(as_text=True))
    for p in ("/", "/transactions", "/splitwise", "/einstellungen", "/fixkosten"):
        check(f"GET {p}", c.get(p).status_code == 200)
    finish()
