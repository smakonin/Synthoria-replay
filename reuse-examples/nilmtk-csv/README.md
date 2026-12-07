# NILMTK and CSV comparison

This standalone version of the manuscript's Usage Notes compares House 05's net meter and public charging port 1 at both electrical resolutions. It checks the first local hour on 1 January 2015: 60 power readings and four energy readings for each site, 128 values in total. The local clock is fixed UTC−08:00; the UTC window is 08:00 inclusive to 09:00 exclusive.

Use Python 3.11 or later in an existing environment containing NILMTK, NumPy, pandas, PyTables and h5py. From the project root:

```sh
python reuse-examples/nilmtk-csv/run.py \
  --release /path/to/downloaded-release \
  --output /path/to/new-comparison-output
```

The release directory must contain `release-inventory.csv`, `Synthoria-NILMTK.h5`, `house05-power.csv`, `house05-energy.csv`, `public-ev-power.csv` and `public-ev-energy.csv`. Download the companion HDF5 archive separately if necessary, keeping its filename. The script refuses an existing output directory or an output path inside the release.

`comparison.csv` records every checked reading, timestamp, meter mapping and unit conversion. NILMTK energy is in kWh; multiplying by 1,000 and rounding to hundredths of Wh reproduces the released energy values. Power is compared in W at one decimal place. `validation.json` records the scope, software versions, source hashes, inventory identity and output checksum. The expected input hashes come from the release inventory; this short example does not rehash the large archive or read its full history.

The bundled [checked output](checked-output/comparison.csv) passed in the already installed project NILMTK environment. Only the stated four series and first-hour readings were checked.

Validation receipts and provenance are included in the [versioned companion ZIP](https://github.com/smakonin/Synthoria-replay/releases/tag/reuse-examples-v1.0.0).
