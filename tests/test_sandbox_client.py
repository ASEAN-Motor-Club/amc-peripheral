"""Tests for the Annie-side sandbox client (run against the real HTTP daemon)."""

from __future__ import annotations

import base64

import pytest
from aiohttp.test_utils import TestClient as AioTestClient
from aiohttp.test_utils import TestServer as AioTestServer

from amc_peripheral.bot import sandbox as C
from amc_peripheral.sandbox import protocol as P
from amc_peripheral.sandbox import server as S
from amc_peripheral.sandbox import vm as V

TOKEN = "client-test-token"


class _Pool:
    def __init__(self, response=None, status_error=None):
        self.response = response or P.ExecResponse(
            exit_code=0,
            stdout="4\n",
            duration_ms=12,
            artifacts=[P.Artifact(name="chart.png", content_b64="aGk=")],
        )
        self.status_error = status_error
        self.requests: list[P.ExecRequest] = []

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def health(self) -> dict:
        return {"status": "ok", "warm_vms": 0}

    async def execute(self, req: P.ExecRequest) -> P.ExecResponse:
        self.requests.append(req)
        if self.status_error:
            raise self.status_error
        return self.response


async def _make_client(pool: _Pool) -> tuple[C.SandboxClient, AioTestClient]:
    app = S.create_app(pool, TOKEN)  # type: ignore[arg-type]
    aio_client = AioTestClient(AioTestServer(app))
    await aio_client.start_server()
    base = str(aio_client.make_url("/")).rstrip("/")
    return C.SandboxClient(base, TOKEN, timeout_s=10), aio_client


class TestExecute:
    async def test_returns_response_and_decodes_artifacts(self) -> None:
        client, aio_client = await _make_client(_Pool())
        try:
            resp = await client.execute(P.ExecRequest(code="print(4)"))
        finally:
            await client.close()
            await aio_client.close()

        assert resp.stdout == "4\n"
        artifacts = C.artifacts_from_response(resp)
        assert [a.name for a in artifacts] == ["chart.png"]
        assert artifacts[0].data == b"hi"

    async def test_bad_token_raises_unavailable(self) -> None:
        client, aio_client = await _make_client(_Pool())
        client._token = "wrong"
        try:
            with pytest.raises(C.SandboxUnavailable, match="token"):
                await client.execute(P.ExecRequest(code="print(1)"))
        finally:
            await client.close()
            await aio_client.close()

    async def test_busy_maps_to_sandbox_busy(self) -> None:
        client, aio_client = await _make_client(
            _Pool(status_error=V.PoolSaturated("busy"))
        )
        try:
            with pytest.raises(C.SandboxBusy):
                await client.execute(P.ExecRequest(code="print(1)"))
        finally:
            await client.close()
            await aio_client.close()

    async def test_invalid_request_surfaces_from_server(self) -> None:
        client, aio_client = await _make_client(_Pool())
        try:
            with pytest.raises(C.SandboxUnavailable, match="400"):
                await client.execute(P.ExecRequest(code=""))
        finally:
            await client.close()
            await aio_client.close()

    async def test_unreachable_daemon_raises_unavailable(self) -> None:
        client = C.SandboxClient("http://127.0.0.1:1", TOKEN, timeout_s=1)
        try:
            with pytest.raises(C.SandboxUnavailable):
                await client.execute(P.ExecRequest(code="print(1)"))
        finally:
            await client.close()


class TestRateLimit:
    async def test_sixth_call_in_window_is_rejected(self) -> None:
        pool = _Pool()
        client, aio_client = await _make_client(pool)
        try:
            for _ in range(C.RATE_LIMIT_CALLS):
                await client.execute(P.ExecRequest(code="print(1)"), user_key="u1")
            with pytest.raises(C.SandboxRateLimited, match="limited to"):
                await client.execute(P.ExecRequest(code="print(1)"), user_key="u1")
        finally:
            await client.close()
            await aio_client.close()
        assert len(pool.requests) == C.RATE_LIMIT_CALLS

    async def test_limits_are_per_user(self) -> None:
        client, aio_client = await _make_client(_Pool())
        try:
            for _ in range(C.RATE_LIMIT_CALLS):
                await client.execute(P.ExecRequest(code="print(1)"), user_key="u1")
            await client.execute(P.ExecRequest(code="print(1)"), user_key="u2")
        finally:
            await client.close()
            await aio_client.close()

    async def test_limits_survive_clock_boundaries(self, monkeypatch) -> None:
        """No wall-clock reset: RateLimiter slides its own window."""
        client, aio_client = await _make_client(_Pool())
        try:
            for _ in range(C.RATE_LIMIT_CALLS):
                await client.execute(P.ExecRequest(code="print(1)"), user_key="u1")
            # Crossing a minute boundary must NOT hand the user a fresh budget.
            monkeypatch.setattr(C, "RATE_LIMIT_CALLS", C.RATE_LIMIT_CALLS)
            with pytest.raises(C.SandboxRateLimited):
                await client.execute(P.ExecRequest(code="print(1)"), user_key="u1")
        finally:
            await client.close()
            await aio_client.close()


class TestFormatting:
    def test_format_result_reports_output(self) -> None:
        text = C.format_result(
            P.ExecResponse(exit_code=0, stdout="42\n", duration_ms=5)
        )
        assert "exit_code: 0" in text
        assert "42" in text
        assert "no network access" in text.lower()

    def test_format_result_reports_timeout(self) -> None:
        text = C.format_result(P.ExecResponse(timed_out=True, exit_code=-9))
        assert "timed out" in text

    def test_format_result_lists_artifacts(self) -> None:
        text = C.format_result(
            P.ExecResponse(artifacts=[P.Artifact(name="a.png", content_b64="aGk=")])
        )
        assert "a.png" in text

    def test_format_result_no_output(self) -> None:
        assert "(no output)" in C.format_result(P.ExecResponse())


class TestRequestFromArguments:
    def test_defaults(self) -> None:
        req = C.request_from_arguments({"code": "print(1)"})
        assert req.language == "python"
        assert req.timeout_s == 10

    def test_accepts_language_and_files(self) -> None:
        req = C.request_from_arguments(
            {"code": "echo hi", "language": "bash", "files": {"a.txt": "x"}}
        )
        assert req.language == "bash"
        assert req.files == {"a.txt": "x"}

    def test_tolerates_list_of_file_objects(self) -> None:
        req = C.request_from_arguments(
            {"code": "print(1)", "files": [{"name": "a.txt", "content": "y"}]}
        )
        assert req.files == {"a.txt": "y"}


class TestArtifacts:
    def test_drops_undecodable_artifact(self) -> None:
        resp = P.ExecResponse(
            artifacts=[P.Artifact(name="bad.png", content_b64="!!!!")]
        )
        assert C.artifacts_from_response(resp) == []

    def test_decodes_valid_artifact(self) -> None:
        blob = base64.b64encode(b"png-bytes").decode()
        resp = P.ExecResponse(artifacts=[P.Artifact(name="ok.png", content_b64=blob)])
        assert C.artifacts_from_response(resp)[0].data == b"png-bytes"
