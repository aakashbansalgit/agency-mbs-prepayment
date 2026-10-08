"""Cohort bands and delinquency buckets used across the analyses."""
import pandas as pd

FICO = [(0, 620, "<620"), (620, 660, "620-659"), (660, 700, "660-699"),
        (700, 740, "700-739"), (740, 1000, "740+")]
LTV = [(0, 60, "<60"), (60, 70, "60-69"), (70, 80, "70-79"),
       (80, 90, "80-89"), (90, 1000, "90+")]
DTI = [(0, 30, "<30"), (30, 35, "30-34"), (35, 40, "35-39"),
       (40, 45, "40-44"), (45, 1000, "45+")]
BALANCE = [(0, 100_000, "<100k"), (100_000, 200_000, "100-200k"),
           (200_000, 300_000, "200-300k"), (300_000, 400_000, "300-400k"),
           (400_000, float("inf"), "400k+")]

DQ_BUCKETS = ["Current", "30-59", "60-89", "90-119", "120-149", "150-179", "180+"]


def band(values: pd.Series, bands) -> pd.Series:
    """Label each value with the band it falls in. Bands are [lo, hi)."""
    edges = [lo for lo, _, _ in bands] + [bands[-1][1]]
    labels = [label for _, _, label in bands]
    out = pd.cut(values, bins=edges, labels=labels, right=False)
    return out.cat.add_categories("Missing").fillna("Missing")


def dq_bucket(status: pd.Series) -> pd.Series:
    """Months delinquent to the standard 30-day buckets. Fannie codes 6 or more
    months as the number itself, and 'XX' when the status is unknown."""
    s = pd.to_numeric(status, errors="coerce")
    labels = pd.Series(pd.NA, index=s.index, dtype="object")
    for months, label in enumerate(DQ_BUCKETS[:-1]):
        labels[s == months] = label
    labels[s >= len(DQ_BUCKETS) - 1] = DQ_BUCKETS[-1]
    return labels.fillna("Unknown")
