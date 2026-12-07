"""Refresh the six released network registers and their copies in synthoria.h5."""
import csv
import hashlib
import io
import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

import h5py
import numpy as np


HERE = Path(__file__).resolve().parent
RELEASE = HERE.parent/'final_dataset'
REGISTERS = ('F1 mill load connections.csv','F1 service connections.csv','F2 service connections.csv',
             'West Hydro station connections.csv','feeder-customers.csv','service-transformer-ratings.csv')


def key(name):
    return 'network_' + Path(name).stem.replace(' ','_').replace('-','_')


def fingerprint(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


def release_text(name):
    # Service CSVs in the public archive contain the topology fields. Extra columns
    # in the engineering copy hold the four separate design cases.
    with (RELEASE/name).open(newline='') as f:
        fields = next(csv.reader(f))
    with (HERE/name).open(newline='') as f:
        table = csv.DictReader(f)
        if not set(fields).issubset(table.fieldnames):
            raise ValueError(f'{name} has changed its public schema')
        if list(table.fieldnames) == fields:
            return (HERE/name).read_bytes()
        out = io.StringIO(newline='')
        writer = csv.DictWriter(out,fieldnames=fields,extrasaction='ignore',lineterminator='\n')
        writer.writeheader()
        writer.writerows(table)
        return out.getvalue().encode()


def verify_data(original, revised):
    """Check every stored data block, including its compression filters and location in the table."""
    with h5py.File(original) as before, h5py.File(revised) as after:
        def verify(name, obj):
            if not isinstance(obj,h5py.Dataset):
                return
            other = after[name]
            if (obj.shape,obj.dtype,obj.chunks) != (other.shape,other.dtype,other.chunks):
                raise ValueError(f'Dataset changed: {name}')
            if not obj.chunks:
                if not np.array_equal(obj[()],other[()]):
                    raise ValueError(f'Data changed: {name}')
                return
            if obj.id.get_num_chunks() != other.id.get_num_chunks():
                raise ValueError(f'Chunk count changed: {name}')
            for k in range(obj.id.get_num_chunks()):
                offset = obj.id.get_chunk_info(k).chunk_offset
                if obj.id.read_direct_chunk(offset) != other.id.read_direct_chunk(offset):
                    raise ValueError(f'Data changed: {name}, chunk {offset}')
        before.visititems(verify)


def main():
    archive = RELEASE/'synthoria.h5'
    manifest = RELEASE/'household-electricity'/'generation-manifest.json'
    registers = {n:release_text(n) for n in REGISTERS}
    with TemporaryDirectory(dir=RELEASE,prefix='.network-registers-') as tmp:
        stage = Path(tmp)
        with h5py.File(archive) as f:
            changed = [n for n,b in registers.items() if bytes(f.attrs[key(n)]) != b]
        if changed:
            previous = fingerprint(archive)
            revised = stage/archive.name
            shutil.copy2(archive,revised)
            with h5py.File(revised,'r+') as f:
                for name in changed:
                    f.attrs[key(name)] = np.bytes_(registers[name])
            verify_data(archive,revised)
            new_hash = fingerprint(revised)
            if previous != fingerprint(archive):
                raise RuntimeError('The combined archive changed during the metadata update. Retry.')
            revised.replace(archive)
        else:
            new_hash = fingerprint(archive)
        for name, data in registers.items():
            if (RELEASE/name).read_bytes() != data:
                path = stage/name
                path.write_bytes(data)
                path.replace(RELEASE/name)
        decision = 'f2-transformer-resize.csv'
        if not (RELEASE/decision).exists() or (RELEASE/decision).read_bytes() != (HERE/decision).read_bytes():
            shutil.copyfile(HERE/decision, stage/decision)
            (stage/decision).replace(RELEASE/decision)
        with h5py.File(archive) as f:
            for name in REGISTERS:
                if bytes(f.attrs[key(name)]) != (RELEASE/name).read_bytes():
                    raise ValueError(f'{name} differs between CSV and archive')
        provenance = json.loads(manifest.read_text())
        if provenance['combined_archive_sha256'] != new_hash:
            provenance.setdefault('combined_archive_at_household_generation_sha256',
                                  provenance['combined_archive_sha256'])
            provenance['combined_archive_sha256'] = new_hash
            path = stage/manifest.name
            path.write_text(json.dumps(provenance,indent=2)+'\n')
            path.replace(manifest)
    print(f'{len(changed)} embedded registers updated; all six match their CSVs. Archive SHA-256 {new_hash}')


if __name__ == '__main__':
    main()
