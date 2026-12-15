""" "Alle Zahlungen" opened without a filter shows the newest year only; every
link that carries a filter (search, category, drilldown) and ?all=1 still
reach all years."""

import re

from _import_common import check, finish, fresh_db, m


def rows(html):
    return len(re.findall(r'class="tx-cat" data-tx-id="(\d+)"', html))


def test_tx_default_year():
    tmp, c = fresh_db()
    con = m.db()
    for i, (day, partner) in enumerate(
        [
            ("2025-03-10", "Altes Abo"),
            ("2025-11-20", "Altes Abo"),
            ("2026-01-05", "Neues Abo"),
            ("2026-06-15", "Neues Abo"),
            ("2026-06-16", "Laden"),
        ]
    ):
        con.execute(
            "INSERT INTO transactions(source,booking_date,partner,description,amount,currency,raw_hash) "
            "VALUES('bank',?,?,'x',-10,'EUR',?)",
            (day, partner, f"h{i}"),
        )
    con.commit()
    con.close()

    page = c.get("/transactions").get_data(as_text=True)
    check("without a filter: the three rows of the newest year", rows(page) == 3, rows(page))
    check("the period is shown and can be lifted", 'id="tx-period"' in page and "/transactions?all=1" in page)
    check("the sum counts those three", "(3 zählende Zeilen" in page)
    page = c.get("/transactions?all=1").get_data(as_text=True)
    check("?all=1: all five rows, no period", rows(page) == 5 and 'id="tx-period"' not in page, rows(page))
    check("a search reaches every year", rows(c.get("/transactions?q=Altes").get_data(as_text=True)) == 2)
    check("a month still works", rows(c.get("/transactions?month=2025-03").get_data(as_text=True)) == 1)
    check("an explicit year still works", rows(c.get("/transactions?year=2025").get_data(as_text=True)) == 2)
    page = c.get("/transactions?cat=none").get_data(as_text=True)
    check("a category link is not narrowed", rows(page) == 5, rows(page))
    con = m.db()
    con.execute("DELETE FROM transactions")
    con.commit()
    con.close()
    check("empty database: the page still loads", c.get("/transactions").status_code == 200)
    finish()
