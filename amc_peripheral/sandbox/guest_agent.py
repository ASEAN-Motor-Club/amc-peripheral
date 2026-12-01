"""Guest-side executor for the Annie Firecracker sandbox.

Runs as PID 1 inside the microVM (via ``/sbin/init``) or as a plain module in
tests. It is **stdlib-only**, like ``protocol.py``: it is copied into the
minimal guest rootfs by ``nix/firecracker-image.nix``.

Lifecycle per request: create a scratch working directory, drop the supplied
input files into it, run the user's code as an unprivileged UID with rlimits,
collect capped stdout/stderr, scan ``out/`` for allowed artifacts, reply over
``virtio-vsock``, and exit. One request per VM — never more.
"""

from __future__ import annotations

import base64
import os
import resource
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

# ``protocol`` is imported as a sibling module both in the repo (``amc_peripheral
# .sandbox``) and in the guest rootfs (``/opt/sandbox``, flat on sys.path).
try:  # pragma: no cover - trivial import shim
    from .protocol import (
        ALLOWED_ARTIFACT_EXTS,
        MAX_ARTIFACT_BYTES,
        MAX_ARTIFACTS,
        MAX_OUTPUT_BYTES,
        VSOCK_PORT,
        Artifact,
        ExecRequest,
        ExecResponse,
        ProtocolError,
        artifact_extension,
        recv_frame,
        send_frame,
        truncate_text,
    )
except ImportError:  # pragma: no cover - guest rootfs layout
    from protocol import (  # type: ignore[no-redef]
        ALLOWED_ARTIFACT_EXTS,
        MAX_ARTIFACT_BYTES,
        MAX_ARTIFACTS,
        MAX_OUTPUT_BYTES,
        VSOCK_PORT,
        Artifact,
        ExecRequest,
        ExecResponse,
        ProtocolError,
        artifact_extension,
        recv_frame,
        send_frame,
        truncate_text,
    )

USER_UID = 65534  # nobody
USER_GID = 65534  # nogroup
WORKSPACE_SIZE_MB = 32
TMP_SIZE_MB = 16

# Address-space cap. The VM has 256 MiB of RAM and no swap, which bounds RSS on
# its own; RLIMIT_AS just needs to be generous enough for CPython plus numpy /
# matplotlib imports while still tripping a runaway allocation early.
RLIMIT_AS_BYTES = 768 * 1024 * 1024
RLIMIT_NPROC = 32
RLIMIT_FSIZE_BYTES = 8 * 1024 * 1024
RLIMIT_CPU_S = 15

SANDBOX_PATH = "/usr/bin:/bin:/usr/local/bin"
CONNECT_HANDSHAKE = b"CONNECT"


def _limits(drop_privs: bool):
    """Return a ``preexec_fn`` applying rlimits (and privilege drop if asked)."""

    def _apply() -> None:  # pragma: no cover - runs in the child
        resource.setrlimit(resource.RLIMIT_CPU, (RLIMIT_CPU_S, RLIMIT_CPU_S))
        resource.setrlimit(resource.RLIMIT_AS, (RLIMIT_AS_BYTES, RLIMIT_AS_BYTES))
        resource.setrlimit(resource.RLIMIT_NPROC, (RLIMIT_NPROC, RLIMIT_NPROC))
        resource.setrlimit(
            resource.RLIMIT_FSIZE, (RLIMIT_FSIZE_BYTES, RLIMIT_FSIZE_BYTES)
        )
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if drop_privs:
            os.setgroups([])
            os.setgid(USER_GID)
            os.setuid(USER_UID)

    return _apply


def _child_env(workdir: Path) -> dict[str, str]:
    return {
        "HOME": str(workdir),
        "PATH": SANDBOX_PATH,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1",
        "MPLCONFIGDIR": str(workdir / ".mpl"),
        "MPLBACKEND": "Agg",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TMPDIR": str(workdir / "tmp"),
    }


def _collect_artifacts(out_dir: Path) -> list[Artifact]:
    """Return allowed, size-capped artifacts from ``out_dir`` (sorted by name)."""
    if not out_dir.is_dir():
        return []
    artifacts: list[Artifact] = []
    candidates = sorted(
        (p for p in out_dir.rglob("*") if p.is_file()),
        key=lambda p: p.as_posix(),
    )
    for path in candidates:
        if len(artifacts) >= MAX_ARTIFACTS:
            break
        if artifact_extension(path.name) not in ALLOWED_ARTIFACT_EXTS:
            continue
        try:
            if not path.resolve().is_relative_to(out_dir.resolve()):
                continue
            if path.stat().st_size > MAX_ARTIFACT_BYTES:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        artifacts.append(
            Artifact(
                name=path.relative_to(out_dir).as_posix(),
                content_b64=base64.b64encode(data).decode("ascii"),
            )
        )
    return artifacts


def execute_request(
    req: ExecRequest,
    workdir: str | os.PathLike[str],
    *,
    drop_privs: bool = False,
    python_bin: str | None = None,
) -> ExecResponse:
    """Run one validated request in ``workdir`` and return its response.

    ``drop_privs`` is only usable when the caller is root (the guest PID 1);
    tests run unprivileged with it off.
    """
    req.validate()
    root = Path(workdir)
    out_dir = root / "out"
    for directory in (root, root / "tmp", out_dir, root / ".mpl"):
        directory.mkdir(parents=True, exist_ok=True)

    for name, content in req.files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    if req.language == "python":
        entry = root / "_main.py"
        entry.write_text(req.code, encoding="utf-8")
        interpreter = python_bin or sys.executable or "python3"
        argv = [interpreter, "-I", str(entry)]
    else:
        entry = root / "_main.sh"
        entry.write_text(req.code, encoding="utf-8")
        argv = ["/bin/sh", str(entry)]

    # PID 1 creates everything as root; hand it to the unprivileged UID before
    # the program starts or its writes to /workspace/out and TMPDIR fail EACCES.
    if drop_privs:
        _chown_tree(root)

    started = time.monotonic()
    timed_out = False
    exit_code = 0

    # Output goes to files, not pipes: a print loop then hits RLIMIT_FSIZE
    # (8 MiB) instead of growing unbounded buffers in the guest's 256 MiB RAM.
    stdout_path = root / ".stdout"
    stderr_path = root / ".stderr"
    with (
        open(stdout_path, "wb") as out_fh,
        open(stderr_path, "wb") as err_fh,
    ):
        proc = subprocess.Popen(
            argv,
            cwd=str(root),
            env=_child_env(root),
            stdin=subprocess.DEVNULL,
            stdout=out_fh,
            stderr=err_fh,
            preexec_fn=_limits(drop_privs),
            start_new_session=True,
        )
        try:
            proc.wait(timeout=req.timeout_s)
            exit_code = proc.returncode or 0
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
            proc.wait()
            exit_code = -signal.SIGKILL
    duration_ms = int((time.monotonic() - started) * 1000)

    stdout_text = _read_capped(stdout_path)
    stderr_text = _read_capped(stderr_path)

    return ExecResponse(
        exit_code=exit_code,
        stdout=stdout_text,
        stderr=stderr_text,
        timed_out=timed_out,
        duration_ms=duration_ms,
        artifacts=[] if timed_out else _collect_artifacts(out_dir),
    )


def _chown_tree(root: Path) -> None:
    """Give the unprivileged sandbox UID ownership of the run directory."""
    paths = [root]
    for child in root.rglob("*"):
        paths.append(child)
    for path in paths:
        try:
            os.chown(path, USER_UID, USER_GID)
        except OSError:  # pragma: no cover - defensive, e.g. exotic fs
            continue


def _read_capped(path: Path) -> str:
    """Read at most MAX_OUTPUT_BYTES from ``path``, adding a truncation marker."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            raw = fh.read(MAX_OUTPUT_BYTES + 1)
    except OSError:
        return ""
    text = raw.decode("utf-8", "replace")
    if size <= MAX_OUTPUT_BYTES and len(raw) <= MAX_OUTPUT_BYTES:
        return text
    return truncate_text(text, MAX_OUTPUT_BYTES)


def _serve_one(conn: socket.socket) -> None:
    payload = recv_frame(conn)
    req = ExecRequest.from_dict(payload)
    resp = execute_request(req, "/workspace", drop_privs=os.geteuid() == 0)
    send_frame(conn, resp.to_dict())


def _listen() -> socket.socket:
    """Bind the vsock listener (the guest kernel has no INET stack).

    ``AF_INET`` is only constructed lazily, and only for local smoke tests, so a
    ``CONFIG_INET=n`` guest never touches it.
    """
    try:
        vsock = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        if not os.environ.get("SANDBOX_GUEST_DEV_INET"):
            raise
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", VSOCK_PORT))
        listener.listen(1)
        return listener
    try:
        vsock.bind((socket.VMADDR_CID_ANY, VSOCK_PORT))  # type: ignore[attr-defined]
        vsock.listen(1)
    except OSError:
        vsock.close()
        raise
    return vsock


def main() -> int:  # pragma: no cover - exercised inside the microVM
    """Guest PID 1: mount pseudo-filesystems, serve exactly one request."""
    if os.geteuid() == 0:
        _mount_pseudo_fs()
    listener = _listen()
    conn, _ = listener.accept()
    try:
        _serve_one(conn)
    except ProtocolError as exc:
        sys.stderr.write(f"guest-agent: {exc}\n")
        return 1
    finally:
        conn.close()
        listener.close()
    return 0


def _mount_pseudo_fs() -> None:  # pragma: no cover - guest only
    import ctypes

    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    mounts = (
        ("proc", "/proc", "proc", None),
        ("sysfs", "/sys", "sysfs", None),
        ("devtmpfs", "/dev", "devtmpfs", None),
        ("tmpfs", "/tmp", "tmpfs", f"size={TMP_SIZE_MB}m"),
        ("tmpfs", "/workspace", "tmpfs", f"size={WORKSPACE_SIZE_MB}m"),
    )
    for source, target, fstype, options in mounts:
        os.makedirs(target, exist_ok=True)
        libc.mount(
            source.encode(),
            target.encode(),
            fstype.encode(),
            0,
            options.encode() if options else None,
        )
    # Scratch space must be writable by the unprivileged sandbox UID.
    os.chmod("/tmp", 0o1777)
    os.chmod("/workspace", 0o777)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
