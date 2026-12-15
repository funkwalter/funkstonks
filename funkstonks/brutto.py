"""Gross salary estimated from the net salary (owner 2026-12-15: "can i
somewhere show brutto income on the year too? based on austrian taxes? like
i know what i got netto, not brutto").

Only an estimate, and the page says so: the bank statement knows what
arrived, not what the payslip says. The model is an Austrian employee
(Angestellte, Vertragsbedienstete) with 14 salaries: twelve taxed by the
wage-tax tariff, two as special payments at the reduced rate. Not modelled:
commuter allowance, family bonus, tax-free allowances, overtime privileges,
the supplement to the Verkehrsabsetzbetrag for low incomes, civil servants'
own contribution rates. `net_of_gross()` is the forward calculation every
"Brutto-Netto-Rechner" does; `gross_of_net()` inverts it by bisection.

The figures per year come from the official tables (BMF tariff, social
insurance values); a year without figures uses the nearest year that has
them."""

from .money import q

# per year: tariff steps (upper bound of the taxable income, rate), the
# Verkehrsabsetzbetrag, the monthly ceiling of the contribution base, and the
# staggered unemployment contribution for low monthly incomes (upper bound, rate)
YEARS = {
    2025: {
        "tariff": [(13308, 0.0), (21617, 0.20), (35836, 0.30), (69166, 0.40), (103072, 0.48), (1000000, 0.50)],
        "vab": 487.0,
        "ceiling": 6450.0,
        "alv": [(2074, 0.0), (2262, 0.01), (2451, 0.02)],
    },
    2026: {
        "tariff": [(13539, 0.0), (21992, 0.20), (36458, 0.30), (70365, 0.40), (104859, 0.48), (1000000, 0.50)],
        "vab": 496.0,
        "ceiling": 6930.0,
        "alv": [(2225, 0.0), (2427, 0.01), (2630, 0.02)],
    },
}
TOP_RATE = 0.55  # above the last tariff step
ALV_FULL = 0.0295
SV_REST = 0.1512  # health 3.87 + pension 10.25 + chamber 0.5 + housing 0.5
SV_REST_SPECIAL = 0.1412  # special payments: no chamber levy, no housing contribution
FLAT_ALLOWANCE = 132.0  # Werbungskostenpauschale
SPECIAL_FREE = 620.0  # tax-free part of the special payments
SPECIAL_EXEMPT = 2100.0  # special payments up to this amount a year stay tax-free
SPECIAL_PHASE_IN = 0.30
SPECIAL_STEPS = [(25000, 0.06), (50000, 0.27), (83333, 0.3575)]  # then 50 %
SALARIES = 14


def _year(year):
    try:
        y = int(year)
    except (TypeError, ValueError):
        y = max(YEARS)
    return YEARS[min(YEARS, key=lambda k: (abs(k - y), -k))]


def _tariff(income, steps):
    tax, lower = 0.0, 0.0
    for upper, rate in steps:
        if income <= lower:
            return tax
        tax += (min(income, upper) - lower) * rate
        lower = upper
    return tax + max(0.0, income - lower) * TOP_RATE


def net_of_gross(gross_year, year):
    """Net of a gross yearly salary paid in 14 parts."""
    p = _year(year)
    month = gross_year / SALARIES
    alv = next((rate for upper, rate in p["alv"] if month <= upper), ALV_FULL)
    sv_month = min(month, p["ceiling"]) * (SV_REST + alv)
    taxable = 12 * (month - sv_month) - FLAT_ALLOWANCE
    tax = max(0.0, _tariff(taxable, p["tariff"]) - p["vab"])
    special = 2 * month
    sv_special = min(special, 2 * p["ceiling"]) * (SV_REST_SPECIAL + alv)
    tax_special = 0.0
    if special > SPECIAL_EXEMPT:
        base, lower = special - sv_special - SPECIAL_FREE, 0.0
        for upper, rate in SPECIAL_STEPS:
            if base > lower:
                tax_special += (min(base, upper) - lower) * rate
            lower = upper
        tax_special += max(0.0, base - lower) * 0.50
        # phasing in above the exemption: never more than 30 % of the excess
        tax_special = min(tax_special, SPECIAL_PHASE_IN * (special - SPECIAL_EXEMPT))
    return gross_year - 12 * sv_month - tax - sv_special - tax_special


def gross_of_net(net_year, year):
    """The gross yearly salary whose net is `net_year` (bisection - the net
    grows with the gross, there is exactly one)."""
    if net_year <= 0:
        return 0.0
    lo, hi = net_year, net_year * 3 + 1000
    for _ in range(60):
        mid = (lo + hi) / 2
        if net_of_gross(mid, year) < net_year:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def estimate_gross(net_received, months, year):
    """Gross for a salary of which `net_received` arrived in `months` months
    of `year`: scaled to a full year, inverted, scaled back - so that a year
    that is not over yet (or tracking that began in spring) is neither read
    as a small yearly salary nor shown as a whole year's gross."""
    if not months or net_received <= 0:
        return 0.0
    return q(gross_of_net(net_received * 12 / months, year) * months / 12)
