"""A shared fixed cost the OTHER one pays (owner 2026-12-05).

The flatmate transfers the rent and enters it in Splitwise; this user pays
her half back with settle-up transfers. Her database has the rent set up as a
shared fixed cost (the setup suggests it). Until 2026-12-05 her share stayed
`info` ("already counted via the reduced bank booking" - a booking only the
payer has) and the transfers are settlements: the rent counted nowhere.
"""

import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from _harness import check, finish  # noqa: E402

import app as m
from funkstonks import views_import, web


def test_fixed_other_payer():
    tmp = tempfile.mkdtemp()
    m.DB_PATH = os.path.join(tmp, "t.db")
    m.init_db()
    con = m.db()
    m.set_setting(con, "setup_done", "1")
    m.set_setting(con, "sources", '["bank","splitwise"]')
    m.set_setting(con, "splitwise_name", "Anna Muster")
    m.set_setting(con, "fixed_cost_group", "wg")

    def cid(name):
        return con.execute("SELECT id FROM categories WHERE name=?", (name,)).fetchone()["id"]

    woh, vers = cid("Wohnung"), cid("Versicherung")
    con.execute("INSERT INTO fixed_costs(pattern,category_id,share_percent,sw_keyword) VALUES('miete',?,50,'')", (woh,))
    con.execute(
        "INSERT INTO fixed_costs(pattern,category_id,share_percent,sw_keyword) VALUES('Versicherung Muster',?,50,'polizze')",
        (vers,),
    )

    def bank(day, partner, amount, key):
        con.execute(
            "INSERT INTO transactions(source,booking_date,partner,description,amount,currency,raw_hash,status)"
            " VALUES('bank',?,?,'Zahlung',?,'EUR',?,'active')",
            (day, partner, amount, key),
        )

    def sw(day, desc, bal, cost, key, payment=False):
        ex = {"cost": cost, "bal": bal, "members": ["Bob"], "is_payment": payment}
        con.execute(
            "INSERT INTO transactions(source,booking_date,partner,description,amount,currency,raw_hash,status,extra)"
            " VALUES('splitwise',?,'wg',?,?,'EUR',?,'info',?)",
            (day, desc, bal, key, json.dumps(ex)),
        )

    def row(key):
        return con.execute("SELECT * FROM transactions WHERE raw_hash=?", (key,)).fetchone()

    def expenses():
        _inc, exp = m.summarize(m.stats_transactions(con))
        return round(sum(v for v, _ in exp.values()), 2)

    bank("2026-05-20", "Start", -1.0, "b0")
    con.execute("UPDATE transactions SET category_id=? WHERE raw_hash='b0'", (cid("Sonstiges"),))
    # June: Bob pays the rent, I transfer my half to him
    sw("2026-06-01", "miete", -450.0, 900.0, "rent-other")
    sw("2026-06-03", "Anna M. zahlte Bob", 450.0, 450.0, "pay1", payment=True)
    bank("2026-06-03", "Bob Beispiel", -450.0, "transfer")
    # a second fixed cost Bob pays, found by its Splitwise keyword
    sw("2026-06-05", "Polizze Haushalt", -10.0, 20.0, "ins-other")
    # July: I pay the rent myself, Bob owes me his half
    bank("2026-07-01", "Miete Hausverwaltung Muster", -900.0, "rent-own-bank")
    sw("2026-07-01", "miete", 450.0, 900.0, "rent-own")
    con.commit()

    print("1) The share of a fixed cost someone else paid is an expense")
    n = views_import._run_automations(con)
    r = row("rent-other")
    check("rent share is active", r["status"] == "active", r["status"])
    check("category of the fixed cost", r["category_id"] == woh, r["category_id"])
    check("note names the payer", r["note"] == "bezahlt von Bob", r["note"])
    check("counted as promoted", n["promoted"] == 2, n["promoted"])
    r = row("ins-other")
    check(
        "keyword match: active with the category of its fixed cost", (r["status"], r["category_id"]) == ("active", vers)
    )
    t = row("transfer")
    check("the transfer to the payer is a settlement, not an expense", t["status"] == "excluded", t["status"])

    print("2) The payer's side is unchanged")
    r = row("rent-own")
    check("own rent position stays info", r["status"] == "info", r["status"])
    check("and still is a shared fixed-cost position", m.is_shared_fixed_cost_position(con, r))
    check("the other one's is not", not m.is_shared_fixed_cost_position(con, row("rent-other")))
    b = row("rent-own-bank")
    check("own bank booking halved", b["effective_amount"] == -450.0, b["effective_amount"])
    check("on the category of the fixed cost", b["category_id"] == woh, b["category_id"])

    print("3) Sums: 1 + 450 (June share) + 10 + 450 (July, halved)")
    check("expenses", expenses() == 911.0, expenses())

    print("4) Idempotent: a second run neither demotes nor promotes")
    n = views_import._run_automations(con)
    check("nothing reconciled", n["recon"] == 0, n["recon"])
    check("nothing promoted", n["promoted"] == 0, n["promoted"])
    check("expenses unchanged", expenses() == 911.0, expenses())

    print("5) A category set by hand survives the next run")
    con.execute("UPDATE transactions SET category_id=?, note='' WHERE raw_hash='rent-other'", (cid("Sonstiges"),))
    con.commit()
    views_import._run_automations(con)
    check("still the manual category", row("rent-other")["category_id"] == cid("Sonstiges"))

    print("6) The start of the app promotes too - nobody has to import a file for it")
    sw("2026-08-01", "miete", -450.0, 900.0, "rent-aug")
    sw("2026-09-01", "miete", -450.0, 900.0, "rent-sep")
    con.commit()
    check("two shares promoted at start", web._promote_shares_at_start() == 2)
    check(
        "both active on the fixed cost's category", {row(k)["category_id"] for k in ("rent-aug", "rent-sep")} == {woh}
    )
    check("a second start changes nothing", web._promote_shares_at_start() == 0)
    check("the manual category survives the start", row("rent-other")["category_id"] == cid("Sonstiges"))

    print("7) The rent someone else pays is a recurring cost")
    rent = [s for s in m.detect_recurring(con) if s["key"] == "fixed:miete"]
    check("one series for the fixed cost", len(rent) == 1, [s["key"] for s in m.detect_recurring(con)])
    ids = set(rent[0]["ids"]) if rent else set()
    shares = {row(k)["id"] for k in ("rent-other", "rent-aug", "rent-sep")}
    check("made of the Splitwise shares", shares <= ids, (shares, ids))
    check("the position paid by the user himself is not in it", row("rent-own")["id"] not in ids)
    con.close()
    finish()
