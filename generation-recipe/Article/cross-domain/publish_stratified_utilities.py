"""Install only the validated utility payload, retaining replaced-file backups."""
from pathlib import Path
import hashlib
import json
import shutil

ROOT=Path(__file__).resolve().parents[2]
RUN=ROOT/'.private/stratified-utilities-run'
STAGE=RUN/'release-staging'
FINAL=ROOT/'final_dataset'


def sha(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def main():
    validation=STAGE/'household-utilities-validation.json'
    report=json.loads(validation.read_text())
    assert report['all_completed_utility_checks_pass']
    for item in report['evidence'].values():
        assert sha(STAGE/item['path'])==item['sha256']
    backup=RUN/'replaced-release-files'
    entries=[]
    for source in sorted(p for p in STAGE.rglob('*') if p.is_file()):
        relative=source.relative_to(STAGE)
        assert relative.parts[0].startswith('household-'),relative
        assert not source.name.endswith('.partial'),source
        target=FINAL/relative;checksum=sha(source)
        old=sha(target) if target.exists() else None
        if old==checksum:
            action='unchanged'
        else:
            if old:
                saved=backup/relative
                saved.parent.mkdir(parents=True,exist_ok=True)
                if saved.exists():assert sha(saved)==old,(relative,'unexpected second overwrite')
                else:shutil.copy2(target,saved)
            target.parent.mkdir(parents=True,exist_ok=True)
            temporary=target.with_name('.'+target.name+'.stratified-partial')
            shutil.copy2(source,temporary)
            assert sha(temporary)==checksum
            temporary.replace(target)
            action='replaced' if old else 'added'
        assert sha(target)==checksum
        entries.append({'path':str(relative),'action':action,'previous_sha256':old,'sha256':checksum})
    receipt={'all_staged_files_installed':True,'files':entries,
      'validation_sha256':sha(validation),'publisher_sha256':sha(Path(__file__))}
    (RUN/'release-installation.json').write_text(json.dumps(receipt,indent=2)+'\n')
    print(json.dumps({'installed_files':len(entries),
      'actions':{a:sum(r['action']==a for r in entries) for a in ['unchanged','added','replaced']}},indent=2))


if __name__=='__main__':main()
