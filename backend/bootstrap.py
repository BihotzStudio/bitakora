"""First-run setup, run by the desktop app once the Python environment exists.

    python bootstrap.py models                    -> downloads the voice and Whisper models
    python bootstrap.py settings '<json patch>'   -> saves the first settings (name, folder, models)

Progress goes to stdout as JSON lines: {"msg": "...", "pct": 0-100}.
"""
import json
import sys
import tarfile
import urllib.request
from pathlib import Path

SHERPA = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
SEG_URL = f"{SHERPA}/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
EMB_URL = f"{SHERPA}/speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx"


def say(msg, pct=None):
    print(json.dumps({"msg": msg, "pct": pct}, ensure_ascii=False), flush=True)


def _download(url, dest, label):
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=60) as r, open(tmp, "wb") as f:
        total, done, last = int(r.headers.get("Content-Length") or 0), 0, -1
        while chunk := r.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            pct = int(done * 100 / total) if total else None
            if pct != last:
                say(label, pct)
                last = pct
    tmp.replace(dest)


def models():
    import config
    import speakers
    dirs = config.APP_DIR / "models"
    dirs.mkdir(parents=True, exist_ok=True)
    if not speakers.SEG_MODEL.exists():
        archive = dirs / "seg.tar.bz2"
        _download(SEG_URL, archive, "Modelo para separar voces")
        with tarfile.open(archive) as t:
            t.extractall(dirs, filter="data")
        archive.unlink()
    if not speakers.EMB_MODEL.exists():
        _download(EMB_URL, speakers.EMB_MODEL, "Modelo de huellas de voz")
    import transcriber  # noqa: F401  (adds the CUDA DLL folders before faster_whisper loads)
    from faster_whisper import download_model
    s = config.get()
    for name in dict.fromkeys([s["whisper_model"], *([s["final_model"]] if s["final_pass"] else [])]):
        say(f"Modelo de transcripción Whisper {name} (puede tardar)")
        download_model(name)
    say("Modelos listos", 100)


def settings(patch):
    import config
    vault = Path(patch.get("vault_path") or config.get()["vault_path"])
    for sub in ("", ".obsidian"):
        (vault / sub).mkdir(parents=True, exist_ok=True)
    config.update({k: v for k, v in patch.items() if not k.startswith("_")})
    say("Ajustes guardados", 100)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "models":
        models()
    elif cmd == "settings":
        settings(json.loads(sys.argv[2]))
    else:
        sys.exit(__doc__)
