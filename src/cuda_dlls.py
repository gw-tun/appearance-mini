"""Register the Windows CUDA 12 runtime before importing PyNvVideoCodec."""
import os
from pathlib import Path

_RUNTIME = "cudart64_12.dll"


def cuda12_bin(environ):
    """Find the runtime that the existing Windows decoder expects."""
    override = environ.get("APPEARANCE_MINI_CUDA12_BIN")
    if override:
        path = Path(override)
        if not (path / _RUNTIME).is_file():
            raise RuntimeError(f"{_RUNTIME} was not found in APPEARANCE_MINI_CUDA12_BIN.")
        return path

    paths = [
        Path(value) / "bin"
        for key, value in sorted(environ.items(), reverse=True)
        if key.startswith("CUDA_PATH_V12_") and value
    ]
    if environ.get("CUDA_PATH"):
        paths.append(Path(environ["CUDA_PATH"]) / "bin")
    root = Path(environ.get("ProgramFiles", r"C:\Program Files")) / "NVIDIA GPU Computing Toolkit" / "CUDA"
    paths.extend(path / "bin" for path in sorted(root.glob("v12.*"), reverse=True))
    for path in paths:
        if (path / _RUNTIME).is_file():
            return path
    raise RuntimeError(
        f"{_RUNTIME} was not found. Install the CUDA 12 runtime used by PyNvVideoCodec "
        "or set APPEARANCE_MINI_CUDA12_BIN to its bin directory."
    )


CUDA12_BIN = None
# Hold the handle for the lifetime of the process. Python uses the registered
# directories when loading dependent Windows extension-module DLLs.
_DLL_HANDLE = None
if os.name == "nt":
    CUDA12_BIN = str(cuda12_bin(os.environ))
    _DLL_HANDLE = os.add_dll_directory(CUDA12_BIN)
