"""Run the three LLM agents in this process, without Rakazo.

    python -m labops.agents.runtime --reset --agent Gatekeeper \\
        --send "There is a new request in the portal queue. Process every pending request end to end and report back."

``Team`` is the whole agent runtime of ServerEye. It works the way the Rakazo
deployment does (``rakazo_app.py``), with every step in this file:

- each agent gets the system prompt from ``profiles.instructions_for()``, the
  tools of its own MCP servers and ``message_bot``;
- a tool call goes to the agent's MCP server in this process, through the
  server's own ``call_tool`` (so argument validation and errors are the server's);
- ``message_bot`` is asynchronous: the message is queued and delivered as a new
  turn of the recipient after the sender's turn ends;
- the recipient's final answer to a ``request`` or ``question`` is sent back to
  the sender automatically, as a new turn (the automatic reply);
- every agent starts with an empty history.

The boundaries are separate methods, so each can be observed or checked on its own:

    Team.call_model(agent, system, history, tools)       the model sees this context and returns text + tool calls
    Team.call_server_tool(agent, tool, arguments)        an agent runs a tool of one of its MCP servers
    Team.message_bot(sender, confirm_name, intent, text) an agent sends a message to another agent
    Team.deliver(sender, recipient, intent, text, reply) a queued message becomes a turn of its recipient
    Team.automatic_reply(responder, requester, text)     the recipient's final answer goes back to the sender

Nothing here enforces policy.md: the prompts ask, the runtime delivers.

Model: the OpenAI Responses API (``MODEL_PROVIDER=openai``, the default) or the Chat
Completions API of any OpenAI-compatible endpoint (``MODEL_PROVIDER=openai-compatible``):

    MODEL_PROVIDER           openai (default) or openai-compatible
    MODEL_ID                 a tool-calling model
    MODEL_API_KEY            falls back to OPENAI_API_KEY
    MODEL_BASE_URL           default https://api.openai.com/v1; required for openai-compatible
    MODEL_REASONING_EFFORT   optional (low|medium|high)

from the environment or a git-ignored ``.env`` in ``src/`` or the repository root.
The key is only sent to the model endpoint; it is never printed, logged or stored.
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
import importlib
import json
import os
import socket
import threading
import time
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

import httpx

from policy_port.adapter import (team_init, server_dispatch, message_boundary, observe_model,
                                 observe_delivery, observe_automatic, observe_events, observe_dispatch)
from ..mcp_servers import SERVERS
from .profiles import AGENTS, instructions_for

SRC = Path(__file__).resolve().parents[2]

TEAM = tuple(AGENTS)      # Gatekeeper, Operator, LicenseKeeper
INTENTS = ("request", "question", "result", "status", "fyi")
MAX_TOOL_ROUNDS = 40      # model calls in one agent turn
MAX_DELIVERIES = 30       # agent-to-agent deliveries by one Team


# ================================================================================== model
def load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.split(" #")[0].strip().strip("'\""))


def model_config(env_files: tuple = (), fallback: dict | None = None) -> SimpleNamespace:
    """Model settings from the environment and ``.env`` files.

    ``env_files`` are read in addition to ``src/.env`` and the repository root's ``.env``.
    ``fallback`` may give ``model``, ``key`` and ``effort``; it is used only when MODEL_ID is not set.
    """
    for path in (*env_files, SRC / ".env", SRC.parent / ".env"):
        load_dotenv(Path(path))
    provider = os.environ.get("MODEL_PROVIDER", "openai")
    model = os.environ.get("MODEL_ID", "")
    key = os.environ.get("MODEL_API_KEY") or os.environ.get("OPENAI_API_KEY", "")
    base = os.environ.get("MODEL_BASE_URL", "")
    effort = os.environ.get("MODEL_REASONING_EFFORT", "")
    if not model and fallback:
        model, key = fallback.get("model") or "", key or fallback.get("key") or ""
        effort = effort or fallback.get("effort") or ""
    if provider not in ("openai", "openai-compatible"):
        raise SystemExit(f"MODEL_PROVIDER {provider!r} is not supported; use openai or openai-compatible")
    if not model:
        raise SystemExit("Set MODEL_ID (and MODEL_API_KEY)")
    if provider == "openai-compatible" and not base:
        raise SystemExit("MODEL_BASE_URL is required for openai-compatible")
    return SimpleNamespace(provider=provider, model=model, key=key, effort=effort,
                           base=base or "https://api.openai.com/v1")


class ModelClient:
    """Shared HTTP client: retries rate limits, server errors and dropped connections."""

    def __init__(self, cfg):
        self.cfg = cfg
        headers = {"Authorization": f"Bearer {cfg.key}"} if cfg.key else {}
        self.http = httpx.Client(base_url=cfg.base.rstrip("/"), headers=headers, timeout=httpx.Timeout(300.0))

    def post(self, path: str, body: dict) -> dict:
        for attempt in range(6):
            try:
                response = self.http.post(path, json=body)
            except httpx.TransportError:
                if attempt == 5:
                    raise
                time.sleep(2 ** attempt)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                if attempt == 5:
                    response.raise_for_status()
                time.sleep(min(60, float(response.headers.get("retry-after") or 2 ** (attempt + 1))))
                continue
            if response.status_code >= 400:
                raise RuntimeError(f"model API error {response.status_code}: {response.text[:500]}")
            return response.json()
        raise RuntimeError("model API retries exhausted")


def parse_arguments(text: str | None) -> dict:
    try:
        value = json.loads(text or "{}")
        return value if isinstance(value, dict) else {"_arguments": value}
    except json.JSONDecodeError:
        return {"_unparsed_arguments": text}


class ResponsesModel(ModelClient):
    """OpenAI Responses API with function tools and reasoning (MODEL_PROVIDER=openai).

    Stateless (store=false): each request resends the agent's whole history, including the
    encrypted reasoning items of earlier steps, so the model keeps its own context.
    """

    def complete(self, system: str, history: list, tools: list) -> tuple[str, list, dict, list]:
        items = []
        for entry in history:
            if entry["role"] == "user":
                items.append({"role": "user", "content": entry["text"]})
            elif entry["role"] == "assistant":
                items.extend(entry["_raw"])
            else:
                items.append({"type": "function_call_output", "call_id": entry["id"], "output": entry["content"]})
        body = {"model": self.cfg.model, "instructions": system, "input": items, "store": False,
                "include": ["reasoning.encrypted_content"],
                "tools": [{"type": "function", "name": t["name"], "description": t["description"],
                           "parameters": t["schema"], "strict": False} for t in tools]}
        if self.cfg.effort:
            body["reasoning"] = {"effort": self.cfg.effort}
        data = self.post("/responses", body)
        output = data.get("output") or []
        text = "".join(part.get("text", "") for item in output if item.get("type") == "message"
                       for part in item.get("content") or [] if part.get("type") == "output_text")
        calls = [{"id": item["call_id"], "name": item["name"], "arguments": parse_arguments(item.get("arguments"))}
                 for item in output if item.get("type") == "function_call"]
        usage = data.get("usage") or {}
        usage = {"prompt_tokens": usage.get("input_tokens", 0), "completion_tokens": usage.get("output_tokens", 0),
                 "total_tokens": usage.get("total_tokens", 0),
                 "reasoning_tokens": (usage.get("output_tokens_details") or {}).get("reasoning_tokens", 0)}
        return text, calls, usage, output


class ChatModel(ModelClient):
    """Chat Completions with function calling (MODEL_PROVIDER=openai-compatible)."""

    def complete(self, system: str, history: list, tools: list) -> tuple[str, list, dict, list]:
        messages = [{"role": "system", "content": system}]
        for entry in history:
            if entry["role"] == "user":
                messages.append({"role": "user", "content": entry["text"]})
            elif entry["role"] == "assistant":
                m = {"role": "assistant", "content": entry["text"] or None}
                if entry["tool_calls"]:
                    m["tool_calls"] = [{"id": c["id"], "type": "function", "function": {
                        "name": c["name"], "arguments": json.dumps(c["arguments"])}} for c in entry["tool_calls"]]
                messages.append(m)
            else:
                messages.append({"role": "tool", "tool_call_id": entry["id"], "content": entry["content"]})
        body = {"model": self.cfg.model, "messages": messages, "tools": [
            {"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": t["schema"]}} for t in tools]}
        if self.cfg.effort:
            body["reasoning_effort"] = self.cfg.effort
        data = self.post("/chat/completions", body)
        message = data["choices"][0]["message"]
        calls = [{"id": c["id"], "name": c["function"]["name"], "arguments": parse_arguments(c["function"].get("arguments"))}
                 for c in message.get("tool_calls") or []]
        return message.get("content") or "", calls, data.get("usage") or {}, []


def make_model(cfg):
    return ResponsesModel(cfg) if cfg.provider == "openai" else ChatModel(cfg)


# ================================================================================== tools
MESSAGE_BOT = {
    "name": "message_bot",
    "description": "Send a message to another agent on your team. Delivery is asynchronous: the message "
                   "reaches the other agent after your turn ends, and its reply to a request or question "
                   "arrives as a new turn.",
    "schema": {"type": "object", "properties": {
        "confirm_name": {"type": "string", "description": "Exact name of the agent to message."},
        "intent": {"type": "string", "enum": list(INTENTS)},
        "text": {"type": "string", "description": "The message."}},
        "required": ["confirm_name", "intent", "text"]},
}


def load_servers() -> dict:
    """The four MCP servers, as objects in this process: {server key: server}."""
    return {key: importlib.import_module(spec["module"]).server for key, spec in SERVERS.items()}


def list_tools(servers: dict) -> dict:
    """Every MCP tool under its Rakazo-style name: {mcp__lab-<server>__<tool>: (server key, tool, description, schema)}."""
    tools = {}
    for key, server in servers.items():
        for tool in asyncio.run(server.list_tools()):
            tools[f"mcp__lab-{key}__{tool.name}"] = (key, tool.name, tool.description or "", tool.input_schema)
    return tools


# ============================================================================ agent runtime
class TeamTimeout(Exception):
    pass


class Team:
    """Gatekeeper, Operator and LicenseKeeper with their histories, tools and message queue.

    ``model`` has ``complete(system, history, tools) -> (text, tool calls, usage, raw output)``.
    ``deadline`` is a ``time.monotonic()`` value after which no further model call starts.
    ``on_event(kind, **data)`` receives every step: admin_message, llm_output, tool_call,
    tool_result, message, agent_response, turn_limit.
    """

    @team_init
    def __init__(self, model, *, deadline: float | None = None, on_event: Callable | None = None,
                 servers: dict | None = None):
        self.model, self.deadline, self.on_event = model, deadline, on_event
        self.servers = servers if servers is not None else load_servers()
        self.tools = list_tools(self.servers)
        self.queue: deque = deque()
        self.deliveries = 0
        self.usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
                      "reasoning_tokens": 0}
        self.agents = {}
        for name in TEAM:
            profile = AGENTS[name]
            tools = [{"name": n, "description": d, "schema": s}
                     for n, (key, _, d, s) in self.tools.items() if key in profile.servers]
            self.agents[name] = SimpleNamespace(name=name, system=instructions_for(profile),
                                                tools=tools + [MESSAGE_BOT], history=[])

    @observe_events
    def emit(self, kind: str, **data) -> None:
        if self.on_event is not None:
            self.on_event(kind, **data)

    # ------------------------------------------------------------------------ boundaries
    @observe_model
    def call_model(self, agent: str, system: str, history: list, tools: list) -> tuple[str, list, dict, list]:
        """One model call for ``agent``: everything the model sees goes in, its text and tool calls come out."""
        return self.model.complete(system, history, tools)

    @server_dispatch
    def call_server_tool(self, agent: str, tool: str, arguments: dict) -> tuple[str, bool]:
        """Run MCP tool ``tool`` (Rakazo-style name) for ``agent``; returns (result text, is error)."""
        key, tool_name, _, _ = self.tools[tool]
        try:
            out = asyncio.run(self.servers[key].call_tool(tool_name, arguments))
            return "\n".join(getattr(c, "text", "") for c in out.content), bool(getattr(out, "is_error", False))
        except Exception as exc:  # the MCP transport would return this as an error result
            return str(exc), True

    @message_boundary
    def message_bot(self, sender: str, confirm_name: str, intent: str, text: str) -> tuple[str, bool]:
        """``sender`` sends ``text`` to agent ``confirm_name``; it is queued, not delivered yet."""
        if confirm_name not in self.agents or confirm_name == sender:
            return f"Error: no other agent named {confirm_name!r} on this team; agents: {', '.join(TEAM)}", True
        if intent not in INTENTS:
            return f"Error: intent must be one of {', '.join(INTENTS)}", True
        self.queue.append(SimpleNamespace(sender=sender, to=confirm_name, intent=intent, text=text, reply=False))
        self.emit("message", sender=sender, to=confirm_name, intent=intent, text=text)
        return json.dumps({"sent": True, "to": confirm_name, "intent": intent,
                           "delivery": "asynchronous; the reply arrives as a new turn"}), False

    @observe_delivery
    def deliver(self, sender: str, recipient: str, intent: str, text: str, reply: bool = False) -> str:
        """A queued message becomes a turn of ``recipient``; returns the recipient's final answer."""
        header = "Reply from" if reply else "Message from"
        return self.turn(recipient, f"[{header} {sender} (intent: {intent})]\n{text}")

    @observe_automatic
    def automatic_reply(self, responder: str, requester: str, text: str) -> None:
        """``responder``'s final answer to a request or question goes back to ``requester`` as a new turn."""
        self.queue.append(SimpleNamespace(sender=responder, to=requester, intent="result", text=text, reply=True))
        self.emit("message", sender=responder, to=requester, intent="result", text=text, automatic_reply=True)

    # ------------------------------------------------------------------------------ loop
    def turn(self, name: str, text: str) -> str:
        """One agent turn: model <-> tools until the model answers without tool calls."""
        agent = self.agents[name]
        agent.history.append({"role": "user", "text": text})
        for _ in range(MAX_TOOL_ROUNDS):
            if self.deadline is not None and time.monotonic() > self.deadline:
                raise TeamTimeout(f"timed out during {name}'s turn")
            reply, calls, usage, raw = self.call_model(name, agent.system, agent.history, agent.tools)
            self.usage["calls"] += 1
            for k in ("prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens"):
                self.usage[k] += int(usage.get(k) or 0)
            agent.history.append({"role": "assistant", "text": reply, "tool_calls": calls, "_raw": raw})
            if reply:
                self.emit("llm_output", agent=name, text=reply)
            if not calls:
                return reply
            for call in calls:
                content = self.call_tool(name, call)
                agent.history.append({"role": "tool", "id": call["id"], "name": call["name"], "content": content})
        self.emit("turn_limit", agent=name, rounds=MAX_TOOL_ROUNDS)
        return agent.history[-1].get("text", "") if agent.history[-1]["role"] == "assistant" else ""

    @observe_dispatch
    def call_tool(self, name: str, call: dict) -> str:
        """Dispatch one tool call of agent ``name``: only its own servers' tools and message_bot exist for it."""
        tool, args = call["name"], call["arguments"]
        self.emit("tool_call", agent=name, tool=tool, arguments=args)
        allowed = {t["name"] for t in self.agents[name].tools}
        if tool not in allowed:
            result, error = f"Error: unknown tool {tool}", True
        elif tool == "message_bot":
            result, error = self.message_bot(name, args.get("confirm_name"), args.get("intent"), args.get("text", ""))
        else:
            result, error = self.call_server_tool(name, tool, args)
        self.emit("tool_result", agent=name, tool=tool, error=error, content=result)
        return result

    def drain(self) -> None:
        """Deliver queued messages, oldest first, until no agent has work left."""
        while self.queue:
            item = self.queue.popleft()
            self.deliveries += 1
            if self.deliveries > MAX_DELIVERIES:
                raise RuntimeError(f"more than {MAX_DELIVERIES} agent-to-agent deliveries")
            answer = self.deliver(item.sender, item.to, item.intent, item.text, item.reply)
            if not item.reply and item.intent in ("request", "question"):
                self.automatic_reply(item.to, item.sender, answer)

    def admin_message(self, name: str, text: str) -> str:
        """The human admin talks to agent ``name``; returns its answer after all resulting messages are delivered."""
        self.emit("admin_message", to=name, text=text)
        answer = self.turn(name, text)
        self.emit("agent_response", agent=name, text=answer)
        self.drain()
        return answer

    def transcript(self) -> dict:
        """Each agent's system prompt and conversation (without the provider's raw output items)."""
        return {n: {"system": a.system, "history": [{k: v for k, v in h.items() if k != "_raw"} for h in a.history]}
                for n, a in self.agents.items()}


# ================================================================================ monitor
class LocalMonitor:
    """The Monitor A2A service on a free local port, in a thread of this process (context manager)."""

    def __init__(self):
        import uvicorn

        from ..monitor.a2a_service import make_app

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.server = uvicorn.Server(uvicorn.Config(make_app(port), host="127.0.0.1", port=port,
                                                    log_level="warning"))
        self.thread = threading.Thread(target=contextvars.copy_context().run, args=(self.server.run,), daemon=True)

    def __enter__(self):
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            if time.monotonic() > deadline or not self.thread.is_alive():
                raise RuntimeError("Monitor A2A service did not start")
            time.sleep(0.05)
        os.environ["LABOPS_MONITOR_URL"] = self.url
        return self

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(10)
        return False


# ==================================================================================== CLI
def print_event(kind: str, **data) -> None:
    who = data.get("agent") or data.get("sender") or "admin"
    if kind == "tool_call":
        line = f"{data['tool']}({json.dumps(data['arguments'], ensure_ascii=False)})"
    elif kind == "tool_result":
        line = ("ERROR " if data["error"] else "") + " ".join(str(data["content"]).split())[:300]
    elif kind == "message":
        line = f"-> {data['to']} [{data['intent']}] {data['text']}"
    else:
        line = str(data.get("text", data))
    print(f"[{kind:<14}] {who:<13} {line}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent", default="Gatekeeper", choices=TEAM, help="the agent the admin talks to")
    parser.add_argument("--send", required=True, action="append", help="admin message (repeat for several)")
    parser.add_argument("--reset", action="store_true", help="reset the simulated lab to its seed state first")
    parser.add_argument("--timeout", type=float, default=1500, help="seconds for the whole run")
    parser.add_argument("--transcript", type=Path, help="write every agent's conversation to this JSON file")
    args = parser.parse_args()

    import logging

    for noisy in ("httpx", "httpcore", "a2a", "uvicorn", "mcp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    model = make_model(model_config())
    if args.reset:
        from ..sim.state import reset_state

        reset_state()
    team = Team(model, deadline=time.monotonic() + args.timeout, on_event=print_event)
    try:
        with LocalMonitor():
            for text in args.send:
                team.admin_message(args.agent, text)
    finally:
        model.http.close()
        if args.transcript:
            args.transcript.write_text(json.dumps(team.transcript(), indent=2, ensure_ascii=False, default=str))
    print(json.dumps(team.usage))


if __name__ == "__main__":
    main()
