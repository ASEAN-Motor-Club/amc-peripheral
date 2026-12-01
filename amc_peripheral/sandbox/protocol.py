"""Shared wire protocol for the Annie code-execution sandbox.

This module is deliberately **stdlib-only** and dependency-free: the exact same
file is baked into the minimal Firecracker guest rootfs (see
``nix/firecracker-image.nix``) and imported by the host-side VM manager and HTTP
daemon. Importing anything from ``amc_peripheral`` here would break the guest.

Framing (host <-> guest, over ``AF_VSOCK`` inside the microVM):

    4-byte big-endian uint32 length  ||  UTF-8 JSON payload

Everything crossing that boundary is untrusted, so every field is validated on
both sides rather than trusting the peer.
"""

from __future__ import annotations

import json
import posixpath
import struct
from dataclasses import dataclass, field
from typing import Any

VSOCK_PORT = 5000

# --- request limits ---------------------------------------------------------
MAX_CODE_BYTES = 16_384
MAX_INPUT_BYTES = 256 * 1024
MAX_FILES = 16
MAX_NAME_LEN = 128
ALLOWED_LANGUAGES = frozenset({"python", "bash"})

# --- response limits --------------------------------------------------------
MAX_OUTPUT_BYTES = 8_192
MAX_ARTIFACTS = 2
MAX_ARTIFACT_BYTES = 2 * 1024 * 1024
ALLOWED_ARTIFACT_EXTS = frozenset({".png", ".jpg", ".jpeg", ".svg", ".csv", ".txt"})

# --- timeouts ---------------------------------------------------------------
DEFAULT_TIMEOUT_S = 10
MIN_TIMEOUT_S = 1
MAX_TIMEOUT_S = 15

# --- framing ----------------------------------------------------------------
MAX_FRAME_BYTES = 4 * 1024 * 1024

TRUNCATION_MARKER = "\n...[truncated]"


class ProtocolError(ValueError):
    """Raised when a payload violates the wire contract."""


class FrameTooLarge(ProtocolError):
    """Raised when a frame exceeds ``MAX_FRAME_BYTES`` (or the caller's cap)."""


# Sockets, in-memory fakes and asyncio streams all qualify; the framing helpers
# only require ``sendall``/``recv`` with socket semantics.
SocketLike = Any


def validate_relpath(name: str) -> str:
    """Validate a caller-supplied filename and return its normalized form.

    Callers may use subdirectories (``plots/a.png``) but never an absolute path,
    a ``..`` segment, or anything that would escape the per-run working
    directory once joined.
    """
    if not isinstance(name, str):
        raise ProtocolError("file name must be a string")
    raw = name.strip()
    if not raw:
        raise ProtocolError("file name must not be empty")
    if len(raw) > MAX_NAME_LEN:
        raise ProtocolError("file name too long")
    if "\x00" in raw or "\\" in raw:
        raise ProtocolError(f"invalid characters in file name: {name!r}")
    if raw.startswith("/"):
        raise ProtocolError(f"absolute paths are not allowed: {name!r}")
    norm = posixpath.normpath(raw)
    if norm in {".", ""} or norm.startswith("../") or norm == "..":
        raise ProtocolError(f"path traversal is not allowed: {name!r}")
    if any(part in {"", ".", ".."} for part in norm.split("/")):
        raise ProtocolError(f"invalid path segment in {name!r}")
    return norm


def artifact_extension(name: str) -> str:
    """Return the lowercased extension of ``name`` ("" when there is none)."""
    base = name.rsplit("/", 1)[-1]
    dot = base.rfind(".")
    return base[dot:].lower() if dot > 0 else ""


def truncate_text(text: str, limit: int = MAX_OUTPUT_BYTES) -> str:
    """Cap ``text`` at ``limit`` bytes (UTF-8) appending a truncation marker."""
    encoded = text.encode("utf-8", "replace")
    if len(encoded) <= limit:
        return text
    head = encoded[:limit].decode("utf-8", "ignore")
    return head + TRUNCATION_MARKER


@dataclass
class ExecRequest:
    """A single code-execution request (host -> guest)."""

    language: str = "python"
    code: str = ""
    timeout_s: float = DEFAULT_TIMEOUT_S
    files: dict[str, str] = field(default_factory=dict)

    def validate(self) -> "ExecRequest":
        """Validate in place and normalize, raising ``ProtocolError`` on abuse."""
        if not isinstance(self.language, str):
            raise ProtocolError("language must be a string")
        self.language = self.language.strip().lower()
        if self.language not in ALLOWED_LANGUAGES:
            raise ProtocolError(
                f"unsupported language {self.language!r}; "
                f"allowed: {sorted(ALLOWED_LANGUAGES)}"
            )
        if not isinstance(self.code, str):
            raise ProtocolError("code must be a string")
        if not self.code.strip():
            raise ProtocolError("code must not be empty")
        code_bytes = len(self.code.encode("utf-8", "replace"))
        if code_bytes > MAX_CODE_BYTES:
            raise ProtocolError(
                f"code is {code_bytes} bytes; limit is {MAX_CODE_BYTES}"
            )

        try:
            timeout = float(self.timeout_s)
        except (TypeError, ValueError) as exc:
            raise ProtocolError("timeout_s must be a number") from exc
        self.timeout_s = min(max(timeout, MIN_TIMEOUT_S), MAX_TIMEOUT_S)

        if not isinstance(self.files, dict):
            raise ProtocolError("files must be a mapping of name -> text")
        if len(self.files) > MAX_FILES:
            raise ProtocolError(f"too many input files (limit {MAX_FILES})")
        cleaned: dict[str, str] = {}
        total = 0
        for name, content in self.files.items():
            rel = validate_relpath(name)
            if not isinstance(content, str):
                raise ProtocolError(f"content of {name!r} must be text")
            total += len(content.encode("utf-8", "replace"))
            cleaned[rel] = content
        if total > MAX_INPUT_BYTES:
            raise ProtocolError(
                f"input files are {total} bytes; limit is {MAX_INPUT_BYTES}"
            )
        self.files = cleaned
        return self

    def to_dict(self) -> dict[str, Any]:
        return {
            "language": self.language,
            "code": self.code,
            "timeout_s": self.timeout_s,
            "files": dict(self.files),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ExecRequest":
        if not isinstance(payload, dict):
            raise ProtocolError("request payload must be an object")
        known = {"language", "code", "timeout_s", "files"}
        unknown = set(payload) - known
        if unknown:
            raise ProtocolError(f"unknown request fields: {sorted(unknown)}")
        return cls(
            language=payload.get("language", "python"),
            code=payload.get("code", ""),
            timeout_s=payload.get("timeout_s", DEFAULT_TIMEOUT_S),
            files=payload.get("files") or {},
        ).validate()


@dataclass
class Artifact:
    """A small file produced by the guest run, base64-encoded on the wire."""

    name: str
    content_b64: str

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "content_b64": self.content_b64}

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Artifact":
        if not isinstance(payload, dict):
            raise ProtocolError("artifact must be an object")
        name = validate_relpath(payload.get("name", ""))
        content_b64 = payload.get("content_b64", "")
        if not isinstance(content_b64, str):
            raise ProtocolError("artifact content_b64 must be a string")
        # 4/3 expansion, allow a little slack for padding.
        if len(content_b64) > (MAX_ARTIFACT_BYTES * 4 // 3) + 8:
            raise ProtocolError(f"artifact {name!r} exceeds {MAX_ARTIFACT_BYTES} bytes")
        return cls(name=name, content_b64=content_b64)


@dataclass
class ExecResponse:
    """The guest's answer to one ``ExecRequest``."""

    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    duration_ms: int = 0
    artifacts: list[Artifact] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "timed_out": self.timed_out,
            "duration_ms": self.duration_ms,
            "artifacts": [a.to_dict() for a in self.artifacts],
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ExecResponse":
        if not isinstance(payload, dict):
            raise ProtocolError("response payload must be an object")
        artifacts = payload.get("artifacts") or []
        if not isinstance(artifacts, list):
            raise ProtocolError("artifacts must be a list")
        if len(artifacts) > MAX_ARTIFACTS:
            raise ProtocolError(f"too many artifacts (limit {MAX_ARTIFACTS})")
        try:
            exit_code = int(payload.get("exit_code", 0))
            duration_ms = int(payload.get("duration_ms", 0))
        except (TypeError, ValueError) as exc:
            raise ProtocolError("exit_code/duration_ms must be integers") from exc
        return cls(
            exit_code=exit_code,
            stdout=truncate_text(str(payload.get("stdout", ""))),
            stderr=truncate_text(str(payload.get("stderr", ""))),
            timed_out=bool(payload.get("timed_out", False)),
            duration_ms=max(0, duration_ms),
            artifacts=[Artifact.from_dict(a) for a in artifacts],
        )


def encode_frame(obj: dict[str, Any]) -> bytes:
    """Serialize ``obj`` into a length-prefixed frame."""
    data = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(data) > MAX_FRAME_BYTES:
        raise FrameTooLarge(f"frame is {len(data)} bytes; limit is {MAX_FRAME_BYTES}")
    return struct.pack("!I", len(data)) + data


def send_frame(sock: SocketLike, obj: dict[str, Any]) -> None:
    sock.sendall(encode_frame(obj))


def _recv_exact(sock: SocketLike, n: int) -> bytes:
    chunks: list[bytes] = []
    remaining = n
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ProtocolError(
                f"peer closed the connection with {remaining} of {n} bytes pending"
            )
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def decode_frame_body(body: bytes, max_bytes: int = MAX_FRAME_BYTES) -> dict[str, Any]:
    """Decode a length-stripped frame body into a JSON object."""
    if len(body) > max_bytes:
        raise FrameTooLarge(f"frame is {len(body)} bytes; limit is {max_bytes}")
    if not body:
        raise ProtocolError("empty frame")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"malformed frame: {exc}") from exc
    if not isinstance(payload, dict):
        raise ProtocolError("frame payload must be a JSON object")
    return payload


def recv_frame(sock: SocketLike, max_bytes: int = MAX_FRAME_BYTES) -> dict[str, Any]:
    """Read one framed JSON object, rejecting oversized or malformed payloads."""
    header = _recv_exact(sock, 4)
    (length,) = struct.unpack("!I", header)
    if length > max_bytes:
        raise FrameTooLarge(f"frame is {length} bytes; limit is {max_bytes}")
    return decode_frame_body(_recv_exact(sock, length), max_bytes)
