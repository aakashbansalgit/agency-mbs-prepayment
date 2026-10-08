"""
Pool stratification at origination and delinquency in the latest month.

Builds the tables a deal or pool review starts from: balance-weighted FICO,
LTV, DTI and note rate overall and by band and state, and the share of the
current balance in each delinquency bucket, overall and by FICO band.

    python -m fnma.credit --glossary crt-file-layout-and-glossary.xlsx \
        --tape data/2022Q1.csv --out results/credit_2022Q1.xlsx
"""
import argparse

import numpy as np
import pandas as pd

from fnma import bands
from fnma.tape import load_layout, read_tape

COLUMNS = [
    "Loan Identifier", "Monthly Reporting Period", "Original UPB",
    "Original Interest Rate", "Borrower Credit Score at Origination",
    "Original Loan to Value Ratio (LTV)", "Debt-To-Income (DTI)",
    "Property State", "Current Actual UPB", "Current Loan Delinquency Status",
]

RENAME = {
    "Loan Identifier": "loan", "Original UPB": "orig_upb",
    "Original Interest Rate": "rate", "Borrower Credit Score at Origination": "fico",
    "Original Loan to Value Ratio (LTV)": "ltv", "Debt-To-Income (DTI)": "dti",
    "Property State": "state", "Current Actual UPB": "cur_upb",
    "Current Loan Delinquency Status": "dq_status",
}


def snapshots(chunks):
    """First and last observation of every loan, from one streaming pass."""
    heads, tails = [], []
    for chunk in chunks:
        c = chunk.rename(columns=RENAME).sort_values(["loan", "period"])
        heads.append(c.groupby("loan").head(1))
        tails.append(c.groupby("loan").tail(1))
    # A loan split across chunks appears more than once; keep its earliest
    # and latest rows.
    first = pd.concat(heads).sort_values("period").drop_duplicates("loan", keep="first")
    last = pd.concat(tails).sort_values("period").drop_duplicates("loan", keep="last")
    return first.set_index("loan"), last.set_index("loan")


def weighted(df: pd.DataFrame, weight: str) -> pd.Series:
    w = df[weight]
    out = {"loans": len(df), "balance": w.sum()}
    for col in ("fico", "ltv", "dti", "rate"):
        ok = df[col].notna()
        out[f"wa_{col}"] = np.average(df.loc[ok, col], weights=w[ok]) if w[ok].sum() > 0 else np.nan
    return pd.Series(out)


def stratify(orig: pd.DataFrame) -> dict:
    orig = orig.assign(fico_band=bands.band(orig["fico"], bands.FICO),
                       ltv_band=bands.band(orig["ltv"], bands.LTV),
                       dti_band=bands.band(orig["dti"], bands.DTI))
    total = orig["orig_upb"].sum()
    tables = {"pool": weighted(orig, "orig_upb").to_frame("pool").T}
    for key in ("fico_band", "ltv_band", "dti_band", "state"):
        t = orig.groupby(key, observed=True).apply(weighted, weight="orig_upb",
                                                   include_groups=False)
        t["share"] = t["balance"] / total
        tables[f"by_{key}"] = t.sort_values("balance", ascending=False) if key == "state" else t
    return tables


def delinquency(latest: pd.DataFrame) -> dict:
    """Delinquency in the last reporting month, on loans still outstanding."""
    month = latest["period"].max()
    live = latest[(latest["period"] == month) & (latest["cur_upb"] > 0)].copy()
    live["bucket"] = pd.Categorical(bands.dq_bucket(live["dq_status"]),
                                    categories=bands.DQ_BUCKETS + ["Unknown"])
    live["fico_band"] = bands.band(live["fico"], bands.FICO)

    pool = live.groupby("bucket", observed=False).agg(
        loans=("cur_upb", "size"), balance=("cur_upb", "sum"))
    pool["share"] = pool["balance"] / pool["balance"].sum()

    by_fico = live.pivot_table(index="fico_band", columns="bucket", values="cur_upb",
                               aggfunc="sum", fill_value=0, observed=False)
    by_fico = by_fico.div(by_fico.sum(axis=1), axis=0)
    return {f"dq_{month}": pool, f"dq_by_fico_{month}": by_fico}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--glossary", required=True)
    ap.add_argument("--tape", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    layout = load_layout(args.glossary)
    orig, latest = snapshots(read_tape(args.tape, layout, COLUMNS))
    tables = {**stratify(orig), **delinquency(latest)}
    with pd.ExcelWriter(args.out) as xl:
        for name, t in tables.items():
            t.to_excel(xl, sheet_name=name[:31])


if __name__ == "__main__":
    main()
