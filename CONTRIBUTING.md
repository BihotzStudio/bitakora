# Contributing to Bitakora

Thanks for helping! A few notes to get going.

## Setup

```powershell
cd app
npm install
npm run dev
```

The first run opens the welcome screen and installs Python, Ollama and the models (see the README). Backend logs go to `%APPDATA%\Bitakora\backend.log`; first-run logs to `%APPDATA%\Bitakora\setup.log`.

## Guidelines

- **Everything stays local.** No feature may send audio, transcripts or notes to an external service.
- **Match the surrounding code:** small modules, comments that explain *why*, Spanish for user-facing text (UI and prompts), English for code and comments.
- **Prompts** live in `backend/notes.py`, `chat.py`, `briefs.py`, `daily.py` and `daynotes.py`. If you change one, test it on a real transcript and keep the shared rules (`DISCRETION`, next steps format).
- **New settings** go in `backend/config.py` (`DEFAULTS`) and get a control in `app/src/components/Settings.jsx`.
- Never commit real meeting data, names from your meetings, or files from `%APPDATA%\Bitakora`.

## Releases

1. Bump `version` in `app/package.json` (e.g. `0.2.0`) and commit.
2. Push the tag `v0.2.0`. The GitHub Actions workflow builds `Bitakora Setup 0.2.0.exe` and uploads it, with `latest.yml` and the blockmap, to a **draft** release.
3. Write the release notes and **publish** the draft: from then on, installed apps download the update.

Keep the previous releases published: their blockmaps let the updater download only what changed. If a release changes `backend/requirements*.txt`, the app reinstalls the Python packages on the first start after updating. New Ollama models or settings are not migrated automatically: handle them in code (defaults in `backend/config.py`).
