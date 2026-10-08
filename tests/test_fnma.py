"""
Runs every analysis on a small synthetic tape whose answers are worked out by
hand. The tape is written in Fannie Mae's format (pipe-delimited, no header,
blank pool ID first, MMYYYY dates) and read in chunks of four rows, so loans
are split across chunk boundaries.

Run from the repo root: python -m pytest tests  (or python tests/test_fnma.py)
"""
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fnma import bands, credit, loss_severity, prepay
from fnma.tape import read_tape

LAYOUT = [
    "Loan Identifier", "Monthly Reporting Period", "Channel", "Original Interest Rate",
    "Original UPB", "Current Actual UPB", "Origination Date",
    "Original Loan to Value Ratio (LTV)", "Debt-To-Income (DTI)",
    "Borrower Credit Score at Origination", "Property State",
    "Current Loan Delinquency Status", "Zero Balance Code",
    "Scheduled Principal Current", "Unscheduled Principal Current",
    "Foreclosure Costs", "Property Preservation and Repair Costs",
    "Asset Recovery Costs", "Net Sales Proceeds",
]

STATIC = {
    # loan: rate, orig UPB, LTV, DTI, FICO, state
    "A": (5.0, 300_000, 80, 30, 750, "CA"),
    "B": (6.0, 150_000, 95, 44, 640, "FL"),
    "C": (5.5, 200_000, 70, 38, 700, "TX"),
}

# loan, month, current UPB, scheduled, unscheduled, DQ status, zero balance code, costs
MONTHS = [
    ("A", 1, 300_000, 0, None, 0, "", None),
    ("A", 2, 299_500, 500, None, 0, "", None),
    ("A", 3, 289_000, 500, 10_000, 0, "", None),     # 10k curtailment
    ("A", 4, 288_500, 500, None, 0, "", None),
    ("A", 5, 0, 500, None, 0, "01", None),           # paid off, unscheduled not reported
    ("B", 1, 150_000, 0, None, 0, "", None),
    ("B", 2, 149_500, 500, None, 1, "", None),
    ("B", 3, 149_000, 500, None, 2, "", None),
    ("B", 4, 0, 0, None, 3, "09", None),              # REO disposition
    ("B", 5, 0, 0, None, None, "09", (5_000, 1_000, 500, 100_000)),  # costs posted late
    ("C", 1, 200_000, 0, None, 0, "", None),
    ("C", 2, 199_600, 400, None, 0, "", None),
    ("C", 3, 199_200, 400, None, 1, "", None),
    ("C", 4, 198_800, 400, None, 2, "", None),
    ("C", 5, 198_400, 400, None, 2, "", None),
]


def write_tape(path):
    lines = []
    for loan, m, upb, sched, unsched, dq, zb, money in MONTHS:
        rate, orig, ltv, dti, fico, state = STATIC[loan]
        costs = money or (None, None, None, None)
        row = {
            "Loan Identifier": loan, "Monthly Reporting Period": f"{m:02d}2022",
            "Channel": "R", "Original Interest Rate": rate, "Original UPB": orig,
            "Current Actual UPB": upb, "Origination Date": "122021",
            "Original Loan to Value Ratio (LTV)": ltv, "Debt-To-Income (DTI)": dti,
            "Borrower Credit Score at Origination": fico, "Property State": state,
            "Current Loan Delinquency Status": "" if dq is None else dq,
            "Zero Balance Code": zb, "Scheduled Principal Current": sched,
            "Unscheduled Principal Current": "" if unsched is None else unsched,
            "Foreclosure Costs": costs[0], "Property Preservation and Repair Costs": costs[1],
            "Asset Recovery Costs": costs[2], "Net Sales Proceeds": costs[3],
        }
        fields = [""] + ["" if row[c] is None else str(row[c]) for c in LAYOUT]
        lines.append("|".join(fields))
    path.write_text("\n".join(lines) + "\n")


def tape():
    d = Path(tempfile.mkdtemp())
    write_tape(d / "tape.csv")
    return d / "tape.csv"


def smm(cpr, cohort_type, cohort, month):
    row = cpr[(cpr.cohort_type == cohort_type) & (cpr.cohort == cohort)
              & (cpr.period == 202200 + month)]
    return float(row["smm"].iloc[0])


def test_prepayment_speeds():
    cpr = prepay.cpr_for_tape(tape(), LAYOUT, chunksize=4)
    # curtailment: reported unscheduled over balance able to prepay
    assert np.isclose(smm(cpr, "fico_band", "740+", 3), 10_000 / (299_500 - 500))
    # payoff with no unscheduled reported: implied from the balance drop
    assert np.isclose(smm(cpr, "fico_band", "740+", 5), 1.0)
    assert np.isclose(smm(cpr, "fico_band", "740+", 4), 0.0)
    # REO is a removal, not a prepayment
    assert np.isclose(smm(cpr, "fico_band", "620-659", 4), 0.0)
    # balance bands pool loans A (300-400k) and C (200-300k) separately
    assert np.isclose(smm(cpr, "balance_band", "200-300k", 3), 0.0)
    # CPR annualises SMM
    row = cpr[(cpr.cohort_type == "fico_band") & (cpr.cohort == "740+") & (cpr.period == 202203)]
    assert np.isclose(row.cpr.iloc[0], 1 - (1 - row.smm.iloc[0]) ** 12)


def test_loss_severity():
    events, bal = loss_severity.collect(read_tape(tape(), LAYOUT, loss_severity.COLUMNS, 4))
    loans = loss_severity.severity(events, bal)
    assert list(loans.index) == ["B"]
    b = loans.loc["B"]
    assert b["upb_at_liquidation"] == 149_000          # last positive balance
    assert b["net_loss"] == 149_000 + 6_500 - 100_000
    assert np.isclose(b["severity"], 55_500 / 149_000)
    assert b["vintage"] == 2021


def test_credit_tables():
    orig, latest = credit.snapshots(read_tape(tape(), LAYOUT, credit.COLUMNS, 4))
    strat = credit.stratify(orig)
    pool = strat["pool"].iloc[0]
    assert pool["loans"] == 3
    assert np.isclose(pool["wa_fico"], (750 * 3e5 + 640 * 1.5e5 + 700 * 2e5) / 6.5e5)
    dq = credit.delinquency(latest)
    table = dq["dq_202205"]
    # only loan C is still outstanding in May, 60-89 days late
    assert table.loc["60-89", "loans"] == 1
    assert table["share"].sum() == 1


def test_delinquency_buckets():
    got = bands.dq_bucket(pd.Series(["0", "1", "5", "6", "11", "XX", None]))
    assert list(got) == ["Current", "30-59", "150-179", "180+", "180+", "Unknown", "Unknown"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("passed", name)
