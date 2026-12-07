"""Verify public replay assets and place them in their project-relative locations."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

HERE = Path(__file__).resolve().parent


def digest(data):
    return hashlib.sha256(data).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('downloads', type=Path, help='Directory holding the five downloaded files')
    parser.add_argument('--project', type=Path, required=True, help='Replay project root')
    args = parser.parse_args()
    manifest = json.loads((HERE / 'model-assets.json').read_text())
    pilot = args.project.resolve() / manifest['pilot_directory']
    staged = []
    for record in manifest['files']:
        path = args.downloads / record['filename']
        data = path.read_bytes()
        if digest(data) != record['sha256']:
            raise SystemExit(f'Failed SHA-256 check: {path.name}')
        if 'archive_member' in record:
            with zipfile.ZipFile(path) as wheel:
                data = wheel.read(record['archive_member'])
            if digest(data) != record['member_sha256']:
                raise SystemExit('Refiner member failed SHA-256 check')
        if 'destination' in record:
            target = pilot / record['destination']
            if target.exists() and digest(target.read_bytes()) != digest(data):
                raise SystemExit(f'Existing replay file differs: {target}')
            staged.append((target, data))
        print(f'Verified {path.name}')
    for target, data in staged:
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            with target.open('xb') as stream:
                stream.write(data)
        print(f'Ready: {target.relative_to(args.project.resolve())}')


if __name__ == '__main__':
    main()
