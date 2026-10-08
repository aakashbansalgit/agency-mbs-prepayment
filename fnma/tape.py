"""
Reading Fannie Mae Single-Family Loan Performance files.

The quarterly files are pipe-delimited with no header, one row per loan per
month, and run to tens of gigabytes, so everything here streams in chunks.
Column names come from Fannie Mae's published file layout and glossary
(crt-file-layout-and-glossary.xlsx), which is free to download alongside the
data.
"""
from typing import Iterable, Iterator, List

import pandas as pd

NUMERIC = [
    "Original UPB",
    "Original Interest Rate",
    "Borrower Credit Score at Origination",
    "Original Loan to Value Ratio (LTV)",
    "Debt-To-Income (DTI)",
    "Current Actual UPB",
    "Scheduled Principal Current",
    "Unscheduled Principal Current",
    "Current Loan Delinquency Status",
    "Foreclosure Costs",
    "Property Preservation and Repair Costs",
    "Asset Recovery Costs",
    "Net Sales Proceeds",
]


def load_layout(glossary_path) -> List[str]:
    """Column names for the performance file, in order.

    The file's first field is the reference pool ID, blank for loan-level
    data, so the layout starts at field position 2."""
    g = pd.read_excel(glossary_path, sheet_name="Combined Glossary")
    g = g[(g["Field Position"] >= 2) & (g["Field Position"] <= 107)]
    return g.sort_values("Field Position")["Field Name"].tolist()


def to_yyyymm(values: pd.Series) -> pd.Series:
    """Fannie writes dates as MMYYYY. Accept YYYYMM and YYYY-MM-DD as well."""
    digits = values.astype(str).str.replace(r"\D", "", regex=True)

    def parse(d):
        if len(d) < 6:
            return pd.NA
        mm, yyyy = int(d[:2]), int(d[2:6])
        if 1 <= mm <= 12 and 1900 <= yyyy <= 2100:
            return yyyy * 100 + mm
        yyyy, mm = int(d[:4]), int(d[4:6])
        if 1900 <= yyyy <= 2100 and 1 <= mm <= 12:
            return yyyy * 100 + mm
        return pd.NA

    return digits.map(parse).astype("Int64")


def read_tape(path, columns: List[str], usecols: Iterable[str],
              chunksize: int = 250_000) -> Iterator[pd.DataFrame]:
    """Yield chunks with named columns, stripped strings and numeric fields
    converted. Only `usecols` are read, which is what keeps memory flat."""
    usecols = list(usecols)
    missing = [c for c in usecols if c not in columns]
    if missing:
        raise KeyError(f"not in the layout: {missing}")
    positions = [columns.index(c) + 1 for c in usecols]   # +1 for the pool ID
    order = [c for _, c in sorted(zip(positions, usecols))]

    reader = pd.read_csv(path, sep="|", header=None, dtype=str,
                         usecols=sorted(positions), chunksize=chunksize)
    for chunk in reader:
        chunk.columns = order
        chunk = chunk.apply(lambda c: c.str.strip())
        for col in NUMERIC:
            if col in chunk.columns:
                chunk[col] = pd.to_numeric(chunk[col], errors="coerce")
        chunk["period"] = to_yyyymm(chunk["Monthly Reporting Period"])
        yield chunk
