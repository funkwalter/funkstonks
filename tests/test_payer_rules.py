"""Rules that also ask who paid in Splitwise ("dm, bezahlt von Bob" gets
another category than "dm"): the import remembers who paid, the narrower rule
wins although it is the newer one, bank rows never match it, and the rule can
be created on the rules page and while going through open payments."""

import json

from _import_common import check, count, finish, fresh_db, george_bank, gr, m, one, q, splitwise_csv, upload

HEAD2 = "Datum,Beschreibung,Kategorien,Kosten,Währung,Anna Muster,Bob"
HEAD3 = "Datum,Beschreibung,Kategorien,Kosten,Währung,Anna Muster,Bob,Carl"
WOHNUNG = splitwise_csv(
    HEAD2,
    [
        "2026-06-05,dm drogerie,Allgemein,20.00,EUR,-10.00,10.00",  # Bob paid
        "2026-06-06,dm einkauf,Allgemein,30.00,EUR,15.00,-15.00",  # I paid
        "2026-06-07,zzkram,Allgemein,12.00,EUR,-6.00,6.00",  # Bob paid, no rule
    ],
)
FREUNDE = splitwise_csv(HEAD3, ["2026-06-08,dm fuer alle,Allgemein,30.00,EUR,-10.00,-10.00,20.00"])  # Carl paid


def cat(name):
    return one("SELECT id FROM categories WHERE name=?", name)["id"]


def sw(desc):
    r = one(
        "SELECT t.*, c.name AS cat FROM transactions t LEFT JOIN categories c ON c.id=t.category_id WHERE t.description=?",
        desc,
    )
    r["extra"] = json.loads(r["extra"] or "{}")
    return r


def test_payer_rules():
    tmp, c = fresh_db()
    con = m.db()
    con.execute("DELETE FROM rules")
    m.upsert_rule(con, "dm", cat("Kosmetik"))  # the older, plain rule
    m.upsert_rule(con, "dm", cat("Haushalt"), "Bob")  # newer, narrower
    con.commit()
    con.close()

    print("1) Two rules on the same word")
    rules = q("SELECT pattern, payer FROM rules ORDER BY id")
    check(
        "pattern + payer is its own rule",
        rules == [{"pattern": "dm", "payer": ""}, {"pattern": "dm", "payer": "Bob"}],
        rules,
    )
    con = m.db()
    m.upsert_rule(con, "DM", cat("Haushalt"), "bob")
    con.commit()
    con.close()
    check("same pattern and payer again: updated, not doubled", one("SELECT COUNT(*) n FROM rules")["n"] == 2)

    print("2) Import: who paid is remembered, the narrower rule wins")
    html = upload(
        c,
        (
            george_bank(
                [
                    ("01.05.2026", "Bank AG", "Kontofuehrung", "-0,50"),
                    ("07.06.2026", "DM DROGERIE 0123", "POS 8,00 AT K1 07.06. 10:11", "-8,00"),
                ]
            ),
            "Umsaetze_2026-06-10.csv",
        ),
        (WOHNUNG, "wohnung_2026-06-10_export.csv"),
        (FREUNDE, "freunde_2026-06-10_export.csv"),
    )
    check("three and one positions imported", gr(html, "wohnung") == (3, 0, 0) and gr(html, "freunde") == (1, 0, 0))
    bob, own, carl = sw("dm drogerie"), sw("dm einkauf"), sw("dm fuer alle")
    check("paid by Bob", bob["extra"].get("paid_by") == ["Bob"], bob["extra"])
    check("paid by myself", own["extra"].get("paid_by") == ["Anna Muster"], own["extra"])
    check("paid by Carl in the group of three", carl["extra"].get("paid_by") == ["Carl"], carl["extra"])
    check(
        "Bob's dm: Haushalt (payer rule, although newer)",
        bob["status"] == "active" and bob["cat"] == "Haushalt",
        bob["cat"],
    )
    check("Carl's dm: Kosmetik (plain rule)", carl["status"] == "active" and carl["cat"] == "Kosmetik", carl["cat"])
    check(
        "dm on the bank statement: Kosmetik - a payer rule never matches a bank row",
        one(
            "SELECT c.name cat FROM transactions t JOIN categories c ON c.id=t.category_id WHERE t.source='bank' AND t.partner LIKE 'DM %'"
        )["cat"]
        == "Kosmetik",
    )
    con = m.db()
    n_payer = len(m.rule_target_txs(con, "dm", "Bob"))
    n_plain = len(m.rule_target_txs(con, "dm"))
    con.close()
    check("retroactive targets: 1 with the payer, more without", n_payer == 1 and n_plain > n_payer, (n_payer, n_plain))

    print("3) Rules page")
    page = c.get("/rules").get_data(as_text=True)
    check("payer field in the form, payer shown at the rule", 'name="payer"' in page and "bezahlt von Bob" in page)
    r = c.post(
        "/rules", data={"pattern": "zzmarkt", "category_id": cat("Haushalt"), "payer": "Bob"}, follow_redirects=True
    )
    check(
        "rule with payer created from the form",
        one("SELECT payer FROM rules WHERE pattern='zzmarkt'")["payer"] == "Bob",
    )
    check("flash names the payer", "bezahlt von Bob" in r.get_data(as_text=True))
    rid = one("SELECT id FROM rules WHERE pattern='dm' AND payer='Bob'")["id"]
    dry = c.post(f"/rules/{rid}/apply", data={"dry": "1"}).get_json()
    check("'rückwirkend anwenden' counts only what Bob paid", dry["matched"] == 1, dry)

    print("4) Durchgehen: 'nur wenn von Bob bezahlt'")
    open_pos = sw("zzkram")
    check(
        "position without a rule waits uncategorised",
        open_pos["status"] == "active" and open_pos["cat"] is None,
        open_pos["cat"],
    )
    page = c.get(f"/review?tx={open_pos['id']}").get_data(as_text=True)
    check("checkbox offered with the payer", 'name="rule_payer" value="Bob"' in page)
    check("source shown as Splitwise", ">Splitwise</span>" in page)
    c.post(
        "/review",
        data={
            "tx_id": open_pos["id"],
            "category_id": cat("Haushalt"),
            "make_rule": "1",
            "rule_pattern": "zzkram",
            "rule_payer": "Bob",
            "correction": "1",
        },
    )
    check("rule saved with the payer", one("SELECT payer FROM rules WHERE pattern='zzkram'")["payer"] == "Bob")
    check("position categorised", sw("zzkram")["cat"] == "Haushalt")
    bank_dm = one("SELECT id FROM transactions WHERE source='bank' AND partner LIKE 'DM %'")["id"]
    check(
        "no checkbox for a bank row", 'name="rule_payer"' not in c.get(f"/review?tx={bank_dm}").get_data(as_text=True)
    )

    print("5) Rows imported before this feature learn the payer at the next import")
    con = m.db()
    for desc in ("dm drogerie", "dm fuer alle"):
        ex = sw(desc)["extra"]
        ex.pop("paid_by")
        con.execute("UPDATE transactions SET extra=? WHERE description=?", (json.dumps(ex), desc))
    con.commit()
    two = con.execute("SELECT * FROM transactions WHERE description='dm drogerie'").fetchone()
    three = con.execute("SELECT * FROM transactions WHERE description='dm fuer alle'").fetchone()
    check("meanwhile: a group of two still tells (I owe, so the other paid)", m.splitwise_payers(two) == ["Bob"])
    check("meanwhile: a bigger group does not", m.splitwise_payers(three) == [])
    con.close()
    n_before = count("source='splitwise'")
    html = upload(c, (WOHNUNG, "wohnung_2026-06-10_export.csv"), (FREUNDE, "freunde_2026-06-10_export.csv"))
    check(
        "re-import: nothing new",
        gr(html, "wohnung") == (0, 3, 0) and count("source='splitwise'") == n_before,
        gr(html, "wohnung"),
    )
    check(
        "payer filled in again",
        sw("dm drogerie")["extra"].get("paid_by") == ["Bob"] and sw("dm fuer alle")["extra"].get("paid_by") == ["Carl"],
    )
    check(
        "categories untouched by the re-import",
        sw("dm drogerie")["cat"] == "Haushalt" and sw("zzkram")["cat"] == "Haushalt",
    )
    finish()
