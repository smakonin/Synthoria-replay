# House 05 activity, gas bill and parcel

This standalone version of the approved release README example follows SYN-H05's first logged shower in the January 2015 gas service period. It joins the activity to overlapping minute gas readings, the household's gas account and service-period bill, its placement record and the parcel polygon. Event and service-period ends are exclusive. Synthoria uses fixed UTC−08:00 throughout the year.

Use Python 3.11 or later; only its standard library is needed. From the project root:

```sh
python3 reuse-examples/h05-event-bill-parcel/run.py \
  --release /path/to/downloaded-release \
  --output /path/to/new-house05-output
```

The release directory must contain `release-inventory.csv`, `home-placement.csv`, `household-utility-accounts.csv`, `household-gas-bills.csv`, `township-map.geojson`, `house05-activity-log.csv` and `house05-gas.csv`. The script refuses an existing output directory or an output path inside the release.

`overlapping-minutes.csv` preserves the 11 meter minutes overlapping the shower, with each minute's whole-home total and water-heater burner input. `result.json` records the joined identifiers, time bounds and complete-period arithmetic. `validation.json` records the checks, software, source hashes, inventory identity and output checksums. The expected input hashes come from the release inventory; this focused example does not rehash the large files.

The [checked output](checked-output/result.json) reproduces the approved README values: parcel PJ-P05B, 5,275,282 J of water-heater burner input during overlapping minutes, 44,640 January meter minutes and CAD 203.88 billed. The published minute total is 6,802 J below billed consumption, within the allowance for rounding each minute and the bill to whole joules.

The overlapping burner input cannot be attributed exactly to this shower. Tank storage, delayed recovery, concurrent draws and the partially overlapping final minute prevent that interpretation. The script checks the joins and accounting within the fictional scenario; it does not validate independent household behaviour.

Validation receipts and provenance are included in the [versioned companion ZIP](https://github.com/smakonin/Synthoria-replay/releases/tag/reuse-examples-v1.0.0).
