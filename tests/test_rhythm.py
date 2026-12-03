"""Recurring costs beyond monthly: half-yearly and yearly series are detected,
"Betrag / Monat" divides by 6 or 12, a forced series estimates its rhythm from
the gaps, and the rhythm can be fixed by hand on the series page (a yearly
subscription forced after its first payment has no gap to estimate from).
User 2026-10-20: "was ist mit abos, welche nicht monatlich sind, sondern zB
jaehrlich oder quartalsmaessig".
"""

import json
import re

from _harness import check, finish  # noqa: E402
from _import_common import *

from funkstonks.money import eq  # noqa: E402


def _series(con, name):
    w, p, b, s = m.recurring_groups(con)
    return next((x for x in p if x["partner"] == name), None), b, s


def test_rhythm():
    tmp, c = fresh_db()
    con = m.db()
    m.set_setting(con, "fixkosten_privat_cats", json.dumps(["Abos"]))
    abos = con.execute("SELECT id FROM categories WHERE name='Abos'").fetchone()["id"]
    con.commit()
    con.close()

    BANK = george_bank(
        [
            ("01.10.2026", "Bank AG", "Kontofuehrung", "-0,50"),  # data end 2026-10-01
            # yearly, three payments, same amount
            ("15.09.2024", "Domain Hosting AG", "Jahresrechnung", "-59,88"),
            ("15.09.2025", "Domain Hosting AG", "Jahresrechnung", "-59,88"),
            ("15.09.2026", "Domain Hosting AG", "Jahresrechnung", "-59,88"),
            # half-yearly, four payments
            ("01.03.2025", "Versicherung Muster", "Praemie", "-120,00"),
            ("01.09.2025", "Versicherung Muster", "Praemie", "-120,00"),
            ("01.03.2026", "Versicherung Muster", "Praemie", "-120,00"),
            ("01.09.2026", "Versicherung Muster", "Praemie", "-120,00"),
            # quarterly (unchanged behaviour)
            ("01.01.2026", "Zeitung Muster", "Quartal", "-30,00"),
            ("01.04.2026", "Zeitung Muster", "Quartal", "-30,00"),
            ("01.07.2026", "Zeitung Muster", "Quartal", "-30,00"),
            # yearly but cancelled: last payment 639 days before the data end
            ("01.01.2023", "Alte Software AG", "Lizenz", "-48,00"),
            ("01.01.2024", "Alte Software AG", "Lizenz", "-48,00"),
            ("01.01.2025", "Alte Software AG", "Lizenz", "-48,00"),
            # yearly with only TWO payments -> not detected, forced by hand
            ("10.05.2025", "Musik Jahresabo", "Abo", "-99,00"),
            ("10.05.2026", "Musik Jahresabo", "Abo", "-99,00"),
            # yearly with ONE payment -> forced, rhythm fixed by hand
            ("20.08.2026", "Cloud Speicher GmbH", "Jahresplan", "-23,88"),
        ]
    )
    upload(c, (BANK, "Umsaetze_2026-10-01.csv"))
    con = m.db()
    con.execute("UPDATE transactions SET category_id=? WHERE partner != 'Bank AG'", (abos,))
    con.commit()
    w, p, b, s = m.recurring_groups(con)
    con.close()
    by = {x["partner"]: x for x in p}

    print("1) Detection")
    dom = by.get("Domain Hosting AG")
    check("yearly series detected", dom is not None, list(by))
    check("interval jaehrlich, divisor 12", dom and (dom["interval"], dom["divisor"]) == ("jährlich", 12), dom)
    check("monthly = 59.88 / 12 = 4.99", dom and eq(dom["monthly"], 4.99), dom and dom["monthly"])
    check("not ended (last payment 16 days before data end)", dom and not dom["ended"], dom and dom["days_since"])
    ver = by.get("Versicherung Muster")
    check("half-yearly series detected", ver is not None and ver["interval"] == "halbjährlich", ver)
    check("monthly = 120 / 6 = 20.00", ver and eq(ver["monthly"], 20.0), ver and ver["monthly"])
    zei = by.get("Zeitung Muster")
    check(
        "quarterly still quarterly, 10.00 / month",
        zei and zei["interval"] == "quartalsweise" and eq(zei["monthly"], 10.0),
        zei,
    )
    alt = next((x for x in b if x["partner"] == "Alte Software AG"), None)
    check(
        "cancelled yearly series under 'nicht mehr aktiv'", alt is not None and alt["ended"], [x["partner"] for x in b]
    )
    check(
        "Musik (2 payments) and Cloud (1 payment) not detected",
        "Musik Jahresabo" not in by and "Cloud Speicher GmbH" not in by,
    )
    check("sum private = 4.99 + 20 + 10", eq(s["privat"], 34.99), s)

    print("\n2) interval_from_gap")
    check(
        "gap -> interval boundaries",
        [m.interval_from_gap(g) for g in (31, 60, 61, 91, 136, 137, 182, 273, 274, 365, 400)]
        == [
            "monatlich",
            "monatlich",
            "quartalsweise",
            "quartalsweise",
            "quartalsweise",
            "halbjährlich",
            "halbjährlich",
            "halbjährlich",
            "jährlich",
            "jährlich",
            "jährlich",
        ],
    )

    print("\n3) Force with two yearly payments -> rhythm estimated from the gap")
    h = c.get("/fixkosten").get_data(as_text=True)
    mkey = re.search(r'<tr class="cand-row" data-key="([^"]+)">\s*<td><a[^>]*>Musik Jahresabo', h)
    ckey = re.search(r'<tr class="cand-row" data-key="([^"]+)">\s*<td><a[^>]*>Cloud Speicher GmbH', h)
    check("both are candidates", bool(mkey) and bool(ckey), h[h.find("Vorschläge") :][:800])
    r = c.post(
        "/fixkosten/override",
        data={"key": mkey.group(1), "mode": "force", "label": "Musik Jahresabo"},
        follow_redirects=True,
    )
    h = r.get_data(as_text=True)
    check("flash names the estimated rhythm", "als laufende Kosten aufgenommen (jährlich)" in h)
    con = m.db()
    mus, _, s = _series(con, "Musik Jahresabo")
    con.close()
    check(
        "forced yearly: 99 / 12 = 8.25 per month",
        mus and mus["interval"] == "jährlich" and eq(mus["monthly"], 8.25),
        mus,
    )
    check("not ended (144 days < 1.5 * 365 + 10)", mus and not mus["ended"], mus and mus["days_since"])
    check("page shows the divisor tooltip", "Letzte Zahlung ÷ 12 (jährlich)" in h)

    print("\n4) Force with ONE payment -> monthly, then fix the rhythm by hand")
    r = c.post(
        "/fixkosten/override",
        data={"key": ckey.group(1), "mode": "force", "label": "Cloud Speicher GmbH"},
        follow_redirects=True,
    )
    h = r.get_data(as_text=True)
    check("flash says monatlich", "„Cloud Speicher GmbH“ als laufende Kosten aufgenommen (monatlich)" in h)
    con = m.db()
    cl, _, s = _series(con, "Cloud Speicher GmbH")
    con.close()
    check("counts 23.88 per month for now", cl and eq(cl["monthly"], 23.88), cl)
    h = c.get("/fixkosten/serie?key=" + ckey.group(1)).get_data(as_text=True)
    check(
        "series page has the rhythm select with 'automatisch' selected",
        'name="rhythm"' in h and 'value="" selected>automatisch' in h,
    )
    check("select offers all four intervals", all(f'value="{i}"' in h for i in m.INTERVALS), list(m.INTERVALS))
    r = c.post(
        "/fixkosten/override",
        data={
            "key": ckey.group(1),
            "mode": "rhythm",
            "rhythm": "jährlich",
            "label": "Cloud Speicher GmbH",
            "back": "/fixkosten/serie?key=" + ckey.group(1),
        },
        follow_redirects=True,
    )
    h = r.get_data(as_text=True)
    check(
        "redirected back to the series page, flash",
        "<h1>Serie: Cloud Speicher GmbH" in h and "„Cloud Speicher GmbH“: jährlich" in h,
    )
    check("select now shows jaehrlich", 'value="jährlich" selected' in h)
    con = m.db()
    cl, _, s = _series(con, "Cloud Speicher GmbH")
    row = con.execute("SELECT mode, rhythm FROM series_overrides WHERE key=?", (ckey.group(1),)).fetchone()
    con.close()
    check(
        "override row keeps mode force, rhythm jaehrlich",
        row and (row["mode"], row["rhythm"]) == ("force", "jährlich"),
        row and tuple(row),
    )
    check("now 23.88 / 12 = 1.99 per month", cl and cl["interval"] == "jährlich" and eq(cl["monthly"], 1.99), cl)
    check("still running: 42 days since, nominal cycle 365", cl and not cl["ended"], cl and cl["days_since"])
    check("sum private = 34.99 + 8.25 + 1.99", eq(s["privat"], 45.23), s)
    d = c.get("/api/period?range=all").get_json()
    check("dashboard API reachable with the new series", d is not None)

    print("\n5) Hide keeps the rhythm, rhythm '' falls back to the estimate")
    c.post("/fixkosten/override", data={"key": ckey.group(1), "mode": "hide", "label": "Cloud Speicher GmbH"})
    con = m.db()
    row = con.execute("SELECT mode, rhythm FROM series_overrides WHERE key=?", (ckey.group(1),)).fetchone()
    con.close()
    check(
        "hide carried the rhythm over", row and (row["mode"], row["rhythm"]) == ("hide", "jährlich"), row and tuple(row)
    )
    c.post("/fixkosten/override", data={"key": ckey.group(1), "mode": "force", "label": "Cloud Speicher GmbH"})
    r = c.post(
        "/fixkosten/override",
        data={"key": ckey.group(1), "mode": "rhythm", "rhythm": "", "label": "Cloud Speicher GmbH"},
        follow_redirects=True,
    )
    check("flash: automatic again", "Rhythmus wird wieder automatisch erkannt" in r.get_data(as_text=True))
    con = m.db()
    cl, _, s = _series(con, "Cloud Speicher GmbH")
    con.close()
    check("back to monthly estimate 23.88", cl and cl["interval"] == "monatlich" and eq(cl["monthly"], 23.88), cl)
    r = c.post(
        "/fixkosten/override",
        data={"key": ckey.group(1), "mode": "rhythm", "rhythm": "woechentlich"},
        follow_redirects=True,
    )
    check("unknown rhythm rejected", "FEHLER" in r.get_data(as_text=True))

    print("\n6) Rhythm on a DETECTED series (no override row yet) creates a force row")
    dkey = dom["key"]
    c.post(
        "/fixkosten/override",
        data={"key": dkey, "mode": "rhythm", "rhythm": "halbjährlich", "label": "Domain Hosting AG"},
    )
    con = m.db()
    row = con.execute("SELECT mode, rhythm FROM series_overrides WHERE key=?", (dkey,)).fetchone()
    dom2, _, s = _series(con, "Domain Hosting AG")
    con.close()
    check("row mode force", row and row["mode"] == "force", row and tuple(row))
    check(
        "detected series now counts as half-yearly: 59.88 / 6 = 9.98",
        dom2 and dom2["interval"] == "halbjährlich" and eq(dom2["monthly"], 9.98),
        dom2,
    )
    check("not flagged as forced (the detection still succeeds)", dom2 and not dom2["forced"])

    finish()
