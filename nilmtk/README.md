# Build Synthoria-NILMTK.h5

Use the approved, flat deposit CSVs for 2015–2017. Put them together under one directory with their published filenames. The builder reads power and energy for 56 homes and three sites, West Hydro station and voltage series, and supporting electrical registers. The prebuilt archive has a reserved Zenodo DOI: [10.5281/zenodo.24896138](https://doi.org/10.5281/zenodo.24896138).

From the repository root, use Python 3.12 with the archive runtime specified in [requirements.txt](requirements.txt). The two Git dependencies require Git. Use a fresh writable scratch directory with room for the archive, per-input HDF5 shards and temporary matrices. Keep the input and scratch directories separate. The build command overwrites previous build outputs in the scratch directory.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r nilmtk/requirements.txt
export SYNTHORIA_DEPOSIT=/absolute/path/to/deposit
export SYNTHORIA_HDF_WORK=/absolute/path/to/fresh/scratch
.venv/bin/python nilmtk/build_dataverse_hdf.py --workers 3
```

The builder writes `Synthoria-NILMTK.h5` and `verified.json` in the scratch directory. It reads the meters back through NILMTK and checks timestamps and measurements against the CSVs. The archive stores active energy in kWh. Building numbers span 1–181 with number 4 reserved. Compare the validation results across builds, since HDF5 serialization can vary with the runtime.

For a separate check of all household electrical series, run:

```sh
.venv/bin/python nilmtk/validate_approved_household_hdf.py \
  --archive "$SYNTHORIA_HDF_WORK/Synthoria-NILMTK.h5" \
  --source "$SYNTHORIA_DEPOSIT" --workers 2 \
  --output "$SYNTHORIA_HDF_WORK/household-validation.json"
```
