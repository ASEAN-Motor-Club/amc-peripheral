"""Tests for the sandbox wire protocol (host <-> guest framing + validation)."""

from __future__ import annotations

import json
import socket
import struct

import pytest

from amc_peripheral.sandbox import protocol as P


class FakeSock:
    """Minimal in-memory socket stand-in for framing tests."""

    def __init__(self, data: bytes = b"") -> None:
        self.buf = bytearray(data)
        self.sent = bytearray()
        self._closed = False

    def sendall(self, data: bytes) -> None:
        self.sent += data
        self.buf += data

    def recv(self, n: int) -> bytes:
        if not self.buf:
            return b""
        chunk = bytes(self.buf[:n])
        del self.buf[:n]
        return chunk


class TestFraming:
    def test_round_trip(self) -> None:
        sock = FakeSock()
        P.send_frame(sock, {"hello": "world", "n": 1})
        assert P.recv_frame(sock) == {"hello": "world", "n": 1}

    def test_frame_is_length_prefixed(self) -> None:
        payload = P.encode_frame({"a": 1})
        (length,) = struct.unpack("!I", payload[:4])
        assert length == len(payload) - 4
        assert json.loads(payload[4:]) == {"a": 1}

    def test_recv_rejects_oversized_declared_length(self) -> None:
        sock = FakeSock(struct.pack("!I", P.MAX_FRAME_BYTES + 1))
        with pytest.raises(P.FrameTooLarge):
            P.recv_frame(sock)

    def test_recv_rejects_oversized_with_explicit_cap(self) -> None:
        sock = FakeSock(P.encode_frame({"a": "x" * 512}))
        with pytest.raises(P.FrameTooLarge):
            P.recv_frame(sock, max_bytes=64)

    def test_send_rejects_oversized_payload(self) -> None:
        with pytest.raises(P.FrameTooLarge):
            P.encode_frame({"a": "x" * (P.MAX_FRAME_BYTES + 10)})

    def test_recv_rejects_truncated_frame(self) -> None:
        sock = FakeSock(struct.pack("!I", 100) + b"{}")
        with pytest.raises(P.ProtocolError, match="closed the connection"):
            P.recv_frame(sock)

    def test_recv_rejects_non_object_json(self) -> None:
        body = b"[1,2,3]"
        sock = FakeSock(struct.pack("!I", len(body)) + body)
        with pytest.raises(P.ProtocolError, match="JSON object"):
            P.recv_frame(sock)

    def test_recv_rejects_invalid_json(self) -> None:
        body = b"{not json"
        sock = FakeSock(struct.pack("!I", len(body)) + body)
        with pytest.raises(P.ProtocolError, match="malformed frame"):
            P.recv_frame(sock)

    def test_recv_over_real_socket_pair(self) -> None:
        left, right = socket.socketpair()
        try:
            P.send_frame(right, {"language": "python", "code": "print(1)"})
            assert P.recv_frame(left)["code"] == "print(1)"
        finally:
            left.close()
            right.close()


class TestValidateRelpath:
    @pytest.mark.parametrize("name", ["a.txt", "plots/chart.png", "data/x.csv"])
    def test_accepts_relative_paths(self, name: str) -> None:
        assert P.validate_relpath(name) == name

    @pytest.mark.parametrize(
        "name",
        [
            "../foo",
            "../../etc/passwd",
            "/etc/passwd",
            "a/../../b",
            "",
            "   ",
            "a\\b.txt",
            "bad\x00name",
        ],
    )
    def test_rejects_traversal_and_absolute(self, name: str) -> None:
        with pytest.raises(P.ProtocolError):
            P.validate_relpath(name)

    def test_rejects_overlong_name(self) -> None:
        with pytest.raises(P.ProtocolError, match="too long"):
            P.validate_relpath("a" * (P.MAX_NAME_LEN + 1))


class TestExecRequest:
    def test_valid_request_round_trips(self) -> None:
        req = P.ExecRequest(
            language="python", code="print(2 + 2)", timeout_s=5, files={"a.txt": "hi"}
        ).validate()
        assert P.ExecRequest.from_dict(req.to_dict()) == req

    def test_defaults(self) -> None:
        req = P.ExecRequest(code="print(1)").validate()
        assert req.language == "python"
        assert req.timeout_s == P.DEFAULT_TIMEOUT_S

    def test_rejects_empty_code(self) -> None:
        with pytest.raises(P.ProtocolError, match="must not be empty"):
            P.ExecRequest(code="   \n").validate()

    def test_rejects_oversized_code(self) -> None:
        with pytest.raises(P.ProtocolError, match="limit is"):
            P.ExecRequest(code="x" * (P.MAX_CODE_BYTES + 1)).validate()

    def test_accepts_code_at_limit(self) -> None:
        P.ExecRequest(code="x" * P.MAX_CODE_BYTES).validate()

    def test_rejects_unknown_language(self) -> None:
        with pytest.raises(P.ProtocolError, match="unsupported language"):
            P.ExecRequest(language="ruby", code="puts 1").validate()

    @pytest.mark.parametrize("language", ["python", "bash", " PYTHON "])
    def test_accepts_supported_languages(self, language: str) -> None:
        assert P.ExecRequest(language=language, code="true").validate().language in {
            "python",
            "bash",
        }

    @pytest.mark.parametrize(
        "given,expected",
        [(-5, P.MIN_TIMEOUT_S), (0, P.MIN_TIMEOUT_S), (2, 2), (99, P.MAX_TIMEOUT_S)],
    )
    def test_timeout_is_clamped(self, given: float, expected: float) -> None:
        assert (
            P.ExecRequest(code="true", timeout_s=given).validate().timeout_s == expected
        )

    def test_rejects_non_numeric_timeout(self) -> None:
        with pytest.raises(P.ProtocolError, match="must be a number"):
            P.ExecRequest(code="true", timeout_s="soon").validate()  # type: ignore[arg-type]

    def test_rejects_traversal_in_files(self) -> None:
        with pytest.raises(P.ProtocolError):
            P.ExecRequest(code="true", files={"../evil.py": "x"}).validate()

    def test_rejects_non_string_file_content(self) -> None:
        with pytest.raises(P.ProtocolError, match="must be text"):
            P.ExecRequest(code="true", files={"a.txt": b"bytes"}).validate()  # type: ignore[dict-item]

    def test_rejects_too_many_files(self) -> None:
        files = {f"f{i}.txt": "x" for i in range(P.MAX_FILES + 1)}
        with pytest.raises(P.ProtocolError, match="too many input files"):
            P.ExecRequest(code="true", files=files).validate()

    def test_rejects_oversized_input_files(self) -> None:
        with pytest.raises(P.ProtocolError, match="input files are"):
            P.ExecRequest(
                code="true", files={"a.txt": "x" * (P.MAX_INPUT_BYTES + 1)}
            ).validate()

    def test_from_dict_rejects_unknown_fields(self) -> None:
        with pytest.raises(P.ProtocolError, match="unknown request fields"):
            P.ExecRequest.from_dict({"code": "true", "sudo": True})

    def test_from_dict_rejects_non_dict(self) -> None:
        with pytest.raises(P.ProtocolError, match="must be an object"):
            P.ExecRequest.from_dict(["nope"])  # type: ignore[arg-type]


class TestExecResponse:
    def test_round_trip_with_artifact(self) -> None:
        resp = P.ExecResponse(
            exit_code=0,
            stdout="4\n",
            stderr="",
            timed_out=False,
            duration_ms=42,
            artifacts=[P.Artifact(name="chart.png", content_b64="aGk=")],
        )
        assert P.ExecResponse.from_dict(resp.to_dict()) == resp

    def test_output_is_truncated(self) -> None:
        resp = P.ExecResponse.from_dict({"stdout": "x" * (P.MAX_OUTPUT_BYTES * 4)})
        assert resp.stdout.endswith(P.TRUNCATION_MARKER)
        assert len(resp.stdout.encode()) <= P.MAX_OUTPUT_BYTES + len(
            P.TRUNCATION_MARKER
        )

    def test_rejects_too_many_artifacts(self) -> None:
        artifacts = [{"name": f"{i}.png", "content_b64": "aGk="} for i in range(3)]
        with pytest.raises(P.ProtocolError, match="too many artifacts"):
            P.ExecResponse.from_dict({"artifacts": artifacts})

    def test_rejects_oversized_artifact(self) -> None:
        blob = "A" * ((P.MAX_ARTIFACT_BYTES * 4 // 3) + 64)
        with pytest.raises(P.ProtocolError, match="exceeds"):
            P.ExecResponse.from_dict(
                {"artifacts": [{"name": "big.png", "content_b64": blob}]}
            )

    def test_rejects_traversal_artifact_name(self) -> None:
        with pytest.raises(P.ProtocolError):
            P.ExecResponse.from_dict(
                {"artifacts": [{"name": "../../etc/shadow", "content_b64": "aGk="}]}
            )


class TestHelpers:
    def test_truncate_text_passthrough(self) -> None:
        assert P.truncate_text("hello") == "hello"

    def test_artifact_extension(self) -> None:
        assert P.artifact_extension("a/b/Chart.PNG") == ".png"
        assert P.artifact_extension("noext") == ""
        assert P.artifact_extension(".hidden") == ""
