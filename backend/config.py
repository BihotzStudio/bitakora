"""Persistent settings stored in %APPDATA%/Bitakora/settings.json (macOS: ~/Library/Application Support/Bitakora)."""
import json
import os
import sys
import threading
from pathlib import Path

import hardware

# The same folder the desktop app uses (Electron's appData): see app/electron/setup.cjs.
if sys.platform == "darwin":
    _ROAMING = Path.home() / "Library" / "Application Support"
else:
    _ROAMING = Path(os.environ.get("APPDATA", str(Path.home())))
# Installs from before the rename keep their data in "MeetingNotes".
APP_DIR = _ROAMING / "MeetingNotes" if (_ROAMING / "MeetingNotes" / "meetings.db").exists() else _ROAMING / "Bitakora"
APP_DIR.mkdir(parents=True, exist_ok=True)
SETTINGS_PATH = APP_DIR / "settings.json"
DB_PATH = APP_DIR / "meetings.db"
MSAL_CACHE_PATH = APP_DIR / "msal_cache.bin"
AUDIO_DIR = APP_DIR / "audio"  # <meeting_id>/<session_ms>_{me,them}.wav, kept for the final pass
EVAL_DIR = APP_DIR / "eval"  # hand-corrected reference excerpts for measuring transcription accuracy

DEFAULTS = {
    # Obsidian
    "vault_path": str(hardware.documents_dir() / "Bitakora"),  # a plain folder; open it in Obsidian as a vault
    "extra_index_paths": [],  # other vaults/folders indexed read-only for recall
    "vault_maintenance": True,  # tidy the vault daily: dated folders, merge duplicate people/topics, recurring pages
    "ignored_topics": [],  # names that never get a topic note (removed by the clean-up too)
    "ignored_people": [],  # names that never get a person note (rooms, teams, mis-heard words)
    "user_name": "Yo",
    "setup_done": False,  # the first-run setup (models, folder, name) has finished
    # Transcription
    "language": "es",
    "glossary": [],  # technical terms and names (edited by the user; also learned from transcript corrections)
    "corrections": {},  # {"mercear": "mergear"}: learned from the user's transcript corrections
    "whisper_model": "large-v3-turbo",
    "whisper_device": "cpu" if sys.platform == "darwin" else "cuda",  # faster-whisper has no Metal backend
    "final_pass": True,  # re-transcribe the saved audio with a better model when the meeting ends
    "final_model": "large-v3",
    "keep_audio_days": 30,
    "mic_device": None,
    "loopback_device": None,
    # Local LLM (Ollama)
    "ollama_url": "http://127.0.0.1:11434",
    "llm_model": "qwen3:14b",
    "fast_llm_model": "qwen3:8b",
    "embed_model": "bge-m3",
    "llm_ctx": 24576,
    # Calendar (Microsoft 365 via Graph, or a published ICS URL as fallback)
    "ms_client_id": "",
    "ms_tenant": "organizations",
    "ics_url": "",
    # Behaviour
    "auto_detect": True,
    "auto_start": False,  # start transcribing on its own when a Teams, Zoom or Meet call is detected
    "auto_stop": True,
    "floating_button": True,  # floating start/stop button while a call is going on
    "auto_stop_silence_s": 180,  # stop after this long with nobody speaking (only once someone has spoken)
    "auto_enhance": True,
    "recall_enabled": True,
    "suggestions_enabled": True,  # suggest something when the meeting gets stuck on a doubt or debate (rarely)
    "recall_interval_s": 45,
    "recall_threshold": 0.58,
    "stop_on_sleep": True,  # stop transcribing when the computer goes to sleep
    "auto_update": True,  # download new versions from GitHub Releases (read by the desktop app)
    # Notes
    "profile": "",  # who the user is and what they work on: steers the notes, briefs and chat
    "default_template": "general",  # id of a built-in template (notes.TEMPLATES) or a custom one
    "custom_templates": [],  # [{"id", "name", "prompt"}]
    "note_sources": True,  # each point of the notes links to the transcript moment it comes from
    "followup_email": True,  # draft a follow-up email after each meeting with notes
    "briefs": True,  # short brief before upcoming meetings, from previous meetings with the same people/topic
    # Chat
    "recipes": [
        {"name": "Mis tareas", "prompt": "¿Qué tareas me tocan a mí? Lista cada una con su reunión y fecha."},
        {"name": "Decisiones", "prompt": "Lista las decisiones tomadas, con la reunión y la fecha de cada una."},
        {"name": "Dudas abiertas", "prompt": "¿Qué preguntas o problemas quedaron sin resolver?"},
        {"name": "Resumen para el equipo", "prompt": "Escribe un resumen breve para compartir con el equipo: contexto, decisiones y próximos pasos."},
        {"name": "Riesgos", "prompt": "¿Qué riesgos, bloqueos o dependencias se mencionaron?"},
    ],
    # Teams
    "live_speaker_names": True,  # name voices with who Teams shows as speaking
    "consent_message": False,  # post a message in the Teams meeting chat when transcription starts
    "consent_text": "Hola, estoy tomando notas de esta reunión con transcripción automática (todo se procesa en mi ordenador).",
}

_lock = threading.Lock()


BACKUP_PATH = APP_DIR / "settings.json.bak"


def _load():
    """Settings from disk. A damaged file falls back to the last good copy, not to the defaults: losing the vault
    path would start writing notes into another folder."""
    data = {}
    for path in (SETTINGS_PATH, BACKUP_PATH):
        if not path.exists():
            continue
        try:
            data = json.loads(path.read_text("utf-8"))
            if isinstance(data, dict):
                break
        except Exception:
            print(f"config: {path.name} está dañado", flush=True)
        data = {}
    return {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS}}


_settings = _load()


def get():
    with _lock:
        return dict(_settings)


def update(patch: dict):
    with _lock:
        for k, v in patch.items():
            if k in DEFAULTS:
                _settings[k] = v
        # Written to a temporary file and swapped in: a crash mid-write can't leave a half-written file.
        tmp = SETTINGS_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(_settings, indent=2, ensure_ascii=False), "utf-8")
        if SETTINGS_PATH.exists():
            SETTINGS_PATH.replace(BACKUP_PATH)
        tmp.replace(SETTINGS_PATH)
        return dict(_settings)
