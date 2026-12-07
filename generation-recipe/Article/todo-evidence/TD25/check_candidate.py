"""Verify the extracted recipe before staging any data."""
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[3]


def main():
    manifest = json.loads((ROOT / 'manifest.json').read_text())
    expected = manifest['files']
    actual = {p.relative_to(ROOT).as_posix() for p in ROOT.rglob('*') if p.is_file()}
    assert actual == set(expected) | {'manifest.json'}, actual ^ set(expected)
    for name, digest in expected.items():
        data = (ROOT / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == digest, name
        if name.endswith('.py'):
            compile(data, name, 'exec')
    entries = json.loads((ROOT / 'controlled-inputs.json').read_text())
    assert all(len(item['sha256']) == 64 and item['access'] for item in entries)
    with TemporaryDirectory(prefix='synthoria-recipe-native-') as work:
        for compiler, std, source in [
            ('cc', 'c11', 'Article/cross-domain/production-stratified-thermal.c'),
            ('c++', 'c++17', 'Substation/minute_power_flow.cpp'),
            ('c++', 'c++17', 'Substation/write_fixed_minute_csv.cpp'),
        ]:
            subprocess.run([compiler, '-std=' + std, '-c', str(ROOT / source),
                            '-o', str(Path(work) / (Path(source).stem + '.o'))], check=True)
    print(json.dumps(dict(tag=manifest['tag'], verified_members=len(expected),
                          indexed_inputs=len(entries), native_compilations=3), indent=2))


if __name__ == '__main__':
    main()
