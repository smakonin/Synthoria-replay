"""Resolve the adopted TD06 utility sources without historical-root fallbacks.

Standard library only. Creating a view writes symlinks into a new directory and
never copies over, synchronizes, or modifies an original source/cache folder.
The view is an input view; generation must write to a separate new output root.
"""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
DEFAULT = Path(__file__).with_name('current-release-sources.json')


def sha(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


class CurrentSources:
    def __init__(self, manifest=DEFAULT, project=ROOT):
        self.manifest_path = Path(manifest)
        self.project = Path(project).resolve()
        self.manifest = json.loads(self.manifest_path.read_text())
        assert self.manifest['schema'] == 'synthoria-current-utility-sources-v1'
        assert self.manifest['adopted_revision'] == 'TD06 explicit child age-group correction'
        assert sorted(self.manifest['homes']) == [f'SYN-H{i:02}' for i in range(1, 57)]

    def resolve(self, entry, verify=True):
        path = self.project / entry['path']
        if not path.is_file():
            raise FileNotFoundError('Adopted source unavailable; historical fallback is forbidden: ' + str(path))
        if verify and sha(path) != entry['sha256']:
            raise RuntimeError('Adopted source identity differs: ' + str(path))
        return path

    def home_dir(self, home):
        path = self.project / self.manifest['homes'][home]['directory']
        if not path.is_dir():
            raise FileNotFoundError('Adopted home unavailable; no historical fallback: ' + str(path))
        return path

    def home_file(self, home, name, verify=True):
        return self.resolve(self.manifest['homes'][home]['files'][name], verify)

    def gas_source(self, home, verify=True):
        return self.resolve(self.manifest['homes'][home]['gas_source'], verify)

    def gas_dirs(self):
        """Accepted directly by township_bills.generate's gas_dirs argument."""
        return {home: self.home_dir(home) for home in self.manifest['homes']}

    def records(self):
        return self.resolve(self.manifest['shared']['records'])

    def state_cache(self, kind, verify=True):
        return self.resolve(self.manifest['shared']['state_caches'][kind], verify)

    def billing_cache(self, home):
        entry = self.manifest['homes'][home]['electricity_daily_cache']
        path = self.resolve(entry)
        saved = json.loads(path.read_text())
        if saved['source_sha256'] != self.manifest['homes'][home]['quarter_hour_source']['sha256']:
            raise RuntimeError('Billing cache belongs to another electricity source: ' + home)
        return path

    def verify(self, payloads=False):
        for entry in self.manifest.get('installed_release', {}).get('identities', {}).values():
            self.resolve(entry)
        for entry in self.manifest['shared']['configuration'].values():
            self.resolve(entry)
        self.records()
        for home in self.manifest['homes']:
            self.home_dir(home)
            self.home_file(home, 'run-complete.json')
            self.home_file(home, 'gas-daily.csv')
            self.gas_source(home)
            self.billing_cache(home)
            if payloads:
                for entry in self.manifest['homes'][home]['files'].values():
                    self.resolve(entry)
        if payloads:
            for entry in self.manifest['shared']['state_caches'].values():
                self.resolve(entry)
        return {'homes': 56, 'corrected': 2, 'retained': 54, 'hashes_checked': True,
                'large_payloads_rehashed': payloads, 'historical_fallback_allowed': False}

    def make_view(self, output):
        output = Path(output).resolve()
        if output.exists():
            raise FileExistsError('Choose a new input-view directory: ' + str(output))
        self.verify(payloads=False)
        output.mkdir(parents=True)

        def link(source, relative):
            target = output / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to(Path(source).resolve(), target_is_directory=Path(source).is_dir())

        for home in self.manifest['homes']:
            link(self.home_dir(home), Path('homes') / home)
            link(self.gas_source(home), Path('input-cache') / (home + '-gas-source.npz'))
            link(self.billing_cache(home), Path('billing-cache-inputs') / (home + '-electricity-daily.json'))
        link(self.records(), 'input-cache/records.json')
        for name, entry in self.manifest['shared']['configuration'].items():
            link(self.resolve(entry), Path('input-cache') / name)
        for name, entry in self.manifest['shared']['state_caches'].items():
            link(self.resolve(entry, verify=False), Path('input-cache') / name)
        (output / 'source-manifest.json').write_text(json.dumps(self.manifest, indent=2) + '\n')
        (output / 'INPUT-VIEW.txt').write_text(
            'Adopted TD06 utility input view. Sources are symlinked and must remain read-only.\n'
            'Write all new generation and billing outputs/cache files to a different new directory.\n'
            'Do not run legacy preparation, generation or publishing commands against this input view.\n')
        return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, default=DEFAULT)
    parser.add_argument('--project', type=Path, default=ROOT)
    parser.add_argument('--home', help='Print the adopted directory for one HOME_ID')
    parser.add_argument('--make-view', type=Path, help='Create a new read-only-by-contract input view')
    parser.add_argument('--verify', action='store_true')
    parser.add_argument('--payloads', action='store_true', help='Also hash all large NPZ/state payloads')
    args = parser.parse_args()
    sources = CurrentSources(args.manifest, args.project)
    if args.make_view:
        print(sources.make_view(args.make_view))
    elif args.home:
        print(sources.home_dir(args.home))
    else:
        print(json.dumps(sources.verify(args.payloads), indent=2))
