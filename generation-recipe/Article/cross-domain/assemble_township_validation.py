"""Assemble completed utility checks; this does not replace their full reruns."""
from pathlib import Path
import csv
import hashlib
import json

ROOT = Path(__file__).resolve().parents[2]
FINAL = ROOT / "final_dataset"
HOMES = [f"SYN-H{i:02d}" for i in range(1, 57)]


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def assemble():
    names = {
        "water": "household-water-independent-validation.json",
        "gas": "household-gas-independent-validation.json",
        "csv": "household-utilities-csv-readback.json",
        "bills": "household-utility-bills/independent-billing-checks.json",
        "delivery": "household-water-delivery-target-summary.json",
        "generation": "household-utilities-generation.json",
    }
    proof = {key: json.loads((FINAL / name).read_text()) for key, name in names.items()}
    assert proof["water"]["all_pass"]
    assert proof["water"]["home_ids"] == HOMES
    assert [home["home_id"] for home in proof["gas"]["homes"]] == HOMES
    assert all(all(home["checks"].values()) for home in proof["gas"]["homes"])
    assert proof["gas"]["summary"]["H05bitparity"]
    assert proof["csv"]["all_minute_and_daily_checks_pass"]
    assert proof["csv"]["wide_files"] == 7
    assert proof["csv"]["minute_rows_per_file"] == 1578240
    assert proof["bills"]["all_line_items_and_credit_banks_match"]
    assert proof["bills"]["electricity_bills_independently_recomputed"] == 2016
    assert proof["bills"]["gas_bills_independently_recomputed"] == 2016
    assert proof["bills"]["water_fee_rows_checked"] == 168
    assert proof["bills"]["annual_rows_reconciled"] == 168
    assert proof["delivery"]["missed40_minutes"] == proof["gas"]["summary"]["unmet40minutes"]
    assert proof["delivery"]["missed30_minutes"] == 0
    assert proof["delivery"]["positive_warm40_request_minutes"] == sum(
        home["positive_warm40_request_minutes"] for home in proof["delivery"]["homes"]
    )
    assert proof["delivery"]["homes"] and len(proof["delivery"]["homes"]) == 56
    assignment = FINAL / "household-heating-efficiency.json"
    assert sha(assignment) == proof["gas"]["assignment_sha256"] == proof["generation"]["assignment_sha256"]
    assignment_csv = FINAL / "household-heating-efficiency.csv"
    with assignment_csv.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert sorted({row["home_id"] for row in rows}) == HOMES
    assert len(rows) == 132
    # The checker reports the hash of every public wide file it fully read.
    for item in proof["csv"]["files"]:
        assert sha(FINAL / item["path"]) == item["sha256"]
    # Prefix/schema coverage for every newly generated utility CSV, including
    # sparse event/trial/exception records and service/account metadata.
    csv_paths = {FINAL / item["path"] for item in proof["csv"]["files"]}
    csv_paths.update(FINAL / name for name in [
        "household-utilities-daily.csv", "household-heating-efficiency.csv",
        "household-water-heater-exceptions.csv",
    ])
    for directory in ["household-utility-events", "household-utility-bills"]:
        csv_paths.update((FINAL / directory).glob("*.csv"))
    csv_paths = sorted(csv_paths)
    for path in csv_paths:
        with path.open(newline="") as stream:
            header = next(csv.reader(stream))
        assert header[:2] == ["timestamp_utc", "datetime_local"], str(path)
    report = {
        "all_completed_utility_checks_pass": True,
        "scope": "All 56 residential water, gas and utility-bill outputs, 2015-2017",
        "home_ids": HOMES,
        "minute_intervals_per_home": 1578240,
        "home_minute_intervals_per_quantity": 88381440,
        "wide_csv_files": 7,
        "daily_home_rows": 61376,
        "itemized_service_period_bills": 4200,
        "annual_household_summaries": 168,
        "heating_assignment_rows": len(rows),
        "CSV_prefix_files_checked": len(csv_paths),
        "H05_reference_bit_parity": True,
        "delivery_targets": {key: value for key, value in proof["delivery"].items() if key != "homes"},
        "gas_summary": proof["gas"]["summary"],
        "totals": proof["generation"]["totals"],
        "evidence": {
            key: {"path": name, "sha256": sha(FINAL / name)} for key, name in names.items()
        },
        "assignment_sha256": sha(assignment),
        "assembler_sha256": sha(Path(__file__)),
        "limits": [
            "Accounting, conservation and export checks do not establish independent behavioural realism or population representativeness.",
            "Source heating ratings remain unknown; efficiencies are explicit synthetic equipment assignments, not certified AFUE/FE measurements.",
            "Water feasibility shares the existing production-routine oracle, as identified in its independent reconstruction report.",
            "Finite-tank target shortfalls are retained with actual delivered temperatures; they are not missing observations.",
            "Unrounded source arrays and full replay require the archived generation inputs; public CSVs and ledgers are independently readable.",
            "Whole-release archival completion, watershed-context records and held-out realism comparisons remain separate milestones.",
        ],
    }
    (FINAL / "household-utilities-validation.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({key: value for key, value in report.items() if isinstance(value, (bool, int))}, indent=2))


if __name__ == "__main__":
    assemble()
