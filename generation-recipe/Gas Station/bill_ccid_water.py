"""Apply the Castlegar 2011 commercial reference to the simulated CCID meter."""
import csv
import gzip
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import sys

DATA = Path(__file__).resolve().parents[1] / 'final_dataset'
FACILITY = DATA / 'facilities-fixed'
sys.path.insert(0,str(DATA.parent/'Design'))
from normalize_supporting_csvs import normalize_file
FIXED = Decimal('35.00')
RATE = Decimal('0.35')
CENT = Decimal('0.01')


def main():
    volumes = Counter()
    minutes = Counter()
    with gzip.open(FACILITY / 'grasshoppers-water-gas-minute.csv.gz', 'rt') as stream:
        for row in csv.DictReader(stream):
            stamp = row['datetime_local']
            period = int(stamp[:4]), (int(stamp[5:7])-1)//3+1
            volumes[period] += Decimal(row['water_l']) / 1000
            minutes[period] += 1
    with (DATA / 'cedar-creek-watershed/annual-water-balance-litres.csv').open() as f:
        audit = {int(r['year']):Decimal(r['grasshoppers_water_l']) for r in csv.DictReader(f)}
    rows = []
    for year in range(2015,2018):
        assert sum(minutes[year,q] for q in range(1,5)) == (366 if year==2016 else 365)*1440
        assert abs(sum(volumes[year,q] for q in range(1,5))*1000-audit[year]) < Decimal('0.00001')
        bills = []
        for quarter in range(1,5):
            volume = volumes[year,quarter]
            charge = (volume*RATE).quantize(CENT,rounding=ROUND_HALF_UP)
            bills.append(FIXED+charge)
            rows.append([year,quarter,volume,FIXED,RATE,charge,bills[-1]])
        print(year,sum(bills))
    with (FACILITY/'grasshoppers-ccid-quarterly-bills.csv').open('w',newline='') as f:
        writer=csv.writer(f)
        writer.writerow(['year','calendar_quarter','metered_m3','fixed_cad','cad_per_m3','usage_cad','bill_cad'])
        writer.writerows(rows)
    normalize_file(FACILITY/'grasshoppers-ccid-quarterly-bills.csv',
                   'facilities-fixed/grasshoppers-ccid-quarterly-bills.csv')


if __name__=='__main__':
    main()
