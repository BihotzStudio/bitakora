"""Local speech-to-text with faster-whisper (CUDA when available)."""
import gc
import os
import queue
import re
import site
import threading
import time
import traceback
from pathlib import Path

import config

# Whisper's classic hallucinations on silence/noise, mostly from Spanish subtitle datasets.
HALLUCINATIONS = [
    r"subt[ií]tulos (realizados )?por la comunidad de amara\.?org",
    r"gracias por ver( el v[ií]deo)?",
    r"suscr[ií]bete( al canal)?",
    r"\[?m[uú]sica\]?",
    r"thanks? for watching",
    r"amara\.org",
]
_HALLU_RE = re.compile(r"^\W*(" + "|".join(HALLUCINATIONS) + r")\W*$", re.I)


def _add_cuda_dll_dirs():
    """cuBLAS/cuDNN come from the nvidia-* pip wheels; make their DLLs loadable on Windows."""
    if os.name != "nt":
        return
    bases = site.getsitepackages() + [site.getusersitepackages()]
    for base in bases:
        nv = Path(base) / "nvidia"
        if not nv.is_dir():
            continue
        for sub in nv.iterdir():
            b = sub / "bin"
            if b.is_dir():
                os.add_dll_directory(str(b))
                os.environ["PATH"] = str(b) + os.pathsep + os.environ.get("PATH", "")


_add_cuda_dll_dirs()


class Transcriber:
    def __init__(self, on_text, on_status=lambda s: None):
        self.on_text = on_text
        self.on_status = on_status
        self.q = queue.Queue()
        self.model = None
        self.device = None
        self.loaded = None  # (model name, device setting) the loaded model was made for
        self.lock = threading.Lock()
        threading.Thread(target=self._run, daemon=True, name="transcriber").start()

    def load(self):
        """The model for the current settings: another model or device chosen in Ajustes is loaded instead."""
        with self.lock:
            s = config.get()
            wanted = (s["whisper_model"], s["whisper_device"])
            if self.model is not None and self.loaded == wanted:
                return self.model
            self.model = None
            gc.collect()
            from faster_whisper import WhisperModel
            self.on_status("loading")
            import models
            models.wait_ready(s["whisper_model"])  # just chosen in Ajustes and still downloading
            if s["whisper_device"] == "cuda":
                try:
                    self.model = WhisperModel(s["whisper_model"], device="cuda", compute_type="float16")
                    self.device = "cuda"
                except Exception:
                    traceback.print_exc()
            if self.model is None:
                self.model = WhisperModel(s["whisper_model"], device="cpu", compute_type="int8")
                self.device = "cpu"
            self.loaded = wanted
            self.on_status("ready")
            return self.model

    def unload(self):
        """Frees the GPU for the notes model. Never while a recording is transcribing: the meeting after this one
        may already have started (back-to-back calls)."""
        with self.lock:
            if self.q.unfinished_tasks:
                return
            self.model = None
            self.loaded = None
            gc.collect()

    def submit(self, job):
        """job: dict(meeting_id, source, start, end, audio, prompt)."""
        self.q.put(job)

    def pending(self):
        return self.q.unfinished_tasks

    def drain(self, timeout=120):
        deadline = time.time() + timeout
        while self.q.unfinished_tasks and time.time() < deadline:
            time.sleep(0.2)

    def _run(self):
        while True:
            job = self.q.get()
            try:
                model = self.load()  # a local reference: unload() can't pull it away mid-transcription
                s = config.get()
                lang = s["language"] or None
                segs, _ = model.transcribe(
                    job["audio"], language=lang if lang != "auto" else None, beam_size=5, vad_filter=True,
                    condition_on_previous_text=False, initial_prompt=job.get("prompt") or None,
                )
                parts = [seg.text.strip() for seg in segs if seg.no_speech_prob < 0.7 and seg.text.strip()]
                text = " ".join(p for p in parts if not _HALLU_RE.match(p)).strip()
                if text:
                    self.on_text(job, text)
            except Exception:
                traceback.print_exc()
            finally:
                self.q.task_done()
