"""macOS audio capture, with the same interface as the Windows code in audio.py.

- Microphone: Core Audio through sounddevice (PortAudio ships inside its wheel).
- System audio (what the others say): bitakora-audiotap, a small helper (app/native/mac/audiotap.swift) that
  captures everything the Mac plays, except Bitakora itself, with ScreenCaptureKit. It writes a 4-byte header with
  the sample rate (uint32, little endian) and then float32 mono samples to stdout. macOS asks once for the
  "Grabación de pantalla y audio del sistema" permission; without it only the microphone is transcribed.
"""
import os
import subprocess
import threading
import time
import traceback
from pathlib import Path

import numpy as np
import sounddevice as sd

from audio import Resampler

SYSTEM = "system"  # the one "loopback device" on a Mac: the whole system output
SYSTEM_NAME = "Todo el audio del Mac"
HELPER = "bitakora-audiotap"

_lock = threading.Lock()
_open_streams = 0  # re-initializing PortAudio closes every stream: never while recording


def helper_path():
    """The audio helper: set by the desktop app, next to the packaged backend, or built in the source tree."""
    here = Path(__file__).resolve().parent
    for p in (os.environ.get("BITAKORA_AUDIOTAP"), here.parent / "bin" / HELPER,
              here.parent / "app" / "native" / "mac" / "build" / HELPER):
        if p and Path(p).is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def pa(reset=False):
    """reset=True re-enumerates devices (PortAudio only sees a headset plugged in later after re-initializing),
    only when no stream is open."""
    with _lock:
        if reset and _open_streams == 0:
            try:
                sd._terminate()
                sd._initialize()
            except Exception:
                traceback.print_exc()


def _mics():
    return [{"index": i, "name": d["name"]} for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]


def list_devices(reset=True):
    pa(reset=reset)
    loops = [{"index": SYSTEM, "name": SYSTEM_NAME}] if helper_path() else []
    return {"mics": _mics(), "loopbacks": loops}


def default_devices():
    mic = None
    try:
        d = sd.query_devices(kind="input")
        mic = d.get("index")
        if mic is None:
            mic = next((m["index"] for m in _mics() if m["name"] == d["name"]), None)
    except Exception:
        pass  # no input device at all
    return mic, (SYSTEM if helper_path() else None)


def AudioSource(name, device, on_audio):  # noqa: N802  (a class on Windows: same call)
    return SystemAudioSource(name, on_audio) if device == SYSTEM else MicSource(name, device, on_audio)


class MicSource:
    """One input device, mono 16 kHz float32 blocks to on_audio(name, samples)."""

    def __init__(self, name, device_index, on_audio):
        global _open_streams
        self.name = name
        self.on_audio = on_audio
        self.last_cb = time.time()  # watchdog: a microphone delivers continuously, even in silence
        info = sd.query_devices(device_index)
        self.rate = int(info["default_samplerate"])
        self.resampler = Resampler(self.rate)
        with _lock:
            _open_streams += 1
        self.closed = False
        try:
            # The first channel only: averaging an interface's unused channels would lower the voice level.
            self.stream = sd.InputStream(device=device_index, channels=1, samplerate=self.rate, dtype="float32",
                                         blocksize=int(self.rate * 0.1), callback=self._cb)
        except Exception:
            self._release()
            raise

    def _release(self):
        global _open_streams
        with _lock:
            if not self.closed:
                self.closed = True
                _open_streams -= 1

    def _cb(self, indata, frames, time_info, status):
        self.last_cb = time.time()
        try:
            y = self.resampler(np.ascontiguousarray(indata[:, 0], dtype=np.float32))
            self.on_audio(self.name, y.astype(np.float32))
        except Exception:
            traceback.print_exc()

    def start(self):
        self.stream.start()

    def stop(self):
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:
            pass
        finally:
            self._release()


class SystemAudioSource:
    """Everything the Mac plays, from the bitakora-audiotap helper."""

    def __init__(self, name, on_audio):
        self.name = name
        self.on_audio = on_audio
        self.last_cb = time.time()
        self.exe = helper_path()
        if not self.exe:
            raise RuntimeError(f"Falta {HELPER}: no se puede capturar el audio del sistema")
        self.proc = None

    def start(self):
        # stdin stays open: the helper exits when it closes, so it never outlives the backend.
        self.proc = subprocess.Popen([self.exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        threading.Thread(target=self._read, args=(self.proc,), daemon=True, name="audiotap").start()
        threading.Thread(target=self._log, args=(self.proc,), daemon=True, name="audiotap-log").start()

    def _read(self, proc):
        try:
            head = proc.stdout.read(4)
            if len(head) < 4:
                return  # it could not start: _log prints why
            rate = int.from_bytes(head, "little")
            resample = Resampler(rate)
            block = int(rate * 0.1) * 4  # 100 ms of float32
            while True:
                data = proc.stdout.read(block)
                if not data:
                    break
                x = np.frombuffer(data[:len(data) // 4 * 4], dtype=np.float32)
                self.last_cb = time.time()
                self.on_audio(self.name, resample(x).astype(np.float32))
        except Exception:
            traceback.print_exc()

    def _log(self, proc):
        for line in proc.stderr:
            print(f"audiotap: {line.decode('utf-8', 'replace').rstrip()}", flush=True)
        code = proc.wait()
        if code not in (0, -15, None) and proc is self.proc:
            print(f"audiotap: terminó con código {code}; solo se transcribe el micrófono", flush=True)

    def stop(self):
        proc, self.proc = self.proc, None
        if not proc:
            return
        try:
            proc.stdin.close()
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
