#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Compare synthetic utility bills with assigned 2015 household income.

Python 3.9+ standard library only. Release inputs are read-only; no private
project modules, raw meter records or tariff recalculation are required.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import platform
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext
from fractions import Fraction
from pathlib import Path
from statistics import median

YEARS = (2015, 2016, 2017)
HOMES = {f"SYN-H{i:02d}" for i in range(1, 57)}
FIXED_LOCAL = timezone(timedelta(hours=-8))
ZERO = Decimal("0")
CENT = Decimal("0.01")
PERCENT_PRECISION = Decimal("0.000001")
SOURCE_NAMES = (
    "household-metadata.csv", "household-utility-accounts.csv",
    "household-electricity-bills.csv", "household-gas-bills.csv",
    "household-water-bills.csv", "household-annual-bills.csv",
)
CHARGE_COMPONENTS = {
    "electricity": ("BASIC_CHARGE", "STEP1_CHARGE", "STEP2_CHARGE", "RATE_RIDER",
                    "GST", "PST", "CLEAN_ENERGY_LEVY"),
    "gas": ("BASIC_CHARGE", "DELIVERY_WITH_RIDERS", "STORAGE_TRANSPORT_WITH_RIDER",
            "COMMODITY_CHARGE", "CARBON_TAX", "CLEAN_ENERGY_LEVY", "GST", "PST"),
    "water": ("ANNUAL_FEE", "VOLUMETRIC_CHARGE", "GST", "PST"),
}
ACCOUNT_FIELDS = {"electricity": "ELECTRICITY_ACCOUNT_ID", "gas": "GAS_ACCOUNT_ID", "water": "CCID_ACCOUNT_ID"}
ANNUAL_FIELDS = {"electricity": "ELECTRICITY_BILLED", "gas": "GAS_BILLED", "water": "WATER_BILLED"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def decimal(value):
    result = Decimal(value)
    require(result.is_finite(), f"Nonfinite numeric value: {value!r}")
    return result


def money(value):
    result = decimal(value)
    require(result == result.quantize(CENT), f"Non-cent monetary amount: {value!r}")
    return result


def independent_cents(value):
    """Parse source monetary strings as integers, independently of Decimal."""
    sign = -1 if value.startswith("-") else 1
    raw = value.lstrip("+-")
    whole, point, fraction = raw.partition(".")
    require(whole.isdigit() and (not point or fraction.isdigit()), f"Invalid money: {value!r}")
    require(len(fraction) <= 2, f"Expected cent precision: {value!r}")
    return sign * (int(whole) * 100 + int(fraction.ljust(2, "0") or "0"))


def boolean(value):
    require(value in ("True", "False"), f"Invalid boolean: {value!r}")
    return value == "True"


def monetary_text(value):
    return format(value.quantize(CENT), ".2f")


def percentage(value):
    return format(value.quantize(PERCENT_PRECISION, rounding=ROUND_HALF_UP), ".6f")


def prefix(day):
    local = datetime.combine(day, time.min, tzinfo=FIXED_LOCAL)
    return {"TIMESTAMP_UTC": str(int(local.timestamp())), "LOCAL_DATE": day.isoformat(), "LOCAL_TIME": "00:00:00"}


def validate_prefix(row, day):
    expected = prefix(day)
    require(all(row[k] == v for k, v in expected.items()), f"Fixed-clock timestamp mismatch: {row.get('HOME_ID')} {day}")


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        require(reader.fieldnames and len(set(reader.fieldnames)) == len(reader.fieldnames), f"Invalid header: {path.name}")
        rows = list(reader)
    require(all(None not in row for row in rows), f"Malformed row: {path.name}")
    return rows


def index_unique(rows, fields, name):
    result = {}
    for row in rows:
        key = tuple(row[f] for f in fields)
        require(key not in result, f"Duplicate {name} key: {key}")
        result[key] = row
    return result


def write_csv(path, rows):
    require(bool(rows), f"Refusing an empty output: {path.name}")
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def run(release, output):
    require(release.is_dir(), f"Release directory does not exist: {release}")
    require(output != release and release not in output.parents, "Choose an output directory outside the release to preserve its inputs.")
    paths = {name: release / name for name in SOURCE_NAMES}
    require(all(path.is_file() for path in paths.values()), "The release is missing one or more of the six required household CSVs.")
    source_hashes = {name: digest(path) for name, path in paths.items()}
    source = {name: read_csv(path) for name, path in paths.items()}
    meta = index_unique(source["household-metadata.csv"], ("HOME_ID",), "metadata")
    accounts = index_unique(source["household-utility-accounts.csv"], ("HOME_ID",), "account")
    annual = index_unique(source["household-annual-bills.csv"], ("HOME_ID", "YEAR"), "annual bill")
    require({key[0] for key in meta} == HOMES and len(meta) == 56, "Metadata must cover exactly SYN-H01–SYN-H56.")
    require(set(accounts) == set(meta), "Account-to-household join is not one-to-one and complete.")
    expected_keys = {(home, str(year)) for home in HOMES for year in YEARS}
    require(set(annual) == expected_keys, "Annual bills must cover exactly 56 homes × three years.")
    incomes = {}
    for home in sorted(HOMES):
        metadata, account = meta[(home,)], accounts[(home,)]
        validate_prefix(metadata, date(2015, 1, 1))
        validate_prefix(account, date(2015, 1, 1))
        for field in ("DISTRICT", "PARCEL_ID", "BUILDING_ID", "METER_ID"):
            require(bool(metadata[field]), f"Missing {field}: {home}")
        incomes[home] = money(metadata["GROSS_HOUSEHOLD_INCOME_2015_CAD"])
        require(incomes[home] > 0, f"A strictly positive assigned income is required for a ratio: {home}")
        for field in ACCOUNT_FIELDS.values():
            require(bool(account[field]), f"Missing service account {field}: {home}")
        boolean(account["PV_NET_METERING"])
        boolean(account["CCID_FEE_APPLIES"])
        require(decimal(account["GENERATION_BANK_INITIAL"]) == 0, f"Unexpected nonzero initial bank: {home}")
    for field in ("BUILDING_ID", "METER_ID"):
        require(len({r[field] for r in meta.values()}) == 56, f"Expected unique {field} per home.")
    for field in ACCOUNT_FIELDS.values():
        require(len({r[field] for r in accounts.values()}) == 56, f"Shared service-account ID: {field}")

    totals = defaultdict(lambda: {"electricity": ZERO, "gas": ZERO, "water": ZERO, "surplus": ZERO})
    counts = defaultdict(Counter)
    cents_totals = defaultdict(lambda: defaultdict(int))
    service_check_count = charge_check_count = 0
    for utility in ("electricity", "gas", "water"):
        name = f"household-{utility}-bills.csv"
        rows = source[name]
        expected_rows = 168 if utility == "water" else 2016
        require(len(rows) == expected_rows, f"Unexpected {utility} bill count: {len(rows)}")
        indexed = index_unique(rows, ("HOME_ID", "LOCAL_DATE"), f"{utility} service period")
        expected_periods = {(home, date(year, month, 1).isoformat()) for home in HOMES for year in YEARS
                            for month in ([1] if utility == "water" else range(1, 13))}
        require(set(indexed) == expected_periods, f"Missing, extra or shifted {utility} billing periods.")
        for row in rows:
            home = row["HOME_ID"]
            account = accounts[(home,)]
            start = date.fromisoformat(row["LOCAL_DATE"])
            end = date(start.year + 1, 1, 1) if utility == "water" else (date(start.year + 1, 1, 1) if start.month == 12 else date(start.year, start.month + 1, 1))
            validate_prefix(row, start)
            require(row["PERIOD_END_EXCLUSIVE"] == end.isoformat(), f"Wrong exclusive service end: {home} {utility} {start}")
            require(int(row["SERVICE_DAYS"]) == (end - start).days, f"Wrong service days: {home} {utility} {start}")
            require(row["ACCOUNT_ID"] == account[ACCOUNT_FIELDS[utility]], f"Wrong account link: {home} {utility}")
            if utility in ("electricity", "gas"):
                require(row["RATE_SCHEDULE"] == account[f"{utility.upper()}_RATE_SCHEDULE"], f"Wrong rate schedule: {home} {utility}")
            charge = money(row["TOTAL_BILLED"])
            require(charge >= 0, f"Negative billed total: {home} {utility} {start}")
            require(sum((money(row[c]) for c in CHARGE_COMPONENTS[utility]), ZERO) == charge, f"Charge components do not reconcile: {home} {utility} {start}")
            key = (home, start.year)
            totals[key][utility] += charge
            cents_totals[key][utility] += independent_cents(row["TOTAL_BILLED"])
            counts[key][utility] += 1
            if utility == "electricity":
                payout = money(row["SURPLUS_PAYMENT"])
                require(payout >= 0 and money(row["NET_COST"]) == charge - payout, f"Electricity payout/net-cost mismatch: {home} {start}")
                require(decimal(row["BILLED_ENERGY"]) >= 0, f"Negative billed energy: {home} {start}")
                if not boolean(account["PV_NET_METERING"]):
                    require(payout == 0 and decimal(row["GRID_EXPORT"]) == 0, f"Non-PV account has export or surplus payment: {home}")
                if payout > 0:
                    require(boolean(account["PV_NET_METERING"]) and start.month == 12, f"Unexpected surplus-settlement period: {home} {start}")
                totals[key]["surplus"] += payout
                cents_totals[key]["surplus"] += independent_cents(row["SURPLUS_PAYMENT"])
            if utility == "water" and not boolean(account["CCID_FEE_APPLIES"]):
                require(charge == 0, f"CCID fee charged to an ineligible account: {home}")
            charge_check_count += 1
            service_check_count += 1

    rows, exact_ratios = [], []
    yearly = defaultdict(list)
    annual_reconciliations = 0
    for home in sorted(HOMES):
        for year in YEARS:
            key = (home, year)
            a = annual[(home, str(year))]
            t = totals[key]
            require(counts[key] == {"electricity": 12, "gas": 12, "water": 1}, f"Incomplete billing year: {key}")
            for utility, field in ANNUAL_FIELDS.items():
                require(t[utility] == money(a[field]), f"Annual {utility} reconciliation failed: {key}")
                require(cents_totals[key][utility] == independent_cents(a[field]), f"Independent integer-cent reconciliation failed: {key} {utility}")
            payout = t["surplus"]
            billed = sum((t[u] for u in ("electricity", "gas", "water")), ZERO)
            after_payout = billed - payout
            require(payout == money(a["ELECTRICITY_SURPLUS_PAYMENT"]), f"Annual payout reconciliation failed: {key}")
            require(after_payout == money(a["NET_COST"]), f"Annual after-payout cost reconciliation failed: {key}")
            require(sum(cents_totals[key][u] for u in ("electricity", "gas", "water")) - cents_totals[key]["surplus"] == independent_cents(a["NET_COST"]), f"Independent net-cost reconciliation failed: {key}")
            income = incomes[home]
            ratio, net_ratio = 100 * billed / income, 100 * after_payout / income
            # Check each displayed ratio using rational arithmetic on integer cents.
            billed_fraction = Fraction(int(billed * 100) * 100, int(income * 100))
            net_fraction = Fraction(int(after_payout * 100) * 100, int(income * 100))
            require(percentage(Decimal(billed_fraction.numerator) / Decimal(billed_fraction.denominator)) == percentage(ratio), f"Ratio check failed: {key}")
            require(percentage(Decimal(net_fraction.numerator) / Decimal(net_fraction.denominator)) == percentage(net_ratio), f"After-payout ratio check failed: {key}")
            metadata, account = meta[(home,)], accounts[(home,)]
            row = {**prefix(date(year, 1, 1)), "HOME_ID": home, "YEAR": year,
                   "PERIOD_END_EXCLUSIVE": date(year + 1, 1, 1).isoformat(),
                   **{field: metadata[field] for field in ("DISTRICT", "PARCEL_ID", "BUILDING_ID", "METER_ID")},
                   **{field: account[field] for field in ("ELECTRICITY_ACCOUNT_ID", "GAS_ACCOUNT_ID", "CCID_ACCOUNT_ID", "ELECTRICITY_RATE_SCHEDULE", "GAS_RATE_SCHEDULE", "PV_NET_METERING", "CCID_FEE_APPLIES")},
                   "INCOME_REFERENCE_YEAR": 2015, "ASSIGNED_BEFORE_TAX_INCOME_2015_CAD": monetary_text(income),
                   "RATIO_BASIS": "2015 assigned-income scenario" if year == 2015 else "later-year bills / frozen assigned 2015 income",
                   "ELECTRICITY_BILLED_CAD": monetary_text(t["electricity"]), "GAS_BILLED_CAD": monetary_text(t["gas"]),
                   "WATER_BILLED_CAD": monetary_text(t["water"]), "TOTAL_BILLED_CAD": monetary_text(billed),
                   "ELECTRICITY_SURPLUS_PAYMENT_CAD": monetary_text(payout),
                   "COST_AFTER_SURPLUS_PAYMENT_CAD": monetary_text(after_payout),
                   "BILLED_COST_TO_ASSIGNED_2015_INCOME_PERCENT": percentage(ratio),
                   "AFTER_PAYOUT_COST_TO_ASSIGNED_2015_INCOME_PERCENT": percentage(net_ratio),
                   "ELECTRICITY_BILL_COUNT": 12, "GAS_BILL_COUNT": 12, "WATER_BILL_COUNT": 1}
            rows.append(row)
            yearly[year].append({"home": home, **t, "billed": billed, "after_payout": after_payout, "ratio": ratio, "net_ratio": net_ratio})
            exact_ratios.append({"HOME_ID": home, "YEAR": year,
                                 "billed_cost_percent_exact_fraction": {"numerator": billed_fraction.numerator, "denominator": billed_fraction.denominator},
                                 "after_payout_cost_percent_exact_fraction": {"numerator": net_fraction.numerator, "denominator": net_fraction.denominator}})
            annual_reconciliations += 1
    require(len(rows) == 168, "Output household-year coverage is incomplete.")
    income_sum = sum(incomes.values(), ZERO)
    summaries = []
    summary_exact = []
    for year in YEARS:
        values = yearly[year]
        summed = {field: sum((r[field] for r in values), ZERO) for field in ("electricity", "gas", "water", "billed", "surplus", "after_payout")}
        ratio_of_sums = 100 * summed["billed"] / income_sum
        net_ratio_of_sums = 100 * summed["after_payout"] / income_sum
        ratios = [r["ratio"] for r in values]
        summaries.append({**prefix(date(year, 1, 1)), "YEAR": year, "HOUSEHOLDS": 56,
                          "ASSIGNED_2015_INCOME_SUM_CAD": monetary_text(income_sum),
                          "ELECTRICITY_BILLED_CAD": monetary_text(summed["electricity"]), "GAS_BILLED_CAD": monetary_text(summed["gas"]),
                          "WATER_BILLED_CAD": monetary_text(summed["water"]), "TOTAL_BILLED_CAD": monetary_text(summed["billed"]),
                          "ELECTRICITY_SURPLUS_PAYMENT_CAD": monetary_text(summed["surplus"]),
                          "COST_AFTER_SURPLUS_PAYMENT_CAD": monetary_text(summed["after_payout"]),
                          "BILLED_COST_TO_ASSIGNED_2015_INCOME_RATIO_OF_SUMS_PERCENT": percentage(ratio_of_sums),
                          "AFTER_PAYOUT_COST_TO_ASSIGNED_2015_INCOME_RATIO_OF_SUMS_PERCENT": percentage(net_ratio_of_sums),
                          "MEDIAN_HOUSEHOLD_BILLED_COST_RATIO_PERCENT": percentage(median(ratios)),
                          "MIN_HOUSEHOLD_BILLED_COST_RATIO_PERCENT": percentage(min(ratios)),
                          "MAX_HOUSEHOLD_BILLED_COST_RATIO_PERCENT": percentage(max(ratios)),
                          "HOMES_RECEIVING_SURPLUS_PAYMENT": sum(r["surplus"] > 0 for r in values)})
        # Independent integer-cent aggregate checks from the separate annual CSV.
        for field, annual_fields in {"billed": ("ELECTRICITY_BILLED", "GAS_BILLED", "WATER_BILLED"),
                                     "surplus": ("ELECTRICITY_SURPLUS_PAYMENT",), "after_payout": ("NET_COST",)}.items():
            expected_cents = sum(independent_cents(annual[(home, str(year))][f]) for home in HOMES for f in annual_fields)
            require(expected_cents == int(summed[field] * 100), f"Independent year aggregate failed: {year} {field}")
        summary_exact.append({"YEAR": year, "ratio_of_sums_percent_decimal_50_digit_context": str(ratio_of_sums),
                              "unweighted_median_household_ratio_percent_decimal_50_digit_context": str(median(ratios))})

    require(all(digest(path) == source_hashes[name] for name, path in paths.items()), "A source changed during execution; no outputs were written.")
    output.mkdir(parents=True, exist_ok=True)
    household_path, summary_path = output / "household-utility-cost-income.csv", output / "annual-summary.csv"
    for path in (household_path, summary_path, output / "validation.json"):
        require(not path.is_symlink(), f"Refusing a symlink output: {path}")
    write_csv(household_path, rows)
    write_csv(summary_path, summaries)
    # Round-trip the actual files before declaring success.
    require(read_csv(household_path) == [{key: str(value) for key, value in row.items()} for row in rows], "Household CSV round-trip failed.")
    require(read_csv(summary_path) == [{key: str(value) for key, value in row.items()} for row in summaries], "Summary CSV round-trip failed.")
    validation = {
        "status": "pass", "python": platform.python_version(), "standard_library_only": True,
        "script": {"name": Path(__file__).name, "sha256": digest(Path(__file__))},
        "sources": [{"name": name, "sha256": source_hashes[name], "bytes": path.stat().st_size,
                     "rows": len(source[name])} for name, path in paths.items()],
        "coverage": {"homes": 56, "years": list(YEARS), "household_years": 168,
                     "home_ids": sorted(HOMES), "household_year_keys_unique": True,
                     "electricity_bills": 2016, "gas_bills": 2016, "water_bills": 168,
                     "annual_bill_rows": 168, "complete_monthly_and_annual_periods": True,
                     "distinct_parcels": len({r["PARCEL_ID"] for r in meta.values()}),
                     "distinct_buildings": 56, "shared_parcel_ids": {p: n for p, n in Counter(r["PARCEL_ID"] for r in meta.values()).items() if n > 1}},
        "services": {"electricity_accounts": 56, "gas_accounts": 56, "ccid_accounts": 56,
                     "ccid_fee_applies_homes": sum(boolean(r["CCID_FEE_APPLIES"]) for r in accounts.values()),
                     "pv_net_metering_homes": sum(boolean(r["PV_NET_METERING"]) for r in accounts.values()),
                     "initial_generation_banks_zero": True,
                     "note": "Account/service labels describe this synthetic billing configuration; IDs are not records of actual customers."},
        "definitions": {"primary_cost": "Sum of electricity, gas and water TOTAL_BILLED: fixed/service charges, consumption charges, riders, levies and taxes; before a separate electricity cash surplus payment.",
                        "credit_treatment": "Released electricity BILLED_ENERGY and charges already reflect tariff net metering/generation-bank use. Do not subtract exports or bank energy again. SURPLUS_PAYMENT is a separate cash settlement, not an extra bill charge.",
                        "after_payout_cost": "Primary billed cost minus ELECTRICITY_SURPLUS_PAYMENT; reconciles with annual NET_COST.",
                        "income": "Assigned fictional household before-tax annual income for 2015, nominal CAD, held fixed as the denominator for all three billing years.",
                        "ratio": "100 × annual scenario cost / assigned 2015 income; 2016–2017 compare later-year bills with a frozen 2015 denominator. No inflation adjustment, income projection, poverty classification, observed burden or causal interpretation.",
                        "aggregate_ratio": "Ratio of summed costs to the sum of the 56 assigned incomes, distinct from an unweighted median household ratio.",
                        "scope": "Published utility account charges only; other living costs, equipment/capital costs, private-water costs and unmodelled services are outside this example.",
                        "clock": "Fixed UTC-08:00; each output prefix denotes 1 January at the start of its billing year; ends are exclusive.",
                        "arithmetic": "Decimal with precision 50; source money is exact to cents; ratios displayed to six decimal places with ROUND_HALF_UP. Exact rational household percentages are retained below."},
        "checks": {"metadata_and_accounts_unique_complete_home_join": True,
                   "bill_account_and_rate_links_verified": service_check_count,
                   "itemized_charge_component_sums_verified": charge_check_count,
                   "annual_household_reconciliations_verified": annual_reconciliations,
                   "independent_integer_cent_source_and_year_checks": True,
                   "independent_fraction_ratio_checks": 168,
                   "non_PV_export_and_payout_checks": True,
                   "exclusive_period_ends_service_days_and_fixed_clock_prefixes": True,
                   "sources_unchanged_during_run": True, "written_CSV_round_trip": True},
        "annual_summary": summaries, "annual_summary_exact_ratios": summary_exact,
        "household_exact_ratio_fractions": exact_ratios,
        "outputs": [{"name": path.name, "sha256": digest(path), "rows": len(values)}
                    for path, values in ((household_path, rows), (summary_path, summaries))],
    }
    (output / "validation.json").write_text(json.dumps(validation, indent=2) + "\n", encoding="utf-8")
    return summaries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True, help="Directory containing the six approved household CSVs")
    parser.add_argument("--output", type=Path, required=True, help="Analysis output directory, outside the release")
    args = parser.parse_args()
    with localcontext() as context:
        context.prec = 50
        summaries = run(args.release.resolve(), args.output.resolve())
    print(json.dumps({"status": "pass", "household_years": 168, "annual_summary": summaries}, indent=2))


if __name__ == "__main__":
    main()
