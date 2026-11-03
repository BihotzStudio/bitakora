<p align="center"><img src="app/assets/icon.png" width="96" alt="Bitakora logo" /></p>

<h1 align="center">Bitakora</h1>

<p align="center"><b>Private, local meeting notes for Windows.</b><br/>
Transcription, AI notes and an Obsidian knowledge base, all running on your own computer.</p>

---

Bitakora listens to your calls (Teams, Google Meet or any app), transcribes them with Whisper and writes clean notes with a local LLM (Ollama) when the meeting ends. Notes, transcripts, people and topics are saved as Markdown in a folder you can open with [Obsidian](https://obsidian.md). Inspired by [Granola](https://granola.ai), but nothing leaves your machine: no cloud, no bot joining your calls, no account.

> The interface and the AI prompts are in **Spanish**, tuned for technical meetings in Spanish with English jargon. Other languages work for transcription; translations of the UI are welcome.

## Features

- **Detects calls** in Teams and Google Meet (in Chrome, Edge, Firefox…), with a floating start/stop button. In Teams it reads the participants and **stops by itself when you hang up**.
- **Local transcription** of your mic and the call audio (faster-whisper on the GPU, or CPU), plus a second, more accurate pass after the call.
- **Who said what:** voices are separated (sherpa-onnx) and remembered once you name them.
- **AI notes** that keep what you typed and add the rest, with **templates** (daily, 1:1, client, tech review…), **source links** from each point to the transcript moment, decisions, next steps and a **follow-up email draft**. Personal topics and criticism of people are left out.
- **Briefs before a meeting** from what was said last time with the same people.
- **Chat with your meetings:** one meeting, all of them, a person, a topic or a hand-picked set, with citations and saved **recipes** (`/` prompts).
- **Live recall:** a heads-up when the meeting re-opens something already settled in a past meeting or in your docs.
- **Obsidian sync both ways:** meeting notes, transcripts, people, topics and a daily journal, linked together; edits you make in Obsidian come back to the app.
- **Calendar** for titles, attendees and reminders: Outlook / Microsoft 365 with *Conectar Outlook* (sign in, read-only access), and **Google Calendar** by pasting its secret iCal address (no sign-in). Both can be used at once.

## Install (2 clicks)

1. Download **`Bitakora Setup x.y.z.exe`** from [Releases](../../releases) and run it. It installs for your user only (no admin rights) and opens the app.
2. Click **Instalar y empezar** on the welcome screen. Your name, the notes folder (`Documents\Bitakora`), "start with Windows" and the AI models recommended for your computer are already filled in.

Bitakora then downloads and sets up everything else by itself: a private Python with [uv](https://github.com/astral-sh/uv), [Ollama](https://ollama.com) (if you don't have it) and **only the models chosen on the welcome screen**. It detects your GPU and preselects:

| Your computer | Notes model | Fast model | Whisper (live / final) |
|---|---|---|---|
| NVIDIA GPU, 11 GB+ VRAM | `qwen3:14b` | `qwen3:8b` | large-v3-turbo / large-v3 |
| NVIDIA GPU, 7–10 GB | `qwen3:8b` | `qwen3:4b` | large-v3-turbo / large-v3 |
| Smaller GPU | `qwen3:4b` | `qwen3:4b` | large-v3-turbo / large-v3-turbo |
| No NVIDIA GPU | `qwen3:4b` | `qwen3:4b` | small / medium (CPU) |

The welcome screen shows the total download before you start: about 7 GB with the light models, 23 GB with the best ones. If anything fails, **Reintentar** resumes where it stopped (log: `%APPDATA%\Bitakora\setup.log`).

**Changing models later:** pick another one in *Ajustes* and save. If it isn't on your computer it downloads in the background (a notice shows the progress), and anything that needs it waits until it is ready. The list of models is in `backend/models.json`.

## Requirements

| | Minimum | Recommended |
|---|---|---|
| System | Windows 10 (1903+) or 11, 64-bit | Windows 11 |
| GPU | None (runs on CPU) | NVIDIA with 12 GB+ VRAM (e.g. RTX 3060 12 GB, RTX 4070); 16 GB for the best models without waiting |
| Memory | 16 GB RAM | 32 GB RAM |
| CPU | 4 modern cores | 8 cores |
| Disk | 15 GB free | 35 GB free (models ~25 GB, plus ~250 MB of audio per meeting hour, kept 30 days) |
| Internet | Only for the first install, updates and the calendar | |

These figures come from the model sizes and from daily use on a 16 GB GPU; lighter machines have not been measured yet.

What changes with the hardware:

- **With an NVIDIA GPU (8 GB+):** live transcription with almost no delay and notes ready 1–3 minutes after a one-hour meeting.
- **Without a GPU:** it works, but the live transcript lags and is less accurate, and the notes take several minutes and are simpler (smaller model). Fine for occasional meetings, not for a full day of calls.
- **AMD/Intel GPUs** are not used for transcription yet (Ollama may still use them for the notes).

Also useful:

- **Headphones:** without them the mic re-records the speakers; Bitakora removes the echo, but transcripts are cleaner with headphones.
- **Microsoft Teams (new Teams desktop app)** for the full experience: participants' names and auto-stop on hang-up. Google Meet in the browser and other call apps are detected through the microphone.
- **[Obsidian](https://obsidian.md)** (optional) to browse the notes folder as a linked vault.

## Updates

Bitakora updates itself from this repository's [Releases](../../releases):

- It checks for a new version 30 seconds after starting and every 6 hours, and downloads it in the background.
- The update installs the next time you close the app. A notice also offers **Reiniciar y actualizar** right away; it refuses while a meeting is being recorded or its notes are being written.
- If the new version needs new Python packages, they are installed on the next start (a short "Actualizando Bitakora" window) before the app opens.
- Meetings, settings, notes and models are kept. Automatic downloads can be turned off in *Ajustes → Comportamiento*; then you update by running the new installer.

## Privacy

Audio, transcripts and notes never leave your computer. The network is used only to download the models on first run, to check for updates and, if you connect it, to read your calendar. The calendar sign-in uses Bitakora's Microsoft app registration with a single delegated permission, `Calendars.Read`; the token and the events are stored only on your computer. If your organization requires admin approval, an admin consents once, or you use an ICS link instead. Audio is kept for 30 days (configurable) so the final transcription pass and playback work, then deleted.

Recording a conversation may require the consent of the other participants where you live. Bitakora can post a notice in the Teams meeting chat when it starts transcribing (*Ajustes → Teams*).

## Run from source

Requirements: Windows, Node 20+. Python, Ollama and the models are installed by the app on first run, exactly like the installer does.

```powershell
git clone https://github.com/BihotzStudio/bitakora.git
cd bitakora/app
npm install
npm run dev      # hot reload
npm start        # build the UI and open the app
npm run dist     # build the installer into app/release
```

If `backend/.venv` exists, the app uses that Python instead of the one in `%LOCALAPPDATA%\Bitakora`.

## How it works

```
app/        Electron + React (Vite, TipTap): UI, tray, floating button, first-run setup
backend/    Python, FastAPI on 127.0.0.1:8765
  recorder.py, audio.py, transcriber.py   WASAPI mic + loopback capture, live faster-whisper
  finalpass.py, speakers.py               accurate second pass, voice separation and profiles
  detector.py, teams_call.py              call detection, Teams participants and hang-up (UI Automation)
  notes.py, chat.py, briefs.py, daily.py  prompts for notes, chat, briefs and the daily journal (Ollama)
  obsidian.py, sync.py, knowledge.py      Markdown vault, two-way sync, semantic index (bge-m3)
  calendar_source.py                      Outlook via Microsoft Graph or an ICS URL
docs/GUIA.md                              full user guide (Spanish)
```

App data (SQLite, settings, audio, voice models) lives in `%APPDATA%\Bitakora`; Python and its packages in `%LOCALAPPDATA%\Bitakora`.

## Contributing

Issues and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). Good first areas: UI translations, Zoom/Slack call detection, macOS support.

## License

[MIT](LICENSE)
