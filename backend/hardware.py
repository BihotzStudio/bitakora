"""This computer: GPU/unified memory, Documents folder and the user's full name (Windows and macOS)."""
import ctypes
import os
import shutil
import subprocess
import sys
from pathlib import Path

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"


def nvidia_vram_gb():
    """VRAM of the biggest NVIDIA GPU in GB, or 0 without one (or without its driver). Always 0 on a Mac."""
    if not IS_WIN:
        return 0
    exe = shutil.which("nvidia-smi") or r"C:\Windows\System32\nvidia-smi.exe"
    try:
        out = subprocess.run([exe, "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10, creationflags=0x08000000).stdout
        return max((int(x) for x in out.split() if x.strip().isdigit()), default=0) / 1024
    except Exception:
        return 0


def ram_gb():
    """Total memory in GB (0 if unknown)."""
    try:
        if IS_MAC:
            out = subprocess.run(["/usr/sbin/sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=5).stdout
            return int(out.strip()) / 1024 ** 3
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3
    except Exception:
        return 0


def apple_silicon():
    if not IS_MAC:
        return False
    try:
        out = subprocess.run(["/usr/sbin/sysctl", "-n", "hw.optional.arm64"], capture_output=True, text=True, timeout=5).stdout
        return out.strip() == "1"
    except Exception:
        return False


def llm_memory_gb():
    """Memory the local language models can use, comparable to NVIDIA VRAM: on Apple Silicon Ollama runs on the
    GPU with the unified memory, of which macOS lets the GPU take about two thirds."""
    if apple_silicon():
        return ram_gb() * 0.6
    return nvidia_vram_gb()


def documents_dir():
    """The user's Documents folder (may be redirected to OneDrive on Windows)."""
    if IS_WIN:
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    return Path.home() / "Documents"


def display_name():
    """'Ana García' from the user account, or '' if the system does not know it."""
    if IS_MAC:
        try:
            import pwd
            return (pwd.getpwuid(os.getuid()).pw_gecos or "").split(",")[0].strip()
        except Exception:
            return ""
    if not IS_WIN:
        return ""
    size = ctypes.c_ulong(0)
    secur = ctypes.windll.secur32
    secur.GetUserNameExW(3, None, ctypes.byref(size))  # 3 = NameDisplay
    if not size.value:
        return ""
    buf = ctypes.create_unicode_buffer(size.value)
    return buf.value if secur.GetUserNameExW(3, buf, ctypes.byref(size)) else ""


windows_display_name = display_name  # older name


if __name__ == "__main__":
    import json
    print(json.dumps({"vram_gb": nvidia_vram_gb(), "llm_memory_gb": llm_memory_gb(), "ram_gb": ram_gb(),
                      "documents": str(documents_dir()), "name": display_name()}, ensure_ascii=False))
