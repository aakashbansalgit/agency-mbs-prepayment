# agency-mbs-prepayment

[![tests](https://github.com/aakashbansalgit/agency-mbs-prepayment/actions/workflows/tests.yml/badge.svg)](https://github.com/aakashbansalgit/agency-mbs-prepayment/actions/workflows/tests.yml)

When mortgage rates dipped in September 2024, Fannie Mae loans from early 2023 over $400k went from 7.6% CPR in July to 16.0% in October, while loans from early 2022, with no refinancing incentive, did not move.

![](results/figures/cpr_by_balance.png)
Prepayment, credit and loss severity analysis on Fannie Mae's public Single-Family Loan Performance data, written for Structured Credit at the University of Illinois. The quarterly files are pipe-delimited, one row per loan per month, and run to tens of gigabytes each, so everything streams in chunks and reads only the columns it needs.

## What it computes

`fnma/prepay.py` measures voluntary prepayment speeds by FICO band, original balance band and loan age. The prepaid amount in a month is the unscheduled principal Fannie reports, or, when that field is blank, the balance that disappeared beyond the scheduled payment. Loans that leave through REO, short sale, third-party sale or a note sale are removals rather than prepayments, so they stay out of the numerator. The denominator is last month's balance less this month's scheduled principal, the amount that could actually have prepaid.

```
SMM = prepaid / (beginning balance - scheduled principal)
CPR = 1 - (1 - SMM)^12
```

`fnma/credit.py` builds the tables a pool review starts from: balance-weighted FICO, LTV, DTI and note rate overall and by band and state at origination, and the split of the current balance across 30-day delinquency buckets in the latest month, overall and by FICO band.

`fnma/loss_severity.py` finds loans liquidated through a third-party sale, short sale or REO and computes severity as the balance at liquidation plus foreclosure, preservation and recovery costs, less net sale proceeds, over the balance. The balance is the last positive one before the loan went to zero, because the zero-balance month itself reports nothing. Costs and proceeds are taken from whichever row reports them, since Fannie can post them months after the disposition. Severity is summarised by vintage, state and liquidation type, both balance-weighted and as a median loan.

An earlier version of the severity script left the unpaid balance out of the loss, so every severity it produced was understated, and it read the balance from the zero-balance row. Both are fixed here, and the tests cover them.

`tools/build_dataset.py` combines several quarterly files into one cleaned CSV or Parquet file, assigning column names and types from Fannie's data dictionary and writing a validation report of type, length and enumeration violations.

## Results on the 2022Q1 and 2023Q1 acquisitions

I ran the course version of the prepayment script on Fannie Mae's 2022Q1 and 2023Q1 acquisition files, through June 2025. The 2022Q1 file holds 793,818 loans and $237 billion of original balance, the 2023Q1 file 210,810 loans and $66 billion, both with weighted FICO around 755. The monthly series are in `results/`, with the charts in `results/figures/`. That version divided by the full beginning balance rather than subtracting scheduled principal first, and did not separate out involuntary payoffs. Scheduled principal is a fraction of a percent of the balance each month, so the levels below would move slightly under the current code and the patterns would not.

CPR pooled over each vintage's life, by original balance:

| Original balance | 2022Q1 | 2023Q1 |
|---|---|---|
| under $100k | 10.5% | 12.8% |
| $100-200k | 8.4% | 10.6% |
| $200-300k | 7.3% | 9.3% |
| $300-400k | 6.6% | 8.8% |
| $400k and over | 6.0% | 9.1% |

The two vintages tell different stories. Loans from early 2022 were made at rates near 4%, and once rates rose that year they had no reason to refinance. Their prepayments are home sales and curtailments, the speeds barely move month to month, and small loans prepay fastest, ranking in strict order of balance.

Loans from early 2023 were made above 6%, and they reacted the moment rates came down. When mortgage rates dipped in September 2024, the 2023Q1 loans over $400k went from 7.6% CPR in July to 16.0% in October, while loans under $100k barely moved, from 13.7% to 14.9%. The 2022Q1 loans showed no spike at all. That is the refinancing incentive at work: the cost of refinancing is largely fixed, so a rate cut is worth acting on for a large loan well before it is worth it for a small one, and only loans with a rate above the market have the option in the money.

By FICO, lower scores prepaid faster in both vintages, 8.0% against 6.7% for 740+ in 2022Q1 and 11.7% against 9.3% in 2023Q1.

## Tests

`tests/test_fnma.py` writes a small tape in Fannie's own format, with a curtailment, a payoff whose unscheduled principal is not reported, an REO with costs posted a month late and a loan sliding into delinquency. It reads the tape back in chunks of four rows, so loan histories straddle chunk boundaries, and checks every number against values worked out by hand.

## Running it

The data is free from Fannie Mae's Data Dynamics site after registering. Download the quarterly performance files and the file layout and glossary (`crt-file-layout-and-glossary.xlsx`), then:

```
pip install numpy pandas matplotlib openpyxl
python -m pytest tests          # or: python tests/test_fnma.py

python -m fnma.prepay --glossary crt-file-layout-and-glossary.xlsx \
    --tape 2022Q1=data/2022Q1.csv --tape 2023Q1=data/2023Q1.csv
python -m fnma.credit --glossary crt-file-layout-and-glossary.xlsx \
    --tape data/2022Q1.csv --out results/credit_2022Q1.xlsx
python -m fnma.loss_severity --glossary crt-file-layout-and-glossary.xlsx \
    --tape data/2007Q1.csv --tape data/2017Q1.csv --out results/severity.xlsx
```
