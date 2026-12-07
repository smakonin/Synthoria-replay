# Compare utility costs with assigned household income

This worked example joins all 56 Synthoria households to their electricity, gas and water bills for 2015–2017. It produces 168 household-year comparisons using only the six published CSVs named below. Python 3.9 or later is sufficient; no packages, project-private modules or network access are required.

From the project directory:

```bash
python3 reuse-examples/utility-cost-income/compare_utility_cost_income.py \
  --release /path/to/downloaded-release \
  --output /path/to/new-cost-output
```

For a downloaded release, point `--release` at the directory containing its CSVs and choose any `--output` directory outside that release. The script reads the originals, validates the joins and accounting, and writes only its three analysis outputs.

## Read the comparison

`household-utility-cost-income.csv` contains one row per home and year, including household, parcel, building, meter and account IDs; assigned income; utility charges; surplus payments; and two cost-to-income percentages. Join on `HOME_ID`. Some parcels contain two homes, so `PARCEL_ID` is not a unique household key.

The primary cost is the sum of electricity, gas and water `TOTAL_BILLED`, including fixed/service charges, consumption charges, riders, levies and taxes. Electricity charges already incorporate the released tariff's net-metering/generation-bank treatment. Do not subtract exports or bank energy again. A cash `SURPLUS_PAYMENT` is shown separately; subtracting it gives the secondary after-payout cost, which reconciles with the source annual `NET_COST`. This example compares account charges, not equipment costs or all household living costs.

Every denominator is the household's **assigned 2015 before-tax income in nominal CAD**. The 2015 ratios are synthetic same-reference-year comparisons. The 2016 and 2017 ratios compare later-year bills with that **frozen 2015 denominator**; they do not project income or adjust for inflation. These are scenario comparisons, not observed household financial conditions, poverty classifications or causal effects.

`annual-summary.csv` reports each year's totals and the ratio of total billed cost to the sum of assigned incomes. It also reports the unweighted median household ratio, a different statistic. Monetary values remain exact to cents. Percentages are rounded to six decimal places; exact rational household percentages are retained in `validation.json`.

All output CSVs start with Unix-second `TIMESTAMP_UTC`, then readable `LOCAL_DATE` and `LOCAL_TIME`. These identify the billing-year start on Synthoria's fixed UTC-08:00 clock. Billing-period ends are exclusive.

## Inputs and checks

| Published input | Role |
| --- | --- |
| `household-metadata.csv` | Household/income denominator and spatial identifiers |
| `household-utility-accounts.csv` | Account IDs, rate schedules, net-metering and CCID fee eligibility |
| `household-electricity-bills.csv` | 2,016 monthly charge records and cash surplus payments |
| `household-gas-bills.csv` | 2,016 monthly charge records |
| `household-water-bills.csv` | 168 annual charge records |
| `household-annual-bills.csv` | Separate annual-summary reconciliation, not the primary calculation |

The script checks all 56 homes and 168 home-years, uniqueness and complete service periods, account/rate links, fixed-clock timestamps, service days, every itemized charge sum, electricity payout accounting, non-PV eligibility and annual totals. An independent integer-cent path checks the separate source summaries, and rational arithmetic checks the displayed ratios. `validation.json` records these checks, source/script/output SHA-256 hashes, exact ratio fractions and annual results. It fails before writing outputs if a source changes or an accounting/coverage check fails.

These are accounting and reproducibility checks, rather than external validation of household incomes or financial outcomes.

The checked outputs in `checked-output/` were generated from the approved `final_final` release. Re-running against identical source bytes reproduces the two CSVs byte for byte; the validation JSON also records the executing Python version.

Validation receipts and provenance are included in the [versioned companion ZIP](https://github.com/smakonin/Synthoria-replay/releases/tag/reuse-examples-v1.0.0).
