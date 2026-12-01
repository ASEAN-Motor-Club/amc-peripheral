"""Client for the Annie code-execution sandbox (hosted on ``asean-mt-server``).

Annie calls this from the ``exec_code`` tool. The sandbox itself is a Firecracker
microVM with no network device at all; this side only knows how to POST a
request over Tailscale, rate-limit per Discord user, and format the result for
the LLM.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import logging
from dataclasses import dataclass
from typing import Any

import aiohttp

from amc_peripheral.sandbox.protocol import (
    MAX_ARTIFACT_BYTES,
    ExecRequest,
    ExecResponse,
    ProtocolError,
)
from amc_peripheral.utils.rate_limiter import RateLimiter

log = logging.getLogger(__name__)

RATE_LIMIT_CALLS = 5
RATE_LIMIT_PERIOD_S = 60


class SandboxErrorBase(Exception):
    """Base error for sandbox client failures."""


class SandboxUnavailable(SandboxErrorBase):
    """The sandbox daemon is unreachable, unauthorized, or returned 5xx."""


class SandboxBusy(SandboxErrorBase):
    """The sandbox is at capacity (HTTP 429) — retry shortly."""


class SandboxRateLimited(SandboxErrorBase):
    """This user has used their code-execution budget for the window."""


@dataclass
class SandboxArtifact:
    """A file produced by the run, ready to attach to a Discord reply."""

    name: str
    data: bytes


def _window_key() -> int:
    return int(datetime.datetime.now().timestamp() // RATE_LIMIT_PERIOD_S)


class SandboxClient:
    """Thin async HTTP client with per-user rate limiting."""

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout_s: float = 20.0,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        if not base_url:
            raise ValueError("base_url is required")
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = aiohttp.ClientTimeout(total=timeout_s)
        self._session = session
        self._own_session = session is None
        self._limiters: dict[str, RateLimiter] = {}
        self._window = _window_key()

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
            self._own_session = True
        return self._session

    async def close(self) -> None:
        if self._own_session and self._session is not None and not self._session.closed:
            await self._session.close()

    # -- rate limiting -----------------------------------------------------
    def check_rate_limit(self, user_key: str) -> None:
        """Raise ``SandboxRateLimited`` when the user is over budget."""
        window = _window_key()
        if window != self._window:
            self._window = window
            self._limiters.clear()
        limiter = self._limiters.setdefault(user_key, RateLimiter(RATE_LIMIT_CALLS, 1))
        allowed, wait = limiter.check()
        if not allowed:
            seconds = int((wait or datetime.timedelta(0)).total_seconds()) + 1
            raise SandboxRateLimited(
                f"Code execution is limited to {RATE_LIMIT_CALLS} runs per minute. "
                f"Try again in {seconds}s."
            )

    # -- execution ---------------------------------------------------------
    async def execute(
        self, request: ExecRequest, *, user_key: str | None = None
    ) -> ExecResponse:
        """Run one request; raises a ``SandboxErrorBase`` subclass on failure."""
        if user_key is not None:
            self.check_rate_limit(user_key)
        session = await self._get_session()
        headers = {"Authorization": f"Bearer {self._token}"}
        try:
            async with session.post(
                f"{self.base_url}/exec",
                json=request.to_dict(),
                headers=headers,
                timeout=self._timeout,
            ) as resp:
                if resp.status == 401:
                    raise SandboxUnavailable("sandbox rejected the API token")
                if resp.status == 429:
                    raise SandboxBusy(
                        "The sandbox is busy right now — try again shortly."
                    )
                if resp.status >= 400:
                    detail = await _safe_text(resp)
                    raise SandboxUnavailable(
                        f"sandbox returned HTTP {resp.status}: {detail}"
                    )
                payload = await resp.json()
        except asyncio.TimeoutError as exc:
            raise SandboxUnavailable("the sandbox timed out") from exc
        except aiohttp.ClientError as exc:
            raise SandboxUnavailable(f"could not reach the sandbox: {exc}") from exc

        try:
            return ExecResponse.from_dict(payload)
        except ProtocolError as exc:
            raise SandboxUnavailable(f"unexpected sandbox response: {exc}") from exc


async def _safe_text(resp: aiohttp.ClientResponse) -> str:
    try:
        return (await resp.text())[:300]
    except Exception:  # noqa: BLE001 - diagnostics must never mask the error
        return "<no body>"


def artifacts_from_response(resp: ExecResponse) -> list[SandboxArtifact]:
    """Decode base64 artifacts, skipping anything that fails sanity checks."""
    out: list[SandboxArtifact] = []
    for artifact in resp.artifacts:
        try:
            data = base64.b64decode(artifact.content_b64, validate=True)
        except Exception:  # noqa: BLE001 - a corrupt artifact must not break the reply
            log.warning("dropping undecodable sandbox artifact %s", artifact.name)
            continue
        if len(data) > MAX_ARTIFACT_BYTES:
            log.warning("dropping oversized sandbox artifact %s", artifact.name)
            continue
        out.append(SandboxArtifact(name=artifact.name, data=data))
    return out


def format_result(resp: ExecResponse) -> str:
    """Render a response as compact text for the LLM (never the raw artifacts)."""
    lines: list[str] = []
    if resp.timed_out:
        lines.append("The run timed out and was killed.")
    else:
        lines.append(f"exit_code: {resp.exit_code}")
    lines.append(f"duration_ms: {resp.duration_ms}")
    if resp.stdout:
        lines.append("stdout:\n" + resp.stdout.rstrip())
    if resp.stderr:
        lines.append("stderr:\n" + resp.stderr.rstrip())
    if not resp.stdout and not resp.stderr and not resp.timed_out:
        lines.append("(no output)")
    if resp.artifacts:
        names = ", ".join(a.name for a in resp.artifacts)
        lines.append(f"attached to your Discord reply: {names}")
    lines.append(
        "The sandbox has NO network access and is destroyed after this run; "
        "each call starts from an empty /workspace."
    )
    return "\n".join(lines)


def request_from_arguments(arguments: dict[str, Any]) -> ExecRequest:
    """Build a validated request from LLM tool arguments."""
    files = arguments.get("files") or {}
    if isinstance(files, list):
        # Tolerate the LLM sending [{name, content}, ...].
        files = {
            str(item.get("name", "")): str(item.get("content", ""))
            for item in files
            if isinstance(item, dict)
        }
    return ExecRequest(
        language=str(arguments.get("language") or "python"),
        code=str(arguments.get("code") or ""),
        timeout_s=arguments.get("timeout_s") or 10,
        files=files,
    ).validate()
