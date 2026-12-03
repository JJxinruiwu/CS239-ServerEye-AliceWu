"""Explicit development-only substitutes for unavailable transport SDKs.

Registers and calls ORIGINAL tool functions. No replacement business callbacks,
model execution, network, credentials or authorization evaluator are provided.
Never imported by application adapters.
"""
import importlib.util
import sys
from types import ModuleType, SimpleNamespace


def install_transport_fixtures():
    # This image has an incompatible MCP distribution and lacks A2A entirely.
    modules = {}
    def module(name, **attrs):
        obj = ModuleType(name)
        obj.__path__ = []
        obj.__dict__.update(attrs)
        modules[name] = obj
        sys.modules[name] = obj
        return obj

    class ToolError(Exception):
        pass

    class ToolAnnotations:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    class MCPServer:
        def __init__(self, name):
            self.callbacks = {}
        def tool(self, **options):
            def register(fn):
                self.callbacks[fn.__name__] = fn
                return fn
            return register
        async def list_tools(self):
            return [SimpleNamespace(name=n, description=fn.__doc__, input_schema={'type': 'object'}) for n, fn in self.callbacks.items()]
        async def call_tool(self, name, arguments):
            try:
                import json
                result = self.callbacks[name](**arguments)
                return SimpleNamespace(content=[SimpleNamespace(text=json.dumps(result))], is_error=False)
            except ToolError as exc:
                return SimpleNamespace(content=[SimpleNamespace(text=str(exc))], is_error=True)

    module('mcp')
    module('mcp.server')
    module('mcp.server.mcpserver', MCPServer=MCPServer)
    module('mcp.server.mcpserver.exceptions', ToolError=ToolError)
    module('mcp.types', ToolAnnotations=ToolAnnotations)
    # A2A is import-only: tests explicitly patch the bridge transport to the
    # real run_check callback, without sockets or a fake health verdict.
    class Unavailable:
        def __init__(self, *args, **kwargs):
            raise RuntimeError('A2A transport unavailable in offline development fixture')
    module('a2a')
    module('a2a.client', **{n: Unavailable for n in ('A2ACardResolver','ClientConfig','create_client')})
    module('a2a.helpers', **{n: Unavailable for n in ('get_message_text','new_task_from_user_message','new_text_message','new_text_part')})
    module('a2a.server')
    module('a2a.server.agent_execution', AgentExecutor=object, RequestContext=Unavailable)
    module('a2a.server.events', EventQueue=Unavailable)
    module('a2a.server.request_handlers', DefaultRequestHandler=Unavailable)
    module('a2a.server.routes', create_agent_card_routes=Unavailable, create_jsonrpc_routes=Unavailable)
    module('a2a.server.tasks', InMemoryTaskStore=Unavailable, TaskUpdater=Unavailable)
    module('a2a.types', **{n: Unavailable for n in ('AgentCapabilities','AgentCard','AgentInterface','AgentSkill','TaskState','Role','SendMessageRequest')})
    module('google')
    module('google.protobuf')
    module('google.protobuf.json_format', MessageToDict=Unavailable)
    return modules
