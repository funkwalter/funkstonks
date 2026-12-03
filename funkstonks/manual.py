"""Payments entered by hand (user 2026-11-02): an income or expense that is
in no export - cash, a second account, a side income. Source 'manual', its
own hash (never an import hash), so no import ever creates, touches or
removes such a row; cleanup_before_start skips the source as well.

Two additions (owner 2026-12-03, about meal vouchers that arrive every
quarter on an account of their own and are spent on groceries: "das eine
ist einnahmen und geht 1:1 auf lebensmittel ... ich würde das gerne
irgendwo mitpflegen, damit das bei ein und ausgaben ordentlich miterfasst
wird"): an entry can carry a counter booking - the same amount with the
opposite sign in a second category, so income and expense both show and
the balance stays - and it can repeat every N months (manual_series)."""

import calendar
import json
import uuid
from datetime import date

from .config import BadInput
from .money import is_zero, q
from .parsing import parse_date
from .rules import tx_hash

MANUAL_SOURCE = "manual"
PAIR_KEY = "manual_pair"  # extra of both rows of an entry with counter booking: their shared id
SERIES_KEY = "manual_series"  # extra of a row a repetition created: manual_series.id
REPEATS = {1: "monatlich", 3: "alle 3 Monate", 6: "halbjährlich", 12: "jährlich"}
COUNTER_NOTE = "Gegenbuchung"


def add_manual_tx(con, booking_date, partner, description, amount, category_id=None, extra=None, note=""):
    """Insert one hand-entered row and return its id. `amount` is signed
    (negative = expense); the date may come in any of the import formats.
    Without a category the row lands in the review queue like an imported
    one. Rules are NOT applied - the user chose the category just now."""
    day = parse_date(booking_date) if booking_date else date.today().isoformat()
    if not day:
        raise BadInput("Datum nicht lesbar (z.B. 2026-11-02 oder 02.11.2026).")
    if amount is None or is_zero(amount):
        raise BadInput("Betrag fehlt oder ist 0.")
    partner = (partner or "").strip()
    description = (description or "").strip()
    if not partner and not description:
        raise BadInput("Partner oder Beschreibung angeben.")
    cur = con.execute(
        "INSERT INTO transactions(source,booking_date,partner,description,amount,category_id,status,raw_hash,"
        "extra,note) VALUES(?,?,?,?,?,?,'active',?,?,?)",
        (
            MANUAL_SOURCE,
            day,
            partner,
            description,
            q(amount),
            category_id,
            tx_hash(MANUAL_SOURCE, uuid.uuid4().hex),
            json.dumps(extra or {}, ensure_ascii=False),
            note,
        ),
    )
    return cur.lastrowid


def add_manual_entry(
    con,
    booking_date,
    partner,
    description,
    amount,
    category_id=None,
    paired=False,
    counter_category_id=None,
    series=None,
):
    """One entry of the form: the row itself and, with `paired`, its counter
    booking - the same amount with the opposite sign in
    `counter_category_id` (a voucher: income, spent at once on groceries).
    Both rows carry the same PAIR_KEY and are deleted together. `series` is
    the manual_series row that creates this entry, if any. Returns the ids."""
    if paired and counter_category_id is not None and counter_category_id == category_id:
        raise BadInput("Die Gegenbuchung braucht eine andere Kategorie als die Zahlung selbst.")
    extra, notes = {}, []
    if series is not None:
        extra[SERIES_KEY] = series["id"]
        notes.append(f"wiederholt sich {REPEATS.get(series['every_months'], '')}".strip())
    if paired:
        extra[PAIR_KEY] = uuid.uuid4().hex
    note = " · ".join(notes)
    ids = [add_manual_tx(con, booking_date, partner, description, amount, category_id, extra, note)]
    if paired:
        counter_note = " · ".join([COUNTER_NOTE] + notes)
        ids.append(
            add_manual_tx(con, booking_date, partner, description, -amount, counter_category_id, extra, counter_note)
        )
    return ids


def _occurrence(start, k, every):
    """Date of the k-th repetition: same day of the month, clamped to the
    month's last day (the 31st becomes the 30th or 28th)."""
    years, month0 = divmod(start.month - 1 + k * every, 12)
    year, month = start.year + years, month0 + 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def next_occurrence(series):
    """ISO date of the next entry a repetition will create."""
    start = date.fromisoformat(series["start_date"])
    k = 0
    while _occurrence(start, k, series["every_months"]).isoformat() <= (series["last_date"] or ""):
        k += 1
    return _occurrence(start, k, series["every_months"]).isoformat()


def add_manual_series(
    con,
    booking_date,
    every_months,
    partner,
    description,
    amount,
    category_id=None,
    paired=False,
    counter_category_id=None,
):
    """Remember an entry that repeats every `every_months` months from
    `booking_date` on. Creates nothing yet - apply_manual_series() does."""
    if every_months not in REPEATS:
        raise BadInput("Diese Wiederholung gibt es nicht.")
    day = parse_date(booking_date) if booking_date else date.today().isoformat()
    if not day:
        raise BadInput("Datum nicht lesbar (z.B. 2026-11-02 oder 02.11.2026).")
    if amount is None or is_zero(amount):
        raise BadInput("Betrag fehlt oder ist 0.")
    partner, description = (partner or "").strip(), (description or "").strip()
    if not partner and not description:
        raise BadInput("Partner oder Beschreibung angeben.")
    if paired and counter_category_id is not None and counter_category_id == category_id:
        raise BadInput("Die Gegenbuchung braucht eine andere Kategorie als die Zahlung selbst.")
    return con.execute(
        "INSERT INTO manual_series(start_date,every_months,partner,description,amount,category_id,paired,"
        "counter_category_id) VALUES(?,?,?,?,?,?,?,?)",
        (day, every_months, partner, description, q(amount), category_id, 1 if paired else 0, counter_category_id),
    ).lastrowid


def apply_manual_series(con, today=None):
    """Create every due entry of the running repetitions (at start-up, with
    every import and right after one is entered). An occurrence is created
    exactly once - `last_date` moves on - so a row the user deleted does
    not come back. Returns the number of entries created."""
    today = today or date.today()
    n = 0
    for s in con.execute("SELECT * FROM manual_series WHERE ended=0 ORDER BY id").fetchall():
        start, last, k = date.fromisoformat(s["start_date"]), s["last_date"] or "", 0
        while True:
            day = _occurrence(start, k, s["every_months"])
            if day > today:
                break
            if day.isoformat() > last:
                add_manual_entry(
                    con,
                    day.isoformat(),
                    s["partner"],
                    s["description"],
                    s["amount"],
                    s["category_id"],
                    bool(s["paired"]),
                    s["counter_category_id"],
                    series=s,
                )
                last = day.isoformat()
                n += 1
            k += 1
        if last != (s["last_date"] or ""):
            con.execute("UPDATE manual_series SET last_date=? WHERE id=?", (last, s["id"]))
    return n


def manual_series_rows(con):
    """The running repetitions for the list under the form."""
    out = []
    for s in con.execute(
        "SELECT s.*, c.name cat, cc.name counter_cat FROM manual_series s "
        "LEFT JOIN categories c ON c.id=s.category_id LEFT JOIN categories cc ON cc.id=s.counter_category_id "
        "WHERE s.ended=0 ORDER BY s.start_date, s.id"
    ):
        row = dict(s)
        row["rhythm"] = REPEATS.get(s["every_months"], "")
        row["next"] = next_occurrence(s)
        row["n"] = con.execute(
            "SELECT COUNT(*) FROM transactions WHERE source=? AND amount*?>0 AND json_extract(extra, '$.' || ?)=?",
            (MANUAL_SOURCE, s["amount"], SERIES_KEY, s["id"]),
        ).fetchone()[0]
        out.append(row)
    return out


def end_manual_series(con, series_id):
    """Stop a repetition; what it created so far stays."""
    if not con.execute("UPDATE manual_series SET ended=1 WHERE id=? AND ended=0", (series_id,)).rowcount:
        raise BadInput("Diese Wiederholung gibt es nicht (mehr).")


def delete_manual_tx(con, tx_id):
    """Remove a hand-entered row for good (imported rows are only excluded,
    never deleted - the next import would bring them back). Splits and
    matches go with it, and so does the counter booking of the same entry
    (one without the other would shift the balance). Returns the number of
    rows deleted."""
    row = con.execute("SELECT source, extra FROM transactions WHERE id=?", (tx_id,)).fetchone()
    if row is None:
        raise BadInput("Diese Zahlung gibt es nicht (mehr).")
    if row["source"] != MANUAL_SOURCE:
        raise BadInput("Nur von Hand erfasste Zahlungen lassen sich löschen – importierte mit ✕ ausschließen.")
    ids = [tx_id]
    pair = json.loads(row["extra"] or "{}").get(PAIR_KEY)
    if pair:
        ids = [
            r["id"]
            for r in con.execute(
                "SELECT id FROM transactions WHERE source=? AND json_extract(extra, '$.' || ?)=?",
                (MANUAL_SOURCE, PAIR_KEY, pair),
            )
        ]
    for i in ids:
        con.execute("DELETE FROM matches WHERE bank_tx=? OR other_tx=?", (i, i))
        con.execute("DELETE FROM splits WHERE tx_id=?", (i,))
        con.execute("DELETE FROM transactions WHERE id=?", (i,))
    return len(ids)
