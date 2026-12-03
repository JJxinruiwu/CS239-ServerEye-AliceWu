"""Host-generated fixed policy factory. Do not edit."""
from pathlib import Path
from policyweave.enforcement import Policy as _Policy

CONTRACT = {'fields': {'request_id': {'cardinality': 'one', 'type': 'symbol', 'unit': None, 'observedAt': None}, 'product': {'cardinality': 'one', 'type': 'symbol', 'unit': None, 'observedAt': None}, 'vendor': {'cardinality': 'one', 'type': 'symbol', 'unit': None, 'observedAt': None}, 'version': {'cardinality': 'one', 'type': 'symbol', 'unit': None, 'observedAt': None}, 'path': {'cardinality': 'one', 'type': 'symbol', 'unit': None, 'observedAt': None}, 'status': {'cardinality': 'one', 'type': 'symbol', 'unit': None, 'observedAt': None}, 'feature': {'cardinality': 'one', 'type': 'symbol', 'unit': None, 'observedAt': None}, 'daemon_status': {'cardinality': 'one', 'type': 'symbol', 'unit': None, 'observedAt': None}, 'expires': {'cardinality': 'one', 'type': 'symbol', 'unit': None, 'observedAt': None}, 'days_left': {'cardinality': 'one', 'type': 'number', 'unit': 'days', 'observedAt': None}, 'installed': {'cardinality': 'one', 'type': 'symbol', 'unit': None, 'observedAt': None}, 'result_row': {'cardinality': 'many', 'type': 'symbol', 'unit': None, 'observedAt': None}, 'outcome': {'cardinality': 'one', 'type': 'symbol', 'unit': None, 'observedAt': None}, 'examined_install': {'cardinality': 'one', 'type': 'symbol', 'unit': None, 'observedAt': None}}}
CALLS = {'update_request': {'request_id': 'symbol', 'status': 'symbol'}, 'install_product': {'path': 'symbol', 'request_id': 'symbol'}, 'download_product': {'vendor': 'symbol', 'product': 'symbol', 'version': 'symbol'}, 'lmstat': {'feature': 'symbol'}, 'verify_install': {'product': 'symbol'}, 'monitor_run_check': {'context_event': 'symbol', 'context_product': 'symbol'}, 'verify_license': {'vendor': 'symbol'}}
MECHANISMS = ('capability', 'observations')
INVARIANTS = ()

def make_policy(**options):
    if {'bundle', 'mechanisms', 'invariants', 'observation_contract', 'call_contract'} & options.keys():
        raise ValueError('Cannot override the frozen policy binding.')
    return _Policy(Path(__file__).with_name('rules.dl'), mechanisms=MECHANISMS,
                   invariants=INVARIANTS, observation_contract=CONTRACT, call_contract=CALLS, **options)
