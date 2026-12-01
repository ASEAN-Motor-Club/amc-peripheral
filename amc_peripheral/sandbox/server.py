"""Authenticated HTTP daemon exposing the Firecracker sandbox pool.

Runs on ``asean-mt-server`` bound to the Tailscale interface only. The token is
a bearer secret from ragenix (``SANDBOX_API_TOKEN``); requests are validated by
``protocol.ExecRequest`` before they ever reach a VM.
"""

from __future__ import annotations

import hmac
import logging
import os
from pathlib import Path

from aiohttp import web

from .protocol import ExecRequest, ProtocolError
from .vm import PoolSaturated, SandboxConfig, SandboxError, VMPool

logger = logging.getLogger(__name__)

MAX_REQUEST_BODY_BYTES = 512 * 1024
DEFAULT_PORT = 7090
EXEC_PATH = "/exec"
HEALTH_PATH = "/health"


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def config_from_env() -> SandboxConfig:
    """Build the VM config from the service environment."""
    rootfs = os.environ.get("SANDBOX_ROOTFS_PATH", "")
    kernel = os.environ.get("SANDBOX_KERNEL_PATH", "")
    if not rootfs or not kernel:
        raise SandboxError("SANDBOX_ROOTFS_PATH and SANDBOX_KERNEL_PATH are required")
    return SandboxConfig(
        kernel_image=kernel,
        rootfs_image=rootfs,
        firecracker_bin=os.environ.get("SANDBOX_FIRECRACKER_BIN", "firecracker"),
        runtime_dir=Path(os.environ.get("SANDBOX_RUNTIME_DIR", "/run/annie-sandbox")),
        boot_timeout_s=float(os.environ.get("SANDBOX_BOOT_TIMEOUT_S", "5")),
        max_concurrent=_env_int("SANDBOX_MAX_CONCURRENT", 2),
        warm_pool_size=_env_int("SANDBOX_WARM_POOL_SIZE", 1),
        saturation_wait_s=float(os.environ.get("SANDBOX_SATURATION_WAIT_S", "5")),
    )


def _authorized(request: web.Request, token: str) -> bool:
    header = request.headers.get("Authorization", "")
    scheme, _, presented = header.partition(" ")
    if scheme.lower() != "bearer" or not presented:
        return False
    return hmac.compare_digest(presented.strip(), token)


def create_app(pool: VMPool, token: str) -> web.Application:
    """Build the aiohttp app; ``pool`` is injected so tests can fake it."""
    if not token:
        raise SandboxError("SANDBOX_API_TOKEN must not be empty")

    app = web.Application(client_max_size=MAX_REQUEST_BODY_BYTES)
    app["pool"] = pool
    app["token"] = token

    async def health(request: web.Request) -> web.Response:
        return web.json_response(await request.app["pool"].health())

    async def exec_code(request: web.Request) -> web.Response:
        if not _authorized(request, request.app["token"]):
            return web.json_response({"error": "unauthorized"}, status=401)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "invalid json"}, status=400)
        try:
            exec_request = ExecRequest.from_dict(payload)
        except ProtocolError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        try:
            response = await request.app["pool"].execute(exec_request)
        except PoolSaturated as exc:
            return web.json_response({"error": str(exc)}, status=429)
        except ProtocolError as exc:
            return web.json_response({"error": str(exc)}, status=502)
        except SandboxError as exc:
            logger.warning("sandbox execution failed: %s", exc)
            return web.json_response({"error": "sandbox unavailable"}, status=503)
        return web.json_response(response.to_dict())

    app.router.add_get(HEALTH_PATH, health)
    app.router.add_post(EXEC_PATH, exec_code)
    return app


async def _startup(app: web.Application) -> None:
    await app["pool"].start()
    health = await app["pool"].health()
    logger.info("sandbox pool ready (warm_vms=%s)", health.get("warm_vms"))


async def _cleanup(app: web.Application) -> None:
    await app["pool"].close()


def build_from_env() -> web.Application:
    # Strip defensively: the auth check strips the presented token, so a trailing
    # newline from a secret file must not turn every request into a 401.
    token = os.environ.get("SANDBOX_API_TOKEN", "").strip()
    pool = VMPool(config_from_env())
    app = create_app(pool, token)
    app.on_startup.append(_startup)
    app.on_cleanup.append(_cleanup)
    return app


def main() -> None:  # pragma: no cover - entry point
    logging.basicConfig(
        level=os.environ.get("SANDBOX_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    host = os.environ.get("SANDBOX_BIND_HOST", "127.0.0.1")
    port = _env_int("SANDBOX_BIND_PORT", DEFAULT_PORT)
    logger.info("starting annie-sandbox on %s:%s", host, port)
    web.run_app(build_from_env(), host=host, port=port, print=None)


if __name__ == "__main__":  # pragma: no cover
    main()
