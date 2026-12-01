"""Audio capture (microphone + system audio) and speech segmentation.

Windows: microphone and WASAPI loopback through PyAudioWPatch. macOS: see audio_mac.py (the same functions and
AudioSource, over Core Audio and ScreenCaptureKit)."""
import math
import sys
import threading
import time
import traceback
import wave
from collections import deque

import numpy as np
from scipy.signal import resample_poly

if sys.platform == "win32":
    import pyaudiowpatch as pyaudio

TARGET_SR = 16000
FRAME = 480  # 30 ms at 16 kHz
FRAME_S = FRAME / TARGET_SR

_pa = None
_pa_lock = threading.Lock()
_open_streams = 0  # terminating PyAudio closes every stream: never while recording


def pa(reset=False):
    """Shared PyAudio instance. reset=True re-enumerates devices (e.g. a headset was plugged in), but only when no
    stream is open: opening Ajustes during a meeting used to cut the recording."""
    global _pa
    with _pa_lock:
        if reset and _pa is not None and _open_streams == 0:
            _pa.terminate()
            _pa = None
        if _pa is None:
            _pa = pyaudio.PyAudio()
        return _pa


def resolve(kind, wanted):
    """kind: 'mics' | 'loopbacks'. wanted: device name (preferred), legacy index, or None for the system default.
    Indices change when Windows re-enumerates devices, so settings store names. Returns (index, name)."""
    devs = list_devices(reset=False)[kind]
    hit = None
    if isinstance(wanted, str) and wanted:
        hit = (next((d for d in devs if d["name"] == wanted), None)
               or next((d for d in devs if wanted.lower() in d["name"].lower() or d["name"].lower() in wanted.lower()), None))
    elif isinstance(wanted, int):
        hit = next((d for d in devs if d["index"] == wanted), None)
    if hit:
        return hit["index"], hit["name"]
    mic, loop = default_devices()
    idx = mic if kind == "mics" else loop
    return idx, next((d["name"] for d in devs if d["index"] == idx), None)


def list_devices(reset=True):
    p = pa(reset=reset)
    wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    mics, loops = [], []
    for i in range(p.get_device_count()):
        d = p.get_device_info_by_index(i)
        if d["hostApi"] != wasapi["index"] or d["maxInputChannels"] < 1:
            continue
        (loops if d.get("isLoopbackDevice") else mics).append({"index": i, "name": d["name"]})
    return {"mics": mics, "loopbacks": loops}


def default_devices():
    p = pa()
    wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    mic = wasapi.get("defaultInputDevice", -1)
    try:
        loop = p.get_default_wasapi_loopback()["index"]
    except Exception:
        loop = None
    return (mic if mic is not None and mic >= 0 else None), loop


class Resampler:
    """Any input rate -> TARGET_SR, block by block.

    Resampling each 100 ms block on its own leaves a click at every block edge: blocks are resampled with the
    previous samples as context and the output is delayed by `ctx` input samples (a few ms)."""

    def __init__(self, rate):
        g = math.gcd(TARGET_SR, rate)
        self.up, self.down = TARGET_SR // g, rate // g
        self.ctx = self.down * max(1, math.ceil(64 / self.down))
        self.tail = np.zeros(2 * self.ctx, dtype=np.float32)

    def __call__(self, x):
        if self.up == self.down:
            return x
        buf = np.concatenate([self.tail, x])
        self.tail = buf[-2 * self.ctx:]
        y = resample_poly(buf, self.up, self.down)
        a = self.ctx * self.up // self.down
        return y[a:a + len(x) * self.up // self.down]


class AudioSource:
    """Captures one device, downmixes to mono 16 kHz float32 and hands blocks to on_audio(name, samples)."""

    def __init__(self, name, device_index, on_audio):
        global _open_streams
        self.name = name
        self.on_audio = on_audio
        self.last_cb = time.time()  # watchdog: a microphone delivers continuously, even in silence
        p = pa()
        info = p.get_device_info_by_index(device_index)
        self.channels = max(1, int(info["maxInputChannels"]))
        self.rate = int(info["defaultSampleRate"])
        self.resampler = Resampler(self.rate)
        with _pa_lock:
            _open_streams += 1
        self.closed = False
        try:
            self.stream = p.open(format=pyaudio.paInt16, channels=self.channels, rate=self.rate, input=True,
                                 input_device_index=device_index, frames_per_buffer=int(self.rate * 0.1),
                                 stream_callback=self._cb, start=False)
        except Exception:
            self._release()
            raise

    def _release(self):
        global _open_streams
        with _pa_lock:
            if not self.closed:
                self.closed = True
                _open_streams -= 1

    def _cb(self, data, frames, time_info, status):
        self.last_cb = time.time()
        try:
            x = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
            if self.channels > 1:
                x = x.reshape(-1, self.channels).mean(axis=1)
            y = self.resampler(x)
            self.on_audio(self.name, y.astype(np.float32))
        except Exception:
            traceback.print_exc()
        return (None, pyaudio.paContinue)

    def start(self):
        self.stream.start_stream()

    def stop(self):
        try:
            self.stream.stop_stream()
            self.stream.close()
        except Exception:
            pass
        finally:
            self._release()


class TrackWriter:
    """Writes one track to a 16 kHz mono WAV aligned to wall-clock time.

    WASAPI loopback delivers nothing while the system is silent, so its gaps are filled with zeros; that keeps
    both tracks on the same timeline as the session start `t0`. A microphone delivers continuously, so its gaps
    are not filled: after a stall it sends the buffered audio late, and padding then shifted the whole track.
    """

    def __init__(self, path, t0, fill_gaps=True):
        self.fill_gaps = fill_gaps
        self.f = wave.open(str(path), "wb")
        self.f.setnchannels(1)
        self.f.setsampwidth(2)
        self.f.setframerate(TARGET_SR)
        self.t0 = t0
        self.pos = 0  # samples written
        self.lock = threading.Lock()

    def write(self, samples, t_end):
        with self.lock:
            if self.f is None:
                return
            start = int((t_end - self.t0) * TARGET_SR) - len(samples)
            gap = start - self.pos
            if self.fill_gaps and gap > TARGET_SR // 4:
                self.f.writeframes(np.zeros(gap, dtype=np.int16).tobytes())
                self.pos += gap
            self.f.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())
            self.pos += len(samples)

    def close(self):
        with self.lock:
            if self.f is not None:
                self.f.close()
                self.f = None


def read_wav(path, start_s=0.0, end_s=None):
    """Float32 samples of a 16 kHz mono WAV between start_s and end_s (seconds from the file start)."""
    with wave.open(str(path), "rb") as f:
        n = f.getnframes()
        a = max(0, int(start_s * TARGET_SR))
        b = n if end_s is None else min(n, int(end_s * TARGET_SR))
        if b <= a:
            return np.zeros(0, dtype=np.float32)
        f.setpos(a)
        return np.frombuffer(f.readframes(b - a), dtype=np.int16).astype(np.float32) / 32768.0


class Segmenter:
    """Energy-based utterance splitter: emits a chunk after a pause or when it gets too long."""

    def __init__(self, source, on_segment, min_speech=0.5, max_len=20.0, silence_end=0.7):
        self.source = source
        self.on_segment = on_segment
        self.min_speech, self.max_len, self.silence_end = min_speech, max_len, silence_end
        self.noise = 0.003
        self.rem = np.zeros(0, dtype=np.float32)
        self.pre = deque(maxlen=10)  # 300 ms pre-roll so word onsets aren't clipped
        self.level = 0.0
        self._reset()

    def _reset(self):
        self.buf = []
        self.in_speech = False
        self.silence = 0.0
        self.speech = 0.0
        self.start_time = None

    def feed(self, x):
        now = time.time()
        x = np.concatenate([self.rem, x])
        n = len(x) // FRAME * FRAME
        self.rem = x[n:]
        for i in range(0, n, FRAME):
            f = x[i:i + FRAME]
            rms = float(np.sqrt(np.mean(f * f))) + 1e-9
            self.level = 0.7 * self.level + 0.3 * rms
            # Track the noise floor: fall quickly, rise slowly.
            self.noise = 0.9 * self.noise + 0.1 * rms if rms < self.noise else 0.999 * self.noise + 0.001 * rms
            is_speech = rms > max(0.006, self.noise * 3)
            if self.in_speech:
                self.buf.append(f)
                if is_speech:
                    self.silence = 0.0
                    self.speech += FRAME_S
                else:
                    self.silence += FRAME_S
                if self.silence >= self.silence_end or len(self.buf) * FRAME_S >= self.max_len:
                    self._flush()
            elif is_speech:
                self.in_speech = True
                self.buf = list(self.pre) + [f]
                self.start_time = now - len(self.buf) * FRAME_S
                self.speech = FRAME_S
                self.pre.clear()
            else:
                self.pre.append(f)

    def _flush(self):
        if self.buf and self.speech >= self.min_speech:
            audio = np.concatenate(self.buf)
            self.on_segment(self.source, self.start_time, self.start_time + len(audio) / TARGET_SR, audio)
        self._reset()

    def flush(self):
        if self.in_speech:
            self._flush()


if sys.platform == "darwin":
    # Same interface on a Mac (defined last: audio_mac uses Resampler and TARGET_SR from above).
    from audio_mac import AudioSource, default_devices, list_devices, pa  # noqa: E402,F401,F811
