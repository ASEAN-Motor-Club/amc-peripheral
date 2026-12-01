"""Firecracker microVM lifecycle for the Annie sandbox.

Host side only. Boots a VM from a pinned kernel + read-only ext4 rootfs, talks
to the guest agent over ``virtio-vsock`` (Firecracker exposes the guest's
``AF_VSOCK`` as a Unix domain socket), runs exactly one request, and destroys
the VM in ``finally`` — every execution gets a fresh kernel.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import signal
import struct
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from aiohttp import ClientSession, ClientTimeout, UnixConnector

from .protocol import (
    MAX_FRAME_BYTES,
    VSOCK_PORT,
    ExecRequest,
    ExecResponse,
    ProtocolError,
    decode_frame_body,
    encode_frame,
)

logger = logging.getLogger(__name__)

CID_MIN = 3
CID_MAX = 65_000
# ``root=`` is not injected by Firecracker — without it the kernel panics and
# never mounts the (read-only) rootfs. The rootfs is the first virtio-blk device,
# so it is /dev/vda. No ``pci=off``: virtio-pci (Firecracker >= 1.7) enumerates
# the vsock and block devices without a hand-written virtio_mmio cmdline.
BOOT_ARGS = (
    "console=ttyS0 reboot=k panic=1 root=/dev/vda ro init=/sbin/init quiet "
    "random.trust_cpu=on"
)
SNAPSHOT_BOOT_POLL_S = 0.025


class SandboxError(RuntimeError):
    """Raised when a VM cannot be booted, driven, or torn down."""


class PoolSaturated(SandboxError):
    """Raised when every VM slot stayed busy past the wait budget."""


class _CidAllocator:
    """Hands out guest CIDs that are not currently in use."""

    def __init__(self) -> None:
        self._in_use: set[int] = set()
        self._free: list[int] = []
        self._next = CID_MIN

    def acquire(self) -> int:
        while self._free:
            cid = self._free.pop()
            if cid not in self._in_use:
                self._in_use.add(cid)
                return cid
        for _ in range(CID_MAX - CID_MIN + 1):
            cid = self._next
            self._next = CID_MIN if cid >= CID_MAX else cid + 1
            if cid not in self._in_use:
                self._in_use.add(cid)
                return cid
        raise SandboxError("exhausted guest CID space")

    def release(self, cid: int) -> None:
        if cid in self._in_use:
            self._in_use.discard(cid)
            self._free.append(cid)


@dataclass
class SandboxConfig:
    """Everything the VM manager needs; filled from the environment by server."""

    kernel_image: str
    rootfs_image: str
    firecracker_bin: str = "firecracker"
    runtime_dir: Path = Path("/run/annie-sandbox")
    vcpu_count: int = 1
    # Must exceed the guest's RLIMIT_AS (768 MiB) or the limit is decorative:
    # the guest OOM killer would fire first and numpy/matplotlib could not load.
    mem_size_mib: int = 1024
    boot_timeout_s: float = 5.0
    max_concurrent: int = 2
    warm_pool_size: int = 1
    saturation_wait_s: float = 5.0


@dataclass
class _Handles:
    process: asyncio.subprocess.Process
    cid: int
    dir: Path


class FirecrackerVM:
    """One microVM, one execution."""

    def __init__(
        self,
        config: SandboxConfig,
        cids: _CidAllocator,
        vm_id: str | None = None,
    ) -> None:
        self.config = config
        self._cids = cids
        self.vm_id = vm_id or uuid.uuid4().hex[:12]
        self.dir = Path(config.runtime_dir) / f"vm-{self.vm_id}"
        self.api_sock = self.dir / "api.sock"
        self.vsock_path = self.dir / "v.sock"
        self.log_path = self.dir / "firecracker.log"
        self._proc: asyncio.subprocess.Process | None = None
        self._cid: int | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._destroyed = False

    # -- lifecycle ---------------------------------------------------------
    async def boot(self) -> "FirecrackerVM":
        self.dir.mkdir(parents=True, exist_ok=True)
        self._cid = self._cids.acquire()
        self._proc = await asyncio.create_subprocess_exec(
            self.config.firecracker_bin,
            "--api-sock",
            str(self.api_sock),
            "--id",
            self.vm_id,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            stdin=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            await self._wait_for_api()
            await self._configure()
            await self._connect_vsock()
        except BaseException:
            await self.destroy()
            raise
        return self

    async def _wait_for_api(self) -> None:
        deadline = asyncio.get_running_loop().time() + self.config.boot_timeout_s
        while asyncio.get_running_loop().time() < deadline:
            if self.api_sock.exists():
                return
            if self._proc is not None and self._proc.returncode is not None:
                raise SandboxError(
                    f"firecracker exited early (rc={self._proc.returncode})"
                )
            await asyncio.sleep(SNAPSHOT_BOOT_POLL_S)
        raise SandboxError("firecracker API socket never appeared")

    async def _api(self, method: str, path: str, payload: dict) -> None:
        timeout = ClientTimeout(total=self.config.boot_timeout_s)
        connector = UnixConnector(path=str(self.api_sock))
        async with ClientSession(connector=connector, timeout=timeout) as session:
            async with session.request(
                method, f"http://localhost{path}", json=payload
            ) as resp:
                if resp.status >= 400:
                    body = await resp.text()
                    raise SandboxError(
                        f"firecracker {path} -> {resp.status}: {body[:200]}"
                    )

    async def _configure(self) -> None:
        await self._api(
            "PUT",
            "/machine-config",
            {
                "vcpu_count": self.config.vcpu_count,
                "mem_size_mib": self.config.mem_size_mib,
                "smt": False,
            },
        )
        await self._api(
            "PUT",
            "/boot-source",
            {
                "kernel_image_path": self.config.kernel_image,
                "boot_args": BOOT_ARGS,
            },
        )
        await self._api(
            "PUT",
            "/drives/rootfs",
            {
                "drive_id": "rootfs",
                "path_on_host": self.config.rootfs_image,
                "is_root_device": True,
                "is_read_only": True,
            },
        )
        await self._api(
            "PUT",
            "/vsock",
            {"guest_cid": self._cid, "uds_path": str(self.vsock_path)},
        )
        await self._api("PUT", "/actions", {"action_type": "InstanceStart"})

    async def _connect_vsock(self) -> None:
        """Complete Firecracker's ``CONNECT <port>`` handshake with the guest."""
        deadline = asyncio.get_running_loop().time() + self.config.boot_timeout_s
        last_error: Exception | None = None
        while asyncio.get_running_loop().time() < deadline:
            try:
                reader, writer = await asyncio.open_unix_connection(
                    path=str(self.vsock_path)
                )
                writer.write(f"CONNECT {VSOCK_PORT}\n".encode())
                await writer.drain()
                line = await asyncio.wait_for(reader.readline(), timeout=1.0)
                if line.startswith(b"OK"):
                    self._reader, self._writer = reader, writer
                    return
                last_error = SandboxError(f"guest rejected vsock: {line!r}")
                writer.close()
            except (OSError, asyncio.TimeoutError) as exc:
                last_error = exc
                await asyncio.sleep(SNAPSHOT_BOOT_POLL_S)
        raise SandboxError(f"guest agent never became reachable: {last_error}")

    # -- request -----------------------------------------------------------
    async def run(self, req: ExecRequest) -> ExecResponse:
        if self._reader is None or self._writer is None:
            raise SandboxError("VM is not booted")
        try:
            self._writer.write(encode_frame(req.to_dict()))
            await self._writer.drain()
            payload = await asyncio.wait_for(
                _read_frame(self._reader), timeout=req.timeout_s + 2.0
            )
            return ExecResponse.from_dict(payload)
        finally:
            await self.destroy()

    async def destroy(self) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        if self._writer is not None:
            with contextlib.suppress(Exception):
                self._writer.close()
        if self._proc is not None and self._proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                self._proc.send_signal(signal.SIGKILL)
            with contextlib.suppress(asyncio.TimeoutError, ProcessLookupError):
                await asyncio.wait_for(self._proc.wait(), timeout=5.0)
        if self._cid is not None:
            self._cids.release(self._cid)
        shutil.rmtree(self.dir, ignore_errors=True)

    @property
    def alive(self) -> bool:
        return (
            self._proc is not None
            and self._proc.returncode is None
            and not self._destroyed
        )


async def _read_frame(reader: asyncio.StreamReader) -> dict:
    """Read one framed JSON object from an asyncio stream."""
    header = await reader.readexactly(4)
    (length,) = struct.unpack("!I", header)
    if length > MAX_FRAME_BYTES:
        raise ProtocolError(f"frame is {length} bytes; limit is {MAX_FRAME_BYTES}")
    body = await reader.readexactly(length)
    return decode_frame_body(body)


class VMPool:
    """Keeps one pre-warmed VM and runs each request in a fresh microVM."""

    def __init__(
        self,
        config: SandboxConfig,
        *,
        vm_factory: Callable[[], Awaitable[Any]] | None = None,
    ) -> None:
        self.config = config
        self._cids = _CidAllocator()
        self._vm_factory = vm_factory or self._default_factory
        self._semaphore = asyncio.Semaphore(max(1, config.max_concurrent))
        self._warm: asyncio.Queue[Any] = asyncio.Queue(
            maxsize=max(0, config.warm_pool_size)
        )
        self._warm_tasks: set[asyncio.Task] = set()
        self._closing = False

    async def _default_factory(self) -> FirecrackerVM:
        vm = FirecrackerVM(self.config, self._cids)
        return await vm.boot()

    # -- warm pool ---------------------------------------------------------
    async def start(self) -> None:
        for _ in range(max(0, self.config.warm_pool_size)):
            self._spawn_warm_vm()

    def _spawn_warm_vm(self) -> None:
        if self._closing or self._warm.full():
            return
        task = asyncio.create_task(self._warm_up())
        self._warm_tasks.add(task)
        task.add_done_callback(self._warm_tasks.discard)

    async def _warm_up(self) -> None:
        if self._closing or self._warm.full():
            return
        try:
            vm = await self._vm_factory()
        except Exception:
            logger.exception("warm VM boot failed")
            return
        if self._closing or self._warm.full():
            await vm.destroy()
            return
        await self._warm.put(vm)

    async def _take_vm(self) -> Any:
        if not self._warm.empty():
            return self._warm.get_nowait()
        return await self._vm_factory()

    # -- execution ---------------------------------------------------------
    async def execute(self, req: ExecRequest) -> ExecResponse:
        try:
            await asyncio.wait_for(
                self._semaphore.acquire(), timeout=self.config.saturation_wait_s
            )
        except asyncio.TimeoutError as exc:
            raise PoolSaturated("sandbox is busy; try again shortly") from exc
        vm: Any = None
        try:
            vm = await self._take_vm()
            self._spawn_warm_vm()
            return await vm.run(req)
        finally:
            if vm is not None:
                await vm.destroy()
            self._semaphore.release()

    async def health(self) -> dict:
        return {"status": "ok", "warm_vms": self._warm.qsize()}

    async def close(self) -> None:
        self._closing = True
        pending = list(self._warm_tasks)
        for task in pending:
            task.cancel()
        if pending:
            # A VM that was mid-boot still has to run its own destroy().
            await asyncio.gather(*pending, return_exceptions=True)
        while not self._warm.empty():
            vm = self._warm.get_nowait()
            await vm.destroy()
