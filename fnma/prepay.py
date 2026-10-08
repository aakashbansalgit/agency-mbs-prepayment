"""
Voluntary prepayment speeds by cohort from loan-level performance data.

For each loan-month the prepaid amount is the unscheduled principal Fannie
reports, or when that is missing, the balance that disappeared beyond the
scheduled payment. Loans that leave through default, short sale, REO or a
note sale are not prepayments, so their removals are excluded from the
numerator. The denominator is last month's balance less this month's
scheduled principal, which is the balance that could have prepaid.

    SMM = prepaid / (beginning balance - scheduled principal)
    CPR = 1 - (1 - SMM)^12

    python -m fnma.prepay --glossary crt-file-layout-and-glossary.xlsx \
        --tape 2022Q1=data/2022Q1.csv --tape 2023Q1=data/2023Q1.csv
"""
import argparse
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from fnma import bands
from fnma.tape import load_layout, read_tape

# Zero balance codes for removals that are not voluntary prepayments:
# 02 third-party sale, 03 short sale, 09 REO disposition, 15 note sale,
# 16 reperforming loan sale.
INVOLUNTARY = {"02", "03", "09", "15", "16"}

COLUMNS = [
    "Loan Identifier", "Monthly Reporting Period", "Original UPB",
    "Borrower Credit Score at Origination", "Current Actual UPB",
    "Scheduled Principal Current", "Unscheduled Principal Current",
    "Zero Balance Code",
]


class PrepayAccumulator:
    """Streams chunks of one vintage and accumulates prepaid amount, eligible
    balance and loan count per (period, cohort). Holds the last balance and
    age of each loan between chunks, since a loan's history can be split
    across a chunk boundary."""

    def __init__(self):
        self.last_upb = {}
        self.first_period = {}
        self.sums = defaultdict(lambda: np.zeros(3))   # prepaid, eligible, loans

    def add(self, chunk: pd.DataFrame):
        df = chunk.sort_values(["Loan Identifier", "period"]).copy()
        ids = df["Loan Identifier"]

        prev = df.groupby(ids)["Current Actual UPB"].shift(1)
        first_in_chunk = ~ids.duplicated()
        prev[first_in_chunk] = ids[first_in_chunk].map(self.last_upb)
        df["begin"] = prev

        for loan, period in df.loc[first_in_chunk, ["Loan Identifier", "period"]].itertuples(index=False):
            self.first_period.setdefault(loan, period)
        start = ids.map(self.first_period)
        df["age"] = ((df["period"] // 100 - start // 100) * 12
                     + df["period"] % 100 - start % 100).astype(int)

        last = df.groupby(ids).tail(1)
        self.last_upb.update(zip(last["Loan Identifier"], last["Current Actual UPB"]))

        sched = df["Scheduled Principal Current"].fillna(0.0)
        end = df["Current Actual UPB"].fillna(0.0)
        implied = (df["begin"] - sched - end).clip(lower=0)
        prepaid = df["Unscheduled Principal Current"].fillna(implied)
        prepaid = prepaid.where(~df["Zero Balance Code"].isin(INVOLUNTARY), 0.0)
        df["prepaid"] = prepaid
        df["eligible"] = df["begin"] - sched

        df = df[df["begin"].notna() & (df["eligible"] > 0)]
        df["fico_band"] = bands.band(df["Borrower Credit Score at Origination"], bands.FICO)
        df["balance_band"] = bands.band(df["Original UPB"], bands.BALANCE)

        for cohort_type in ("fico_band", "balance_band", "age"):
            g = df.groupby(["period", cohort_type], observed=True).agg(
                prepaid=("prepaid", "sum"), eligible=("eligible", "sum"),
                loans=("Loan Identifier", "nunique"))
            for (period, cohort), row in g.iterrows():
                self.sums[(int(period), cohort_type, str(cohort))] += row.to_numpy()

    def result(self) -> pd.DataFrame:
        rows = [(p, t, c, *v) for (p, t, c), v in self.sums.items()]
        out = pd.DataFrame(rows, columns=["period", "cohort_type", "cohort",
                                          "prepaid", "eligible", "loans"])
        out["smm"] = out["prepaid"] / out["eligible"]
        out["cpr"] = 1 - (1 - out["smm"]) ** 12
        return out.sort_values(["cohort_type", "cohort", "period"]).reset_index(drop=True)


def cpr_for_tape(path, layout, chunksize=250_000) -> pd.DataFrame:
    acc = PrepayAccumulator()
    for chunk in read_tape(path, layout, COLUMNS, chunksize):
        acc.add(chunk)
    return acc.result()


def plot(cpr: pd.DataFrame, vintage: str, out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    for cohort_type in ("fico_band", "balance_band"):
        sub = cpr[cpr.cohort_type == cohort_type]
        wide = sub.pivot(index="period", columns="cohort", values="cpr")
        wide.index = pd.to_datetime(wide.index.astype(str), format="%Y%m")
        ax = (wide * 100).plot(figsize=(9, 5))
        ax.set_ylabel("CPR, %")
        ax.set_xlabel("")
        ax.set_title(f"{vintage}: CPR by {cohort_type.replace('_', ' ')}")
        ax.grid(alpha=0.3)
        plt.tight_layout()
        plt.savefig(out_dir / f"cpr_{cohort_type}_{vintage}.png", dpi=120)
        plt.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--glossary", required=True)
    ap.add_argument("--tape", action="append", required=True,
                    help="LABEL=path, for example 2022Q1=data/2022Q1.csv")
    ap.add_argument("--out", default="results")
    args = ap.parse_args()

    layout = load_layout(args.glossary)
    out = Path(args.out)
    frames = []
    for spec in args.tape:
        label, path = spec.split("=", 1)
        cpr = cpr_for_tape(path, layout).assign(vintage=label)
        plot(cpr, label, out / "figures")
        frames.append(cpr)
    pd.concat(frames).to_csv(out / "cpr_by_cohort.csv", index=False)


if __name__ == "__main__":
    main()
