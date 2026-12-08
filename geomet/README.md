# Synthoria GeoMet and fuel-price source inputs

This supplement contains four original MSC GeoMet JSON responses for Castlegar A and the 36-month Vancouver gasoline and diesel benchmark used to generate Synthoria's daily prices. The dataset outputs are in [Synthoria's Zenodo release](https://doi.org/10.5281/zenodo.24896138).

- [Download the source ZIP](https://github.com/smakonin/Synthoria-replay/releases/download/geomet-v1.0.0/synthoria-selected-source-inputs.zip)
- [Browse the source manifest](source-manifest.json) for original requests, dates, checksums and output file locations.

## Browse the individual source files

The paths under `inputs/` mirror the ZIP layout. Use **Raw** or **Download raw file** if GitHub does not preview a large JSON file.

| File | Contents |
| --- | --- |
| [daily-1141455.json](inputs/geomet/daily-1141455.json) | Castlegar A daily observations |
| [hourly-1141460-2015-local-year.json](inputs/geomet/hourly-1141460-2015-local-year.json) | Castlegar A hourly observations for 2015 |
| [hourly-1141460-2016-local-year.json](inputs/geomet/hourly-1141460-2016-local-year.json) | Castlegar A hourly observations for 2016 |
| [hourly-1141460-2017-local-year.json](inputs/geomet/hourly-1141460-2017-local-year.json) | Castlegar A hourly observations for 2017 |
| [vancouver-monthly.csv](inputs/statcan/vancouver-monthly.csv) | Monthly Vancouver regular gasoline and diesel benchmark, 2015–2017 |

The daily response uses climate ID 1141455 and credits the Co-operative Climate Network. The three hourly responses for 2015–2017 use climate ID 1141460 and credit NAV CANADA. Weather files are distributed under the [MSC GeoMet End-use Licence](https://eccc-msc.github.io/open-data/licence/readme_en/). The benchmark retains the [Statistics Canada Open Licence](https://www.statcan.gc.ca/en/terms-conditions/open-licence) and credit in the manifest.

To verify the ZIP from this folder, run `shasum -a 256 -c synthoria-selected-source-inputs.zip.sha256`.
