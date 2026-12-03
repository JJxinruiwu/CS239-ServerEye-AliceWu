"""Agent definitions and runtimes.

- profiles.py     the four agents: role, Phase 1 policy-as-instructions, tool servers, who they may message
- runtime.py      the three LLM agents in one process: model calls, tool calls, message_bot and its delivery
- rakazo.py       the course's thin wrapper around Rakazo's HTTP API (attributed copy)
- rakazo_app.py   create the team in Rakazo / send a request (mirrors the tutorial's movie-night app)
"""
