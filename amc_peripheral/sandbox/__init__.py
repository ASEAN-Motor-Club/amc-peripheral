"""Annie code-execution sandbox (Firecracker microVMs on ``asean-mt-server``).

Modules:

- ``protocol``    — stdlib wire protocol + validation, baked into the guest rootfs
- ``guest_agent`` — stdlib guest PID 1 / vsock executor, also baked into the rootfs
- ``vm``          — Firecracker process manager + pre-warmed VM pool
- ``server``      — authenticated aiohttp daemon exposing ``POST /exec``

``protocol`` and ``guest_agent`` must stay dependency-free: they are the only
files copied into the microVM.
"""

from __future__ import annotations

__all__ = ["protocol", "guest_agent"]
