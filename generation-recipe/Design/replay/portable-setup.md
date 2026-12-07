# Portable setup and input access

Use the [Dataverse release guide](../../final_final/README.md) to analyse the approved files. Its House 05 activity–bill–map example runs with standard-library Python and those files alone. The instructions below are for authorized users regenerating model outputs. The reference platform is macOS on Apple silicon, CPython 3.12.14 and Apple Clang with C11 and C++17 support. Use a fresh scratch directory on a volume with tens of GB free for the one-home test. Source snapshots contain private inputs.

## Verify downloaded release files

Preserve the original filenames and download `release-inventory.csv` with the desired files. From their directory, run the following with Python 3.11 or later. Replace the two sample filenames with any inventory entries, including `Synthoria-NILMTK.h5`. These checks use the deposit inventory for `final_final`; the larger working-stage inventory belongs to a different file collection.

```sh
python3 - README.md household-utility-accounts.csv <<'PYTHON'
import csv
import hashlib
from pathlib import Path
import sys

with open("release-inventory.csv", newline="") as stream:
    inventory = {row["FILENAME"]: row for row in csv.DictReader(stream)}
for name in sys.argv[1:]:
    path = Path(name)
    record = inventory[name]
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if path.stat().st_size != int(record["SIZE_BYTES"]) or actual != record["SHA256"]:
        raise SystemExit(f"Size or SHA-256 mismatch: {name}")
    print(f"Verified {name}")
PYTHON
```

## Obtain the inputs

| Stage | What to obtain and where |
| --- | --- |
| Offline native and meter runtime | Request `township-replay-arm64.zip` and `archive-libraries-arm64.zip` from the project maintainer. Check both against the [bundle verification record](bundle/verification.json). The first includes the frozen native source, production overrides, Python packages, donor inputs and seven-day signed-load fixture. The second supplies pinned archive libraries including NILMTK. |
| Adopted household water and gas | Request `replay-inputs.json` with the 328 files listed under its relative `snapshot` paths. On the project host they are in `.private/ds25-stratified-clean-replay/`. The [input index](stratified-clean-inputs.json) lists sizes, hashes and roles. The 5,226,893,105 bytes include the frozen workbook, timestamps, indoor temperature, occupancy, inlet and irrigation records, native electrical/event inputs, billing energy and model source. One H05 bill is labelled for comparison. Use the historical input precision and filenames. |
| Household appliance models | Follow the [verified asset download and staging guide](../../Article/todo-evidence/TD23/README.md). Download the banks and checkpoint from the public Synthoria-replay tags, and verify and extract the refiner from Dataverse file 14507914. |
| Household donors | Obtain HUE residential and weather records, AMPds2 refrigerator channel FGE, Tracebase freezer D36601, and the three original EV-CPW captures. The [bundle guide](bundle/README.md) gives donor placement, identifiers and upstream links. The [EV mapping](../../Article/pilot/2026-12-04-households/ev/README.md) identifies which capture belongs to each vehicle. |
| Weather, facilities and grid | The [production replay table](README.md#earlier-product-coverage-and-execution-order) identifies the prepared weather inputs, production seeds, facility schedules, network fixtures and corresponding entry points. See the [station and SFU-EVP R2 records](../../Gas%20Station/README.md), [sawmill donor records](../../Sawmill/Data), and [ECCC station and substitution notes](../../final_final/README.md#weather-and-water-supply). Obtain controlled donor files and historical templates by filename and hash from the maintainer. |

For current-release utilities, follow the corrected [TD23 input manifest and resolver instructions](../../Article/todo-evidence/TD23/README.md#3-request-controlled-files-and-verify-before-replay). The 328-file thermal instructions below reproduce their archived historical baseline.

## Install offline and exercise the native and meter paths

Start in a shell with `PY312` set to the absolute path to CPython 3.12.14, `BUNDLES` to the absolute directory containing both ZIPs, and `FROZEN` to the absolute directory containing the indexed water/gas snapshot. Keep the same shell for both blocks. The current directory can be anywhere.

```sh
set -eu
: "${PY312:?Set PY312}" "${BUNDLES:?Set BUNDLES}" "${FROZEN:?Set FROZEN}"
STAGE=$(mktemp -d)
STAGE=$(cd "$STAGE" && pwd -P)
export STAGE FROZEN
cd "$STAGE"
"$PY312" -c 'import platform, sys; assert platform.system()=="Darwin" and platform.machine()=="arm64" and sys.version_info[:3]==(3,12,14)'
(cd "$BUNDLES" && shasum -a 256 -c <<'HASHES'
6188f1e3a6ba166ee79d0644e633059f2761c14d434724b8d4c5efb044a2c0aa  township-replay-arm64.zip
1af8145b85ac068fcd94873252dd674f66a206cc7b782b41434a5d5b5750597d  archive-libraries-arm64.zip
HASHES
)
unzip -qo "$BUNDLES/township-replay-arm64.zip" -d inputs
"$PY312" -m venv env
env/bin/python -I inputs/Design/replay/bundle/test.py "$STAGE/work"
unzip -qo "$BUNDLES/archive-libraries-arm64.zip" archive_runtime.py
env/bin/python -I archive_runtime.py test "$BUNDLES/archive-libraries-arm64.zip" --root "$STAGE/inputs" --work "$STAGE/work"
```

A successful run creates `work/receipt.json` and `work/archive-runtime-receipt.json`. They cover the three-year native H01 output, a seven-day grid solve, and H01’s working-stage CSVs and NILMTK meters. The final Dataverse archive uses the later approved schemas.

## Exercise the historical adopted thermal model from a relocated snapshot

The following block copies only indexed inputs into a fresh working tree, verifies every copy, rebuilds the model inputs, and runs H01 for all 1,578,240 minutes. It uses the archived execution driver, a single worker and an initially absent compiled thermal library. The four final SHA-256 values come from the adopted DS25.1 clean replay.

```sh
env/bin/python -I - <<'PY'
import hashlib
import json
import os
from pathlib import Path
import shutil

source = Path(os.environ["FROZEN"])
target = Path(os.environ["STAGE"]) / "thermal"
target.mkdir()
manifest = source / "replay-inputs.json"
def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()
assert digest(manifest) == "f5808e91ba2585499cdd5092616677ea1e73efbe0e5f34a33643c5a094616639"
shutil.copyfile(manifest, target / manifest.name)
files = json.loads(manifest.read_text())["files"]
assert len(files) == 328
for item in files:
    rel = Path(item["snapshot"])
    out = target / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source / rel, out)
    assert digest(out) == item["sha256"], rel
PY
```

For the one-home check, continue below. For the full replay, go directly to the next section with the newly staged snapshot.

```sh
driver="$STAGE/thermal/Design/replay/replay_stratified_utilities.py"
env/bin/python -I "$driver" --phase prepare --work "$STAGE/thermal"
env/bin/python -I "$driver" --phase generate --homes SYN-H01 --workers 1 --work "$STAGE/thermal"
(cd "$STAGE/thermal/.private/stratified-utilities-run/homes/SYN-H01" && shasum -a 256 -c <<'HASHES'
123a201265828e693a4e2d2e2f49c449495f6584f62d3a8c52459018bcc229f8  gas-burner-substeps.npz
1a2bb6622386e9581313953fe5a2032c76ddb9bf06daa3fdf33779ba3dbaac66  gas-results.npz
56c42a4d8724cb9e7c979844a71540db1f34766ac933b75e8779e5e795b89f83  gas-tank-checkpoints.npz
7c2e41b6a9a42c6baa927af8dbf61b6a1e482bd678c8aad7b37c9c37f19f833f  water-request-minute.npz
HASHES
)
```

## Repeat the historical 56-home replay, bills and exports

Set `PROJECT` to the absolute path to the reference project containing the tools, issued `final_dataset`, private production comparison records and approved `final_final` files. Start from a newly staged snapshot, before running any one-home generation. Use the same isolated environment as above. This utility-only path needs the eight native Python distributions from the verified runtime bundle. NILMTK is needed for the separate electrical checks. The full replay used eight workers, single-threaded numerical libraries and a freshly compiled thermal engine. Allow scratch space for the 5.23 GB snapshot, native output, seven export matrices, CSVs and billing caches.

```sh
set -eu
: "${PROJECT:?Set PROJECT to the absolute project path}"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
w="$STAGE/thermal"
py="$STAGE/env/bin/python"
checker="$PROJECT/Design/replay/compare_stratified_replay.py"
"$py" -I "$checker" --work "$w" --phase freeze
"$py" -I "$PROJECT/Design/replay/replay_stratified_utilities.py" --work "$w" --phase prepare
"$py" -I "$w/Design/replay/replay_stratified_utilities.py" --work "$w" --phase generate --workers 8
"$py" -I "$checker" --work "$w" --phase homes
"$py" -I "$w/Design/replay/replay_stratified_bills.py" "$w" --reference "$PROJECT/final_dataset/household-utility-bills"
"$py" -I "$w/Article/cross-domain/export_stratified_utilities.py"
"$py" -I "$w/Article/cross-domain/check_stratified_exports.py"
"$py" -I "$checker" --work "$w" --phase public
"$py" -I "$PROJECT/Design/replay/capture_stratified_runtime.py" --work "$w"
"$py" -I "$PROJECT/Design/replay/compare_deposit_utilities.py" "$w" "$PROJECT/final_final"
```

The reference checker freezes issued digests separately from calculation inputs. Preparation uses the maintained driver to compile once before worker startup. Generation uses the archived driver bound to the 328-input manifest. The working-stage comparison checks original CSV bytes. The deposit comparison checks the published timestamps and quantities after unit conversion, event projection and bill formatting. The comparison targets are read-only.

The deposit checker also rebuilds all 56 gas-event CSVs in a temporary directory using the completed simulation’s per-home gas-event logs. It compares each regenerated SHA-256 with both the issued file and its release-inventory entry. To repeat just this check, run the following after the household generation step, with the same paths as above.

```sh
"$py" -I "$PROJECT/Design/replay/compare_deposit_utilities.py" "$w" "$PROJECT/final_final" --gas-events-only
```

The [gas-event replay receipt](deposit-gas-events-replay.json) records all 56 byte matches and the per-home counts for 485,605 events. Each successful run writes its own receipt to `$w/deposit-gas-events-replay.json`.

## Verification scope

The [test receipt](portable-setup-test.json) covers a fresh environment on the original Apple silicon host, 4,764 verified bundle members, and four byte-identical adopted House 01 utility archives. The subsequent [full replay receipt](portable-full-replay.json) covers all 56 homes in a second fresh environment on the same Mac. All 253 primary working-stage files matched byte for byte. Direct comparisons against 172 deposit files covered minute quantities, event fields and billed amounts at their published precision. The [TD23 asset audit](../../Article/todo-evidence/TD23/README.md) verified public asset downloads and their loading from a relocated fixture. Installation on an independent machine remains unverified.
