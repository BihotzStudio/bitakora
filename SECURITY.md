# Security

Bitakora handles private conversations, so it is built to keep them on your computer.

## How it is protected

- **Local only.** The backend listens on `127.0.0.1:8765` and audio, transcripts and notes never leave the machine. Network access: model downloads (first run), update checks (GitHub Releases), and your calendar if you connect it.
- **Authenticated local API.** Any web page open in a browser can send requests to `127.0.0.1`, so every API call and the WebSocket require a random token created on each launch by the desktop app (`X-Bitakora-Token` header or `token` query parameter). Requests whose `Host` is not `127.0.0.1:8765`/`localhost:8765` are rejected (DNS rebinding), and CORS only allows the app's own origins.
- **Untrusted text is sanitized.** Notes, chat answers and briefs are written by a local model from what was said in a meeting, so they are treated as untrusted: Markdown is rendered through DOMPurify, the packaged app's Content-Security-Policy forbids inline scripts, links only open `https`, `http`, `mailto` and `obsidian` URLs in the system browser, and the windows are sandboxed with context isolation.
- **Calendar.** Microsoft sign-in is a public client with one delegated permission (`Calendars.Read`); tokens are cached in `%APPDATA%\Bitakora`. An ICS address (e.g. Google's secret iCal address) is stored in the local settings and must use `https://`.
- **Teams.** Call detection reads the Teams window through Windows UI Automation (read-only). The optional consent message is the only action Bitakora takes in Teams, and it is off by default.

## What is not protected

- Other programs running as **your Windows user** can read Bitakora's data folder (`%APPDATA%\Bitakora`, including `api_token`) like any of your files. Use full-disk encryption (BitLocker) on laptops.
- The first-run setup downloads uv, Python packages, Ollama and the models over HTTPS from their official sources without pinning checksums.
- The installer is not code-signed yet, so Windows SmartScreen warns on first launch.

## Reporting a vulnerability

Please report it privately through GitHub's **Security → Report a vulnerability** on this repository rather than in a public issue.
