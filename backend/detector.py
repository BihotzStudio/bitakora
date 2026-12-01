"""Detects meetings by watching which apps hold the microphone plus window titles.

Windows: the privacy registry and Win32 window titles. macOS: Core Audio and Quartz (macos.py)."""
import ctypes
import re
import sys
import threading
import time
import traceback

if sys.platform == "win32":
    import ctypes.wintypes as wt
    import winreg

import config
import teams_call

MIC_KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
BROWSERS = ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "arc.exe", "vivaldi.exe")
# macOS: bundle ids of the browsers (their helper processes capture the mic: com.google.Chrome.helper, …).
MAC_BROWSERS = ("com.google.chrome", "com.microsoft.edgemac", "org.mozilla.firefox", "com.brave.browser",
                "company.thebrowser.browser", "com.operasoftware.opera", "com.vivaldi.vivaldi", "com.apple.safari",
                "com.apple.webkit")
MAC_BROWSER_APPS = ("google chrome", "microsoft edge", "firefox.app", "brave browser", "arc.app", "opera.app",
                    "vivaldi.app", "safari.app")  # by path, for a helper without a bundle id
SELF_MARKERS = ("python", "electron", "meeting-notes", "meetingnotes", "bitakora")
# Teams no longer shows the call for this long: the user hung up. A re-render hides it ~1 s, and sharing the
# screen (the meeting window minimizes and the compact view opens) hid it up to ~13 s: 3 s cut meetings in two.
TEAMS_GONE_S = 20
# Window titles Teams gives the call itself, not the meeting's name: never a sign of a different call.
GENERIC_CALL_TITLES = {"", "vista compacta de la reunión", "compact meeting view"}
TICK_S, TICK_RECORDING_S = 3, 1  # poll faster while recording, so hanging up stops it within seconds
PEOPLE_EVERY_S = 20  # how often the participants are read from the call window
SPEAKING_EVERY_S = 2  # how often the active speaker is read from the call window
SPEAKING_GIVE_UP_S = 300  # no speaking mark in this long: this Teams doesn't expose it
PROBE_PATH = config.APP_DIR / "teams_probe.txt"  # what Teams exposes, to check the speaking signal
# Calls that may start transcribing on their own. Not "Navegador": any web page using the mic would count.
AUTO_START_APPS = ("Microsoft Teams", "Microsoft Teams (web)", "Zoom", "Google Meet")


def _in_use(key):
    try:
        start, _ = winreg.QueryValueEx(key, "LastUsedTimeStart")
        stop, _ = winreg.QueryValueEx(key, "LastUsedTimeStop")
        return start > 0 and stop == 0
    except OSError:
        return False


def apps_using_mic():
    """Names of the apps currently capturing the microphone."""
    found = []
    for sub in ("", "\\NonPackaged"):
        try:
            root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, MIC_KEY + sub)
        except OSError:
            continue
        i = 0
        while True:
            try:
                name = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            if name == "NonPackaged":
                continue
            with winreg.OpenKey(root, name) as k:
                if _in_use(k):
                    found.append(name.replace("#", "\\"))
    return found


def _is_browser(app):
    low = app.lower()
    return (low.endswith(BROWSERS) or low.startswith(MAC_BROWSERS)
            or any(f"/{b}" in low for b in MAC_BROWSER_APPS))


def window_titles():
    user32 = ctypes.windll.user32
    titles = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                titles.append(buf.value)
        return True

    user32.EnumWindows(cb, 0)
    return titles


def classify():
    """Returns (app_label, window_title) for an active call, or (None, None)."""
    apps = [a for a in apps_using_mic() if not any(m in a.lower() for m in SELF_MARKERS)]
    if not apps:
        return None, None
    titles = [_strip_browser(t) for t in window_titles()]
    for a in apps:
        low = a.lower()
        if "teams" in low:
            return "Microsoft Teams", _teams_title(titles)
        if "zoom" in low:
            return "Zoom", ""
    if any(_is_browser(a) for a in apps):
        meet = _meet_title(titles)
        if meet is not None:
            return "Google Meet", meet
        if any("microsoft teams" in t.lower() for t in titles):
            return "Microsoft Teams (web)", _teams_title(titles)
        return "Navegador", ""
    return None, None


# Teams windows that are app sections, not a meeting ("Chat | General | Microsoft Teams").
TEAMS_SECTIONS = {"chat", "calendario", "calendar", "actividad", "activity", "teams", "equipos", "llamadas", "calls",
                  "onedrive", "aplicaciones", "apps", "comunidades", "communities", "copilot", "archivos", "files",
                  "personas", "people", "microsoft teams", "ventana anclada", "docked window", "notificación",
                  "notification"}
_BROWSER_SUFFIX = re.compile(r"\s+[-–—]\s+(Google Chrome|Microsoft​? Edge|Mozilla Firefox|Brave|Opera|Vivaldi|Arc)\b.*$")
_MEET_CODE = re.compile(r"^[a-z]{3}-[a-z]{4}-[a-z]{3}$")


def _strip_browser(t):
    return _BROWSER_SUFFIX.sub("", t).strip()


def _teams_title(titles):
    """Meeting name from a Teams window title like 'Sync Frontend & QA | Microsoft Teams'."""
    for t in titles:
        if "microsoft teams" not in t.lower():
            continue
        parts = [p.strip() for p in t.split("|") if p.strip() and "microsoft teams" not in p.lower()]
        if parts and parts[0].lower() not in TEAMS_SECTIONS and len(parts) == 1:
            return parts[0]
    return ""


def _meet_title(titles):
    """'' if a Meet tab is open but only shows the meeting code, None if there is no Meet tab."""
    for t in titles:
        m = re.match(r"^(google )?meet\s*[-–—]\s*(.+)$", t, re.I)
        if m:
            name = m.group(2).strip()
            return "" if _MEET_CODE.match(name) else name
        if t.lower() in ("google meet", "meet"):
            return ""
    return None


if sys.platform == "darwin":
    from macos import apps_using_mic, window_titles  # noqa: E402,F811


class Detector:
    """Polls every few seconds; emits meeting_detected / meeting_ended / event_starting."""

    def __init__(self, calendar, recorder, emit, on_auto_stop, on_title, on_participants, on_speaking=None,
                 on_auto_start=None):
        self.calendar = calendar
        self.recorder = recorder
        self.emit = emit
        self.on_auto_stop = on_auto_stop
        self.on_auto_start = on_auto_start  # (app, title, event) -> True if it started transcribing
        self.on_title = on_title  # (meeting_id, window title) while recording
        self.on_participants = on_participants  # (meeting_id, [names], own name) from the Teams call
        self.on_speaking = on_speaking  # (meeting_id, ts, [names]) who Teams shows as speaking
        self._speaking_for = None  # meeting id the active-speaker sampler is running for (or gave up on)
        self._consent_sent = set()  # meetings whose chat already got the notice (once, even if resumed)
        self.active_app = None
        self.dismissed_until = 0
        self.rec = None  # end-of-meeting signals for the current recording
        self._last_state = None
        self.notified_events = set()
        self.call = None  # {app, title, event} while a call is going on, for the floating button
        threading.Thread(target=self._loop, daemon=True, name="detector").start()

    def dismiss(self, minutes=30):
        self.dismissed_until = time.time() + minutes * 60

    def _loop(self):
        while True:
            try:
                self._tick()
            except Exception:
                traceback.print_exc()
            time.sleep(TICK_RECORDING_S if self.recorder.recording else TICK_S)

    def _log(self, msg):
        print(f"detector: {msg}", flush=True)

    def _tick(self):
        s = config.get()
        app, title = classify()
        # Teams with the mic muted releases the device: its meeting window says whether a call is on.
        try:
            teams = teams_call.find_call()
        except Exception:
            traceback.print_exc()
            teams = None
        if teams:
            app, title = "Microsoft Teams", teams["title"] or title
        now = time.time()
        if (app, title) != self._last_state:
            self._log(f"app={app!r} ventana={title!r}")
            self._last_state = (app, title)
        self.call = {"app": app, "title": title, "event": self.calendar.current_event()} if app else None

        if self.recorder.recording:
            self._watch_recording(s, app, title, teams, now)
            return
        self.rec = None

        if not s["auto_detect"]:
            return
        # Calendar heads-up one minute before an event starts.
        for ev in self.calendar.events():
            if 0 <= ev["start_ts"] - now <= 60 and ev["id"] not in self.notified_events:
                self.notified_events.add(ev["id"])
                self.emit("event_starting", {"event": ev})
        if app and app != self.active_app and now > self.dismissed_until:
            event = self.calendar.current_event()
            started = s["auto_start"] and app in AUTO_START_APPS and self.on_auto_start and \
                self.on_auto_start(app, title, event)
            if not started:
                self.emit("meeting_detected", {"app": app, "title": title, "event": event})
        self.active_app = app

    def _sample_speakers(self, mid, hwnd):
        """While this meeting records, samples who Teams shows as speaking (its own thread: a tree walk takes
        a moment and must not delay noticing the hang-up)."""
        auto = teams_call._auto()
        probe, probe_written, seen_signal, gave_up, t0 = set(), False, False, False, time.time()
        try:
            while self.recorder.meeting_id == mid and auto:
                window = auto.ControlFromHandle(hwnd)
                if not window:
                    break
                names = teams_call.speaking(window, None if probe_written else probe)
                if names:
                    self.on_speaking(mid, time.time(), names)
                    seen_signal = True
                if not probe_written and time.time() - t0 > 120:
                    PROBE_PATH.write_text("\n".join(sorted(probe)), "utf-8")
                    probe_written = True
                # Each read walks the whole call window: if this Teams never says who is speaking, stop trying.
                if not seen_signal and time.time() - t0 > SPEAKING_GIVE_UP_S:
                    self._log("Teams no indica quién habla en esta llamada: nombres por voz solo por huella")
                    gave_up = True
                    break
                time.sleep(SPEAKING_EVERY_S)
        except Exception:
            traceback.print_exc()
        finally:
            if not probe_written and probe:
                PROBE_PATH.write_text("\n".join(sorted(probe)), "utf-8")
            # Gave up: stays marked so the next tick doesn't start another sampler for this meeting.
            if self._speaking_for == mid and not gave_up:
                self._speaking_for = None

    def _post_consent(self, hwnd, text):
        auto = teams_call._auto()
        try:
            ok = auto and teams_call.post_chat_message(auto.ControlFromHandle(hwnd), text)
            self._log(f"aviso en el chat de Teams: {'enviado' if ok else 'no se encontró el chat'}")
        except Exception:
            traceback.print_exc()

    def _watch_recording(self, s, app, title, teams, now):
        """Ends the recording when the call is over. Independent signals, any of them is enough: Teams no
        longer shows a call (its hang-up button is gone), the call app released the mic, the meeting window
        closed, or nobody has spoken for a while. In a Teams call only hanging up counts."""
        mid = self.recorder.meeting_id
        if self.rec is None or self.rec["mid"] != mid:
            self.rec = {"mid": mid, "app_seen": False, "app_gone": None, "win_seen": False, "win_gone": None,
                        "teams_seen": False, "teams_gone": None, "teams_title": None, "people_at": 0.0}
        r = self.rec
        if teams:
            # The call vanished and Teams now shows another one (hung up and joined the next meeting within
            # TEAMS_GONE_S): this recording is over, and the new call is detected as a meeting of its own.
            t = (teams["title"] or "").strip()
            specific = t.lower() not in GENERIC_CALL_TITLES
            if s["auto_stop"] and r["teams_gone"] and specific and r["teams_title"] and t != r["teams_title"]:
                self._end(mid, f"has pasado a otra llamada de Teams ({t})")
                self.active_app = None
                return
            if specific:
                r["teams_title"] = t
            r["teams_seen"], r["teams_gone"] = True, None
            hwnd = teams["window"].NativeWindowHandle
            if s["live_speaker_names"] and self.on_speaking and self._speaking_for != mid:
                self._speaking_for = mid
                threading.Thread(target=self._sample_speakers, args=(mid, hwnd), daemon=True,
                                 name="teams-speaking").start()
            if s["consent_message"] and mid not in self._consent_sent:
                self._consent_sent.add(mid)
                threading.Thread(target=self._post_consent, args=(hwnd, s["consent_text"]), daemon=True).start()
            if now - r["people_at"] > PEOPLE_EVERY_S:
                r["people_at"] = now
                me, others = teams_call.participants(teams["window"])
                if others:
                    self.on_participants(mid, others, me)
        elif r["teams_seen"]:
            r["teams_gone"] = r["teams_gone"] or now
        if app:
            r["app_seen"], r["app_gone"] = True, None
        elif r["app_seen"]:
            r["app_gone"] = r["app_gone"] or now
        if title:
            r["win_seen"], r["win_gone"] = True, None
            self.on_title(mid, title)
        elif r["win_seen"]:
            r["win_gone"] = r["win_gone"] or now

        if not s["auto_stop"]:
            return
        # Nothing heard at all (muted mic, silent call) counts from the start of the recording.
        silence = now - (self.recorder.last_speech or self.recorder.started_at or now)
        reason = None
        if r["teams_seen"]:
            # A Teams call ends when you hang up, nothing else: long silences happen, and muting releases the mic.
            if r["teams_gone"] and now - r["teams_gone"] > TEAMS_GONE_S:
                reason = "has salido de la llamada de Teams"
        elif r["app_gone"] and now - r["app_gone"] > 45:
            reason = "la llamada ha soltado el micrófono"
        elif r["win_gone"] and now - r["win_gone"] > 60:
            reason = "se ha cerrado la ventana de la reunión"
        elif silence > s["auto_stop_silence_s"]:
            reason = f"nadie ha hablado en {int(silence // 60)} minutos"
        if reason:
            self._end(mid, reason)

    def _end(self, mid, reason):
        self._log(f"fin de reunión {mid}: {reason}")
        self.rec = None
        self.emit("meeting_ended", {"meeting_id": mid, "reason": reason})
        self.on_auto_stop(mid)
