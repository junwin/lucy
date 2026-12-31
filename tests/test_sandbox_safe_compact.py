"""Permission and compact-output regression coverage for sandbox_execute."""
from types import SimpleNamespace

from src.handlers.sandbox_execute_handler import SandboxExecuteHandler


class Registry:
    def __init__(self):
        self.calls = []
        self.allow = {"read", "write", "sandbox_execute"}

    def eligible_tool_defs(self, agent, context_state):
        return [{"name": name} for name in agent.allowed_tools
                if name in self.allow and name not in (context_state or {}).get("deny", [])]

    def create(self, name, config):
        self.calls.append(name)
        if name not in self.allow:
            raise KeyError(name)
        return Tool(name)


class Tool:
    def __init__(self, name):
        self.name = name

    def execute(self, args, *, account_name):
        if self.name == "read":
            return {"ok": True, "tool": "read", "value": "secret" * 4000,
                    "stdout": "ffmpeg " * 5000}
        return {"ok": True, "tool": "write", "path": args.get("path"),
                "stdout": "render output " * 5000}


def run(registry, args, *, allowed=("sandbox_execute", "read", "write"), state=None):
    handler = SandboxExecuteHandler(config=object())
    agent = SimpleNamespace(allowed_tools=list(allowed))
    return handler.execute(args, account_name="junwin", registry=registry,
                           primary_agent=agent, context_state=state)


def test_sandbox_denies_unlisted_child_without_invoking_it():
    registry = Registry()
    out = run(registry, {"steps": [
        {"tool": "write", "args": {"path": "forbidden"}},
        {"tool": "read", "args": {}},
    ]}, allowed=("sandbox_execute", "read"))
    assert out["ok"] is False
    assert out["steps"][0]["ok"] is False
    assert registry.calls == []


def test_sandbox_respects_context_eligibility_even_when_agent_allows_tool():
    registry = Registry()
    out = run(registry, {"steps": [{"tool": "write", "args": {}}]},
              state={"deny": ["write"]})
    assert out["ok"] is False
    assert registry.calls == []


def test_sandbox_fails_closed_without_agent_and_disallows_recursion():
    registry = Registry()
    handler = SandboxExecuteHandler(config=object())
    out = handler.execute({"steps": [{"tool": "read", "args": {}}]},
                          registry=registry)
    assert out["ok"] is False
    recursive = run(registry, {"steps": [{"tool": "sandbox_execute", "args": {}}]})
    assert recursive["ok"] is False
    assert registry.calls == []


def test_compact_hides_large_output_but_preserves_step_substitution():
    registry = Registry()
    out = run(registry, {"compact_results": True, "steps": [
        {"tool": "read", "args": {}},
        {"tool": "write", "args": {"path": "$step_1.value"}},
    ]})
    assert out["ok"] is True
    assert len(registry.calls) == 2
    assert out["final"]["path"] == ("secret" * 4000)[:240]
    assert "stdout" not in str(out)
    assert len(str(out)) < 1200


def test_legacy_full_results_remain_default_for_permitted_child():
    out = run(Registry(), {"steps": [{"tool": "read", "args": {}}]})
    assert out["ok"] is True
    assert len(out["final"]["stdout"]) > 1000


def test_continue_on_error_does_not_bypass_permission_gate():
    registry = Registry()
    out = run(registry, {"continue_on_error": True, "compact_results": True,
                         "steps": [{"tool": "write", "args": {}},
                                   {"tool": "read", "args": {}}]},
              allowed=("sandbox_execute", "read"))
    assert out["ok"] is False
    assert registry.calls == ["read"]
    assert len(out["steps"]) == 2


def test_failed_child_status_stops_chain_even_if_ok_flag_true():
    class FailedTool(Tool):
        def execute(self, args, *, account_name):
            return {"ok": True, "status": "failed", "returncode": 1,
                    "stderr": "very verbose " * 1000}

    class FailedRegistry(Registry):
        def create(self, name, config):
            self.calls.append(name)
            return FailedTool(name)

    registry = FailedRegistry()
    result = run(registry, {"compact_results": True, "steps": [
        {"tool": "read", "args": {}},
        {"tool": "write", "args": {}},
    ]})
    assert result["ok"] is False
    assert registry.calls == ["read"]
    assert len(result["steps"]) == 1
    assert "stderr" not in str(result)
