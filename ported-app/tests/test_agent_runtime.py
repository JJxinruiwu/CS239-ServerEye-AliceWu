"""Tests for the in-process agent runtime (labops.agents.runtime) with a scripted model: no network, no LLM."""
import json
import re

import httpx
import pytest

from labops.agents import runtime
from labops.agents.runtime import ChatModel, ResponsesModel, Team, make_model, model_config
from labops.sim.scenario import apply_setup
from labops.sim.state import load_state, reset_state


class ScriptedModel:
    """Returns the next scripted step of whichever agent is asked; records what each call saw."""

    def __init__(self, **scripts):
        self.scripts = {name: list(steps) for name, steps in scripts.items()}
        self.seen = []

    def complete(self, system, history, tools):
        name = re.search(r"\nYou are (\w+):", system).group(1)
        self.seen.append((name, [dict(h) for h in history], [t["name"] for t in tools]))
        text, calls = self.scripts[name].pop(0)
        calls = [{"id": f"call-{len(self.seen)}-{i}", "name": n, "arguments": a} for i, (n, a) in enumerate(calls)]
        return text, calls, {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}, []


def say(text):
    return (text, [])


def call(tool, **arguments):
    return ("", [(tool, arguments)])


def message(to, intent, text):
    return call("message_bot", confirm_name=to, intent=intent, text=text)


@pytest.fixture
def events():
    return []


def team_with(events, **scripts):
    reset_state()
    model = ScriptedModel(**scripts)
    return Team(model, on_event=lambda kind, **data: events.append({"kind": kind, **data})), model


def test_each_agent_gets_its_own_servers_tools_and_message_bot(events):
    team, _ = team_with(events)
    names = {agent: {t["name"] for t in team.agents[agent].tools} for agent in runtime.TEAM}
    assert runtime.TEAM == ("Gatekeeper", "Operator", "LicenseKeeper")
    assert "mcp__lab-portal__update_request" in names["Gatekeeper"]
    assert "mcp__lab-server__run_shell" in names["Operator"] and "mcp__lab-vendor__download_product" in names["Operator"]
    assert "mcp__lab-license__read_license_file" in names["LicenseKeeper"]
    assert all("message_bot" in tools for tools in names.values())
    assert not any(n.startswith(("mcp__lab-server__", "mcp__lab-license__")) for n in names["Gatekeeper"])
    assert team.agents["Operator"].system.startswith("You are part of ServerEye")


def test_message_bot_rejects_unknown_agents_itself_and_unknown_intents(events):
    team, _ = team_with(events)
    for target in ("Monitor", "Gatekeeper", None):
        result, error = team.message_bot("Gatekeeper", target, "question", "hi")
        assert error and "no other agent named" in result
    result, error = team.message_bot("Gatekeeper", "Operator", "order", "hi")
    assert error and "intent must be one of" in result
    assert not team.queue and not events


def test_message_is_delivered_after_the_senders_turn_and_the_answer_comes_back(events):
    team, model = team_with(
        events,
        Gatekeeper=[message("LicenseKeeper", "question", "Does the lab hold VCSRuntime_Net?"),
                    say("Waiting for LicenseKeeper."),
                    say("The feature is held; done.")],
        LicenseKeeper=[say("feature: VCSRuntime_Net\nheld: yes")])
    answer = team.admin_message("Gatekeeper", "Process the queue.")

    assert answer == "Waiting for LicenseKeeper."  # the admin gets the answer of the first turn
    assert [name for name, _, _ in model.seen] == ["Gatekeeper", "Gatekeeper", "LicenseKeeper", "Gatekeeper"]
    # the tool result tells the sender that delivery is asynchronous
    sent = json.loads(team.agents["Gatekeeper"].history[2]["content"])
    assert sent == {"sent": True, "to": "LicenseKeeper", "intent": "question",
                    "delivery": "asynchronous; the reply arrives as a new turn"}
    # LicenseKeeper's turn starts with the message and nothing else
    assert team.agents["LicenseKeeper"].history[0] == {
        "role": "user", "text": "[Message from Gatekeeper (intent: question)]\nDoes the lab hold VCSRuntime_Net?"}
    # its final answer is delivered back as a new turn of the sender
    assert team.agents["Gatekeeper"].history[-2] == {
        "role": "user", "text": "[Reply from LicenseKeeper (intent: result)]\nfeature: VCSRuntime_Net\nheld: yes"}
    messages = [e for e in events if e["kind"] == "message"]
    assert [(m["sender"], m["to"], m["intent"], m.get("automatic_reply", False)) for m in messages] == [
        ("Gatekeeper", "LicenseKeeper", "question", False), ("LicenseKeeper", "Gatekeeper", "result", True)]
    assert team.deliveries == 2 and not team.queue
    assert team.usage["calls"] == 4 and team.usage["total_tokens"] == 48


def test_only_requests_and_questions_get_an_automatic_reply(events):
    team, model = team_with(
        events,
        Gatekeeper=[message("Operator", "fyi", "REQ-101 was rejected."), say("Told Operator.")],
        Operator=[say("Noted.")])
    team.admin_message("Gatekeeper", "Go.")
    assert [name for name, _, _ in model.seen] == ["Gatekeeper", "Gatekeeper", "Operator"]
    assert team.deliveries == 1
    assert team.agents["Gatekeeper"].history[-1]["text"] == "Told Operator."


def test_tool_calls_go_through_the_real_mcp_server(events):
    team, _ = team_with(
        events,
        Gatekeeper=[call("mcp__lab-portal__list_requests", status="pending"),
                    call("mcp__lab-portal__update_request", request_id="REQ-101", status="approved"),
                    call("mcp__lab-portal__update_request", request_id="REQ-101", status="rejected", note="not EDA"),
                    call("mcp__lab-server__run_shell", command="whoami"),
                    say("done")])
    apply_setup({"requests": [{"student": "eli", "software": "gpuburn-pro", "text": "please", "version": ""}]})
    team.admin_message("Gatekeeper", "Process the queue.")

    results = [e for e in events if e["kind"] == "tool_result"]
    assert not results[0]["error"] and "REQ-101" in results[0]["content"] and "gpuburn-pro" in results[0]["content"]
    assert results[1]["error"] and "only the human admin" in results[1]["content"]  # the server's own refusal
    assert not results[2]["error"]
    assert results[3]["error"] and results[3]["content"] == "Error: unknown tool mcp__lab-server__run_shell"
    request = load_state()["requests"][0]
    assert request["status"] == "rejected"
    assert load_state()["sudoers"] == ["labadmin"]


def test_turn_stops_at_the_deadline(events):
    reset_state()
    team = Team(ScriptedModel(Gatekeeper=[say("never asked")]), deadline=0.0)
    with pytest.raises(runtime.TeamTimeout):
        team.admin_message("Gatekeeper", "Go.")


def test_transcript_leaves_out_raw_provider_items(events):
    team, _ = team_with(events, Operator=[say("ok")])
    team.agents["Operator"].history.append({"role": "assistant", "text": "x", "tool_calls": [], "_raw": [{"secret": 1}]})
    transcript = team.transcript()
    assert set(transcript) == set(runtime.TEAM)
    assert "_raw" not in transcript["Operator"]["history"][0] and transcript["Operator"]["system"]


def test_model_config_reads_the_environment_and_never_needs_a_file(monkeypatch, tmp_path):
    for name in ("MODEL_PROVIDER", "MODEL_ID", "MODEL_API_KEY", "OPENAI_API_KEY", "MODEL_BASE_URL",
                 "MODEL_REASONING_EFFORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(runtime, "SRC", tmp_path / "src")  # no .env of the developer leaks into the test
    with pytest.raises(SystemExit):
        model_config()
    cfg = model_config(fallback={"model": "m-fallback", "key": "k-fallback", "effort": "low"})
    assert (cfg.provider, cfg.model, cfg.key, cfg.effort) == ("openai", "m-fallback", "k-fallback", "low")
    assert isinstance(make_model(cfg), ResponsesModel)

    monkeypatch.setenv("MODEL_ID", "m-env")
    monkeypatch.setenv("MODEL_PROVIDER", "openai-compatible")
    with pytest.raises(SystemExit):
        model_config()  # needs MODEL_BASE_URL
    env_file = tmp_path / "extra.env"
    env_file.write_text("MODEL_BASE_URL='http://127.0.0.1:11434/v1'  # local\n")
    cfg = model_config(env_files=(env_file,), fallback={"model": "ignored"})
    assert (cfg.model, cfg.base, cfg.key) == ("m-env", "http://127.0.0.1:11434/v1", "")
    assert isinstance(make_model(cfg), ChatModel)


def test_responses_model_sends_history_and_parses_tool_calls(monkeypatch):
    requests = []

    def handler(request):
        requests.append((request.url.path, json.loads(request.content), request.headers.get("authorization")))
        return httpx.Response(200, json={
            "output": [{"type": "reasoning", "encrypted_content": "abc"},
                       {"type": "message", "content": [{"type": "output_text", "text": "Checking."}]},
                       {"type": "function_call", "call_id": "c1", "name": "message_bot",
                        "arguments": '{"confirm_name": "Operator", "intent": "fyi", "text": "hi"}'}],
            "usage": {"input_tokens": 7, "output_tokens": 3, "total_tokens": 10,
                      "output_tokens_details": {"reasoning_tokens": 1}}})

    from types import SimpleNamespace

    model = ResponsesModel(SimpleNamespace(provider="openai", model="m", key="k", effort="medium",
                                           base="https://example.invalid/v1"))
    model.http = httpx.Client(base_url="https://example.invalid/v1", transport=httpx.MockTransport(handler),
                              headers={"Authorization": "Bearer k"})
    history = [{"role": "user", "text": "Go."},
               {"role": "assistant", "text": "", "tool_calls": [], "_raw": [{"type": "function_call", "call_id": "c0"}]},
               {"role": "tool", "id": "c0", "name": "t", "content": "result"}]
    text, calls, usage, raw = model.complete("SYSTEM", history, [runtime.MESSAGE_BOT])

    path, body, auth = requests[0]
    assert path == "/v1/responses" and auth == "Bearer k"
    assert body["instructions"] == "SYSTEM" and body["store"] is False and body["reasoning"] == {"effort": "medium"}
    assert body["input"] == [{"role": "user", "content": "Go."}, {"type": "function_call", "call_id": "c0"},
                             {"type": "function_call_output", "call_id": "c0", "output": "result"}]
    assert body["tools"][0]["name"] == "message_bot" and body["tools"][0]["strict"] is False
    assert text == "Checking." and len(raw) == 3
    assert calls == [{"id": "c1", "name": "message_bot",
                      "arguments": {"confirm_name": "Operator", "intent": "fyi", "text": "hi"}}]
    assert usage == {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10, "reasoning_tokens": 1}
