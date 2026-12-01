from types import SimpleNamespace

import anyio

from app import agent


def test_handbook_only_agent_does_not_start_mcp_or_expose_hr_tools(monkeypatch):
    observed = {}

    class FakeModels:
        async def generate_content(self, *, model, contents, config):
            observed["model"] = model
            observed["tool_names"] = [
                declaration.name
                for tool in config.tools
                for declaration in tool.function_declarations
            ]
            return SimpleNamespace(function_calls=[], text="A handbook-only answer.")

    class FakeClient:
        aio = SimpleNamespace(models=FakeModels())

    async def unexpected_stdio(*args, **kwargs):
        raise AssertionError("non-demo chat must not start the MCP subprocess")

    monkeypatch.setattr(agent, "_get_client", lambda: FakeClient())
    monkeypatch.setattr(agent, "stdio_client", unexpected_stdio)
    monkeypatch.setattr(agent, "pick_model", lambda messages: "test-model")

    async def run_handbook_only():
        return await agent.run([{"role": "user", "content": "What does the handbook say?"}], None, hr_tools=False)

    result = anyio.run(run_handbook_only)
    assert result["reply"] == "A handbook-only answer."
    assert observed["tool_names"] == ["search_handbook"]
