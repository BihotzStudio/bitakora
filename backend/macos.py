"""macOS counterparts of the Windows meeting signals in detector.py.

- apps_using_mic(): which processes are capturing audio input, from Core Audio's process objects (macOS 14+).
  macOS 13 only says whether the default microphone is in use, not by whom.
- window_titles(): titles of the app windows, from Quartz. macOS only gives other apps' titles with the
  "Grabación de pantalla" permission, which the system audio capture needs anyway; without it they are empty and
  meetings are still detected, only without their name.
"""
import ctypes
import os
import struct
from ctypes import POINTER, byref, c_char_p, c_int32, c_uint32, c_void_p, sizeof

_ca = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
_cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
_proc = ctypes.cdll.LoadLibrary("/usr/lib/libproc.dylib")


def _fourcc(s):
    return struct.unpack(">I", s.encode("ascii"))[0]


class _Address(ctypes.Structure):  # AudioObjectPropertyAddress
    _fields_ = [("selector", c_uint32), ("scope", c_uint32), ("element", c_uint32)]


_ca.AudioObjectGetPropertyDataSize.argtypes = [c_uint32, POINTER(_Address), c_uint32, c_void_p, POINTER(c_uint32)]
_ca.AudioObjectGetPropertyDataSize.restype = c_int32
_ca.AudioObjectGetPropertyData.argtypes = [c_uint32, POINTER(_Address), c_uint32, c_void_p, POINTER(c_uint32), c_void_p]
_ca.AudioObjectGetPropertyData.restype = c_int32
_cf.CFStringGetCString.argtypes = [c_void_p, c_char_p, ctypes.c_long, c_uint32]
_cf.CFStringGetCString.restype = ctypes.c_bool
_cf.CFRelease.argtypes = [c_void_p]
_proc.proc_pidpath.argtypes = [c_int32, c_char_p, c_uint32]
_proc.proc_pidpath.restype = c_int32

SYSTEM_OBJECT = 1  # kAudioObjectSystemObject
SCOPE_GLOBAL = _fourcc("glob")
UTF8 = 0x08000100  # kCFStringEncodingUTF8


def _addr(selector):
    return _Address(_fourcc(selector), SCOPE_GLOBAL, 0)  # element: kAudioObjectPropertyElementMain


def _get(obj, selector, ctype):
    val = ctype()
    size = c_uint32(sizeof(val))
    a = _addr(selector)
    if _ca.AudioObjectGetPropertyData(obj, byref(a), 0, None, byref(size), byref(val)):
        return None
    return val.value


def _get_ids(obj, selector):
    a = _addr(selector)
    size = c_uint32(0)
    if _ca.AudioObjectGetPropertyDataSize(obj, byref(a), 0, None, byref(size)) or not size.value:
        return []
    ids = (c_uint32 * (size.value // 4))()
    if _ca.AudioObjectGetPropertyData(obj, byref(a), 0, None, byref(size), ids):
        return []
    return list(ids[:size.value // 4])


def _get_string(obj, selector):
    ref = _get(obj, selector, c_void_p)  # a CFStringRef the caller owns
    if not ref:
        return ""
    try:
        buf = ctypes.create_string_buffer(1024)
        return buf.value.decode("utf-8", "replace") if _cf.CFStringGetCString(ref, buf, 1024, UTF8) else ""
    finally:
        _cf.CFRelease(ref)


def _pid_path(pid):
    buf = ctypes.create_string_buffer(4096)
    return buf.value.decode("utf-8", "replace") if pid and _proc.proc_pidpath(pid, buf, 4096) > 0 else ""


def apps_using_mic():
    """'<bundle id> <executable path>' of each process capturing audio input (this process excluded), e.g.
    'com.microsoft.teams2 /Applications/Microsoft Teams.app/Contents/MacOS/MSTeams'."""
    processes = _get_ids(SYSTEM_OBJECT, "prs#")  # kAudioHardwarePropertyProcessObjectList (macOS 14+)
    if not processes:
        device = _get(SYSTEM_OBJECT, "dIn ", c_uint32)  # kAudioHardwarePropertyDefaultInputDevice
        in_use = device and _get(device, "gone", c_uint32)  # kAudioDevicePropertyDeviceIsRunningSomewhere
        return ["(micrófono en uso)"] if in_use else []
    found = []
    own = {os.getpid()}
    for p in processes:
        if not _get(p, "piri", c_uint32):  # kAudioProcessPropertyIsRunningInput
            continue
        pid = _get(p, "ppid", c_int32)  # kAudioProcessPropertyPID
        if pid in own:
            continue
        bundle = _get_string(p, "pbid")  # kAudioProcessPropertyBundleID
        found.append(f"{bundle} {_pid_path(pid)}".strip())
    return found


def window_titles():
    """Titles of the normal app windows, also minimized or on another desktop (Space)."""
    try:
        import Quartz
    except ImportError:
        return []
    opts = Quartz.kCGWindowListOptionAll | Quartz.kCGWindowListExcludeDesktopElements
    info = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []
    titles = []
    for w in info:
        name = w.get(Quartz.kCGWindowName)
        if name and w.get(Quartz.kCGWindowLayer, 0) == 0:
            titles.append(str(name))
    return titles
