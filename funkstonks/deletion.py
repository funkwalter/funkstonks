"""Deleting a payment for good - also an imported one (owner 2026-12-15: "i
want to be able to delete entries if not needed or i cleaned them up
somewhere else").

Until then only hand-entered rows could go, imported ones were excluded with
✕: the next import of the same file would have brought a deleted row back.
Now its hash is remembered in `deleted_tx`, and every importer skips a hash
it finds there. The row itself is really removed - nothing in the app has to
learn a new status - after everything attached to it is undone: an expense
it lowered counts in full again, an account debit netted against it counts
again. `deleted_tx` is also the way back: taking a hash out of it lets the
next import of the file create the row again."""

from datetime import date

from .config import BadInput
from .importers import unlink_splitwise_position
from .manual import MANUAL_SOURCE, delete_manual_tx
from .repay import POOL_KEY, auto_link_repayments, release_repayment


def _detach(con, row):
    """Undo what hangs on a row before it goes: repayments in both
    directions, Splitwise shares in both directions, and the netting of a
    PayPal or card receipt against its account debit."""
    i = row["id"]
    # an incoming payment that lowered expenses (linked or in a yearly pot)
    if (
        POOL_KEY in (row["extra"] or "")
        or con.execute("SELECT 1 FROM matches WHERE other_tx=? AND kind='repayment'", (i,)).fetchone()
    ):
        release_repayment(con, i)
    # an expense that was lowered: each repayment is a credit of its own again
    # (the automation that runs afterwards finds it a new expense, if any)
    for m in con.execute("SELECT DISTINCT other_tx FROM matches WHERE bank_tx=? AND kind='repayment'", (i,)).fetchall():
        release_repayment(con, m["other_tx"])
    # a Splitwise position that lowered a booking - or the booking itself
    if row["source"] == "splitwise":
        unlink_splitwise_position(con, i)
    for m in con.execute(
        "SELECT DISTINCT other_tx FROM matches WHERE bank_tx=? AND kind='splitwise_share'", (i,)
    ).fetchall():
        unlink_splitwise_position(con, m["other_tx"])
    # a PayPal/card receipt: the account debit counts again once nothing else
    # is netted against it (a card statement keeps its other items)
    for m in con.execute("SELECT bank_tx FROM matches WHERE other_tx=? AND kind IN ('paypal','card')", (i,)).fetchall():
        others = con.execute(
            "SELECT COUNT(*) FROM matches WHERE bank_tx=? AND other_tx!=? AND kind IN ('paypal','card')",
            (m["bank_tx"], i),
        ).fetchone()[0]
        if not others:
            con.execute(
                "UPDATE transactions SET status='active', category_id=NULL, note='' WHERE id=? AND status='excluded'",
                (m["bank_tx"],),
            )


def delete_tx(con, tx_id):
    """Remove one payment for good, whatever its source. A hand-entered one
    goes as before (with its counter booking, delete_manual_tx); an imported
    one leaves its hash in `deleted_tx` so that no import brings it back.
    Returns the number of rows deleted."""
    row = con.execute("SELECT * FROM transactions WHERE id=?", (tx_id,)).fetchone()
    if row is None:
        raise BadInput("Diese Zahlung gibt es nicht (mehr).")
    _detach(con, row)
    if row["source"] == MANUAL_SOURCE:
        n = delete_manual_tx(con, tx_id)
    else:
        con.execute("DELETE FROM matches WHERE bank_tx=? OR other_tx=?", (tx_id, tx_id))
        con.execute("DELETE FROM splits WHERE tx_id=?", (tx_id,))
        con.execute("DELETE FROM transactions WHERE id=?", (tx_id,))
        if row["raw_hash"]:
            con.execute(
                "INSERT OR REPLACE INTO deleted_tx(raw_hash,source,booking_date,partner,description,amount,deleted_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (
                    row["raw_hash"],
                    row["source"],
                    row["booking_date"],
                    row["partner"] or "",
                    row["description"] or "",
                    row["amount"],
                    date.today().isoformat(),
                ),
            )
        n = 1
    auto_link_repayments(con)  # a yearly pot spreads over what is left, a freed repayment finds its expense
    return n


def deleted_rows(con):
    """What was deleted, newest first - for the list in the settings."""
    return con.execute("SELECT * FROM deleted_tx ORDER BY deleted_at DESC, booking_date DESC").fetchall()


def restore_deleted(con, raw_hash):
    """Forget that a row was deleted: the next import of its file creates
    it again. Returns whether there was such an entry."""
    return con.execute("DELETE FROM deleted_tx WHERE raw_hash=?", (raw_hash,)).rowcount > 0
