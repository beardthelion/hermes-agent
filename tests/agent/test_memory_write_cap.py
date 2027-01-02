"""One turn may remove or rewrite saved memory only so many times, however valid each change is (#81120)."""

import json
import os
from pathlib import Path
from types import SimpleNamespace

from agent.inline_tool_executors import INLINE_TOOL_EXECUTORS, InlineToolContext
from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall, write_hermes_home
from tools import memory_tool as mt

FACTS = [f"durable fact number {i}" for i in range(40)]
# More refused calls than the failure streak that ends an unattended turn.
LOOP = len(FACTS) - 5


def _remove(i):
    return {"target": "memory", "operations": [{"action": "remove", "old_text": FACTS[i]}]}


def _saved():
    path = Path(os.environ["HERMES_HOME"]) / "memories" / "MEMORY.md"
    return [e for e in path.read_text(encoding="utf-8").split(mt.ENTRY_DELIMITER) if e]


def test_a_runaway_of_valid_changes_is_bounded_and_the_turn_still_answers():
    from run_agent import AIAgent

    cap = getattr(mt, "MAX_REWRITES_PER_TURN", 8)
    home = Path(os.environ["HERMES_HOME"])
    (home / "memories").mkdir(parents=True, exist_ok=True)
    (home / "memories" / "MEMORY.md").write_text(mt.ENTRY_DELIMITER.join(FACTS), encoding="utf-8")
    replies = [*(ToolCall("memory", _remove(i)) for i in range(LOOP)), Text("Here is your answer."),
               ToolCall("memory", _remove(LOOP)), Text("Removed.")]
    with FakeLLMServer(replies) as server:
        write_hermes_home(home, server.base_url)
        agent = AIAgent(base_url=server.base_url, api_key="sk-fake-e2e", provider="custom", model="fake-model",
                        quiet_mode=True, skip_context_files=True, enabled_toolsets=["memory"], platform="telegram",
                        max_iterations=LOOP + 5)
        first = agent.run_conversation("what is on today?")
        assert first["final_response"] == "Here is your answer."
        assert _saved() == FACTS[cap:]
        second = agent.run_conversation("forget that fact", conversation_history=first["messages"])
        assert second["final_response"] == "Removed."
        assert FACTS[LOOP] not in _saved()  # a new turn may change memory again


def test_the_cap_is_the_agents_own_not_the_shared_stores(tmp_path, monkeypatch):
    """A background review shares its parent's store, and the user's approvals write through one as well."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    store = mt.MemoryStore()
    chat, review = (SimpleNamespace(_memory_store=store, _memory_manager=None) for _ in range(2))

    def send(agent, **op):
        args = {"target": "memory", "operations": [op]}
        return json.loads(INLINE_TOOL_EXECUTORS["memory"](agent, args, InlineToolContext("t", "c")))["success"]

    assert all(send(chat, action="add", content=f"note number {i:02}") for i in range(20))  # no fact is turned away
    removed = [send(chat, action="remove", old_text=f"note number {i:02}") for i in range(12)]
    assert removed[0] and not removed[-1]
    assert send(chat, action="add", content="asked for after the limit")
    assert send(review, action="remove", old_text="note number 19")
    for i in range(12):
        assert mt.apply_memory_pending({"action": "add", "target": "memory", "content": f"approved {i}"}, store)["success"]
