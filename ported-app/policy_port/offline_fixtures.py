"""Development-only import/transport fixtures, never production fallbacks.

The installed MCP distribution has a different API; A2A is unavailable. These
fixtures allow the unchanged application callbacks to be imported for offline
unit tests. No callback, simulator, health rule or native decision is mocked.
"""
import sys
import types


def install_protocol_import_fixtures():
    def module(name, **exports):
        value = types.ModuleType(name)
        value.__dict__.update(exports)
        sys.modules[name] = value
        return value

    class ToolError(Exception):
        pass

    class MCPServer:
        def __init__(self, title):
            self.title, self.registered = title, {}

        def tool(self, **options):
            def register(fn):
                self.registered[fn.__name__] = fn
                return fn
            return register

    class Placeholder:
        def __init__(self, *args, **kwargs):
            self.__dict__.update(kwargs)

    class Role:
        ROLE_USER = 'user'

    def unavailable(*args, **kwargs):
        raise RuntimeError('Offline import fixture: external transport is unavailable')

    module('mcp.server.mcpserver', MCPServer=MCPServer)
    module('mcp.server.mcpserver.exceptions', ToolError=ToolError)
    # Existing mcp.types belongs to a different installed protocol version.
    module('mcp.types', ToolAnnotations=Placeholder)
    for name in ('a2a', 'a2a.server'):
        value = module(name)
        value.__path__ = []
    module('a2a.helpers', **{name: unavailable for name in
           ('get_message_text', 'new_task_from_user_message', 'new_text_message', 'new_text_part')})
    for path, names in {
        'a2a.server.agent_execution': ('AgentExecutor', 'RequestContext'),
        'a2a.server.events': ('EventQueue',),
        'a2a.server.request_handlers': ('DefaultRequestHandler',),
        'a2a.server.tasks': ('InMemoryTaskStore', 'TaskUpdater'),
    }.items():
        module(path, **{name: Placeholder for name in names})
    module('a2a.server.routes', create_agent_card_routes=unavailable, create_jsonrpc_routes=unavailable)
    module('a2a.types', Role=Role, **{name: Placeholder for name in
           ('AgentCapabilities', 'AgentCard', 'AgentInterface', 'AgentSkill', 'TaskState', 'SendMessageRequest')})
    module('a2a.client', A2ACardResolver=unavailable, ClientConfig=Placeholder, create_client=unavailable)
    # protobuf is not needed by the synchronous callbacks under test.
    if 'google.protobuf.json_format' not in sys.modules:
        try:
            __import__('google.protobuf.json_format')
        except ImportError:
            module('google')
            module('google.protobuf')
            module('google.protobuf.json_format', MessageToDict=unavailable)


class OfflineModelFixture:
    """Fixed visible response; this is not an application-agent/model run."""
    label = 'offline model fixture — development test'

    def generate(self, messages):
        from policyweave.enforcement.telemetry import current_trace
        output = {'text': 'Check the actual server state.',
                  'tool_proposal': {'name': 'lmstat', 'arguments': {'feature': 'VCSRuntime_Net'}}}
        trace = current_trace()
        if trace:
            trace.participant('offline-development-model', kind='agent')
            trace.model_output('offline-development-model', output, stage=self.label)
        return output
