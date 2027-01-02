"""Optional CUDA for the local scorer. Never changes the system DLL search path."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
CUDA_RUNTIME = ROOT / ".runtime-cuda"
CUDA_LIBS = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Ollama/lib/ollama/cuda_v13"
DEVICE_HEADROOM_MIB = 640
_DLL_DIRS = []


def _memory() -> int:
    """Avoid paging a model into shared RAM on small Windows GPUs."""
    result = subprocess.run(
        [str(Path(os.environ["SystemRoot"]) / "System32/nvidia-smi.exe"),
         "--id=0", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
        capture_output=True, text=True, timeout=4, check=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return int(result.stdout.strip())


def _cuda_ready() -> bool:
    # Only the GPU used by this process. Leave an already-active context alone.
    driver = ctypes.WinDLL("nvcuda.dll")
    device = ctypes.c_int()
    if driver.cuInit(0) or driver.cuDeviceGet(ctypes.byref(device), 0):
        return False
    active, flags = ctypes.c_int(), ctypes.c_uint()
    if driver.cuDevicePrimaryCtxGetState(device,ctypes.byref(flags),ctypes.byref(active)) == 0 and not active.value:
        # CU_CTX_SCHED_BLOCKING_SYNC. A driver may decline this scheduling hint.
        driver.cuDevicePrimaryCtxSetFlags_v2(device, (flags.value & ~7) | 4)
    return True


def select_backend(weights: Path, cpu_only: bool) -> tuple[str, str]:
    """Return backend and fallback reason. Selection is fixed for this process."""
    if cpu_only:
        return "cpu", ""
    if sys.platform != "win32" or not (CUDA_RUNTIME/"llama_cpp/lib/ggml-cuda.dll").is_file():
        return "cpu", "no_cuda_runtime"
    try:
        runtime = CUDA_LIBS
        required = ("cublas64_13.dll", "cublasLt64_13.dll", "cudart64_13.dll")
        if not all((runtime / lib).is_file() for lib in required):
            return "cpu", "missing_cuda_libraries"
        if _memory() < (weights.stat().st_size + 1048575)//1048576 + DEVICE_HEADROOM_MIB:
            return "cpu", "low_vram"
        if not _cuda_ready():
            return "cpu", "driver_unavailable"
        # Keep both handles alive for lazy loading by the CUDA runtime.
        for folder in (runtime, CUDA_RUNTIME/"llama_cpp/lib"):
            _DLL_DIRS.append(os.add_dll_directory(str(folder)))
        # Preload only the CUDA redistributables from Ollama. Its own GGML
        # binaries are not ABI-compatible with the ones in this wheel.
        for name in required:
            _DLL_DIRS.append(ctypes.WinDLL(str(runtime/name)))
        _DLL_DIRS.append(ctypes.WinDLL(str(CUDA_RUNTIME/"llama_cpp/lib/ggml-cuda.dll")))
    except (OSError, ValueError, KeyError, AttributeError, subprocess.SubprocessError):
        return "cpu", "cuda_unavailable"
    sys.path.insert(0, str(CUDA_RUNTIME))
    return "cuda", ""
