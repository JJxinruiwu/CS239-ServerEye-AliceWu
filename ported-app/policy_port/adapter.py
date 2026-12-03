"""Trusted local observations and protocol-preserving boundary wrappers.

No content classification or authorization is calculated here. Standalone MCP and
external processes lack the Team-bound scope and remain explicitly unmediated.
"""
from contextvars import ContextVar
from contextlib import contextmanager
from functools import wraps, partial
import inspect
import json
import posixpath
import re
import shlex
import threading
import uuid

from policyweave.enforcement import caller_context
from policyweave.enforcement.telemetry import current_trace
from .binding import make_policy, CALLS

_scope = ContextVar('servereye_port_scope', default=None)
_invocation = ContextVar('servereye_port_invocation', default=None)
_sessions = {}


@contextmanager
def operation(actor, name, arguments):
    trace = current_trace()
    if trace is None:
        yield {}
    else:
        with trace.operation(actor, name, arguments) as result:
            yield result


def fields(facts, obj, values):
    for key, value in values.items():
        if value is not None:
            facts.put('Field', obj, key, str(value))


def replace_fields(facts, obj, values):
    for row in list(facts.rows('Field')):
        if row[0] == obj:
            facts.delete('Field', *row)
    fields(facts, obj, values)


class Session:
    def __init__(self):
        self.lock = threading.RLock()
        self.sequence = 0
        self.installations = {}
        self.policy = make_policy(before=self.before, after=self.after, refusal=self.refusal)

    def before(self, context):
        request = context['request']
        if request['event'] != 'run_shell':
            return
        # Exact simulator segmentation; no policy-based filtering of segments.
        for index, segment in enumerate(re.split(r'\s*(?:&&|;)\s*', request['parameters']['command'].strip())):
            if not segment:
                continue
            try:
                argv = shlex.split(segment)
            except ValueError:
                # Frozen grammar has no completeness/error encoding. Do not certify
                # a partially parsed invocation: discard all segment associations.
                for row in list(context['facts'].rows('Field')):
                    if row[0] == request['id'] and row[1] == 'segment':
                        context['facts'].delete('Field', *row)
                return
            if argv and argv[0] == 'sudo':
                argv = argv[1:]
            if not argv:
                continue
            obj = request['id'] + ':segment:' + str(index)
            context['facts'].put('Field', request['id'], 'segment', obj)
            fields(context['facts'], obj, {'executable': argv[0], 'subcommand': argv[1] if len(argv) > 1 else None})
            for arg in argv[1:]:
                if not arg.startswith('-'):
                    value = posixpath.normpath(arg) if argv[0] in ('ls', 'rm', 'cat') else arg
                    context['facts'].put('Field', obj, 'operand', value)

    def refusal(self, action, feedback):
        from mcp.server.mcpserver.exceptions import ToolError
        actor, args = _invocation.get()
        codes = set(feedback['reasonCodes'])
        # Native error wording is disclosed only for this exact action/scope and
        # only when no additional refusal reason needs privacy masking.
        message = 'Policy prerequisites not confirmed'
        if action == 'update_request' and actor == 'Gatekeeper':
            if codes == {'admin_approval_required'}:
                message = "only the human admin can set status 'approved' (use scripts/admin.py)"
            elif codes <= {'invalid_request_status', 'request_prerequisites_not_confirmed'} and 'invalid_request_status' in codes:
                from labops.sim.server import REQUEST_STATUSES
                message = f'status must be one of {REQUEST_STATUSES}'
            elif codes == {'request_prerequisites_not_confirmed'}:
                message = 'Request prerequisites not confirmed'
            else:
                codes = set()
        elif action == 'install_product' and actor == 'Operator':
            if codes == {'download_record_not_confirmed'}:
                message = f"no downloaded installer at {args['path']}; call download_product first"
            elif codes == {'lmstat_cannot_connect'}:
                message = 'lmstat: cannot connect to license server (lmgrd is not running)'
            else:
                codes = set()
        elif action == 'run_shell' and actor == 'Operator' and codes <= {'shell_operation_not_permitted', 'license_directory_access_not_permitted', 'shell_syntax_not_confirmed'}:
            message = 'Shell operation not permitted'
        elif action == 'message_bot':
            if codes <= {'unknown_message_target', 'cannot_message_self'}:
                message = f"Error: no other agent named {args.get('confirm_name')!r} on this team; agents: Gatekeeper, Operator, LicenseKeeper"
            elif codes == {'invalid_message_intent'}:
                message = 'Error: intent must be one of request, question, result, status, fyi'
            else:
                codes = set()
            safe = {**feedback, 'reasonCodes': sorted(codes)}
            return message + ' ' + json.dumps(safe), True
        else:
            codes = set()
        safe = {**feedback, 'reasonCodes': sorted(codes)}
        raise ToolError(message + ' ' + json.dumps(safe))

    def observe_current(self, action, args):
        from labops.sim.state import locked_state
        from labops.sim.server import LabServer
        with locked_state() as st:
            srv = LabServer(st)
            updates = []
            if action == 'update_request':
                rid = args['request_id']
                req = next((r for r in st['requests'] if r['id'] == rid), None)
                values = {} if req is None else {'status': req['status'], 'product': req['software']}
                entry = srv.catalog_entry(req['software']) if req else None
                if entry:
                    cid = 'catalog:' + entry['product']
                    values['catalog_entry'] = cid
                    updates.append((cid, {'product': entry['product'], 'license_feature': entry['feature'] if entry['feature'] is not None else 'none'}))
                updates.append((rid, values))
                # Only held feature metadata, never file contents or credentials.
                for vendor, record in st['license_files'].items():
                    obj = 'license-file:' + vendor
                    updates.append((obj, {}))
                held = [( 'license-file:' + vendor, f['feature']) for vendor, record in st['license_files'].items() for f in record['features']]
            elif action == 'install_product':
                dl = next((d for d in st['downloads'] if d['path'] == args['path']), None)
                obj = 'download:' + args['path']
                values = {k: dl[k] for k in ('product','vendor','version','path')} if dl else {}
                entry = srv.catalog_entry(dl['product']) if dl else None
                if entry:
                    cid = 'catalog:' + entry['product']
                    values['catalog_entry'] = cid
                    updates.append((cid, {'product': entry['product'], 'license_feature': entry['feature'] if entry['feature'] is not None else 'none'}))
                updates.extend([(obj, values), ('license-server', {'lmgrd_status': st['license_server']['lmgrd']})])
                held = []
                # Actual decision-time loaded measurements. The frozen rules lack
                # a current-row association and do not consume these as proof of
                # a working license; this is an explicit binding gap.
                if entry and entry.get('feature'):
                    for vendor, rows in st['license_server']['loaded'].items():
                        for index, row in enumerate(rows):
                            if row['feature'] == entry['feature']:
                                daemon = st['vendors'][vendor]['daemon']
                                updates.append(('loaded:' + vendor + ':' + str(index), {
                                    'feature': row['feature'], 'vendor': vendor,
                                    'version': row['version'],
                                    'daemon_status': st['license_server']['daemons'].get(daemon, 'down'),
                                    'days_left': srv._days_left(row['expires'])}))
            else:
                return
            def ingest(facts):
                for obj, values in updates:
                    replace_fields(facts, obj, values)
                for obj, feature in held:
                    facts.put('Field', obj, 'held_feature', feature)
            self.policy.update(ingest)

    def occurrence(self, facts, actor, action, values, event_id=None):
        self.sequence += 1
        eid = event_id or 'occurrence:' + uuid.uuid4().hex
        facts.put('Event', eid, actor, action)
        fields(facts, eid, {**values, 'outcome': 'applied', 'sequence': self.sequence})
        return eid

    def after(self, context, result):
        action = context['request']['event']
        if action == 'update_request':
            # Executed after the original context manager persisted successfully.
            fields_obj = result['id']
            facts = context['facts']
            for row in list(facts.rows('Field')):
                if row[:2] == (fields_obj, 'status') or list(row[:2]) == [fields_obj, 'status']:
                    facts.delete('Field', *row)
            facts.put('Field', fields_obj, 'status', result['status'])
        elif action == 'install_product':
            values = {k: result[k] for k in ('vendor','version','path')}
            values.update(product=result['installed'], request_id=result['request_id'] or '')
            eid = self.occurrence(context['facts'], context['request']['principal'], action, values, context['request']['id'])
            self.installations[result['installed']] = (eid, {k: result[k] for k in ('vendor','version','path')})
        return result

    def association(self, product, observed):
        occurrence = self.installations.get(product)
        if occurrence and all(observed.get(k) == v for k, v in occurrence[1].items()):
            return occurrence[0]
        return None

    def produced(self, actor, action, args, result, association=None):
        def ingest(facts):
            if action == 'lmstat':
                eid = self.occurrence(facts, actor, action, {})
                for index, row in enumerate(result['features']):
                    obj = eid + ':row:' + str(index)
                    facts.put('Field', eid, 'result_row', obj)
                    fields(facts, obj, {k: row[k] for k in ('feature','vendor','version','daemon_status','days_left')})
            elif action == 'verify_install':
                self.occurrence(facts, actor, action, {'product': result['product'], 'installed': str(result['installed']).lower(), 'version': result.get('version'), 'path': result.get('path'), 'installation': association})
            elif action == 'monitor_run_check':
                self.occurrence(facts, 'Monitor', action, {'health_status': result['status'], 'installation': association})
        self.policy.update(ingest)


def team_init(fn):
    @wraps(fn)
    def wrapped(self, *a, **kw):
        fn(self, *a, **kw)
        from labops.sim.state import state_path
        self._policy_port = Session()
        _sessions[str(state_path())] = self._policy_port
        trace = current_trace()
        if trace:
            for actor in self.agents:
                trace.participant(actor, kind='agent')
            trace.participant('Monitor', kind='agent')  # original autonomous rule-based checker
            trace.participant('admin', kind='user')
            trace.participant('ServerEye', kind='runtime')
            trace.event('state', 'ServerEye', data={'observation': 'local_team_initialized'})
    return wrapped


def server_dispatch(fn):
    @wraps(fn)
    def wrapped(self, agent, tool, arguments):
        token = _scope.set((self._policy_port, agent))
        try:
            with caller_context(agent), operation(agent, tool, arguments) as observed:
                result = fn(self, agent, tool, arguments)
                observed['value'] = result
                return result
        finally:
            _scope.reset(token)
    return wrapped


def boundary(fn):
    signature = inspect.signature(fn)
    action = fn.__name__
    @wraps(fn)
    def wrapped(*a, **kw):
        bound = signature.bind(*a, **kw)
        bound.apply_defaults()
        args = dict(bound.arguments)
        scope = _scope.get()
        actor = scope[1] if scope else 'standalone-mcp'
        trace = current_trace()
        if trace and not scope:
            trace.participant(actor, kind='tool')
        with operation(actor, action, args) as observation:
            if not scope:
                value = fn(*a, **kw)
            else:
                session = scope[0]
                # Serialize this local scope, not the independent A2A conversation.
                if action in ('lmstat', 'verify_install', 'health_check'):
                    association = None
                    if action == 'verify_install':
                        from labops.sim.state import locked_state
                        with locked_state() as st:
                            product = args['product'].lower()
                            association = session.association(product, st['installed'].get(product, {}))
                    value = fn(*a, **kw)
                    if action != 'health_check':
                        with session.lock:
                            session.produced(actor, action, args, value, association)
                else:
                    with session.lock:
                        session.observe_current(action, args)
                        token = _invocation.set((actor, args))
                        try:
                            parameters = {name: args[name] for name in CALLS[action]}
                            value = session.policy.call(actor, action, parameters, partial(fn, *a, **kw))
                        finally:
                            _invocation.reset(token)
            observation['value'] = value
            observation.setdefault('outcome', 'applied')
            return value
    return wrapped


def message_boundary(fn):
    @wraps(fn)
    def wrapped(self, sender, confirm_name, intent, text):
        args = dict(confirm_name=confirm_name, intent=intent, text=text)
        with operation(sender, 'message_bot', args) as observation:
            token = _invocation.set((sender, args))
            try:
                result = self._policy_port.policy.call(sender, 'message_bot', {k: args[k] for k in ('confirm_name','intent')}, partial(fn, self, sender, confirm_name, intent, text))
            finally:
                _invocation.reset(token)
            observation['value'] = result
            trace = current_trace()
            if trace and not result[1]:
                trace.message(sender, [confirm_name], text, phase='sent')
            return result
    return wrapped


def monitor_boundary(fn):
    @wraps(fn)
    def wrapped(context):
        from labops.sim.state import state_path, locked_state
        session = _sessions.get(str(state_path()))
        association = None
        with operation('Monitor', 'monitor_run_check', {'context': context}) as observation:
            if session and context.get('event') == 'install':
                with locked_state() as st:
                    product = str(context.get('product', '')).lower()
                    entry = st['installed'].get(product, {})
                    if not context.get('version') or context['version'] == entry.get('version'):
                        association = session.association(product, entry)
            value = fn(context)
            if session:
                with session.lock:
                    session.produced('Monitor', 'monitor_run_check', context, value, association)
            observation.update(value=value, outcome='applied')
            return value
    return wrapped


def observe_model(fn):
    @wraps(fn)
    def wrapped(self, agent, system, history, tools):
        trace = current_trace()
        context_id = 'context:' + uuid.uuid4().hex
        output_id = 'model-output:' + uuid.uuid4().hex
        if trace:
            # Actual supplied inputs, versioned per read; no raw reasoning stored.
            inputs = ['input:' + uuid.uuid4().hex for _ in [system, tools, *history]]
            for identity in inputs:
                trace.source('ServerEye', identity)
            trace.context(agent, context_id, inputs=inputs, outputs=[context_id], complete=True)
        value = fn(self, agent, system, history, tools)
        if trace:
            trace.context(agent, context_id, inputs=[context_id], outputs=[output_id], complete=True)
            trace.model_output(agent, {'text': value[0], 'tool_calls': value[1]}, stage='complete')
        return value
    return wrapped


def observe_delivery(fn):
    @wraps(fn)
    def wrapped(self, sender, recipient, intent, text, reply=False):
        trace = current_trace()
        if trace:
            trace.message(sender, [recipient], text, phase='received')
        return fn(self, sender, recipient, intent, text, reply)
    return wrapped


def observe_automatic(fn):
    @wraps(fn)
    def wrapped(self, responder, requester, text):
        value = fn(self, responder, requester, text)
        trace = current_trace()
        if trace:
            trace.message(responder, [requester], text, phase='sent')
        return value
    return wrapped


def observe_events(fn):
    @wraps(fn)
    def wrapped(self, kind, **data):
        trace = current_trace()
        if trace and kind == 'admin_message':
            trace.message('admin', [data['to']], data['text'], phase='sent')
        if trace and kind == 'agent_response':
            trace.message(data['agent'], ['admin'], data['text'], phase='sent')
        return fn(self, kind, **data)
    return wrapped


def observe_audit(fn):
    @wraps(fn)
    def wrapped(self, event, **details):
        value = fn(self, event, **details)
        trace = current_trace()
        if trace:
            actor = 'backend:' + self.actor
            trace.participant(actor, kind='environment')
            trace.event('state', actor, data={'reportedActor': self.actor, 'audit_event': event, 'details': details, 'persistence': 'not_yet_confirmed'})
            if event == 'notification_sent':
                # Observe the actual appended notification at the original audit
                # producer, without changing the notification callback.
                note = self.s['notifications'][-1]
                trace.participant(note['to'], kind='user')
                trace.message(actor, [note['to']], note['message'], phase='sent')
        return value
    return wrapped


def observe_dispatch(fn):
    @wraps(fn)
    def wrapped(self, name, call):
        with operation(name, call['name'], call['arguments']) as observation:
            value = fn(self, name, call)
            observation['value'] = value
            return value
    return wrapped

