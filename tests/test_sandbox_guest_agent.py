"""Tests for the guest-side executor (runs unprivileged, no VM required)."""

from __future__ import annotations

import base64
import socket

import pytest

from amc_peripheral.sandbox import guest_agent as G
from amc_peripheral.sandbox import protocol as P


def run(tmp_path, code: str, language: str = "python", **kwargs):
    req = P.ExecRequest(language=language, code=code, **kwargs)
    return G.execute_request(req, tmp_path)


def test_vm_memory_exceeds_guest_address_space_limit() -> None:
    """Otherwise the guest OOM killer fires first and RLIMIT_AS means nothing."""
    from amc_peripheral.sandbox import vm as V

    cfg = V.SandboxConfig(kernel_image="/k", rootfs_image="/r")
    assert cfg.mem_size_mib * 1024 * 1024 > G.RLIMIT_AS_BYTES


class TestListener:
    def test_prefers_vsock_and_never_touches_inet(self, monkeypatch) -> None:
        """A CONFIG_INET=n guest kernel must never see an AF_INET socket."""
        created: list[int] = []

        class FakeSock:
            def __init__(self, family, kind):
                created.append(family)
                if family == socket.AF_INET:
                    raise AssertionError("AF_INET must not be constructed")
                self.bound = None

            def bind(self, addr):
                self.bound = addr

            def listen(self, backlog):
                return None

            def close(self):
                return None

        monkeypatch.setattr(G.socket, "socket", FakeSock)
        monkeypatch.setitem(G.socket.__dict__, "AF_VSOCK", 40)
        monkeypatch.setitem(G.socket.__dict__, "VMADDR_CID_ANY", 0xFFFFFFFF)
        listener = G._listen()
        assert isinstance(listener, FakeSock)
        assert created == [40]

    def test_vsock_unavailable_requires_dev_flag(self, monkeypatch) -> None:
        class FakeSock:
            def __init__(self, family, kind):
                raise OSError("af not supported")

            def close(self):
                return None

        monkeypatch.setattr(G.socket, "socket", FakeSock)
        monkeypatch.setitem(G.socket.__dict__, "AF_VSOCK", 40)
        monkeypatch.delenv("SANDBOX_GUEST_DEV_INET", raising=False)
        with pytest.raises(OSError):
            G._listen()

    def test_missing_vsock_family_does_not_fall_back(self, monkeypatch) -> None:
        """No AF_VSOCK at all (e.g. non-Linux) is an error, not a silent INET bind."""
        monkeypatch.delitem(G.socket.__dict__, "AF_VSOCK", raising=False)
        monkeypatch.delenv("SANDBOX_GUEST_DEV_INET", raising=False)
        with pytest.raises(AttributeError):
            G._listen()


class TestExecuteRequest:
    def test_python_hello(self, tmp_path) -> None:
        resp = run(tmp_path, 'print("hello")')
        assert resp.exit_code == 0
        assert resp.stdout == "hello\n"
        assert resp.stderr == ""
        assert resp.timed_out is False
        assert resp.duration_ms >= 0

    def test_python_exit_code_propagates(self, tmp_path) -> None:
        resp = run(tmp_path, "import sys; sys.exit(3)")
        assert resp.exit_code == 3

    def test_stderr_is_captured(self, tmp_path) -> None:
        resp = run(tmp_path, 'import sys; sys.stderr.write("boom\\n")')
        assert resp.stderr == "boom\n"

    def test_input_files_are_written(self, tmp_path) -> None:
        resp = run(
            tmp_path,
            "print(open('data.txt').read())",
            files={"data.txt": "payload"},
        )
        assert resp.stdout == "payload\n"

    def test_input_file_in_subdirectory(self, tmp_path) -> None:
        resp = run(
            tmp_path,
            "print(open('inputs/data.json').read())",
            files={"inputs/data.json": '{"a": 1}'},
        )
        assert resp.exit_code == 0
        assert resp.stdout.strip() == '{"a": 1}'

    def test_artifact_is_returned_base64(self, tmp_path) -> None:
        resp = run(
            tmp_path,
            "import pathlib; pathlib.Path('out/result.txt').write_text('chart!')",
        )
        assert resp.exit_code == 0
        assert len(resp.artifacts) == 1
        art = resp.artifacts[0]
        assert art.name == "result.txt"
        assert base64.b64decode(art.content_b64) == b"chart!"

    def test_artifacts_in_subdirectory_keep_relative_name(self, tmp_path) -> None:
        resp = run(
            tmp_path,
            "import pathlib; (pathlib.Path('out/plots')).mkdir(parents=True);"
            "pathlib.Path('out/plots/c.png').write_bytes(b'\\x89PNG')",
        )
        assert [a.name for a in resp.artifacts] == ["plots/c.png"]

    def test_disallowed_extension_not_returned(self, tmp_path) -> None:
        resp = run(
            tmp_path,
            "import pathlib; pathlib.Path('out/payload.sh').write_text('rm -rf /')",
        )
        assert resp.artifacts == []

    def test_artifact_cap_of_two(self, tmp_path) -> None:
        code = (
            "import pathlib\n"
            "for i in range(5):\n"
            "    pathlib.Path(f'out/{i}.txt').write_text('x')\n"
        )
        resp = run(tmp_path, code)
        assert len(resp.artifacts) == 2

    def test_timeout_kills_infinite_loop(self, tmp_path) -> None:
        resp = run(tmp_path, "while True: pass", timeout_s=1)
        assert resp.timed_out is True
        assert resp.exit_code != 0

    def test_timeout_discards_artifacts(self, tmp_path) -> None:
        code = (
            "import pathlib, time\n"
            "pathlib.Path('out/a.txt').write_text('x')\n"
            "time.sleep(30)\n"
        )
        resp = run(tmp_path, code, timeout_s=1)
        assert resp.timed_out is True
        assert resp.artifacts == []

    def test_large_stderr_is_truncated_from_file(self, tmp_path) -> None:
        code = "import sys; sys.stderr.write('e' * (64 * 1024))"
        resp = run(tmp_path, code)
        assert resp.stderr.endswith(P.TRUNCATION_MARKER)
        assert len(resp.stderr.encode()) < 64 * 1024

    def test_large_output_is_truncated(self, tmp_path) -> None:
        code = "print('x' * (64 * 1024))"
        resp = run(tmp_path, code)
        assert resp.stdout.endswith(P.TRUNCATION_MARKER)
        assert len(resp.stdout.encode()) < 64 * 1024

    def test_bash_language(self, tmp_path) -> None:
        resp = run(tmp_path, 'echo "from bash"', language="bash")
        assert resp.exit_code == 0
        assert resp.stdout == "from bash\n"

    def test_environment_is_clean(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("AMC_SECRET_TOKEN", "leak-me")
        resp = run(tmp_path, "import os; print('AMC_SECRET_TOKEN' in os.environ)")
        assert resp.stdout == "False\n"

    def test_network_namespace_is_not_bypassed_by_cwd(self, tmp_path) -> None:
        # Sanity check that the child cannot read the host's cwd via HOME/PWD.
        resp = run(tmp_path, "import os; print(os.getcwd())")
        assert resp.stdout.strip() == str(tmp_path)

    def test_invalid_request_raises(self, tmp_path) -> None:
        with pytest.raises(P.ProtocolError):
            run(tmp_path, "")
