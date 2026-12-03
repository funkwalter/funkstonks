"""The cash account behind the depot (Flatex "Kontoumsätze") looks like a bank
statement but must not count: its deposit mirrors the transfer that already
sits on the checking account, its purchases are in the depot export. The
import recognises the file, takes nothing from it and removes what an earlier
version imported from the very same file as a bank statement - by hash,
together with matches and splits."""

from _import_common import check, count, finish, fr, fresh_db, george_bank, m, one, upload

KONTO = (
    "Buchungstag;Valuta;Empfänger;Zahlungspfl.;TA.Nr.;Buchungsinformationen;Betrag;\n"
    "30.09.2026;30.09.2026;;;1001;Zinsabschluss 01.07.2026 - 30.09.2026;0,12;EUR\n"
    "23.10.2026;23.10.2026;;;1002;Kauf IE00TEST00001 351349;-1.998,50;EUR\n"
    "27.10.2026;27.10.2026;;Anna Muster;1003;George-UEberweisung;2.000,00;EUR\n"
).encode()
NAME = "Kontoumsätze.csv"


def todo():
    con = m.db()
    n = m.todo_count(con)
    con.close()
    return n


def test_depotkonto():
    print("1) Detection")
    head = KONTO.decode("utf-8").splitlines()[0].split(";")
    check("cash account of the depot recognised", m.detect_kind(head) == "depotkonto", m.detect_kind(head))
    check(
        "a George statement stays a bank statement",
        m.detect_kind("Buchungsdatum;Partnername;Partner IBAN;Buchungs-Details;Betrag;Währung;Eigene IBAN".split(";"))
        == "bank",
    )

    print("2) A fresh import takes nothing from the file")
    tmp, c = fresh_db()
    upload(
        c,
        (
            george_bank(
                [
                    ("01.10.2026", "BILLA DANKT 0001234", "POS 12,34 AT K1 01.10. 10:11", "-12,34"),
                    ("27.10.2026", "Anna Muster", "Sparplan Depot", "-2000,00"),
                ]
            ),
            "Umsaetze_2026-11-01.csv",
        ),
    )
    bank_before, todo_before = count("source='bank'"), todo()
    html = upload(c, (KONTO, NAME))
    check(
        "file row: kind depotkonto, nothing new, nothing removed",
        fr(html, "Kontoums") == ("depotkonto", 0, 0, 0),
        fr(html, "Kontoums"),
    )
    check("named on the result card", "Depot-Verrechnungskonto" in html and "Format nicht erkannt" not in html)
    check("no bank row added", count("source='bank'") == bank_before, count("source='bank'"))
    check("nothing new to go through", todo() == todo_before, todo())
    hist = one("SELECT kind, new_rows, removed, note FROM imports ORDER BY id DESC LIMIT 1")
    check("history says it does not count", hist["kind"] == "depotkonto" and "zählt nicht" in hist["note"], hist)

    print("3) What an earlier version imported from it as a bank statement is removed")
    html = upload(c, (KONTO, NAME), force_kind="bank")  # the old behaviour
    check("old behaviour: three bank rows", fr(html, "Kontoums") == ("bank", 3, 0, 0), fr(html, "Kontoums"))
    check("they sit in the review queue", todo() == todo_before + 3, todo())
    con = m.db()
    cat = con.execute("SELECT id FROM categories WHERE name='Sonstiges'").fetchone()["id"]
    buy = con.execute("SELECT id FROM transactions WHERE source='bank' AND ABS(amount + 1998.5) < 0.005").fetchone()[
        "id"
    ]
    con.execute("INSERT INTO splits(tx_id,category_id,amount) VALUES(?,?,?)", (buy, cat, -1998.5))
    dep = con.execute("SELECT id FROM transactions WHERE source='bank' AND ABS(amount - 2000) < 0.005").fetchone()["id"]
    out = con.execute("SELECT id FROM transactions WHERE source='bank' AND ABS(amount + 2000) < 0.005").fetchone()["id"]
    con.execute("INSERT INTO matches(bank_tx,other_tx,kind) VALUES(?,?,'repayment')", (out, dep))
    con.commit()
    con.close()
    html = upload(c, (KONTO, NAME))
    check(
        "importing the file again removes exactly its three rows",
        fr(html, "Kontoums") == ("depotkonto", 0, 0, 3),
        fr(html, "Kontoums"),
    )
    check("bank rows as before", count("source='bank'") == bank_before, count("source='bank'"))
    check("the transfer on the checking account stays", count("source='bank' AND ABS(amount + 2000) < 0.005") == 1)
    check("review queue as before", todo() == todo_before, todo())
    check(
        "no split left behind",
        one("SELECT COUNT(*) n FROM splits WHERE tx_id NOT IN (SELECT id FROM transactions)")["n"] == 0,
    )
    check("no match left behind", one("SELECT COUNT(*) n FROM matches WHERE kind='repayment'")["n"] == 0)
    html = upload(c, (KONTO, NAME))
    check("once more: nothing left to remove", fr(html, "Kontoums") == ("depotkonto", 0, 0, 0), fr(html, "Kontoums"))
    finish()
