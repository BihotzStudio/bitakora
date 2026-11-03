"""This computer: NVIDIA memory, Documents folder and the Windows user's name."""
import ctypes
import shutil
import subprocess
from pathlib import Path


def nvidia_vram_gb():
    """VRAM of the biggest NVIDIA GPU in GB, or 0 without one (or without its driver)."""
    exe = shutil.which("nvidia-smi") or r"C:\Windows\System32\nvidia-smi.exe"
    try:
        out = subprocess.run([exe, "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10, creationflags=0x08000000).stdout
        return max((int(x) for x in out.split() if x.strip().isdigit()), default=0) / 1024
    except Exception:
        return 0


def documents_dir():
    """The user's Documents folder (may be redirected to OneDrive)."""
    buf = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
        return Path(buf.value)
    return Path.home() / "Documents"


def windows_display_name():
    """'Ana García' from the Windows account, or '' if Windows does not know it."""
    size = ctypes.c_ulong(0)
    secur = ctypes.windll.secur32
    secur.GetUserNameExW(3, None, ctypes.byref(size))  # 3 = NameDisplay
    if not size.value:
        return ""
    buf = ctypes.create_unicode_buffer(size.value)
    return buf.value if secur.GetUserNameExW(3, buf, ctypes.byref(size)) else ""


if __name__ == "__main__":
    import json
    print(json.dumps({"vram_gb": nvidia_vram_gb(), "documents": str(documents_dir()),
                      "name": windows_display_name()}, ensure_ascii=False))
