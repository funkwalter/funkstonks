"""Repayments: offset an incoming payment against an expense (manually and via
repay_rules), undo."""

import json
from datetime import date, timedelta

from .config import BadInput
from .db import system_cat_id
from .money import EPS, cents, eq, q
from .stats import eff

# An incoming payment (a friend transfers his share, an insurer reimburses, a
# merchant refunds) is linked to one or more expenses: the expense then counts
# only with the remainder (effective_amount), the credit itself becomes
# 'excluded' and gets the system category "Rueckzahlung". Before, the only
# option was to put the credit into the same category - correct in total, but
# neither per booking nor in "Laufende Kosten" (Spotify showed 20.99 there
# instead of the own share). User request 2026-10-10. Same delta model as
# splitwise_share: matches.amount = what this link changed on the expense, so
# that several repayments (and a Splitwise share) can stack on the same expense
# and be undone individually.

REPAY_NOTE = "Rückzahlung verknüpft"


def repayment_candidates_sql():
    """Expenses a repayment may be booked against: counting bank/PayPal/card
    bookings with a negative (remaining) amount, no split payments (their
    amount lives in the split parts, effective_amount would be ignored there)."""
    return (
        "status='active' AND source IN ('bank','paypal','card','manual') "
        "AND COALESCE(effective_amount, amount) < -0.004 "
        "AND id NOT IN (SELECT tx_id FROM splits)"
    )


def link_repayment(con, in_id, tx_ids, manual=True):
    """Distribute the incoming payment `in_id` over the expenses `tx_ids`.

    Distribution is proportional to each expense's open remainder (the last
    one gets the rounding remainder); no expense is pushed below 0. If the
    open remainder of all chosen expenses does not cover the whole credit,
    NOTHING happens and a BadInput is raised - better the user picks one more
    expense than a remainder silently vanishing somewhere.
    Returns the list (expense_id, delta)."""
    inc = con.execute("SELECT * FROM transactions WHERE id=?", (in_id,)).fetchone()
    if not inc or inc["source"] not in ("bank", "paypal", "card", "manual") or inc["amount"] <= EPS:
        raise BadInput("Nur eine eingehende Konto-, PayPal- oder Kartenzahlung kann eine Rückzahlung sein.")
    if inc["status"] != "active":
        raise BadInput("Diese Zahlung zählt gerade nicht (ausgeschlossen oder schon verknüpft).")
    if con.execute("SELECT 1 FROM matches WHERE other_tx=? AND kind='repayment'", (in_id,)).fetchone():
        raise BadInput("Diese Zahlung ist schon als Rückzahlung verknüpft – erst aufheben.")
    ids = []
    for i in tx_ids:
        if str(i).strip().isdigit() and int(i) not in ids:
            ids.append(int(i))
    if not ids:
        raise BadInput("Keine Ausgabe gewählt.")
    ph = ",".join("?" * len(ids))
    exps = con.execute(
        "SELECT * FROM transactions WHERE id IN ("
        + ph
        + ") AND "
        + repayment_candidates_sql()
        + " ORDER BY booking_date, id",
        ids,
    ).fetchall()
    if len(exps) != len(ids) or in_id in ids:
        raise BadInput(
            "Mindestens eine gewählte Zahlung ist keine offene Ausgabe (aufgeteilt, "
            "ausgeschlossen oder schon komplett zurückgezahlt)."
        )
    rest = {e["id"]: q(-eff(e)) for e in exps}
    total_rest = q(sum(rest.values()))
    amt = q(inc["amount"])
    if amt > total_rest + EPS:
        raise BadInput(
            f"Die Rückzahlung ({amt:.2f} €) ist höher als der offene Betrag der gewählten "
            f"Ausgabe{'n' if len(exps) > 1 else ''} ({total_rest:.2f} €) – eine Ausgabe mehr auswählen."
        )
    parts, given = [], 0.0
    for i, e in enumerate(exps):
        if i == len(exps) - 1:
            part = q(amt - given)
        else:
            part = min(q(amt * rest[e["id"]] / total_rest), rest[e["id"]])
        given = q(given + part)
        parts.append([e, part])
    # The rounding remainder must not push the last expense below 0 - then
    # shift it to an expense with room (with a single expense the check above
    # already covers this).
    over = q(parts[-1][1] - rest[parts[-1][0]["id"]])
    if over > EPS:
        parts[-1][1] = rest[parts[-1][0]["id"]]
        for p in parts[:-1]:
            room = q(rest[p[0]["id"]] - p[1])
            take = min(room, over)
            p[1] = q(p[1] + take)
            over = q(over - take)
            if over <= EPS:
                break
    how = "manuell" if manual else "automatisch"
    done = []
    for e, part in parts:
        if part <= EPS:
            continue
        new_eff = q(eff(e) + part)
        tag = f"{REPAY_NOTE} ({how}, −{part:.2f} €)"
        note = tag if not (e["note"] or "") else (e["note"] + " · " + tag)
        con.execute("UPDATE transactions SET effective_amount=?, note=? WHERE id=?", (new_eff, note[:300], e["id"]))
        con.execute(
            "INSERT INTO matches(bank_tx, other_tx, kind, amount) VALUES(?,?,'repayment',?)", (e["id"], in_id, part)
        )
        done.append((e, part))
    ex = json.loads(inc["extra"] or "{}")
    ex["repay_prev"] = {"category_id": inc["category_id"]}
    targets = ", ".join((e["partner"] or e["description"] or "")[:30] for e, _ in done)
    con.execute(
        "UPDATE transactions SET status='excluded', category_id=?, note=?, extra=? WHERE id=?",
        (
            system_cat_id(con, "Rückzahlung"),
            f"Rückzahlung für: {targets}"[:300],
            json.dumps(ex, ensure_ascii=False),
            in_id,
        ),
    )
    return [(e["id"], p) for e, p in done]


def unlink_repayment(con, in_id):
    """Completely undo the repayment link of an incoming payment: every expense
    gets its delta back (without further links and without a fixed-cost
    reduction it lands at amount again -> effective_amount NULL), the credit
    becomes active again with its former category."""
    inc = con.execute("SELECT * FROM transactions WHERE id=?", (in_id,)).fetchone()
    if not inc:
        return 0
    n = 0
    for m in con.execute(
        "SELECT id, bank_tx, amount FROM matches WHERE other_tx=? AND kind='repayment'", (in_id,)
    ).fetchall():
        e = con.execute("SELECT * FROM transactions WHERE id=?", (m["bank_tx"],)).fetchone()
        if e is None:
            continue
        new_eff = q(eff(e) - (m["amount"] or 0))
        others = con.execute("SELECT COUNT(*) FROM matches WHERE bank_tx=? AND id!=?", (e["id"], m["id"])).fetchone()[0]
        # remove exactly this link's note part, the others stay
        parts = [p for p in (e["note"] or "").split(" · ") if p]
        tag_amt = f"−{(m['amount'] or 0):.2f} €"
        idx = next(
            (i for i, p in enumerate(parts) if p.startswith(REPAY_NOTE) and tag_amt in p),
            next((i for i, p in enumerate(parts) if p.startswith(REPAY_NOTE)), None),
        )
        if idx is not None:
            parts.pop(idx)
        note = " · ".join(parts)
        if not others and eq(new_eff, e["amount"]):
            con.execute("UPDATE transactions SET effective_amount=NULL, note=? WHERE id=?", (note, e["id"]))
        else:
            con.execute("UPDATE transactions SET effective_amount=?, note=? WHERE id=?", (new_eff, note, e["id"]))
        n += 1
    con.execute("DELETE FROM matches WHERE other_tx=? AND kind='repayment'", (in_id,))
    if n:
        ex = json.loads(inc["extra"] or "{}")
        prev = ex.pop("repay_prev", None) or {}
        con.execute(
            "UPDATE transactions SET status='active', category_id=?, note='', extra=? WHERE id=?",
            (prev.get("category_id"), json.dumps(ex, ensure_ascii=False), in_id),
        )
    return n


def is_repayment_linked(con, tx_id):
    return con.execute("SELECT 1 FROM matches WHERE other_tx=? AND kind='repayment'", (tx_id,)).fetchone() is not None


# ------------------------------------------------------------------ yearly pot
# Owner 2026-12-03, about four friends paying monthly and one paying yearly
# for the same subscription: "ich möchte die monatszahler ... und den
# jahreszahler nicht mit einzelnen posten verknüpfen. sondern einfach
# innerhalb eines jahres alles in einen topf. wann das geld kommt ist ja
# egal, einfach nur, dass es passt." A rule with pool=1 therefore does not
# look for the one expense a transfer belongs to: everything its senders pay
# in a calendar year is one sum, spread over that year's expenses of the
# series in proportion to what each still costs. It is recomputed whenever
# the automation runs, so a transfer that arrives in November also lowers
# January - and money that arrives before its expenses exist waits in the pot.
#
# What enters a pot by itself (owner 2026-12-03, the day the pot went out: a
# 70 EUR transfer that had nothing to do with the subscription came from a
# sender a name rule also matched, and emptied his share to 0 - "die zahlung
# über 70 wurde ja nicht daraufhin verbucht? das war ganz was anderes"):
# only a transfer that could be a share - not larger than one debit of the
# series - or that names the series in its text. Anything else from the
# same sender stays what it was until the owner puts it in himself, and
# every transfer can be taken out again for good (HAND_KEY).
POOL_KEY = "repay_pool"  # extra of an incoming payment in a pot: the pot's out_pattern (lowercased)
HAND_KEY = "pot_by_hand"  # extra: the owner's own decision about a transfer, {"pot": out_pattern, "in": bool}


def release_repayment(con, in_id):
    """unlink_repayment() plus what a pot adds to a transfer: the marker in
    `extra` and the state of the part that waits for an expense (it counts
    as a credit of its own until then, see _pool_year). Returns the number
    of dissolved links, at least 1 for a transfer that only waited."""
    n = unlink_repayment(con, in_id)
    inc = con.execute("SELECT status, extra FROM transactions WHERE id=?", (in_id,)).fetchone()
    if inc is None:
        return n
    ex = json.loads(inc["extra"] or "{}")
    if POOL_KEY not in ex:
        return n
    ex.pop(POOL_KEY)
    if n:  # unlink_repayment already gave it back its status and category
        con.execute(
            "UPDATE transactions SET effective_amount=NULL, extra=? WHERE id=?",
            (json.dumps(ex, ensure_ascii=False), in_id),
        )
    else:
        prev = ex.pop("repay_prev", None) or {}
        con.execute(
            "UPDATE transactions SET status='active', category_id=?, effective_amount=NULL, note='', extra=? WHERE id=?",
            (prev.get("category_id"), json.dumps(ex, ensure_ascii=False), in_id),
        )
    return max(n, 1)


def _pots(con):
    """{out_pattern: [in_pattern, ...]} of the pooled rules, lowercased."""
    pots = {}
    for r in con.execute("SELECT in_pattern, out_pattern FROM repay_rules WHERE pool=1 ORDER BY id"):
        ip, op = (r["in_pattern"] or "").lower().strip(), (r["out_pattern"] or "").lower().strip()
        if ip and op:
            pots.setdefault(op, []).append(ip)
    return pots


def pot_names(con):
    """The yearly pots a single transfer can be put into, for the repayment
    page: [{"key": lowercased pattern, "name": as the rule spells it}]."""
    out = {}
    for r in con.execute("SELECT out_pattern FROM repay_rules WHERE pool=1 ORDER BY id"):
        name = (r["out_pattern"] or "").strip()
        if name:
            out.setdefault(name.lower(), name)
    return [{"key": k, "name": v} for k, v in out.items()]


def put_into_pot(con, in_id, out_pattern):
    """One incoming payment into the yearly pot of a series, without a rule
    for its sender. Whatever it was linked to before is dissolved first.
    Returns True when the pot took it."""
    op = (out_pattern or "").lower().strip()
    if op not in _pots(con):
        raise BadInput("Diese Serie hat (noch) keinen Jahrestopf.")
    release_repayment(con, in_id)
    set_pot_choice(con, in_id, op, True)
    auto_link_repayments(con)
    ex = json.loads(con.execute("SELECT extra FROM transactions WHERE id=?", (in_id,)).fetchone()["extra"] or "{}")
    return ex.get(POOL_KEY) == op


def _hay(t):
    return ((t["partner"] or "") + " " + (t["description"] or "")).lower()


def _pot_candidates(con, op, ins):
    """(expenses, [(transfer, state)]) of one pot over all years. Expenses:
    counting, unsplit debits containing the pot's pattern. Transfers: every
    incoming payment from one of its senders - and every single transfer the
    owner put in himself, whoever sent it (owner 2026-12-15: someone pays his
    share once a year, no rule should ever wait for him) - with what the pot
    does with it:

    in    part of the pot
    out   taken out by the owner - stays out
    big   larger than any debit of the series and without the series in its
          text: probably something else, left alone until the owner decides
    busy  not available (linked to other expenses, excluded by hand)"""
    debits = [
        e
        for e in con.execute(
            "SELECT * FROM transactions WHERE status='active' AND source IN ('bank','paypal','card','manual') "
            "AND amount < -0.004 AND id NOT IN (SELECT tx_id FROM splits) ORDER BY booking_date, id"
        )
        if op in _hay(e)
    ]
    ids = {e["id"] for e in debits}
    largest = max((cents(-e["amount"]) for e in debits), default=0)
    linked = {}
    for r in con.execute("SELECT bank_tx, other_tx FROM matches WHERE kind='repayment'"):
        linked.setdefault(r["other_tx"], set()).add(r["bank_tx"])
    out = []
    for t in con.execute(
        "SELECT * FROM transactions WHERE source IN ('bank','paypal','card','manual') AND amount > 0.004 "
        "AND status IN ('active','excluded') ORDER BY booking_date, id"
    ):
        hay = _hay(t)
        ex = json.loads(t["extra"] or "{}")
        hand = ex.get(HAND_KEY) or {}
        hand = hand if hand.get("pot") == op else {}
        if not (hand.get("in") or any(ip in hay for ip in ins)):
            continue
        in_pot = ex.get(POOL_KEY) == op
        ours = t["id"] in linked and linked[t["id"]] <= ids  # linked - by rule or by hand - only to this series
        free = t["status"] == "active" and t["id"] not in linked
        if hand.get("in") is False:
            state = "out"
        elif not (in_pot or ours or free):
            state = "busy"
        elif hand.get("in") or cents(t["amount"]) <= largest or op in hay:
            state = "in"
        else:
            state = "big"
        out.append((t, state))
    return debits, out


def _pot_members(con, op, ins):
    """(expenses, transfers in the pot, transfers to drop): the last are
    those that carry the pot's marker but no longer belong in it."""
    debits, cands = _pot_candidates(con, op, ins)
    incs = [t for t, state in cands if state == "in"]
    dropped = [t for t, state in cands if state != "in" and json.loads(t["extra"] or "{}").get(POOL_KEY) == op]
    return debits, incs, dropped


def set_pot_choice(con, in_id, out_pattern, into):
    """The owner's own decision about one transfer: into the pot although
    the automation left it out, or out of it - and out it stays, whatever
    the rules say. Returns the number of links this dissolved."""
    op = (out_pattern or "").lower().strip()
    t = con.execute("SELECT amount FROM transactions WHERE id=?", (in_id,)).fetchone()
    if t is None or t["amount"] <= EPS or not op:
        raise BadInput("Diese Zahlung gibt es nicht (mehr) oder sie ist kein Eingang.")
    n = 0 if into else release_repayment(con, in_id)
    ex = json.loads(con.execute("SELECT extra FROM transactions WHERE id=?", (in_id,)).fetchone()["extra"] or "{}")
    ex[HAND_KEY] = {"pot": op, "in": bool(into)}
    con.execute("UPDATE transactions SET extra=? WHERE id=?", (json.dumps(ex, ensure_ascii=False), in_id))
    return n


def release_by_hand(con, in_id):
    """ "Rückzahlung aufheben" on a transfer: release_repayment(), and a
    transfer that was in a pot is kept out of it from now on - otherwise the
    next run of the automation would put it straight back."""
    row = con.execute("SELECT extra FROM transactions WHERE id=?", (in_id,)).fetchone()
    op = json.loads(row["extra"] or "{}").get(POOL_KEY) if row else None
    return set_pot_choice(con, in_id, op, False) if op else release_repayment(con, in_id)


def pot_transfers(con, out_pattern):
    """The transfers of a pot's senders and those put in by hand, for the
    series page, newest first, with their state (see _pot_candidates) -
    without those that are busy elsewhere."""
    op = (out_pattern or "").lower().strip()
    ins = _pots(con).get(op)
    if not ins:
        return []
    _, cands = _pot_candidates(con, op, ins)
    return [
        {
            "id": t["id"],
            "booking_date": t["booking_date"],
            "partner": (t["partner"] or "").strip() or (t["description"] or "").strip()[:40],
            "amount": t["amount"],
            "state": state,
        }
        for t, state in reversed(cands)
        if state != "busy"
    ]


def _pot_plan(con, debits, incs):
    """What one year's pot should look like: {(expense id, transfer id):
    cents} and, per expense, what it costs before the pot. The pot (all
    transfers, at most what the expenses still cost) is spread over the
    expenses in proportion to that cost; the transfers are then poured into
    those shares in date order - which transfer pays which expense carries
    no meaning, only the sums do."""
    inc_ids = {t["id"] for t in incs}
    ours = {}
    for r in con.execute("SELECT bank_tx, other_tx, amount FROM matches WHERE kind='repayment'"):
        if r["other_tx"] in inc_ids:
            ours[r["bank_tx"]] = ours.get(r["bank_tx"], 0) + cents(r["amount"] or 0)
    base = {e["id"]: cents(eff(e)) - ours.get(e["id"], 0) for e in debits}  # effective without this pot
    cap = {i: max(0, -b) for i, b in base.items()}
    total_cap = sum(cap.values())
    pot = min(sum(cents(t["amount"]) for t in incs), total_cap)
    share = {i: (pot * c // total_cap if total_cap else 0) for i, c in cap.items()}
    left = pot - sum(share.values())
    for i in sorted(cap, key=lambda i: (-(pot * cap[i] % total_cap if total_cap else 0), i)):
        if left <= 0:
            break
        if share[i] < cap[i]:
            share[i] += 1
            left -= 1
    plan, room = {}, dict(share)
    order = [e["id"] for e in debits]
    for t in incs:
        rest = cents(t["amount"])
        for i in order:
            take = min(rest, room[i])
            if take > 0:
                plan[(i, t["id"])] = take
                room[i] -= take
                rest -= take
    return plan, base


def _pool_year(con, op, year, debits, incs, series_cat):
    """Bring one pot of one year in line with _pot_plan(). Writes nothing
    when it already is. Returns how many transfers entered the pot.

    A transfer that is used up is excluded as "Rückzahlung", like every
    repayment. What does not fit yet (more came in than the year's expenses
    cost so far) must not vanish from the balance: that part of the transfer
    keeps counting as a credit in the category of the series
    (`series_cat`) until expenses arrive for it."""
    plan, base = _pot_plan(con, debits, incs)
    inc_ids = {t["id"] for t in incs}
    current = {
        (r["bank_tx"], r["other_tx"]): cents(r["amount"] or 0)
        for r in con.execute("SELECT bank_tx, other_tx, amount FROM matches WHERE kind='repayment'")
        if r["other_tx"] in inc_ids
    }
    in_pot = [t for t in incs if json.loads(t["extra"] or "{}").get(POOL_KEY) == op]
    if current == plan and len(in_pot) == len(incs):
        return 0
    for t in incs:
        release_repayment(con, t["id"])
    cat = system_cat_id(con, "Rückzahlung")
    for e in debits:
        parts = [(key[1], c) for key, c in plan.items() if key[0] == e["id"]]
        if not parts:
            continue
        row = con.execute("SELECT note FROM transactions WHERE id=?", (e["id"],)).fetchone()
        tags = [f"{REPAY_NOTE} (Topf {year}, −{c / 100:.2f} €)" for _, c in parts]
        note = " · ".join([p for p in [row["note"] or ""] if p] + tags)
        new_eff = q((base[e["id"]] + sum(c for _, c in parts)) / 100)
        con.execute("UPDATE transactions SET effective_amount=?, note=? WHERE id=?", (new_eff, note[:300], e["id"]))
        for in_id, c in parts:
            con.execute(
                "INSERT INTO matches(bank_tx, other_tx, kind, amount) VALUES(?,?,'repayment',?)",
                (e["id"], in_id, c / 100),
            )
    for t in incs:
        fresh = con.execute("SELECT category_id, extra FROM transactions WHERE id=?", (t["id"],)).fetchone()
        ex = json.loads(fresh["extra"] or "{}")
        ex["repay_prev"] = {"category_id": fresh["category_id"]}
        ex[POOL_KEY] = op
        waiting = cents(t["amount"]) - sum(c for key, c in plan.items() if key[1] == t["id"])
        note = f"Rückzahlung im Topf {op} {year}"
        if not waiting:
            con.execute(
                "UPDATE transactions SET status='excluded', category_id=?, effective_amount=NULL, note=?, extra=? WHERE id=?",
                (cat, note, json.dumps(ex, ensure_ascii=False), t["id"]),
            )
            continue
        con.execute(
            "UPDATE transactions SET status='active', category_id=?, effective_amount=?, note=?, extra=? WHERE id=?",
            (
                series_cat if series_cat is not None else fresh["category_id"],
                waiting / 100 if waiting != cents(t["amount"]) else None,
                note + f" – {waiting / 100:.2f} € warten auf Abbuchungen",
                json.dumps(ex, ensure_ascii=False),
                t["id"],
            ),
        )
    return len(incs) - len(in_pot)


def pool_repayments(con):
    """Apply the pooled repayment rules (idempotent). Returns the number of
    transfers that newly entered a pot."""
    n = 0
    for op, ins in _pots(con).items():
        debits, incs, dropped = _pot_members(con, op, ins)
        if dropped:  # taken out by hand, or pooled before the pot learned to leave large transfers alone
            for t in dropped:
                release_repayment(con, t["id"])
            debits, incs, dropped = _pot_members(con, op, ins)
        # the category the series is booked in (its newest categorised expense)
        series_cat = next((e["category_id"] for e in reversed(debits) if e["category_id"] is not None), None)
        for year in sorted({t["booking_date"][:4] for t in incs}):
            n += _pool_year(
                con,
                op,
                year,
                [e for e in debits if e["booking_date"][:4] == year],
                [t for t in incs if t["booking_date"][:4] == year],
                series_cat,
            )
    return n


def pot_summary(con, out_pattern):
    """Per year of one pot, newest first: what the expenses cost, what came
    in, what is still waiting for an expense, and what the owner pays -
    the numbers that show whether it adds up."""
    op = (out_pattern or "").lower().strip()
    ins = _pots(con).get(op)
    if not ins:
        return []
    debits, incs, _ = _pot_members(con, op, ins)
    used = {}
    for r in con.execute("SELECT other_tx, SUM(amount) s FROM matches WHERE kind='repayment' GROUP BY other_tx"):
        used[r["other_tx"]] = r["s"] or 0.0
    out = []
    for year in sorted({t["booking_date"][:4] for t in debits + incs}, reverse=True):
        d = [e for e in debits if e["booking_date"][:4] == year]
        i = [t for t in incs if t["booking_date"][:4] == year]
        received = q(sum(t["amount"] for t in i))
        out.append(
            {
                "year": year,
                "n_debits": len(d),
                "cost": q(-sum(e["amount"] for e in d)),
                "n_in": len(i),
                "received": received,
                "waiting": q(received - sum(used.get(t["id"], 0.0) for t in i)),
                "own": q(-sum(eff(e) for e in d)),
            }
        )
    return out


def auto_link_repayments(con):
    """Apply repayment rules (import pipeline, idempotent): "incoming from
    <in_pattern>" is offset against the closest open expense that contains
    <out_pattern> and lies within the window [incoming - window, incoming + 7
    days] (Spotify bills on the 29th, the friends transfer on the 1st/2nd of
    the following month). Only if the expense's open remainder covers the
    WHOLE credit - never partially. On a tie the older expense wins (the
    current bill, not already the next one). Rules with pool=1 work per
    year instead (pool_repayments) and run first."""
    pooled = pool_repayments(con)
    rules = con.execute("SELECT * FROM repay_rules WHERE COALESCE(pool,0)=0 ORDER BY id").fetchall()
    if not rules:
        return pooled
    taken = {r[0] for r in con.execute("SELECT other_tx FROM matches WHERE kind='repayment'")}
    incs = [
        t
        for t in con.execute(
            "SELECT * FROM transactions WHERE status='active' AND source IN ('bank','paypal','card') "
            "AND amount > 0.004 ORDER BY booking_date, id"
        )
        if t["id"] not in taken and POOL_KEY not in (t["extra"] or "")  # money waiting in a pot stays there
    ]
    n = 0
    for r in rules:
        ip = (r["in_pattern"] or "").lower().strip()
        op = (r["out_pattern"] or "").lower().strip()
        if not ip or not op:
            continue
        for inc in incs:
            if inc["id"] in taken:
                continue
            if ip not in ((inc["partner"] or "") + " " + (inc["description"] or "")).lower():
                continue
            d = date.fromisoformat(inc["booking_date"])
            lo = (d - timedelta(days=r["window_days"] or 45)).isoformat()
            hi = (d + timedelta(days=7)).isoformat()
            cands = [
                e
                for e in con.execute(
                    "SELECT * FROM transactions WHERE "
                    + repayment_candidates_sql()
                    + " AND booking_date BETWEEN ? AND ?",
                    (lo, hi),
                )
                if op in ((e["partner"] or "") + " " + (e["description"] or "")).lower()
                and -eff(e) >= inc["amount"] - EPS
            ]
            if not cands:
                continue
            cands.sort(key=lambda e: (abs((date.fromisoformat(e["booking_date"]) - d).days), e["booking_date"]))
            link_repayment(con, inc["id"], [cands[0]["id"]], manual=False)
            taken.add(inc["id"])
            n += 1
    return n + pooled
