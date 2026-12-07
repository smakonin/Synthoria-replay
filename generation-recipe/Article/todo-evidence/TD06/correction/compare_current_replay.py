"""Compare fresh private utility outputs with manifest-selected adopted homes.

This replaces historical-root private comparisons for the current revision.
It does not alter the original comparison code or its historical receipts.
"""
import argparse
import json
from pathlib import Path
import sys

from current_utility_sources import CurrentSources, ROOT, DEFAULT, sha


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--work', type=Path, required=True)
    p.add_argument('--manifest', type=Path, default=DEFAULT)
    p.add_argument('--homes', nargs='+')
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    sources = CurrentSources(args.manifest)
    homes = args.homes or list(sources.manifest['homes'])
    assert len(set(homes)) == len(homes) and set(homes) <= set(sources.manifest['homes'])
    if args.output.exists():
        raise FileExistsError('Choose a new comparison receipt: ' + str(args.output))
    sys.path.insert(0, str(ROOT / 'Design/replay'))
    from compare_stratified_replay import compare_archive, PRIVATE_ARCHIVES, PRIVATE_SUMMARIES
    results = []
    for home in homes:
        fresh = args.work / '.private/stratified-utilities-run/homes' / home
        reference = sources.home_dir(home)
        identities = sources.manifest['homes'][home]['files']
        arrays = {n: compare_archive(fresh / n, reference / n, identities[n]['sha256']) for n in PRIVATE_ARCHIVES}
        csvs = {}
        for n in PRIVATE_SUMMARIES:
            before = sha(reference / n)
            assert before == identities[n]['sha256'], (home, n, 'adopted reference changed')
            after = sha(fresh / n)
            csvs[n] = {'issued_sha256': before, 'rebuilt_sha256': after, 'byte_match': before == after}
        results.append({'home_id': home, 'adopted_reference_directory': str(reference.relative_to(ROOT)),
                        'archive_comparisons': arrays, 'summary_comparisons': csvs,
                        'all_arrays_exact': all(r['all_arrays_exact'] for r in arrays.values()),
                        'all_summary_CSVs_byte_match': all(r['byte_match'] for r in csvs.values())})
    report = {'home_count': len(homes), 'homes': results,
              'all_arrays_exact': all(r['all_arrays_exact'] for r in results),
              'all_summary_CSVs_byte_match': all(r['all_summary_CSVs_byte_match'] for r in results),
              'source_manifest_sha256': sha(args.manifest), 'comparator_sha256': sha(Path(__file__)),
              'historical_reference_fallback_allowed': False}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({k: v for k, v in report.items() if k != 'homes'}, indent=2))
    if not report['all_arrays_exact'] or not report['all_summary_CSVs_byte_match']:
        raise SystemExit('Fresh outputs differ from the manifest-selected adopted references')


if __name__ == '__main__':
    main()
