# Draft 1 companion reuse examples

Browse the scripts, instructions and checked results below. The [versioned companion ZIP](https://github.com/smakonin/Synthoria-replay/releases/tag/reuse-examples-v1.0.0) also contains the validation receipts and packaging manifest.

| Example | What it demonstrates | Checked coverage |
| --- | --- | --- |
| [NILMTK/CSV comparison](nilmtk-csv/README.md) | Load matching household and public EV series with their units and timestamps | Four series, 128 first-hour readings |
| [H05 event, bill and parcel](h05-event-bill-parcel/README.md) | Follow an activity through gas meter minutes, an account, a bill and geography | One shower, 11 overlapping minutes and the complete January service period |
| [Utility cost and assigned income](utility-cost-income/README.md) | Join three utility services to synthetic household economic metadata | 56 homes, 168 household-years and 4,200 service-period bills |

Each directory contains its executable script, instructions, checked outputs and validation evidence. Supply the downloaded release directory with `--release` and choose an output directory outside it. NILMTK/CSV additionally needs an existing NILMTK environment and the separately downloaded HDF5 archive; the other two examples use Python's standard library.

The household example reports whole-home burner fuel during overlapping minutes, which cannot be attributed precisely to one shower. The economic example divides billed charges by assigned 2015 before-tax nominal income; the later-year ratios retain that baseline, and cash surplus payments are shown separately. These examples demonstrate internal joins and scenario accounting, with the limits recorded in their READMEs.

See the [licence notices](LICENSING.md). Obtain input data from [Harvard Dataverse](https://doi.org/10.7910/DVN/M99LRO) and the [Zenodo electrical archive](https://doi.org/10.5281/zenodo.24896138).
