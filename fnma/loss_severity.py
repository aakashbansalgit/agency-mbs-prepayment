"""
Loss severity on liquidated loans, by origination vintage and state.

    severity = (UPB at liquidation + foreclosure, preservation and recovery
                costs - net sales proceeds) / UPB at liquidation

A liquidation is a zero balance code of 02 (third-party sale), 03 (short
sale) or 09 (REO disposition). The balance used is the last positive balance
reported before the loan went to zero, since the zero-balance month itself
reports a balance of nothing.

    python -m fnma.loss_severity --glossary crt-file-layout-and-glossary.xlsx \
        --tape data/2007Q1.csv --tape data/2017Q1.csv --out results/severity.xlsx
"""
import argparse

import pandas as pd

from fnma.tape import load_layout, read_tape, to_yyyymm

LIQUIDATION = {"02", "03", "09"}
COSTS = ["Foreclosure Costs", "Property Preservation and Repair Costs",
         "Asset Recovery Costs"]
COLUMNS = ["Loan Identifier", "Monthly Reporting Period", "Origination Date",
           "Property State", "Current Actual UPB", "Zero Balance Code",
           "Net Sales Proceeds", *COSTS]


def collect(chunks):
    """One pass that keeps, for every loan, its last positive balance, its
    liquidation row, and any costs and proceeds it reports. Fannie can post
    costs and proceeds on a later row than the zero-balance month, so they are
    taken from whichever row carries them."""
    balances, events, amounts = [], [], []
    money = COSTS + ["Net Sales Proceeds"]
    for c in chunks:
        pos = c[c["Current Actual UPB"] > 0]
        balances.append(pos.sort_values("period").groupby("Loan Identifier").tail(1)
                        [["Loan Identifier", "period", "Current Actual UPB"]])
        events.append(c[c["Zero Balance Code"].isin(LIQUIDATION)]
                      [["Loan Identifier", "period", "Origination Date",
                        "Property State", "Zero Balance Code"]])
        has_money = c[money].notna().any(axis=1)
        amounts.append(c.loc[has_money, ["Loan Identifier", *money]])
    bal = (pd.concat(balances).sort_values("period")
           .drop_duplicates("Loan Identifier", keep="last")
           .set_index("Loan Identifier")["Current Actual UPB"])
    ev = (pd.concat(events).sort_values("period")
          .drop_duplicates("Loan Identifier", keep="first")
          .set_index("Loan Identifier"))
    amt = pd.concat(amounts).groupby("Loan Identifier")[money].max()
    return ev.join(amt), bal


def severity(events: pd.DataFrame, last_balance: pd.Series) -> pd.DataFrame:
    out = events.copy()
    out["upb_at_liquidation"] = last_balance.reindex(out.index)
    out["costs"] = out[COSTS].fillna(0).sum(axis=1)
    out["proceeds"] = out["Net Sales Proceeds"].fillna(0)
    out["net_loss"] = out["upb_at_liquidation"] + out["costs"] - out["proceeds"]
    out["severity"] = out["net_loss"] / out["upb_at_liquidation"]
    out["vintage"] = to_yyyymm(out["Origination Date"]) // 100
    return out[out["upb_at_liquidation"] > 0]


def summarise(loans: pd.DataFrame) -> dict:
    def table(g):
        return g.apply(lambda d: pd.Series({
            "loans": len(d),
            "upb": d["upb_at_liquidation"].sum(),
            "net_loss": d["net_loss"].sum(),
            # balance-weighted severity: total loss over total balance
            "severity": d["net_loss"].sum() / d["upb_at_liquidation"].sum(),
            "median_loan_severity": d["severity"].median(),
        }), include_groups=False)

    by_vintage = table(loans.groupby("vintage"))
    by_state = table(loans.groupby(["vintage", "Property State"]))
    by_code = table(loans.groupby(["vintage", "Zero Balance Code"]))
    return {"by_vintage": by_vintage, "by_state": by_state,
            "by_liquidation_type": by_code}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--glossary", required=True)
    ap.add_argument("--tape", action="append", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    layout = load_layout(args.glossary)
    frames = []
    for path in args.tape:
        events, bal = collect(read_tape(path, layout, COLUMNS))
        frames.append(severity(events, bal))
    loans = pd.concat(frames)
    with pd.ExcelWriter(args.out) as xl:
        loans.to_excel(xl, sheet_name="loans")
        for name, t in summarise(loans).items():
            t.to_excel(xl, sheet_name=name)


if __name__ == "__main__":
    main()
