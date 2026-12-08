# Synthoria Township

Synthoria is a synthetic community dataset linking households, utilities and economic activity. This repository hosts the electrical replay for 2015–2017. It generates 56 homes, combines their signed meter loads with the issued facility profiles, solves West Hydro for 1,578,240 consecutive minutes, and assembles 181 building groups in a NILMTK-compatible HDF5 archive. The release uses a fixed UTC−08:00 local clock throughout.

## Replay scripts

| Script | Purpose |
|---|---|
| [run.py](replay/run.py) | Check input revisions, generate the homes, and run the electrical replay through validation |
| [rebuild_grid_archive.py](replay/rebuild_grid_archive.py) | Package household meters, run West Hydro, assemble the archive and validate its CSV readback |
| [compare_archive.py](replay/compare_archive.py) | Compare the rebuilt archive with the issue by timestamp, meter value, unit and metadata |

## Verify the deposit utility files

With Python 3.12, NumPy and pandas installed, run the following from the repository root. Set `THERMAL` to a completed stratified utility replay containing `.private/stratified-utilities-run/homes/SYN-H01/gas-events.csv` through SYN-H56. Set `DEPOSIT` to the directory containing the 56 published gas-event CSVs and `release-inventory.csv`.

```sh
THERMAL=/path/to/completed/thermal-replay
DEPOSIT=/path/to/deposit
python replay/compare_deposit_utilities.py "$THERMAL" "$DEPOSIT" --gas-events-only
```

The checker rebuilds the 56 CSVs in scratch space, compares their hashes with both the deposit files and the inventory, and writes `deposit-gas-events-replay.json` under `$THERMAL`. The [reference receipt](replay/deposit-gas-events-replay.json) records all 485,605 events. Omit the flag to also check the household water and gas minute series, water-event logs and bills using the complete replay outputs and deposit.

## Rerun the pre-submission exclusion check

From this repository root, set `PROJECT` to the township working directory containing `final_final/`, the review files in `Article/deposit-review/`, and `Design/replay/deposit-gas-events-replay.json`. Use Python 3.11 or newer with h5py installed, Git with HTTPS access to this repository, and the GitHub CLI authenticated for access to the release assets.

```sh
PROJECT=/absolute/path/to/synthoria.township
python replay/check_deposit_exclusions.py --project "$PROJECT" --receipt ./submission-exclusions-new.json
```

Choose a fresh receipt filename. A successful run exits with status zero and records `status: passed`. The checker compares filenames, review aliases and exact file hashes in the staged deposit, reachable branch and tag history, and GitHub release assets. The seven reference CSVs are permitted only at their matching paths and hashes under `provenance/` and `validation/` in Git. The [recorded exclusion receipt](replay/deposit-exclusion-check.json) identifies the audited revision and deposit inventory digest.

## Build the deposit electricity archive

The reserved Zenodo DOI for the 180-building archive is [10.5281/zenodo.24896138](https://doi.org/10.5281/zenodo.24896138).

To generate the 180-building `Synthoria-NILMTK.h5` directly from the deposit CSVs, follow the [NILMTK build and validation instructions](nilmtk/README.md). The electrical replay below produces the earlier 181-building working archive.

## Run with the township project inputs

Obtain the authorized replay-input ZIP, issued `synthoria.h5`, reference receipts under `Design/replay/`, and the two supplemental design files under `Substation/` from the project maintainer. The runner uses the recorded checksums to verify the ZIP, archive, station sizing record and conductor summary. The ZIP supplies the frozen household generator and the model inputs.

On Linux ARM64, use Python 3.12, Git and a C++17 compiler. From the repository root, set the paths below to the local project and a fresh scratch directory. The scratch filesystem must support symbolic and hard links.

```sh
PROJECT=/path/to/township
BUNDLE=/path/to/township-replay-arm64.zip
WORK=/scratch/synthoria-run
python3.12 -m venv .venv
.venv/bin/python -m pip install -r "$PROJECT/Design/replay/deep1/linux-freeze.txt"
.venv/bin/python replay/run.py "$BUNDLE" "$PROJECT/final_dataset/synthoria.h5" "$WORK" --records "$PROJECT/Design/replay" --network "$PROJECT/Substation" --check-only
.venv/bin/python replay/run.py "$BUNDLE" "$PROJECT/final_dataset/synthoria.h5" "$WORK" --records "$PROJECT/Design/replay" --network "$PROJECT/Substation" --workers 4
```

The run writes one log per household and produces `combined.h5` in the scratch directory. Read `ds22-validation.json` for checks against the regenerated CSVs and `archive-comparison.json` for the numerical comparison with the issued archive. The household and grid CSV comparison files record which exports matched byte for byte.

The software license is available in [LICENSE](LICENSE). Third-party inputs retain their source terms.

## Supporting records

The [GeoMet and fuel-price input supplement](geomet/README.md) provides the exact five source files used for weather preparation and the synthetic fuel-price benchmarks.

| Record | Township project source | Purpose |
|---|---|---|
| [station-donor-days.csv](provenance/grasshoppers/station-donor-days.csv) | `final_dataset/station-donor-days.csv` | Daily donor mapping. |
| [source-block-assignments.csv](provenance/faux-mill/source-block-assignments.csv) | `final_dataset/source-block-assignments.csv` | Source intervals assigned to the mill. |
| [pv-warmup-2014-12-snowfall.csv](provenance/weather/pv-warmup-2014-12-snowfall.csv) | `final_dataset/pv-warmup-2014-12-snowfall.csv` | Original solar initialization extract. |
| [gap-estimates.csv](validation/watershed/gap-estimates.csv) | `final_dataset/cedar-creek-watershed/gap-estimates.csv` | Watershed observation gap estimates. |
| [intake-operations-annual.csv](validation/ccid/intake-operations-annual.csv) | `final_dataset/cedar-creek-watershed/intake-operations-annual.csv` | Annual intake operations check. |
| [faux-mill-quarter-hour.csv](validation/faux-mill/faux-mill-quarter-hour.csv) | `final_dataset/facilities-fixed/faux-mill-quarter-hour.csv` | Quarter-hour mean power validation series. |
| [household-bath-scheduling.csv](validation/households/bath-scheduling/household-bath-scheduling.csv) | `final_dataset/household-utility-events/SYN-H*-bath-trials.csv` | Seven-home summary derived by counting eligible, selected and placed trials per home. |
