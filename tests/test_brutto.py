"""Gross salary estimated from the net one (brutto.py), the year page that
shows it, and the year page's tiles: investments apart from the expenses and
monthly averages without the month that is still running."""

import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from _harness import check, finish  # noqa: E402

import app as m
from funkstonks.brutto import estimate_gross, gross_of_net, net_of_gross


def near(a, b, tol=0.01):
    return abs(a - b) <= tol


def test_brutto():
    print("1) Net of a gross salary - worked out by hand from the 2026 tables")
    # 3,000 a month: insurance 18.07 % = 542.10; taxable 12 x 2,457.90 - 132 =
    # 29,362.80; tariff 1,690.60 + 2,211.24 - 496 = 3,405.84. Special payments
    # 6,000: insurance 17.07 % = 1,024.20; 6 % of (6,000 - 1,024.20 - 620) = 261.35.
    check("3,000 a month", near(net_of_gross(42000, 2026), 30803.41), net_of_gross(42000, 2026))
    # 1,500 a month: no unemployment contribution (15.12 %), no wage tax left
    # after the Verkehrsabsetzbetrag; special payments 3,000 at 14.12 % and 6 %.
    check("1,500 a month", near(net_of_gross(21000, 2026), 17737.42), net_of_gross(21000, 2026))
    # 7,500 a month: insurance only up to the ceiling of 6,930 (and 13,860 of
    # the special payments), the top of the taxable income at 48 %.
    check("7,500 a month, above the ceiling", near(net_of_gross(105000, 2026), 65640.57), net_of_gross(105000, 2026))
    check("2025 has its own tariff", near(net_of_gross(42000, 2025), 30710.71), net_of_gross(42000, 2025))
    check("a later year uses the newest figures", net_of_gross(42000, 2031) == net_of_gross(42000, 2026))
    check("an earlier year uses the oldest figures", net_of_gross(42000, 2019) == net_of_gross(42000, 2025))
    check("a year that is no number does not crash", net_of_gross(42000, "x") == net_of_gross(42000, 2026))
    # (below 2,630 a month the staggered unemployment contribution really
    # makes the net dip at each step - that is the law, not the model)
    nets = [net_of_gross(g, 2026) for g in range(38000, 300000, 250)]
    check("more gross is never less net", all(b >= a for a, b in zip(nets, nets[1:])))

    print("\n2) Back from the net to the gross")
    for g in (21000, 42000, 63000, 105000, 180000):
        back = gross_of_net(net_of_gross(g, 2026), 2026)
        check(f"round trip {g}", near(back, g, 0.05), back)
    check("nothing received, nothing estimated", gross_of_net(0, 2026) == 0.0 and estimate_gross(0, 5, 2026) == 0.0)
    check("no month, nothing estimated", estimate_gross(1000, 0, 2026) == 0.0)
    check("a whole year", near(estimate_gross(30803.41, 12, 2026), 42000, 0.05), estimate_gross(30803.41, 12, 2026))
    # three months of the same salary are a quarter of the yearly gross, not
    # the gross of somebody who earns 7,700 a year
    check("three months", near(estimate_gross(7700.85, 3, 2026), 10500, 0.05), estimate_gross(7700.85, 3, 2026))

    print("\n3) The year page")
    tmp = tempfile.mkdtemp()
    m.DB_PATH = os.path.join(tmp, "t.db")
    m.init_db()
    m.app.config["TESTING"] = True
    m.app.secret_key = "t"
    c = m.app.test_client()
    con = m.db()
    m.set_setting(con, "setup_done", "1")
    con.execute("INSERT OR IGNORE INTO categories(name,color,kind) VALUES('Investitionen','#123456','expense')")

    def cid(name):
        return con.execute("SELECT id FROM categories WHERE name=?", (name,)).fetchone()["id"]

    def add(day, partner, amount, cat):
        con.execute(
            """INSERT INTO transactions(source,booking_date,partner,description,amount,currency,raw_hash,status,
            category_id) VALUES('bank',?,?,?,?,'EUR',?,'active',?)""",
            (day, partner, partner, amount, f"{day}{partner}{amount}", cid(cat)),
        )

    for month in ("01", "02", "03"):
        add(f"2026-{month}-01", "Muster AG", 2566.95, "Gehalt")
    add("2026-01-15", "Markt", -300.0, "Lebensmittel")
    add("2026-02-15", "Markt", -300.0, "Lebensmittel")
    add("2026-03-10", "Markt", -100.0, "Lebensmittel")  # the newest booking: March is still running
    add("2026-01-20", "Broker", -500.0, "Investitionen")
    con.commit()
    con.close()
    html = c.get("/jahr?y=2026").get_data(as_text=True)
    kpis = html[html.index('<div class="kpis">') : html.index("Was kostet mich wieviel")]

    def tile(title):
        mo = re.search(r"<span>" + title + r"[^<]*</span>\s*(?:<a [^>]*>\s*)?<b[^>]*>\s*(-?[\d.]+) €", kpis)
        return float(mo.group(1)) if mo else None

    check("expenses without the investment", tile("Ausgaben") == 700.0, tile("Ausgaben"))
    check("the investment has its own tile", tile("Investiert") == 500.0, tile("Investiert"))
    check("the balance still subtracts both", near(tile("Saldo"), 7700.85 - 1200.0), tile("Saldo"))
    check(
        "the expenses link leaves the investment out",
        f"cat={cid_of(c, 'Investitionen')}" not in kpis.split("Investiert")[0],
    )
    table = html[html.index("Was kostet mich wieviel") :]
    table = table[: table.index("</table>")]
    check("no investment row in the cost table", "Investitionen" not in table)
    check("the table sums up to the tile", "<b>700.00 €</b>" in table)
    check("the page says what the averages leave out", "Ø ohne den laufenden Monat" in html)
    check("expenses a month from January and February only", "Ø 300.00 € / Monat" in kpis, kpis)
    # (2 x 2,566.95 - 600 - 500) / 2
    check("left over a month likewise", "Ø 2016.95 € / Monat übrig" in kpis)
    check("salary a month likewise", re.search(r"Ø Gehalt / Monat</span><b>2566.95 €", kpis) is not None)
    check("the table averages likewise", "<b>300.00 €</b>" in table)
    check("no estimate unless switched on", "brutto" not in kpis)

    print("\n4) The same averages on the dashboard and the investments page")
    dash = c.get("/?range=2026").get_data(as_text=True)
    check("dashboard expenses a month", "Ø 300.00 € / Monat" in dash)
    check("dashboard names the reason", "Ø-Werte rechnen ohne den laufenden Monat" in dash)
    inv = c.get("/investitionen?range=2026").get_data(as_text=True)
    check("investments page a month", "Ø 250.00 €" in inv and "Ø ohne den laufenden Monat" in inv)
    one = c.get("/?month=2026-03").get_data(as_text=True)
    check("a single running month is not averaged away", "Ø-Werte rechnen" not in one)

    print("\n5) The switch")
    form = {
        "action": "general",
        "income_pattern": "",
        "income_category": "Gehalt",
        "shared_name": "",
        "data_cutoff": "",
        "brutto_estimate_present": "1",
        "brutto_estimate": "1",
    }
    check("switch on the settings page", 'name="brutto_estimate"' in c.get("/einstellungen").get_data(as_text=True))
    c.post("/einstellungen", data=form)
    html = c.get("/jahr?y=2026").get_data(as_text=True)
    check("estimate shown, marked as one", "≈ 10500 € brutto in 2026 · geschätzt" in html)
    check("the year sums are untouched by it", "7700.85 €" in html)
    del form["brutto_estimate"]
    c.post("/einstellungen", data=form)
    check("switched off again", "brutto in 2026" not in c.get("/jahr?y=2026").get_data(as_text=True))

    print("\n6) Wording")
    check(
        "the full list is called what the menu calls it",
        "<h1>Alle Zahlungen</h1>" in c.get("/transactions").get_data(as_text=True),
    )
    finish()


def cid_of(client, name):
    con = m.db()
    try:
        return con.execute("SELECT id FROM categories WHERE name=?", (name,)).fetchone()["id"]
    finally:
        con.close()


if __name__ == "__main__":
    test_brutto()
