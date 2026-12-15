"""The year page's tiles: investments apart from the expenses, and monthly
averages without the month that is still running - the same on the
dashboard and on the investments page."""

import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from _harness import check, finish  # noqa: E402

import app as m


def near(a, b, tol=0.01):
    return abs(a - b) <= tol


def test_jahr_tiles():
    print("1) The year page")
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

    print("\n2) The same averages on the dashboard and the investments page")
    dash = c.get("/?range=2026").get_data(as_text=True)
    check("dashboard expenses a month", "Ø 300.00 € / Monat" in dash)
    check("dashboard names the reason", "Ø-Werte rechnen ohne den laufenden Monat" in dash)
    inv = c.get("/investitionen?range=2026").get_data(as_text=True)
    check("investments page a month", "Ø 250.00 €" in inv and "Ø ohne den laufenden Monat" in inv)
    one = c.get("/?month=2026-03").get_data(as_text=True)
    check("a single running month is not averaged away", "Ø-Werte rechnen" not in one)

    print("\n3) Wording")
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
    test_jahr_tiles()
