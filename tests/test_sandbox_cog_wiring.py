"""Tests for the exec_code tool wiring inside KnowledgeCog."""

from __future__ import annotations

from unittest.mock import MagicMock


from amc_peripheral.bot import knowledge_cog as KC
from amc_peripheral.bot import sandbox as C
from amc_peripheral.sandbox import protocol as P


class StubClient:
    def __init__(self, response=None, error: Exception | None = None):
        self.response = response or P.ExecResponse(
            exit_code=0, stdout="42\n", duration_ms=7
        )
        self.error = error
        self.calls: list[tuple[P.ExecRequest, str | None]] = []

    async def execute(self, request: P.ExecRequest, *, user_key=None):
        self.calls.append((request, user_key))
        if self.error:
            raise self.error
        return self.response


def make_cog() -> KC.KnowledgeCog:
    bot = MagicMock()
    cog = KC.KnowledgeCog(bot)
    cog._memory_store = None
    return cog


def tool_names(cog: KC.KnowledgeCog) -> list[str]:
    return [t["function"]["name"] for t in cog._get_shared_tool_definitions()]


class TestToolExposure:
    def test_exec_code_hidden_when_unconfigured(self, monkeypatch) -> None:
        monkeypatch.setattr(KC, "SANDBOX_API_URL", "")
        assert "exec_code" not in tool_names(make_cog())

    def test_exec_code_hidden_for_non_discord_paths(self, monkeypatch) -> None:
        monkeypatch.setattr(KC, "SANDBOX_API_URL", "http://sandbox:7090")
        cog = make_cog()
        names = [
            t["function"]["name"]
            for t in cog._get_shared_tool_definitions(discord=False)
        ]
        assert "exec_code" not in names

    async def test_helper_defaults_to_no_code_execution(self, monkeypatch) -> None:
        """ai_helper_discord only exposes exec_code when the caller opts in."""
        monkeypatch.setattr(KC, "SANDBOX_API_URL", "http://sandbox:7090")
        cog = make_cog()
        seen: dict = {}

        async def fake_loop(messages, tools, model, **kwargs):
            seen["tools"] = [t["function"]["name"] for t in tools]
            return "ok"

        monkeypatch.setattr(cog, "_call_llm_with_tools", fake_loop)
        await cog.ai_helper_discord("p", "q", "")
        assert "exec_code" not in seen["tools"]

        await cog.ai_helper_discord("p", "q", "", allow_code_execution=True)
        assert "exec_code" in seen["tools"]

    def test_exec_code_advertised_when_configured(self, monkeypatch) -> None:
        monkeypatch.setattr(KC, "SANDBOX_API_URL", "http://sandbox:7090")
        cog = make_cog()
        assert "exec_code" in tool_names(cog)
        tool = next(
            t
            for t in cog._get_shared_tool_definitions()
            if t["function"]["name"] == "exec_code"
        )
        assert tool["function"]["parameters"]["required"] == ["code"]


class TestExecuteCode:
    async def test_runs_code_and_returns_formatted_output(self, monkeypatch) -> None:
        monkeypatch.setattr(KC, "SANDBOX_API_URL", "http://sandbox:7090")
        cog = make_cog()
        stub = StubClient()
        cog._sandbox_client = stub

        result = await cog._execute_code({"code": "print(42)"}, player_id="u1")

        assert "42" in result
        assert stub.calls[0][0].code == "print(42)"
        assert stub.calls[0][1] == "u1"

    async def test_artifacts_are_queued_then_taken(self, monkeypatch) -> None:
        monkeypatch.setattr(KC, "SANDBOX_API_URL", "http://sandbox:7090")
        cog = make_cog()
        cog._sandbox_client = StubClient(
            response=P.ExecResponse(
                stdout="done\n",
                artifacts=[P.Artifact(name="chart.png", content_b64="aGk=")],
            )
        )

        KC._PENDING_ARTIFACTS.set([])
        await cog._execute_code({"code": "print(1)"})
        files = cog._take_pending_artifacts()
        assert [f.filename for f in files] == ["chart.png"]
        assert cog._take_pending_artifacts() == []

    async def test_artifact_without_pending_buffer_is_ignored(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(KC, "SANDBOX_API_URL", "http://sandbox:7090")
        cog = make_cog()
        cog._sandbox_client = StubClient(
            response=P.ExecResponse(
                artifacts=[P.Artifact(name="chart.png", content_b64="aGk=")]
            )
        )
        KC._PENDING_ARTIFACTS.set(None)
        result = await cog._execute_code({"code": "print(1)"})
        assert "chart.png" in result

    async def test_rate_limited_returns_message(self, monkeypatch) -> None:
        monkeypatch.setattr(KC, "SANDBOX_API_URL", "http://sandbox:7090")
        cog = make_cog()
        cog._sandbox_client = StubClient(error=C.SandboxRateLimited("slow down"))
        assert "slow down" in await cog._execute_code({"code": "print(1)"})

    async def test_busy_returns_message(self, monkeypatch) -> None:
        monkeypatch.setattr(KC, "SANDBOX_API_URL", "http://sandbox:7090")
        cog = make_cog()
        cog._sandbox_client = StubClient(error=C.SandboxBusy("busy"))
        assert "busy" in await cog._execute_code({"code": "print(1)"})

    async def test_unavailable_returns_clean_message(self, monkeypatch) -> None:
        monkeypatch.setattr(KC, "SANDBOX_API_URL", "http://sandbox:7090")
        cog = make_cog()
        cog._sandbox_client = StubClient(
            error=C.SandboxUnavailable("connection refused")
        )
        assert "unavailable" in await cog._execute_code({"code": "print(1)"})

    async def test_unexpected_error_is_swallowed(self, monkeypatch) -> None:
        monkeypatch.setattr(KC, "SANDBOX_API_URL", "http://sandbox:7090")
        cog = make_cog()
        cog._sandbox_client = StubClient(error=RuntimeError("kaboom"))
        assert "failed" in await cog._execute_code({"code": "print(1)"})

    async def test_invalid_request_reports_reason(self, monkeypatch) -> None:
        monkeypatch.setattr(KC, "SANDBOX_API_URL", "http://sandbox:7090")
        cog = make_cog()
        cog._sandbox_client = StubClient()
        result = await cog._execute_code({"code": "", "language": "pig latin"})
        assert "rejected" in result.lower()

    async def test_unconfigured_returns_unavailable(self, monkeypatch) -> None:
        monkeypatch.setattr(KC, "SANDBOX_API_URL", "")
        cog = make_cog()
        assert "not available" in await cog._execute_code({"code": "print(1)"})


class TestDispatch:
    async def test_execute_tool_dispatches_exec_code(self, monkeypatch) -> None:
        monkeypatch.setattr(KC, "SANDBOX_API_URL", "http://sandbox:7090")
        cog = make_cog()
        cog._sandbox_client = StubClient()

        result = await cog._execute_tool(
            "exec_code", {"code": "print(1)"}, player_id="u9"
        )
        assert "42" in result
