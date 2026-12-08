# Synthoria GeoMet and fuel-price source inputs

This supplement contains four original MSC GeoMet JSON responses for Castlegar A and the 36-month Vancouver gasoline and diesel benchmark used to generate Synthoria's daily prices. The dataset outputs are in [Synthoria's Zenodo release](https://doi.org/10.5281/zenodo.24896138).

- [Download the source ZIP](https://github.com/smakonin/Synthoria-replay/releases/download/geomet-v1.0.0/synthoria-selected-source-inputs.zip)
- [Browse the source manifest](source-manifest.json) for original requests, dates, checksums and output file locations.
- [Browse the Statistics Canada benchmark CSV](../fuel-prices/vancouver-monthly.csv).

The daily response uses climate ID 1141455 and credits the Co-operative Climate Network. The three hourly responses for 2015–2017 use climate ID 1141460 and credit NAV CANADA. Weather files are distributed under the [MSC GeoMet End-use Licence](https://eccc-msc.github.io/open-data/licence/readme_en/). The benchmark retains the [Statistics Canada Open Licence](https://www.statcan.gc.ca/en/terms-conditions/open-licence) and credit in the manifest.

To verify the ZIP from this folder, run `shasum -a 256 -c synthoria-selected-source-inputs.zip.sha256`.
