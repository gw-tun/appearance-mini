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
