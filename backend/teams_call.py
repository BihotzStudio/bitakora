"""The Teams call as Teams shows it, read through Windows UI Automation (local, no permissions).

Watching the microphone is not enough for Teams: with the mic muted it releases the device, and calls went
undetected. A Teams meeting window has a "Salir" (hang-up) button while the call is on, and its video tiles
carry each participant's name ("Ana García López, El vídeo está activado, …").
"""
import ctypes
import re
import sys
import threading

if sys.platform == "win32":
    import ctypes.wintypes as wt

# Teams windows that are app sections ("Chat | General | Microsoft Teams"), not a meeting: not searched.
SECTIONS = {"chat", "calendario", "calendar", "actividad", "activity", "teams", "equipos", "llamadas", "calls",
            "onedrive", "aplicaciones", "apps", "comunidades", "communities", "copilot", "archivos", "files",
            "personas", "people", "microsoft teams", "notificación", "notification"}
SEARCH_DEPTH = 30
# Tile names: "<Nombre>, El vídeo está activado, …"; the user's own: "Vídeo de mí mismo, <Nombre>, …".
_TILE_RE = re.compile(r"^([^,]+), (?:el vídeo|el video|video|vídeo|silenciad|micrófono|tiene |levant|menú contextual|"
                      r"is |has |muted|camera|video is)", re.I)
_SELF_RE = re.compile(r"^(?:Vídeo de mí mismo|Your video|Video of myself), ([^,]+)", re.I)

# Video tiles are exposed as these controls; chat messages (list items, text) never count as a participant or
# speaker, even if they read "Ana, tiene que…" or "seguimos hablando".
_TILE_TYPES = ("MenuItemControl", "ImageControl")

_local = threading.local()


def _auto():
    """uiautomation, initialized for COM once per thread; None if it isn't installed."""
    if not hasattr(_local, "auto"):
        try:
            import uiautomation as auto
            _local.init = auto.UIAutomationInitializerInThread()
            _local.auto = auto
        except Exception:
            _local.auto = None
    return _local.auto


def _teams_windows():
    """[(hwnd, title)] of visible Teams windows. Win32 enumeration: listing the desktop through
    UI Automation took ~1 s, because every window gets asked."""
    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if cls.value == "TeamsWebView" and user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            found.append((hwnd, buf.value))
        return True

    user32.EnumWindows(cb, 0)
    return found


_last_call = {}  # hwnd -> title of the window where the last call was seen


def find_call():
    """{"title", "window"} for the Teams window with a call going on, or None. Windows only: on a Mac, Teams
    calls are detected by the microphone and the window title (detector.py)."""
    if sys.platform != "win32":
        return None
    auto = _auto()
    if not auto:
        return None
    for hwnd, title in _teams_windows():
        if title.split("|")[0].strip().lower() in SECTIONS:
            continue
        parts = [p.strip() for p in title.split("|") if p.strip() and "microsoft teams" not in p.lower()]
        name = parts[0] if parts else ""
        w = auto.ControlFromHandle(hwnd)
        if ctypes.windll.user32.IsIconic(hwnd) and hwnd in _last_call:
            # Minimized, Chromium may not expose its contents: still the call we saw in it.
            return {"title": name, "window": w}
        if w.ButtonControl(searchDepth=SEARCH_DEPTH, AutomationId="hangup-button").Exists(0, 0):
            _last_call.clear()
            _last_call[hwnd] = name
            return {"title": name, "window": w}
    _last_call.clear()
    return None


def participants(window):
    """(self_name, [other participants' names]) from the video tiles currently on screen."""
    me, others = None, []

    def walk(c, depth):
        nonlocal me
        if depth > SEARCH_DEPTH:
            return
        for ch in c.GetChildren():
            name = ch.Name
            if name and ch.ControlTypeName in _TILE_TYPES:
                m = _SELF_RE.match(name)
                if m:
                    me = m.group(1).strip()
                    continue
                m = _TILE_RE.match(name)
                if m:
                    others.append(m.group(1).strip())
                    continue
            walk(ch, depth + 1)

    try:
        walk(window, 0)
    except Exception:
        pass  # the window closed while reading
    return me, [n for n in dict.fromkeys(others) if n != me]


# Who is speaking: Teams marks the active speaker's tile for screen readers. The exact wording has not been
# checked against every Teams version, so any tile/element text that says so counts, and the first call of each
# session writes what it saw to teams_probe.txt to check it against.
_SPEAKING_RE = re.compile(r"\b(est[aá] hablando|hablando|is speaking|speaking)\b", re.I)


def speaking(window, probe=None):
    """Names Teams shows as speaking right now, read from the video tiles only. probe: a set that collects the
    tile texts seen (no chat or other window text, which could be private)."""
    out = []

    def walk(c, depth):
        if depth > SEARCH_DEPTH:
            return
        for ch in c.GetChildren():
            name = ch.Name or ""
            tile = name and ch.ControlTypeName in _TILE_TYPES and (_SELF_RE.match(name) or _TILE_RE.match(name))
            if tile:
                if probe is not None and len(probe) < 100:
                    probe.add(f"{ch.ControlTypeName}: {name[:200]}")
                if _SPEAKING_RE.search(name):
                    out.append(tile.group(1).strip())
                continue
            walk(ch, depth + 1)

    try:
        walk(window, 0)
    except Exception:
        pass  # the window closed while reading
    return list(dict.fromkeys(out))


def _foreground_is(window):
    import ctypes
    return ctypes.windll.user32.GetForegroundWindow() == window.NativeWindowHandle


def post_chat_message(window, text):
    """Writes text in the meeting chat and sends it. Opens the chat panel if needed. Returns True if sent.

    It fills the box through UI Automation when Teams allows it; typing is the fallback, and only while the Teams
    window is in front: keystrokes must never land in another app the user is writing in."""
    auto = _auto()
    text = re.sub(r"[{}\r\n]+", " ", text or "").strip()
    if not auto or not text:
        return False
    is_compose = lambda c, _depth: bool(re.search(r"mensaje|message", c.Name or "", re.I))  # noqa: E731
    box = window.EditControl(searchDepth=SEARCH_DEPTH, Compare=is_compose)
    if not box.Exists(0, 0):
        btn = window.ButtonControl(searchDepth=SEARCH_DEPTH, AutomationId="chat-button")
        if not btn.Exists(0, 0):
            return False
        btn.Click(simulateMove=False)
        box = window.EditControl(searchDepth=SEARCH_DEPTH, Compare=is_compose)
        if not box.Exists(3, 0.3):
            return False
    filled = False
    try:
        box.GetValuePattern().SetValue(text)
        filled = text in (box.GetValuePattern().Value or "")
    except Exception:
        pass
    if not filled:
        window.SetActive()
        box.SetFocus()
        if not _foreground_is(window):
            return False
        for word in re.findall(r"\S+\s*", text):  # word by word, checking Teams is still in front
            if not _foreground_is(window):
                return False
            auto.SendKeys(word, interval=0.005, waitTime=0)
    is_send = lambda c, _depth: (c.Name or "").strip().lower() in ("enviar", "send", "envia", "senden", "envoyer", "inviare")  # noqa: E731
    send = window.ButtonControl(searchDepth=SEARCH_DEPTH, Compare=is_send)
    if send.Exists(0, 0):
        send.Click(simulateMove=False)
        return True
    if _foreground_is(window) and box.HasKeyboardFocus:
        auto.SendKeys("{Enter}")
        return True
    return False
