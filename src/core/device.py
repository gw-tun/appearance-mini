"""Which device a model loads on, decided once and said out loud.

doc/PLAN-CPU-SEARCH.md. Search and indexing do not need the same hardware: a
query is one phrase through a text tower, an index is 8 frames of 448x448
through a vision tower. The first is affordable on a CPU and the second is not.

THIS IS FOR SEARCH ONLY. The capture pipeline decodes with NVDEC, keeps frames
as `uint8 cuda` throughout, and loads its detector with `map_location="cuda"`;
there is no CPU path down there and `src/main.py` keeps refusing to start
without a GPU. `auto` in this module means "CUDA if it works, CPU if not" --
in the pipeline the equivalent is "CUDA or refuse", and that is not softened.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

#: dtype per device. Not a free choice alongside `device`: `bfloat16` is a GPU
#: decision, and on a CPU many ops fall back or run slowly. Every measurement in
#: PLAN-CPU-SEARCH was float32, so a resolver that returned a device and left
#: the dtype alone would hand a CPU a precision chosen for other hardware.
_CPU_DTYPE = "float32"

MODES = ("auto", "cuda", "cpu")


class DeviceUnavailable(RuntimeError):
    """`device: cuda` was asked for and there is no usable GPU."""


def resolve(mode: str, gpu_dtype: str) -> tuple[str, str]:
    """`(device, dtype)` for a requested mode.

    Decided ONCE, at load, never per query. A process that changed device
    mid-run would make its own latency unexplainable -- 240 ms and 2500 ms with
    nothing to say which one just happened.

    `auto` FALLS BACK LOUDLY. A search that silently became ten times slower is
    the failure this project keeps removing: not a wrong answer, but one nobody
    can account for.
    """
    if mode not in MODES:
        raise ValueError(f"model.device must be one of {MODES}, got {mode!r}")

    if mode == "cpu":
        log.info("device: cpu (asked for), dtype %s", _CPU_DTYPE)
        return "cpu", _CPU_DTYPE

    why = _cuda_unavailable()
    if mode == "cuda":
        if why:
            # Refused rather than quietly demoted. Someone who wrote `cuda`
            # wants to know it did not happen.
            raise DeviceUnavailable(
                f"model.device is 'cuda' and no usable GPU was found: {why}")
        log.info("device: cuda (asked for), dtype %s", gpu_dtype)
        return "cuda", gpu_dtype

    if why:
        log.warning("device: falling back to CPU -- %s. Query embedding is "
                    "~240 ms on a CPU against a few ms on a GPU, and the "
                    "appearance axis is ~2.5 s. Set model.device explicitly to "
                    "make this a decision.", why)
        return "cpu", _CPU_DTYPE

    log.info("device: cuda (auto), dtype %s", gpu_dtype)
    return "cuda", gpu_dtype


def _cuda_unavailable() -> str | None:
    """Why CUDA cannot be used, or None if it can.

    `torch.cuda.is_available()` is necessary and not sufficient -- a GPU can be
    present and out of memory, or its driver broken -- so this also allocates.
    A device that cannot hold one tensor cannot hold a model, and finding that
    out here is cheaper than finding it out halfway through a load.
    """
    try:
        import torch
    except Exception as exc:                                # noqa: BLE001
        return f"torch did not import: {exc}"

    if not torch.cuda.is_available():
        return "torch.cuda.is_available() is False"
    try:
        torch.zeros(1, device="cuda")
    except Exception as exc:                                # noqa: BLE001
        return f"a GPU is visible but unusable: {type(exc).__name__}: {exc}"
    return None
