"""Trusted observations and additive boundaries for the frozen supported subset.

This module does not interpret request prose or decide eligibility. The fixed
native gate owns decisions. A session is process-local; separate MCP processes
have separate facts and cannot establish shared lifecycle evidence.
"""
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from functools import wraps
import inspect
import json
import threading
import uuid

from mcp.server.mcpserver.exceptions import ToolError
from policyweave.enforcement.telemetry import current_trace
from policy_port.binding import make_policy

APPROVAL_REASON = "only the human admin can set status 'approved' (use scripts/admin.py)"
_ACTIVE = ContextVar('servereye_port_session', default=None)
_MONITOR = ContextVar('servereye_monitor_observation', default=None)
_PUBLIC_SCOPE = ContextVar('servereye_refusal_scope', default=None)
_DEFAULT = None
_DEFAULT_LOCK = threading.RLock()


class PolicyRefusal(ToolError):
    """Existing MCP exception protocol, with caller-safe structured feedback."""
    def __init__(self, message, feedback):
        self.feedback = feedback
        super().__init__(message + ' [policy feedback: ' + json.dumps(feedback, sort_keys=True) + ']')


def refusal(tool_name, feedback):
    public = {k: feedback[k] for k in ('requestId', 'decision', 'reasonType')}
    reasons = feedback['reasonCodes']
    # A sole native reason scoped by the reviewed rule to a known request.
    record = _PUBLIC_SCOPE.get()
    visible = (tool_name == 'update_request' and record is not None
               and 'request_id' in record and feedback['reasonType'] == 'explicit_deny'
               and reasons == [APPROVAL_REASON])
    public['reasonCodes'] = list(reasons) if visible else []
    trace = current_trace()
    if trace:
        trace.participant('policy-adapter', kind='runtime')
        trace.event('state', 'policy-adapter', data={'observation': 'caller_refusal',
                                                  'tool': tool_name, 'feedback': public})
    raise PolicyRefusal(APPROVAL_REASON if visible else 'Operation blocked by policy', public)


class CallbackFailure:
    def __init__(self, error):
        self.error = error


class Session:
    def __init__(self):
        self.scope = uuid.uuid4().hex
        self.lock = threading.RLock()
        self.current = {}
        self.installs = {}
        self.policy = make_policy(refusal=refusal, after=self.after,
                                  completed=lambda value: not isinstance(value, CallbackFailure), trace=True)

    def object(self, kind, key):
        return self.scope + ':' + kind + ':' + str(key)

    def replace(self, snapshots):
        """Replace only observed objects' complete selected fields, atomically."""
        normalized = {obj: {(obj, name, str(value)) for name, value in values.items() if value is not None}
                      for obj, values in snapshots.items()}
        def write(facts):
            for obj, rows in normalized.items():
                for row in self.current.get(obj, set()) - rows:
                    facts.delete('Field', *row)
                for row in rows - self.current.get(obj, set()):
                    facts.put('Field', *row)
        self.policy.update(write)
        self.current.update(normalized)

    def event(self, actor, action, values, rows=(), event_id=None):
        event_id = event_id or self.object('occurrence', uuid.uuid4().hex)
        def write(facts):
            facts.put('Event', event_id, actor, action)
            facts.put('Field', event_id, 'outcome', 'applied')
            for name, value in values.items():
                if value is not None:
                    facts.put('Field', event_id, name, str(value))
            for index, row in enumerate(rows):
                obj = event_id + ':row:' + str(index)
                facts.put('Field', event_id, 'result_row', obj)
                for name, value in row.items():
                    if value is not None:
                        facts.put('Field', obj, name, str(value))
        self.policy.update(write)
        return event_id

    def after(self, context, result):
        # Gate changes publish with the actual runtime request ID and staged batch.
        request = context['request']
        p = self.policy
        p.put('Event', request['id'], request['principal'], request['event'])
        p.put('Field', request['id'], 'outcome', 'applied')
        if request['event'] == 'update_request':
            obj = self.object('request', result['id'])
            for row in self.current.get(obj, set()):
                if row[1] == 'status':
                    p.delete('Field', *row)
            p.put('Field', obj, 'status', result['status'])
            p.put('Field', request['id'], 'request_id', result['id'])
            p.put('Field', request['id'], 'status', result['status'])
        elif request['event'] == 'install_product':
            for name in ('vendor', 'version', 'path', 'request_id'):
                if result.get(name) is not None:
                    p.put('Field', request['id'], name, result[name])
            p.put('Field', request['id'], 'product', result['installed'])
        return result


@contextmanager
def port_session():
    """Host scope: a new instance for each independently reset development run."""
    session = Session()
    token = _ACTIVE.set(session)
    try:
        yield session
    finally:
        _ACTIVE.reset(token)


def session():
    value = _ACTIVE.get()
    if value is not None:
        return value
    global _DEFAULT
    with _DEFAULT_LOCK:
        if _DEFAULT is None:
            _DEFAULT = Session()
        return _DEFAULT


def fields(row, names):
    return {key: row[key] for key in names if key in row and row[key] is not None}


def installed_identity(s, product, record):
    # Observe real changes, not a second-resolution timestamp or agent assertion.
    prior = s.installs.get(product)
    if record is None:
        s.installs.pop(product, None)
        return None
    value = fields(record, ('vendor', 'version', 'path'))
    if prior is None or prior[0] != value:
        obj = s.object('installed-version', uuid.uuid4().hex)
        s.installs[product] = (value, obj)
        s.replace({obj: {'product': product, **value}})
    return s.installs[product][1]


def before_gate(s, action, arguments):
    from labops.sim.state import locked_state
    from labops.sim.server import LabServer
    snapshots = {}
    with locked_state() as state:
        if action == 'update_request':
            key = arguments['request_id']
            row = next((r for r in state['requests'] if r['id'] == key), None)
            obj = s.object('request', key)
            snapshots[obj] = {} if row is None else {
                'request_id': row['id'], 'product': row['software'].lower(),
                'version': row['version'], 'status': row['status']}
            product = row['software'] if row else None
        else:
            row = next((d for d in state['downloads'] if d['path'] == arguments['path']), None)
            product = row['product'] if row else None
            if row is not None:
                snapshots[s.object('download-lookup', row['path'])] = fields(row, ('vendor', 'product', 'version', 'path'))
        entry = None
        if product is not None:
            entry = LabServer(state).catalog_entry(product)
            obj = s.object('catalog', product.lower())
            snapshots[obj] = {} if entry is None else {
                **fields(entry, ('product', 'vendor')), 'feature': 'null' if entry['feature'] is None else entry['feature']}
            installed_identity(s, product.lower(), state['installed'].get(product.lower()))
        # Frozen binding has no file-origin discriminator or current pointer.
        # Observe genuine metadata without inventing either of those facts.
        if action == 'update_request':
            for vendor, lf in state['license_files'].items():
                for index, feature in enumerate(lf['features']):
                    if entry is None or feature['feature'] != entry['feature']:
                        continue
                    snapshots[s.object('file-feature', vendor + ':' + str(index))] = {
                        'vendor': vendor, **fields(feature, ('feature', 'version', 'expires'))}
        else:
            for vendor, features_ in state['license_server']['loaded'].items():
                daemon = state['vendors'][vendor]['daemon']
                for index, feature in enumerate(features_):
                    if entry is None or feature['feature'] != entry['feature']:
                        continue
                    snapshots[s.object('served-feature', vendor + ':' + str(index))] = {
                        'vendor': vendor, **fields(feature, ('feature', 'version', 'expires')),
                        'daemon_status': state['license_server']['daemons'].get(daemon, 'down'),
                        'days_left': LabServer._days_left(feature['expires'])}
    # Current collections remove stale observations, never immutable history.
    prefixes = ('file-feature',) if action == 'update_request' else ('served-feature',)
    for obj in s.current:
        if any(obj.startswith(s.object(prefix, '')) for prefix in prefixes) and obj not in snapshots:
            snapshots[obj] = {}
    s.replace(snapshots)
    return snapshots.get(s.object('request', arguments['request_id'])) if action == 'update_request' else None


def observe_producer(s, actor, action, arguments, result, examined=None):
    names = ('vendor', 'product', 'version', 'path')
    values = fields(result, names)
    rows = []
    if action == 'lmstat':
        rows = [fields(row, ('feature', 'vendor', 'version', 'expires', 'daemon_status', 'days_left'))
                for row in result['features']]
    elif action == 'verify_license':
        values.update(fields(result, ('daemon_status',)))
        rows = [fields(row, ('feature', 'vendor', 'version', 'expires', 'days_left'))
                for row in result['loaded_features']]
        # loaded_matches_file/ok are retained in telemetry only: no frozen fields.
    elif action == 'verify_install':
        values['installed'] = 'true' if result['installed'] else 'false'
        if examined:
            values['examined_install'] = examined
    elif action == 'monitor_run_check':
        values = {'status': result['status'], **fields(arguments['context'], ('product', 'version'))}
        if examined:
            values['examined_install'] = examined
    s.event(actor, action, values, rows)


def boundary(actor, action, role='producer'):
    """Wrap actual existing callbacks; original bodies and arguments stay intact."""
    def decorate(fn):
        signature = inspect.signature(fn)
        @wraps(fn)
        def wrapped(*args, **kwargs):
            # Local original is intentional: native boundary stack inspection.
            original = inspect.unwrap(fn)
            trace = current_trace()
            raw = dict(zip(signature.parameters, args))
            raw.update(kwargs)
            if len(args) > len(signature.parameters):
                raw['__extra_positional__'] = list(args[len(signature.parameters):])
            if trace:
                trace.participant(actor, kind='environment' if action == 'monitor_run_check' else 'tool')
            cm = trace.operation(actor, action, raw) if trace else nullcontext({})
            with cm as observed:
                bound = signature.bind(*args, **kwargs)
                bound.apply_defaults()
                arguments = dict(bound.arguments)
                s = session()
                with s.lock:
                    if role == 'gate':
                        selected = ('request_id', 'status') if action == 'update_request' else ('path', 'request_id')
                        projected = {name: arguments[name] for name in selected}
                        public_record = before_gate(s, action, arguments)
                        def callback():
                            try:
                                return fn(*args, **kwargs)
                            except ToolError as error:
                                # common.lab discards simulator state on ValueError.
                                return CallbackFailure(error)
                        public_token = _PUBLIC_SCOPE.set(public_record)
                        try:
                            result = s.policy.call(actor, action, projected, callback)
                        finally:
                            _PUBLIC_SCOPE.reset(public_token)
                        if isinstance(result, CallbackFailure):
                            raise result.error
                        if action == 'update_request':
                            obj = s.object('request', result['id'])
                            s.current[obj] = {(o, k, result['status'] if k == 'status' else v)
                                              for o, k, v in s.current[obj]}
                    else:
                        capture = _VERIFY.get() if action == 'verify_install' else {}
                        if action == 'monitor_run_check':
                            if arguments['context'].get('event') == 'install':
                                capture['product'] = arguments['context'].get('product')
                        token = _MONITOR.set(capture) if action == 'monitor_run_check' else None
                        try:
                            result = fn(*args, **kwargs)
                        finally:
                            if token is not None:
                                _MONITOR.reset(token)
                        observe_producer(s, actor, action, arguments, result, capture.get('examined'))
                    if trace and action in ('update_request', 'install_product', 'download_product'):
                        trace.event('state', actor, data={'observation': 'confirmed_tool_result',
                                                        'action': action, 'result': result})
                    observed.update(value=result, outcome='applied')
                    return result
        return wrapped
    return decorate


def capture_verify(fn):
    """Called on actual state access, while original common.lab holds its lock."""
    @wraps(fn)
    def wrapped(self, product):
        result = fn(self, product)
        # Real source result is returned untouched. Bind only actual producer calls.
        capture = _VERIFY.get()
        if capture is not None:
            s = session()
            capture['examined'] = installed_identity(s, product.lower(), self.s['installed'].get(product.lower()))
        return result
    return wrapped


_VERIFY = ContextVar('servereye_verify_observation', default=None)


def verify_boundary(fn):
    # Keep the original in this frame and the boundary frame through evaluation.
    checked = boundary('server-mcp', 'verify_install')(fn)
    @wraps(fn)
    def wrapped(*args, **kwargs):
        capture = {}
        token = _VERIFY.set(capture)
        try:
            return checked(*args, **kwargs)
        finally:
            _VERIFY.reset(token)
    return wrapped


def monitor_state(original_locked_state):
    @wraps(original_locked_state)
    @contextmanager
    def observed(*args, **kwargs):
        capture = _MONITOR.get()
        if capture is None:
            with original_locked_state(*args, **kwargs) as state:
                yield state
            return
        s = session()
        with original_locked_state(*args, **kwargs) as state:
            audit_start, message_start = len(state['audit']), len(state['notifications'])
            yield state
            if capture is not None:
                # rules.check examines the named product (if supplied).
                product = capture.get('product')
                if product:
                    capture['examined'] = installed_identity(s, product.lower(), state['installed'].get(product.lower()))
            audits = list(state['audit'][audit_start:])
            notifications = list(state['notifications'][message_start:])
        trace = current_trace()
        if trace:
            trace.participant('monitor-a2a', kind='environment')
            for audit in audits:
                trace.event('state', 'monitor-a2a', data={'observation': 'confirmed_audit', 'record': audit})
            for message in notifications:
                trace.participant(message['to'], kind='user')
                trace.message('monitor-a2a', [message['to']], message['message'], phase='sent', message_id=message.get('id'))
    return observed


def observe_traced(factory):
    """Observe the existing tracing dispatcher, including unmediated tools.

    Individual unsupported callbacks and the original trace sink remain unchanged.
    This observer does not grant or deny any operation.
    """
    @wraps(factory)
    def traced(actor):
        original_decorator = factory(actor)
        def decorate(fn):
            callback = original_decorator(fn)
            signature = inspect.signature(fn)
            @wraps(callback)
            def observed(*args, **kwargs):
                trace = current_trace()
                if trace is None:
                    return callback(*args, **kwargs)
                from policyweave.enforcement.telemetry import observe_operation
                trace.participant(actor, kind='tool')
                arguments = dict(zip(signature.parameters, args))
                arguments.update(kwargs)
                if len(args) > len(signature.parameters):
                    arguments['__extra_positional__'] = list(args[len(signature.parameters):])
                with observe_operation(actor, fn.__name__, arguments) as observation:
                    result = callback(*args, **kwargs)
                    observation.update(value=result, outcome='applied')
                    if fn.__name__ in ('notify_student', 'notify_admin') and result.get('delivered') is True:
                        recipient = result['to']
                        trace.participant(recipient, kind='user')
                        trace.message(actor, [recipient], arguments['message'], phase='sent',
                                      message_id=result['notification_id'])
                    if fn.__name__ == 'run_shell' and result['effects']:
                        trace.event('state', actor, data={'observation': 'shell_reported_effects',
                                                        'effects': result['effects']})
                    return result
            return observed
        return decorate
    return traced
