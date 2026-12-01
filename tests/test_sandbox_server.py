"""Tests for the VM pool and the HTTP daemon (no real Firecracker needed)."""

from __future__ import annotations

import asyncio

import pytest
from aiohttp.test_utils import TestClient
from aiohttp.test_utils import TestServer as AioTestServer

from amc_peripheral.sandbox import protocol as P
from amc_peripheral.sandbox import server as S
from amc_peripheral.sandbox import vm as V

TOKEN = "test-token"


class FakeVM:
    """Stand-in for ``FirecrackerVM`` that records lifecycle calls."""

    def __init__(self, response: P.ExecResponse | None = None, delay: float = 0.0):
        self.response = response or P.ExecResponse(stdout="4\n")
        self.delay = delay
        self.requests: list[P.ExecRequest] = []
        self.destroyed = False

    async def run(self, req: P.ExecRequest) -> P.ExecResponse:
        self.requests.append(req)
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.response

    async def destroy(self) -> None:
        self.destroyed = True


def make_config(**overrides) -> V.SandboxConfig:
    defaults = dict(
        kernel_image="/kernel",
        rootfs_image="/rootfs",
        max_concurrent=2,
        warm_pool_size=1,
        saturation_wait_s=0.05,
    )
    defaults.update(overrides)
    return V.SandboxConfig(**defaults)


class TestVMPool:
    async def test_execute_uses_factory_and_destroys_vm(self) -> None:
        created: list[FakeVM] = []

        async def factory() -> FakeVM:
            vm = FakeVM()
            created.append(vm)
            return vm

        pool = V.VMPool(make_config(warm_pool_size=0), vm_factory=factory)
        try:
            resp = await pool.execute(P.ExecRequest(code="print(4)"))
        finally:
            await pool.close()

        assert resp.stdout == "4\n"
        assert created and all(vm.destroyed for vm in created)
        assert created[0].requests[0].code == "print(4)"

    async def test_warm_vm_is_handed_out(self) -> None:
        created: list[FakeVM] = []

        async def factory() -> FakeVM:
            vm = FakeVM()
            created.append(vm)
            return vm

        pool = V.VMPool(make_config(), vm_factory=factory)
        await pool.start()
        await asyncio.sleep(0.05)  # let the warm-up task finish
        assert (await pool.health())["warm_vms"] == 1

        try:
            await pool.execute(P.ExecRequest(code="print(1)"))
        finally:
            await pool.close()
        assert created[0].destroyed is True

    async def test_warm_vms_are_replaced_after_use(self) -> None:
        created: list[FakeVM] = []

        async def factory() -> FakeVM:
            vm = FakeVM()
            created.append(vm)
            return vm

        pool = V.VMPool(make_config(), vm_factory=factory)
        try:
            await pool.start()
            await asyncio.sleep(0.05)
            await pool.execute(P.ExecRequest(code="print(1)"))
            await asyncio.sleep(0.05)
            assert (await pool.health())["warm_vms"] == 1
        finally:
            await pool.close()

    async def test_saturation_raises_pool_saturated(self) -> None:
        async def factory() -> FakeVM:
            return FakeVM(delay=0.3)

        pool = V.VMPool(
            make_config(warm_pool_size=0, max_concurrent=1, saturation_wait_s=0.01),
            vm_factory=factory,
        )
        try:
            first = asyncio.create_task(pool.execute(P.ExecRequest(code="print(1)")))
            await asyncio.sleep(0.05)
            with pytest.raises(V.PoolSaturated):
                await pool.execute(P.ExecRequest(code="print(2)"))
            await first
        finally:
            await pool.close()

    async def test_close_destroys_warm_vms(self) -> None:
        created: list[FakeVM] = []

        async def factory() -> FakeVM:
            vm = FakeVM()
            created.append(vm)
            return vm

        pool = V.VMPool(make_config(), vm_factory=factory)
        await pool.start()
        await asyncio.sleep(0.05)
        await pool.close()
        assert created and created[0].destroyed is True
        assert (await pool.health())["warm_vms"] == 0

    async def test_factory_failure_fails_that_request_only(self) -> None:
        calls = {"n": 0}

        async def factory() -> FakeVM:
            calls["n"] += 1
            if calls["n"] == 1:
                raise V.SandboxError("boot failed")
            return FakeVM()

        pool = V.VMPool(make_config(warm_pool_size=0), vm_factory=factory)
        try:
            with pytest.raises(V.SandboxError):
                await pool.execute(P.ExecRequest(code="print(1)"))
            # The failure is not sticky: the next request boots fresh and works.
            assert (await pool.execute(P.ExecRequest(code="print(1)"))).stdout
        finally:
            await pool.close()
        assert calls["n"] == 2


class TestCidAllocator:
    def test_cids_are_unique_and_released(self) -> None:
        alloc = V._CidAllocator()
        first = alloc.acquire()
        second = alloc.acquire()
        assert first != second
        alloc.release(first)
        assert alloc.acquire() == first


def _make_client(pool: object) -> TestClient:
    app = S.create_app(pool, TOKEN)  # type: ignore[arg-type]
    return TestClient(AioTestServer(app))


class FakePool:
    def __init__(
        self, response: P.ExecResponse | None = None, error: Exception | None = None
    ):
        self.response = response or P.ExecResponse(stdout="ok\n")
        self.error = error
        self.requests: list[P.ExecRequest] = []

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def health(self) -> dict:
        return {"status": "ok", "warm_vms": 1}

    async def execute(self, req: P.ExecRequest) -> P.ExecResponse:
        self.requests.append(req)
        if self.error:
            raise self.error
        return self.response


class TestServer:
    async def test_health(self) -> None:
        client = _make_client(FakePool())
        await client.start_server()
        try:
            resp = await client.get("/health")
            assert resp.status == 200
            assert await resp.json() == {"status": "ok", "warm_vms": 1}
        finally:
            await client.close()

    async def test_exec_requires_token(self) -> None:
        client = _make_client(FakePool())
        await client.start_server()
        try:
            resp = await client.post("/exec", json={"code": "print(1)"})
            assert resp.status == 401
        finally:
            await client.close()

    async def test_exec_rejects_bad_token(self) -> None:
        client = _make_client(FakePool())
        await client.start_server()
        try:
            resp = await client.post(
                "/exec",
                json={"code": "print(1)"},
                headers={"Authorization": "Bearer nope"},
            )
            assert resp.status == 401
        finally:
            await client.close()

    async def test_exec_rejects_oversized_code(self) -> None:
        pool = FakePool()
        client = _make_client(pool)
        await client.start_server()
        try:
            resp = await client.post(
                "/exec",
                json={"code": "x" * (P.MAX_CODE_BYTES + 1)},
                headers={"Authorization": f"Bearer {TOKEN}"},
            )
            assert resp.status == 400
            assert pool.requests == []
        finally:
            await client.close()

    async def test_exec_dispatches_to_pool(self) -> None:
        pool = FakePool()
        client = _make_client(pool)
        await client.start_server()
        try:
            resp = await client.post(
                "/exec",
                json={"code": "print(1)"},
                headers={"Authorization": f"Bearer {TOKEN}"},
            )
            assert resp.status == 200
            assert (await resp.json())["stdout"] == "ok\n"
            assert pool.requests[0].code == "print(1)"
        finally:
            await client.close()

    async def test_exec_maps_saturation_to_429(self) -> None:
        client = _make_client(FakePool(error=V.PoolSaturated("busy")))
        await client.start_server()
        try:
            resp = await client.post(
                "/exec",
                json={"code": "print(1)"},
                headers={"Authorization": f"Bearer {TOKEN}"},
            )
            assert resp.status == 429
        finally:
            await client.close()

    async def test_exec_maps_sandbox_error_to_503(self) -> None:
        client = _make_client(FakePool(error=V.SandboxError("boom")))
        await client.start_server()
        try:
            resp = await client.post(
                "/exec",
                json={"code": "print(1)"},
                headers={"Authorization": f"Bearer {TOKEN}"},
            )
            assert resp.status == 503
            assert (await resp.json())["error"] == "sandbox unavailable"
        finally:
            await client.close()

    def test_empty_token_is_rejected(self) -> None:
        with pytest.raises(V.SandboxError):
            S.create_app(FakePool(), "")  # type: ignore[arg-type]

    def test_boot_args_mount_the_rootfs(self) -> None:
        assert "root=/dev/vda ro" in V.BOOT_ARGS
        assert "init=/sbin/init" in V.BOOT_ARGS
        assert "pci=off" not in V.BOOT_ARGS

    def test_env_token_is_stripped(self, monkeypatch) -> None:
        monkeypatch.setenv("SANDBOX_ROOTFS_PATH", "/rootfs.ext4")
        monkeypatch.setenv("SANDBOX_KERNEL_PATH", "/vmlinux")
        monkeypatch.setenv("SANDBOX_API_TOKEN", "  secret\n")
        app = S.build_from_env()
        assert app["token"] == "secret"

    def test_config_from_env_requires_images(self, monkeypatch) -> None:
        monkeypatch.delenv("SANDBOX_ROOTFS_PATH", raising=False)
        monkeypatch.delenv("SANDBOX_KERNEL_PATH", raising=False)
        with pytest.raises(V.SandboxError, match="SANDBOX_ROOTFS_PATH"):
            S.config_from_env()

    def test_config_from_env_reads_limits(self, monkeypatch) -> None:
        monkeypatch.setenv("SANDBOX_ROOTFS_PATH", "/rootfs.ext4")
        monkeypatch.setenv("SANDBOX_KERNEL_PATH", "/vmlinux")
        monkeypatch.setenv("SANDBOX_MAX_CONCURRENT", "2")
        monkeypatch.setenv("SANDBOX_WARM_POOL_SIZE", "1")
        monkeypatch.setenv("SANDBOX_BIND_PORT", "7090")
        cfg = S.config_from_env()
        assert cfg.rootfs_image == "/rootfs.ext4"
        assert cfg.kernel_image == "/vmlinux"
        assert cfg.max_concurrent == 2
