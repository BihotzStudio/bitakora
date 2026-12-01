"""Which AI models are installed, and downloading the ones the settings ask for.

Only the chosen models are downloaded: at first run (the setup screen picks them) and whenever a different one is
selected in Ajustes. Whatever needs a model that is still downloading waits for it (wait_ready).
"""
import json
import threading
import time
import traceback
from pathlib import Path

import httpx

import config
import hardware

CATALOG = json.loads((Path(__file__).parent / "models.json").read_text("utf-8"))
OLLAMA_KEYS = ("llm_model", "fast_llm_model", "embed_model")
WHISPER_KEYS = ("whisper_model", "final_model")

_lock = threading.Lock()
_jobs = {}  # model id -> {"kind", "pct", "state": downloading|done|error, "error"}
_emit = lambda kind, data: None  # noqa: E731  (set by the server: progress goes to the UI)


def set_emitter(fn):
    global _emit
    _emit = fn


def recommended():
    """The models that fit this computer (same rule as the first-run setup)."""
    vram = hardware.nvidia_vram_gb()
    llm_mem = hardware.llm_memory_gb()  # NVIDIA VRAM, or the unified memory share on Apple Silicon
    pick = lambda items: next(m["id"] for m in items if m.get("min_vram", 0) <= llm_mem)  # noqa: E731
    if hardware.IS_MAC:
        # Whisper runs on the CPU on a Mac: a light live model, a better one after the meeting if memory allows.
        whisper, final = "small", ("large-v3-turbo" if hardware.ram_gb() >= 16 else "medium")
    else:
        whisper = "large-v3-turbo" if vram >= 4 else "small"
        final = "large-v3" if vram >= 7 else ("large-v3-turbo" if vram >= 4 else "medium")
    return {"llm_model": pick(CATALOG["llm"]), "fast_llm_model": pick(CATALOG["fast_llm"]),
            "whisper_model": whisper, "final_model": final,
            "vram_gb": round(vram, 1), "mac": hardware.IS_MAC, "ram_gb": round(hardware.ram_gb())}


# ---------- what is installed ----------
def ollama_installed():
    try:
        r = httpx.get(f"{config.get()['ollama_url']}/api/tags", timeout=3)
        names = {m["name"] for m in r.json().get("models", [])}
        return names | {n.removesuffix(":latest") for n in names}
    except Exception:
        return None  # Ollama not running


def whisper_installed(name):
    try:
        from faster_whisper import download_model
        download_model(name, local_files_only=True)
        return True
    except Exception:
        return False


def status():
    s = config.get()
    ollama = ollama_installed()
    whisper = {m["id"]: whisper_installed(m["id"]) for m in CATALOG["whisper"]}
    for key in WHISPER_KEYS:  # a custom model typed in Ajustes
        whisper.setdefault(s[key], whisper_installed(s[key]))
    with _lock:
        jobs = {k: dict(v) for k, v in _jobs.items()}
    return {"catalog": CATALOG, "ollama_running": ollama is not None, "ollama": sorted(ollama or []),
            "whisper": whisper, "jobs": jobs, "recommended": recommended()}


# ---------- downloading ----------
def _report(model, **fields):
    with _lock:
        job = _jobs.setdefault(model, {})
        job.update(fields)
        data = {"model": model, **job}
    _emit("model_download", data)


def _pull_ollama(model):
    last = 0
    with httpx.stream("POST", f"{config.get()['ollama_url']}/api/pull", json={"model": model, "stream": True},
                      timeout=None) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line:
                continue
            ev = json.loads(line)
            if ev.get("error"):
                raise RuntimeError(ev["error"])
            if ev.get("total") and time.time() - last > 1:
                last = time.time()
                _report(model, pct=int(ev.get("completed", 0) * 100 / ev["total"]))


def _download_whisper(model):
    import transcriber  # noqa: F401  (CUDA DLL folders before faster_whisper loads)
    from faster_whisper import download_model
    download_model(model)


def _run(model, kind):
    try:
        if kind == "ollama":
            _pull_ollama(model)
        else:
            _download_whisper(model)
        _report(model, state="done", pct=100)
    except Exception as e:
        traceback.print_exc()
        _report(model, state="error", error=str(e))


def ensure(settings=None):
    """Starts downloading every configured model that is missing. Returns the models being downloaded."""
    s = settings or config.get()
    started = []
    ollama = ollama_installed()
    wanted = [(s[k], "ollama") for k in OLLAMA_KEYS if ollama is not None and s[k] not in ollama]
    wanted += [(s[k], "whisper") for k in WHISPER_KEYS
               if (k != "final_model" or s["final_pass"]) and not whisper_installed(s[k])]
    for model, kind in dict(wanted).items():
        with _lock:
            if _jobs.get(model, {}).get("state") == "downloading":
                continue
            _jobs[model] = {"kind": kind, "pct": 0, "state": "downloading"}
        _report(model)
        threading.Thread(target=_run, args=(model, kind), daemon=True, name=f"download-{model}").start()
        started.append(model)
    return started


def downloading(model):
    with _lock:
        return _jobs.get(model, {}).get("state") == "downloading"


def wait_ready(model, on_wait=None, timeout=6 * 3600):
    """Blocks while `model` is still downloading (the notes wait for a model chosen a minute ago)."""
    t0 = time.time()
    while downloading(model) and time.time() - t0 < timeout:
        if on_wait:
            with _lock:
                on_wait(_jobs[model].get("pct") or 0)
        time.sleep(2)
