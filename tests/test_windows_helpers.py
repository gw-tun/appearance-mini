"""Portable checks for the Windows launch helpers; GPU checks run on the server."""
import pytest

from src.cuda_dlls import cuda12_bin
from tools.run_browser_test import timestamp


def test_cuda_runtime_override_and_versioned_toolkit(tmp_path):
    runtime = tmp_path / "cuda" / "bin"
    runtime.mkdir(parents=True)
    (runtime / "cudart64_12.dll").touch()
    assert cuda12_bin({"APPEARANCE_MINI_CUDA12_BIN": str(runtime)}) == runtime
    assert cuda12_bin({"CUDA_PATH_V12_8": str(runtime.parent)}) == runtime
    with pytest.raises(RuntimeError, match="APPEARANCE_MINI_CUDA12_BIN"):
        cuda12_bin({"APPEARANCE_MINI_CUDA12_BIN": str(tmp_path / "unavailable")})


@pytest.mark.parametrize("value,seconds", [("10.5", 10.5), ("1:02.5", 62.5), ("1:02:03", 3723)])
def test_browser_timestamp_accepts_video_player_clock(value, seconds):
    assert timestamp(value) == pytest.approx(seconds)


@pytest.mark.parametrize("value", ["-1", "0", "1:60", "nan", "", "1:2:3:4"])
def test_browser_timestamp_rejects_invalid_input(value):
    with pytest.raises(ValueError):
        timestamp(value)


def test_completed_preflight_requires_success_marker(capsys):
    from tools.run_cuda import check_preflight_exit

    check_preflight_exit(0, True, windows=True)
    assert capsys.readouterr().err == ""
    with pytest.raises(RuntimeError, match="did not complete"):
        check_preflight_exit(0, False, windows=True)


@pytest.mark.parametrize("status", [0xC0000409, 0xC0000409 - 2**32])
def test_windows_teardown_after_success_warns_and_allows_launch(status, capsys):
    from tools.run_cuda import check_preflight_exit

    check_preflight_exit(status, True, windows=True)
    assert "0xC0000409" in capsys.readouterr().err
    with pytest.raises(RuntimeError, match="did not complete"):
        check_preflight_exit(status, False, windows=True)
    with pytest.raises(RuntimeError, match="did not complete"):
        check_preflight_exit(status, True, windows=False)


@pytest.mark.parametrize("status", [1, 0xC0000005, 0xC000013A, -9])
def test_other_preflight_failures_are_not_ignored(status):
    from tools.run_cuda import check_preflight_exit

    with pytest.raises(RuntimeError, match="did not complete"):
        check_preflight_exit(status, True, windows=True)


def test_launcher_observes_completion_message_and_streams_probe_output(monkeypatch, capsys):
    from tools import run_cuda

    class FakeProbe:
        stdout = ["GPU: NVIDIA GeForce RTX 4090\n", "NVDEC and TorchScript forward pass OK (48 decoded frames).\n",
                  "CUDA preflight passed.\n"]

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def wait(self):
            return 0

    def start_probe(command, **options):
        assert command[-4:] == ["-m", "tools.check_cuda", "--config", "config.yaml"]
        assert options["stderr"] == run_cuda.subprocess.STDOUT
        return FakeProbe()

    monkeypatch.setattr(run_cuda.subprocess, "Popen", start_probe)
    run_cuda.run_preflight("config.yaml", {})
    assert "48 decoded frames" in capsys.readouterr().out
