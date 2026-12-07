"""Project corrected bills to the existing flat-release schema and precision."""
import csv
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import sys

from replay_utilities import ROOT, WORK, RUN, EVIDENCE, CHANGED, sha, write
from rebuild_bills import field_hash, read

CLOCK = ['TIMESTAMP_UTC', 'LOCAL_DATE', 'LOCAL_TIME']
LOCAL = timezone(timedelta(hours=-8))
MAP = {'COMMODITY_CHARGE': 'commodity_cad', 'YEAR': 'service_year',
       'NET_COST': 'net_service_cost_cad', 'TOTAL_BILLED': 'total_cad',
       'BASIC_CHARGE': 'basic_cad', 'STEP1_CHARGE': 'step1_energy_cad',
       'STEP2_CHARGE': 'step2_energy_cad', 'SURPLUS_PAYMENT': 'annual_surplus_payment_cad',
       'PERIOD_END_EXCLUSIVE': 'service_end_exclusive_local', 'GRID_IMPORT': 'grid_import_kWh',
       'GRID_EXPORT': 'grid_export_kWh', 'BILLED_ENERGY': 'billed_energy_kWh'}


def main():
    source = RUN / 'release-staging/household-utility-bills'
    output = WORK / 'billing-flat-stage'
    assert not output.exists()
    output.mkdir()
    checks = []
    for kind in ['electricity', 'gas', 'water', 'annual', 'electricity-daily']:
        name = 'household-electricity-daily.csv' if kind == 'electricity-daily' else f'household-{kind}-bills.csv'
        src_name = ('electricity-daily.csv' if kind == 'electricity-daily' else
                    'utility-bills-annual.csv' if kind == 'annual' else f'{kind}-bills.csv')
        header, old = read(ROOT / 'final_final' / name)
        _, rows = read(source / src_name)
        projected = []
        for row in rows:
            derived = {}
            if 'timestamp_utc' in row:
                timestamp = datetime.fromisoformat(row['timestamp_utc'].replace('Z', '+00:00'))
                local = timestamp.astimezone(LOCAL)
                derived.update(zip(CLOCK, [str(int(timestamp.timestamp())), str(local.date()), local.strftime('%H:%M:%S')]))
            if kind == 'gas':
                derived['CONSUMPTION'] = str(round(Decimal(row['consumption_GJ']) * 10**9))
            if kind == 'annual':
                derived['NET_COST'] = row['net_utility_service_cost_cad']
            if kind == 'electricity-daily':
                for key in header:
                    if key not in CLOCK + ['HOME_ID']:
                        derived[key] = str(round(Decimal(row[key.lower() + '_kWh']) * 1000))
            result = {}
            for key in header:
                if key in derived:
                    result[key] = derived[key]
                else:
                    field = MAP.get(key, key.lower())
                    result[key] = row[field] if field in row else row[field + '_cad']
            projected.append(result)
        assert len(projected) == len(old)
        retained_old = [r for r in old if r['HOME_ID'] not in CHANGED]
        retained_new = [r for r in projected if r['HOME_ID'] not in CHANGED]
        assert field_hash(header, retained_old) == field_hash(header, retained_new), name
        with (output / name).open('w', newline='') as stream:
            writer = csv.DictWriter(stream, header)
            writer.writeheader(); writer.writerows(projected)
        checks.append({'file': name, 'rows': len(projected), 'retained54_rows': len(retained_new),
            'retained54_field_sha256': field_hash(header, retained_old),
            'source_sha256': sha(source / src_name), 'sha256': sha(output / name)})
    sys.path.insert(0, str(ROOT / 'Design/replay'))
    from compare_deposit_utilities import verify_bills
    counts = verify_bills(source, output)
    assert counts == {'electricity': 2016, 'gas': 2016, 'water': 168, 'annual': 168}
    write(EVIDENCE / 'flat-bill-projection.json', {
        'output': str(output.relative_to(ROOT)), 'files': checks,
        'bill_fields_independently_compared': counts,
        'daily_energy_unit': 'Wh integers, Decimal nearest integer with ties to even, matching the approved projection',
        'bill_precision': 'Preserve exact charge/energy strings from audited source registers; gas consumption rounded to J integers.',
        'all54_retained_fields_unchanged': True, 'driver_sha256': sha(Path(__file__))})
    print(json.dumps({'output': str(output), 'files': checks}, indent=2))


if __name__ == '__main__':
    main()
