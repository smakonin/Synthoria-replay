# Synthetic daily fuel prices

This package produces a 2015–2017 scenario for regular self-service gasoline and diesel pump prices in non-metropolitan British Columbia. All daily values are **synthetic**, in nominal Canadian cents per litre, including GST. They are not observations from Synthoria or an estimate of a particular rural retailer's historical prices.

The source input contains 36 monthly observations for each fuel in Vancouver, British Columbia. These provide a wide-area benchmark. The model replaces the regional motor-fuel tax package, retains the other components of the Vancouver price, and adds seeded daily variation. Regional differences in transport costs, margins and competition are not estimated.

## Reproduce

Run from this directory with NumPy, ReportLab and pypdf installed. `requirements.txt` pins the checked versions:

```sh
python generate_fuel_prices.py --seed 20261204 --font-dir /System/Library/Fonts/Supplemental
```

`--font-dir` must point to an existing directory containing Times New Roman. The script registers the available regular/bold/italic faces and embeds the required PDF font subsets. It does not copy font files into this package. On another operating system, supply that system's font directory.

The source paths default to the files beside the script. An independent replay can write to a new directory:

```sh
python generate_fuel_prices.py --seed 20261204 --font-dir /path/to/fonts --output replay-output
```

Use `--monthly` and `--provenance` to supply another location for the same checked inputs. The monthly CSV's SHA-256 must match `benchmark-provenance.json`. Inputs are never overwritten. Local preview/earlier-attempt folders are not package inputs.

PDFs are generated directly with ReportLab in the prior report's format: a 792 × 792 pt standalone page and a paper crop with MediaBox and CropBox `[25, 350, 770, 792]`. Title/subtitle positions, Times New Roman sizes, axis box, legend, table spacing and footnote blocks are retained. The original blue solid gasoline line and orange dashed diesel line are retained. The numerical y-range is 80–135 cents/L to accommodate the new data; source/model notes identify the new provenance. The paper figure contains the original title/subtitle and plot, with the new synthetic-model description supplied by its manuscript caption.

For an optional standalone PNG, add `--png`. Only that option requires the external Poppler command `pdftoppm`; default CSV, JSON and PDF generation does not.

## Input and tax adjustment

`vancouver-monthly.csv` preserves the Vancouver observations extracted from Statistics Canada Table 18-10-0001-01. `benchmark-provenance.json` records the official download, archive/extract SHA-256, vectors, unit, period, licence, attribution and historical tax references.

For pump price `P`, GST fraction `g`, Vancouver motor-fuel tax `T_V` and non-metropolitan motor-fuel tax `T_N`, all per-litre amounts in cents:

```text
target = (P / (1 + g) - T_V + T_N) * (1 + g)
       = P + (T_N - T_V) * (1 + g)
```

| Fuel | Vancouver package, cents/L | Rest-of-BC package, cents/L | GST | Tax-inclusive adjustment, cents/L |
| --- | ---: | ---: | ---: | ---: |
| Regular gasoline | 25.50 | 14.50 | 5% | -11.55 |
| Diesel | 26.00 | 15.00 | 5% | -11.55 |

These historical rates apply throughout the modelled period. Common federal excise and carbon levies remain inside the benchmark; they are not subtracted or added again. The monthly targets are **modelled tax adjustments** of observed Vancouver prices.

The archived government references are listed in the provenance JSON:

- [BC Financial and Economic Review 2017, tax comparison](https://www2.gov.bc.ca/assets/gov/british-columbians-our-governments/government-finances/financial-economic-review/financial-economic-review-2017.pdf#page=58).
- [BC Budget and Fiscal Plan 2015, tax comparison](https://bcbudget.gov.bc.ca/2015/bfp/2015_budget_and_fiscal_plan.pdf#page=114).
- [Natural Resources Canada, 2015 Annual Review, pump taxes and GST](https://natural-resources.canada.ca/sites/nrcan/files/energy/files/pdf/2015/2015AnnualReviewFinal.pdf#page=6).

## Daily variation

The release seed is **20261204**. NumPy PCG64 uses three deterministic SeedSequence child streams: one shared component and independent gasoline- and diesel-specific components.

For each component, the daily state is `clip(rho * previous + sigma * standard_normal, -bound, bound)`, starting at zero and carried continuously across all 1,096 dates.

| Component | rho | Innovation standard deviation, cents/L | Absolute bound, cents/L |
| --- | ---: | ---: | ---: |
| Shared | 0.85 | 0.65 | 3.00 |
| Each fuel-specific component | 0.60 | 0.35 | 1.00 |

Within each calendar month, each component's mean is subtracted. If centering exceeds its amplitude bound, that month's component is uniformly scaled back to the bound. Each fuel adds the common component and its own component to its monthly target.

The published CSV uses 0.01-cent precision. A deterministic largest-remainder allocation of the daily deviations makes their integer hundredth-cent sum exactly zero for each fuel and month. Fractional ties use chronological order. Consequently, every published monthly mean equals its target exactly and every daily deviation is at most 4.00 cents/L.

These parameters are scenario choices, not fitted estimates of historical daily retail volatility. Month-constant targets can create month-boundary steps. Centering introduces within-month dependence; the resulting process is not claimed to be an unmodified stationary AR(1) series. The validation JSON reports the realized correlations and bounds.

## Outputs

| File | Contents |
| --- | --- |
| `fuel-prices.csv` | 1,096 daily rows; existing schema `date,gasoline_price,diesel_price`, cents/L, two decimals. The date is the scenario's local calendar date. |
| `fuel-prices.pdf` | Standalone chart, three-row annual summary and source/model notes. |
| `fuel-prices.png` | Optional raster version of the standalone chart and summary, generated only with `--png`. |
| `fuel-prices-plot.pdf` | Chart-only publication figure. Its caption should identify the synthetic variation, tax-adjusted monthly benchmark and source. |
| `fuel-prices-annual.json` | Day-weighted annual means/minima/maxima, day counts and gasoline-minus-diesel differences, cents/L. Differences use unrounded means and are rounded once at the end. |
| `monthly-targets.csv` | Vancouver inputs, adjusted targets and independently checked published means for all 36 months. |
| `validation.json` | Input/code/output hashes, model parameters, recorded runtime/fonts and verification results. |

The generator reads the saved CSV independently with Decimal arithmetic to check every date, numeric format, monthly mean and deviation bound. It tests same-seed replay and different-seed sensitivity. The complete-year means do not depend on the daily seed because monthly means are constrained. PDF timestamps are omitted; byte identity is expected within the recorded runtime/font versions. Exact cross-version PDF-byte identity is not asserted.

## Source credit

Adapted from Statistics Canada, Table 18-10-0001-01, 2015–2017. This does not constitute an endorsement by Statistics Canada of this product.

[Monthly average retail prices for gasoline and fuel oil, by geography](https://doi.org/10.25318/1810000101-eng) · [Statistics Canada Open Licence](https://www.statcan.gc.ca/en/terms-conditions/open-licence).

The unchanged monthly source extract also carries the original-source credit recorded in `benchmark-provenance.json`. Retain both notices when distributing the source and synthetic outputs together.
