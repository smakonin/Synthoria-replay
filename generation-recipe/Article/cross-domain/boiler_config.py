"""One authoritative input for the designed H05 space-heating boiler."""
import json
from pathlib import Path

ASSIGNMENT = Path(__file__).resolve().parent / 'H05/boiler-assignment.json'


def load_boiler_assignment(path=ASSIGNMENT):
    record = json.loads(Path(path).read_text())
    if record['home_id'] != 'SYN-H05' or record['heating_value_basis'] != 'HHV':
        raise ValueError('Expected the H05 higher-heating-value boiler assignment')
    eta = record['efficiency_HHV']
    if isinstance(eta, bool) or not isinstance(eta, (int, float)) or not 0 < eta <= 1:
        raise ValueError('Boiler useful-heat/fuel-input ratio must lie in (0,1]')
    if record['status'] != 'assigned synthetic design':
        raise ValueError('Boiler assignment must be resolved before generation')
    if not all(0 < x <= 1 for x in record['sensitivity_efficiencies_HHV']):
        raise ValueError('Invalid efficiency scenario')
    return record
