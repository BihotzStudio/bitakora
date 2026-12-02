"""Local backend for the meeting-notes app: REST + WebSocket on 127.0.0.1:8765."""
import asyncio
import json
import os
import queue
import re
import secrets
import shutil
import threading
import time
import traceback
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta

import uvicorn
from fastapi import Body, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

import audio
import briefs
import chat
import config
import daily
import monthly
import daynotes
import finalpass
import glossary
import graph
import llm
import models
import speakers
import notes
import obsidian
import series
import vault_maintenance
from calendar_source import Calendar
from detector import Detector
from knowledge import Knowledge
from recorder import Recorder
from store import Store
from sync import Sync

@asynccontextmanager
async def lifespan(_app):
    # Only the running server writes it: a script that merely imports this module must not replace the token.
    token_file = config.APP_DIR / "api_token"
    token_file.write_text(API_TOKEN, "utf-8")
    if os.name != "nt":
        os.chmod(token_file, 0o600)  # macOS: readable only by this user (Windows: the profile folder already is)
    hub.loop = asyncio.get_running_loop()
    bg(reindex_forever)
    bg(finalpass.cleanup_old_audio)
    bg(resume_pending)
    bg(daily_worker)
    bg(monthly_watch)
    bg(sync.run_forever)
    bg(day_notes_worker)
    bg(briefs_worker)
    bg(maintenance_worker)
    bg(lambda: (time.sleep(20), models.ensure()))  # a configured model that is missing gets downloaded
    yield


def reindex_forever():
    """Picks up notes and docs added to the vault while the app is running (only changed files are embedded)."""
    while True:
        try:
            knowledge.reindex()
        except Exception:
            traceback.print_exc()
        time.sleep(600)


app = FastAPI(lifespan=lifespan)

# ---------- access control ----------
# The API holds every meeting and transcript, so only the Bitakora app may use it: any web page open in a browser
# can also send requests to 127.0.0.1. Every request needs the per-launch token the desktop app passes in
# BITAKORA_TOKEN (also written to api_token in the data folder, readable only by this Windows user, for scripts).
API_TOKEN = os.environ.get("BITAKORA_TOKEN") or secrets.token_urlsafe(32)  # written to api_token when serving
APP_ORIGINS = ["file://", "null", "http://localhost:5173"]  # the packaged UI (file://) and the Vite dev server
ALLOWED_HOSTS = {"127.0.0.1:8765", "localhost:8765"}  # anything else is DNS rebinding


def _authorized(headers, query):
    token = headers.get("x-bitakora-token") or query.get("token") or ""
    return (secrets.compare_digest(token.encode("utf-8"), API_TOKEN.encode("utf-8"))
            and headers.get("host", "") in ALLOWED_HOSTS)


@app.middleware("http")
async def require_token(request, call_next):
    if request.method != "OPTIONS" and not _authorized(request.headers, request.query_params):
        return JSONResponse({"detail": "No autorizado"}, status_code=401)
    return await call_next(request)


app.add_middleware(CORSMiddleware, allow_origins=APP_ORIGINS, allow_methods=["*"],
                   allow_headers=["Content-Type", "X-Bitakora-Token"])

_ID_RE = re.compile(r"^[0-9a-f]{12}$")


def _check_id(mid):
    """Meeting ids name folders on disk (audio): never let one walk out of them."""
    if not _ID_RE.match(mid or ""):
        raise HTTPException(400, "Id de reunión no válido")
    return mid


class Hub:
    """Broadcasts events from worker threads to every connected WebSocket."""

    def __init__(self):
        self.clients = set()
        self.loop = None

    async def _send(self, msg):
        for ws in list(self.clients):
            try:
                await ws.send_text(msg)
            except Exception:
                self.clients.discard(ws)

    def emit(self, kind, data):
        if self.loop:
            asyncio.run_coroutine_threadsafe(self._send(json.dumps({"type": kind, "data": data})), self.loop)


hub = Hub()
store = Store()
knowledge = Knowledge(store)
calendar = Calendar()
recorder = Recorder(store, knowledge, hub.emit)
enhancing = set()


def _reindex(kind, ref, path):
    try:
        knowledge.index_file(path)
    except Exception:
        traceback.print_exc()


sync = Sync(store, hub.emit, on_change=_reindex)


def is_generic_title(title):
    return not title or title == "Nueva reunión" or title.startswith("Reunión en ")


def write_note(meeting, transcript=None, force=False, pull=True, light=False):
    """(Re)writes the meeting's Obsidian note + transcript, renaming them if the title changed.
    Pending edits made in Obsidian are imported first so they end up in the rewritten note.
    A note the user deleted in Obsidian is only recreated when forced (regenerating the notes)."""
    mid = meeting["id"]
    with _note_lock(mid):
        return _write_note(mid, transcript, force, pull, light)


_note_locks = {}
_note_locks_guard = threading.Lock()


def _note_lock(mid):
    """Two quick changes (ticking two tasks) start two rewrites: they must not finish out of order."""
    with _note_locks_guard:
        return _note_locks.setdefault(mid, threading.Lock())


def _write_note(mid, transcript, force, pull, light=False):
    """light: the vault clean-up rewriting every note (no re-embedding now: changed files are reindexed in the
    background; the recurring-meeting pages are written once at the end)."""
    if pull:
        sync.pull_meeting(mid)
    meeting = store.get_meeting(mid)  # the latest version, not the caller's snapshot
    if not meeting:
        return None
    meta = dict(meeting.get("meta") or {})
    if meta.get("obsidian_deleted") and not force:
        return None
    meta.pop("obsidian_deleted", None)
    if transcript is None:
        transcript = notes.format_transcript(store.segments(mid), meeting["start_ts"],
                                             config.get()["user_name"] or "Yo")
    old = meeting.get("obsidian_path")
    ser = series.series_of(store, mid)
    path = notes.save_to_obsidian(meeting, meeting["enhanced_md"], meta, transcript, io=sync.io(),
                                  series={"name": ser["name"], "path": ser["path"]} if ser else None)
    store.update_meeting(mid, obsidian_path=path, meta=meta)
    if old and old != path:
        store.delete_chunks(old)
    if light:
        return path
    try:
        knowledge.index_file(path)
        if ser:  # the series page lists this meeting (with its new summary/path)
            sp = series.write_note(store, series.series_of(store, mid), io=sync.io())
            if sp:
                knowledge.index_file(sp)
    except Exception:
        traceback.print_exc()
    return path


def on_window_title(mid, title):
    """While recording, adopt the meeting window's name (e.g. Teams) if the meeting still has a placeholder title."""
    m = store.get_meeting(mid) if mid else None
    if m and is_generic_title(m["title"]) and title != m["title"]:
        store.update_meeting(mid, title=title)
        hub.emit("meeting_updated", {"meeting_id": mid, "title": title})


def on_participants(mid, names, me):
    """Participants read from the Teams call join the meeting's attendees (they reach the notes, the people
    notes in Obsidian and Whisper's spelling of names). The user's own name is left out."""
    m = store.get_meeting(mid) if mid else None
    if not m:
        return
    known = {a.lower() for a in m.get("attendees") or []}
    new = [n for n in names if n.lower() not in known and n != me]
    if new:
        attendees = [*(m.get("attendees") or []), *new]
        store.update_meeting(mid, attendees=attendees)
        if recorder.meeting_id == mid:
            recorder.attendees = attendees
        hub.emit("meeting_updated", {"meeting_id": mid, "attendees": attendees})


def run_enhance(mid):
    if mid in enhancing:
        return
    enhancing.add(mid)
    try:
        meeting = store.get_meeting(mid)
        segments = store.segments(mid)
        if not segments and not (meeting.get("notes_md") or "").strip():
            hub.emit("enhance", {"meeting_id": mid, "state": "error", "message": "No hay transcripción ni notas"})
            return
        status = lambda m: hub.emit("enhance", {"meeting_id": mid, "state": "running", "message": m})  # noqa: E731
        # Whisper + the big LLM don't fit in VRAM together: wait for the live meeting to end.
        while recorder.recording:
            status("En cola: se escribirán al terminar la reunión en curso")
            time.sleep(5)
        if not recorder.recording:  # a meeting may have started meanwhile: it needs the live model
            recorder.transcriber.unload()  # free VRAM for the bigger LLM
        llm_model = config.get()["llm_model"]
        models.wait_ready(llm_model, on_wait=lambda pct: status(f"Descargando el modelo {llm_model}… {pct}%"))
        status("Preparando…")
        if sync.pull_meeting(mid):  # e.g. a title changed in Obsidian
            meeting = store.get_meeting(mid)
        finalize_transcript(meeting, status)
        segments = store.segments(mid)
        fixes = notes.find_corrections(segments, status)
        if fixes:
            for seg in segments:
                fixed = notes.apply_corrections(seg["text"], fixes)
                if fixed != seg["text"]:
                    seg["text"] = fixed
                    store.update_segment_text(seg["id"], fixed)
            hub.emit("transcript_corrected", {"meeting_id": mid, "fixes": fixes})
        enhanced, meta, transcript = notes.enhance(
            meeting, segments, on_status=status,
            on_delta=lambda d: hub.emit("enhance_delta", {"meeting_id": mid, "delta": d}),
        )
        # Properties and tags the user added in Obsidian survive regenerating the notes, and so does what the
        # meeting was created with: the calendar series (groups a recurring meeting even if its title changes)
        # and the call it came from.
        current = store.get_meeting(mid)
        old_meta = current.get("meta") or {}
        meta.update({k: old_meta[k] for k in ("fm_extra", "tags", "template", "series_id", "from_call")
                     if k in old_meta})
        # The notes were edited in Obsidian (already imported): keep a copy of that version before replacing it.
        old_path = current.get("obsidian_path")
        if old_meta.get("obsidian_edited") and old_path and os.path.exists(old_path):
            sync.backup(old_path, open(old_path, encoding="utf-8").read())
        fields = {"enhanced_md": enhanced, "summary": meta.get("resumen", ""), "meta": meta}
        # The real meeting name (calendar / Teams window) wins; the generated title only replaces placeholders.
        if is_generic_title(meeting["title"]) and meta.get("titulo"):
            fields["title"] = meta["titulo"]
        meeting = store.update_meeting(mid, **fields)
        hub.emit("enhance", {"meeting_id": mid, "state": "running", "message": "Guardando en Obsidian…"})
        # Regenerating replaces the notes on purpose: no import first; an edited note is backed up by sync.write.
        write_note(meeting, transcript, force=True, pull=False)
        if config.get()["followup_email"]:
            status("Redactando el correo de seguimiento…")
            try:
                cur = store.get_meeting(mid)
                store.update_meeting(mid, meta={**(cur.get("meta") or {}), "followup": notes.followup_email(cur)})
            except Exception:
                traceback.print_exc()  # the email is a nice-to-have: the notes are already saved
        hub.emit("enhance", {"meeting_id": mid, "state": "done", "meeting": store.get_meeting(mid)})
        request_daily(meeting_day(meeting))  # the day's journal now includes this meeting
    except Exception as e:
        traceback.print_exc()
        hub.emit("enhance", {"meeting_id": mid, "state": "error", "message": str(e)})
    finally:
        enhancing.discard(mid)


transcribing = threading.Lock()  # one final pass at a time (GPU)


def finalize_transcript(meeting, status, force=False):
    """Second pass over the saved audio. Skipped if the final transcript already covers every recording session."""
    mid = meeting["id"]
    if not config.get()["final_pass"] or not finalpass.has_audio(mid):
        return False
    with transcribing:
        final = store.segments(mid, "final")
        last_session = finalpass.sessions(mid)[-1][0]
        if final and not force and max(s["start"] for s in final) >= last_session:
            return False
        if not recorder.recording:
            recorder.transcriber.unload()
        t = time.time()
        # Voices the user has named help Whisper spell those names right.
        segs, voices = finalpass.run({**meeting, "_names": [n for n, _ in store.voices()]}, status)
        problem = finalpass.looks_broken(segs, store.segments(mid, "live"))
        print(f"final pass {mid}: {len(segs)} turns in {time.time() - t:.0f}s" + (f" — DESCARTADA: {problem}" if problem else ""))
        if problem:
            # Keep the live transcript; drop any stale final one so notes use the live text.
            store.replace_final(mid, [])
            (config.AUDIO_DIR / mid / "final.skip").write_text(problem, "utf-8")  # don't retry on every start
            return False
        # Voices the user named in earlier meetings are recognized automatically (only the participants'
        # voices when Teams or the calendar says who was there).
        people = store.get_meeting(mid).get("attendees") or []
        names, learn = speakers.name_voices(voices, store.voices(), people)
        # Who Teams showed as speaking while each voice talked is direct evidence: it wins over voice profiles.
        from_teams = speakers.names_from_teams(segs, store.speaking(mid), config.get()["user_name"])
        if from_teams:
            profiles = [n for n, _ in store.voices()]
            for key, name in from_teams.items():
                # Keep the name already used for that person's voice profile ("Ana" for "Ana García").
                name = next((p for p in profiles if speakers.same_person(p, name)), name)
                names[key] = name
                emb = next((v["emb"] for v in voices if v["key"] == key), None)
                if emb is not None:
                    learn = [(n, e) for n, e in learn if n != name] + [(name, emb)]
        store.set_speakers(mid, [{**v, "name": names[v["key"]]} for v in voices])
        for name, emb in learn:
            store.learn_voice(name, emb)
        store.replace_final(mid, segs)
        hub.emit("transcript_corrected", {"meeting_id": mid, "final": True})
        return True


daily_queue = queue.Queue()
daily_pending = set()
daily_forced = set()


def request_daily(day_iso, force=False):
    """Queues (re)generation of a day's journal; one at a time, after recordings and notes (GPU).
    Automatic requests skip a journal the user edited in Obsidian; force (the "Regenerar" button) does not."""
    if force:
        daily_forced.add(day_iso)
    if day_iso not in daily_pending:
        daily_pending.add(day_iso)
        daily_queue.put(day_iso)
        hub.emit("daily", {"date": day_iso, "state": "queued"})


def request_monthly(month, force=False):
    """Queues (re)generation of a month's summary ('YYYY-MM') behind the journals already queued (same worker:
    one model job at a time, and the month's last journals are written first). Automatic requests skip a summary
    the user edited in Obsidian; force (the button) does not."""
    request_daily(month, force)


def daily_worker():
    while True:
        day_iso = daily_queue.get()
        try:
            while recorder.recording or enhancing or vault_maintenance.RUNNING.locked():
                time.sleep(10)
            if len(day_iso) == 7:  # 'YYYY-MM': a monthly summary
                run_monthly(day_iso)
                continue
            if day_iso not in daily_forced and sync.daily_edited(day_iso):
                print(f"diario {day_iso}: editado en Obsidian, no se regenera solo", flush=True)
                hub.emit("daily", {"date": day_iso, "state": "skipped"})
                continue
            daily_forced.discard(day_iso)
            hub.emit("daily", {"date": day_iso, "state": "running"})
            rec = daily.generate(store, date.fromisoformat(day_iso), io=sync.io())
            if rec and rec.get("obsidian_path"):
                knowledge.index_file(rec["obsidian_path"])
                daily.relink_nav(sync.retrack)  # the journals before and after now point to this one
            print(f"diario {day_iso}: {'generado' if rec else 'sin reuniones'}", flush=True)
            hub.emit("daily", {"date": day_iso, "state": "done"})
        except Exception as e:
            traceback.print_exc()
            hub.emit("daily", {"date": day_iso, "state": "error", "message": str(e)})
        finally:
            daily_pending.discard(day_iso)


def run_monthly(month):
    try:
        if month not in daily_forced and sync.file_edited("monthly", month):
            print(f"resumen {month}: editado en Obsidian, no se regenera solo", flush=True)
            hub.emit("monthly", {"month": month, "state": "skipped"})
            return
        daily_forced.discard(month)
        hub.emit("monthly", {"month": month, "state": "running"})
        rec = monthly.generate(store, month, io=sync.io())
        if rec and rec.get("obsidian_path"):
            knowledge.index_file(rec["obsidian_path"])
        print(f"resumen {month}: {'generado' if rec else 'sin diarios'}", flush=True)
        hub.emit("monthly", {"month": month, "state": "done"})
    except Exception as e:
        traceback.print_exc()
        hub.emit("monthly", {"month": month, "state": "error", "message": str(e)})


def monthly_watch():
    """Once a month is over, its summary is written by itself (checked hourly, so a month change while the app
    is open counts too). Only the month just finished: older months are generated from the button."""
    time.sleep(120)  # after the startup backfill of missing journals has been queued
    while True:
        try:
            last = monthly.month_key(monthly.previous(date.today().replace(day=1)))
            if not store.get_monthly(last) and last not in daily_pending and monthly.journals_of(store, last):
                request_monthly(last)
        except Exception:
            traceback.print_exc()
        time.sleep(3600)


day_notes_busy = threading.Lock()


def process_day_notes(day):
    with day_notes_busy:
        hub.emit("daynotes", {"date": day, "state": "running"})
        try:
            res = daynotes.process(store, day, io=sync.io())
            for t in (res or {}).get("temas", []):
                _reindex("tema", t, str(obsidian.vault() / obsidian.TOPICS / f"{t}.md"))
            if res:
                _reindex("daynote", day, res["path"])
            print(f"notas del día {day}: guardadas ({', '.join(res['temas']) or 'nada relevante'})", flush=True)
            hub.emit("daynotes", {"date": day, "state": "done", "result": res})
            request_daily(day)  # the day's journal with its final TODO state and notes
        except Exception as e:
            traceback.print_exc()
            hub.emit("daynotes", {"date": day, "state": "error", "message": str(e)})


def run_maintenance(use_llm=False):
    """Tidies the vault (see vault_maintenance). Returns the report."""
    hub.emit("vault_maintenance", {"state": "running"})
    try:
        report = vault_maintenance.run(store, sync, lambda m: write_note(m, light=True),
                                       use_llm=use_llm and llm.available())
        hub.emit("vault_maintenance", {"state": "done", "report": report})
        return report
    except Exception as e:
        traceback.print_exc()
        hub.emit("vault_maintenance", {"state": "error", "message": str(e)})
        raise


def maintenance_worker():
    """Once a day (and once a week with the local model grouping topics) the vault is tidied up, when nothing
    is being recorded or written. The first run after updating moves a vault with the old flat layout."""
    time.sleep(45)
    while True:
        try:
            kind = vault_maintenance.due() if config.get().get("vault_maintenance", True) else None
            if kind and not recorder.recording and not enhancing and not day_notes_busy.locked():
                run_maintenance(use_llm=kind == "full")
        except Exception:
            traceback.print_exc()
        time.sleep(30 * 60)


def day_notes_worker():
    """At the end of each day (or the next time the app runs) the day's notes are saved to the vault."""
    time.sleep(60)
    while True:
        try:
            if not recorder.recording and not enhancing:
                for rec in store.day_notes_to_process(daynotes.today()):
                    process_day_notes(rec["date"])
        except Exception:
            traceback.print_exc()
        time.sleep(15 * 60)


def meeting_day(m):
    return datetime.fromtimestamp(m["start_ts"]).date().isoformat()


def resume_pending():
    """Finishes work interrupted by closing the app or shutting down: meetings that ended without a final pass
    (audio saved, no final transcript) or without notes."""
    time.sleep(10)  # let the UI connect first
    for m in store.list_meetings():
        if m["status"] != "done" or recorder.meeting_id == m["id"]:
            continue
        full = store.get_meeting(m["id"])
        audio_dir = config.AUDIO_DIR / m["id"]
        needs_final = (config.get()["final_pass"] and finalpass.has_audio(m["id"])
                       and not store.segments(m["id"], "final") and not (audio_dir / "final.skip").exists())
        needs_notes = bool(config.get()["auto_enhance"] and not full.get("enhanced_md") and store.segments(m["id"]))
        if needs_final or needs_notes:
            print(f"reanudando {m['id']} ({m['title']}): final={needs_final} notas={needs_notes}", flush=True)
            if needs_final:
                finalize_transcript(full, lambda msg, mid=m["id"]: hub.emit(
                    "enhance", {"meeting_id": mid, "state": "running", "message": msg}))
                hub.emit("enhance", {"meeting_id": m["id"], "state": "idle"})
            if needs_notes:
                run_enhance(m["id"])
            elif needs_final and full.get("enhanced_md") and full.get("obsidian_path"):
                write_note(full)  # the better transcript in Obsidian; the notes the user has stay as they are
    # Journals missing for recent days with finished meetings.
    recent = {meeting_day(m) for m in store.list_meetings() if m["start_ts"] > time.time() - 14 * 86400}
    recent |= {d for d in store.day_notes_dates() if d >= (date.today() - timedelta(days=14)).isoformat()}
    for d in sorted(recent):
        if not store.get_daily(d) and daily.day_has_content(store, date.fromisoformat(d)):
            request_daily(d)


# What a call that nobody picked up leaves in the transcript: Teams/phone messages, voicemail.
_UNANSWERED_RE = re.compile(
    r"no est[aá] disponible|no se encuentra disponible|no puede atender|buz[oó]n de voz|deje (su|un) mensaje"
    r"|despu[eé]s de la se[nñ]al|fuera de cobertura|apagado o fuera|is not available|isn'?t available|unavailable"
    r"|leave a message|after the (tone|beep)|voicemail|no ha respondido|did not answer|didn'?t answer", re.I)


def unanswered_reason(mid):
    """Why a just-stopped recording is not a meeting (a call nobody answered, a few seconds with nothing said), or
    None. Only a recording with nothing else in it: no notes written, no notes generated before (a resumed meeting
    keeps everything)."""
    m = store.get_meeting(mid)
    if not m or (m.get("notes_md") or "").strip() or (m.get("enhanced_md") or "").strip():
        return None
    segs = store.segments(mid, "live")
    words = lambda src: sum(len(x["text"].split()) for x in segs if src in (None, x["source"]))  # noqa: E731
    them, total = words("them"), words(None)
    duration = (m.get("end_ts") or time.time()) - m["start_ts"]
    text = " ".join(x["text"] for x in segs)
    if duration < 240 and _UNANSWERED_RE.search(text) and total < 80:
        return "la llamada no se ha contestado"
    if duration < 45 and total < 40:
        return "ha durado menos de un minuto y no se ha dicho nada"
    # A detected call where the other side hardly said a word in three minutes: nobody answered. (Not for a
    # meeting started by hand: an in-person chat only has the microphone.)
    if duration < 180 and them < 8 and total < 60 and (m.get("meta") or {}).get("from_call"):
        return "nadie ha contestado al otro lado"
    return None


def stop_and_enhance(mid):
    recorder.stop()
    reason = unanswered_reason(mid)
    if reason:
        m = store.get_meeting(mid)
        store.delete_meeting(mid)
        shutil.rmtree(config.AUDIO_DIR / mid, ignore_errors=True)
        print(f"grabación {mid} descartada: {reason}", flush=True)
        hub.emit("meeting_discarded", {"meeting_id": mid, "title": m["title"], "reason": reason})
        return
    if config.get()["auto_enhance"]:
        run_enhance(mid)
    else:
        try:
            finalize_transcript(store.get_meeting(mid), lambda m: hub.emit(
                "enhance", {"meeting_id": mid, "state": "running", "message": m}))
        finally:
            hub.emit("enhance", {"meeting_id": mid, "state": "idle"})


def bg(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()


def on_speaking(mid, ts, names):
    store.add_speaking(mid, ts, names)
    hub.emit("speaking", {"meeting_id": mid, "names": names})


def briefs_worker():
    """Writes briefs ahead of time for the next hours' meetings (only when nothing else needs the GPU)."""
    time.sleep(90)
    while True:
        try:
            if config.get()["briefs"] and llm.available():
                now = time.time()
                for ev in calendar.events():
                    if not (now < ev["start_ts"] < now + 12 * 3600) or store.get_brief(ev["id"]):
                        continue
                    while recorder.recording or enhancing:
                        time.sleep(30)
                    rec = briefs.generate(store, ev)
                    if rec:
                        hub.emit("brief", {"event_id": ev["id"], **rec})
        except Exception:
            traceback.print_exc()
        time.sleep(15 * 60)


def on_auto_start(app_name, title, event):
    """A call was detected with "Empezar a transcribir automáticamente" on: the same meeting the "Tomar notas"
    button would create. A window named differently from the event (a 1:1 right after it) is a new meeting."""
    norm = lambda s: (s or "").strip().lower()
    ev = event if event and not (title and norm(title) != norm(event["title"])) else None
    try:
        m = create_meeting({"event": ev} if ev else {"title": title or f"Reunión en {app_name}"})
        store.update_meeting(m["id"], meta={**(m.get("meta") or {}), "from_call": app_name})
        recorder.start(m["id"])
    except Exception:
        traceback.print_exc()
        return False  # the detector shows "Reunión detectada" instead
    print(f"grabación {m['id']} empezada sola: reunión detectada en {app_name}", flush=True)
    hub.emit("meeting_autostarted", {"meeting_id": m["id"], "app": app_name, "title": m["title"]})
    return True


models.set_emitter(hub.emit)
detector = Detector(calendar, recorder, hub.emit, lambda mid: bg(stop_and_enhance, mid), on_window_title,
                    on_participants, on_speaking, on_auto_start)


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    origin = ws.headers.get("origin")
    if not _authorized(ws.headers, ws.query_params) or (origin and origin not in APP_ORIGINS):
        await ws.close(code=1008)
        return
    await ws.accept()
    hub.clients.add(ws)
    await ws.send_text(json.dumps({"type": "hello", "data": {
        "recording": recorder.meeting_id, "enhancing": list(enhancing)}}))
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        hub.clients.discard(ws)


@app.get("/health")
def health():
    return {"ok": True, "ollama": llm.available(), "recording": recorder.meeting_id,
            "recording_since": recorder.started_at if recorder.recording else None,
            "call": detector.call, "busy": bool(enhancing) or transcribing.locked()}


# ---------- settings / devices ----------
@app.get("/settings")
def get_settings():
    return config.get()


@app.put("/settings")
def put_settings(patch: dict = Body(...)):
    saved = config.update(patch)
    models.ensure(saved)  # choosing another model in Ajustes downloads it
    return saved


@app.get("/models")
def models_status():
    return models.status()


@app.get("/devices")
def devices():
    return audio.list_devices()


# ---------- meetings ----------
@app.get("/meetings")
def list_meetings():
    return store.list_meetings()


@app.post("/meetings")
def create_meeting(body: dict = Body(default={})):
    ev = body.get("event")
    if ev:
        existing = store.find_by_event(ev["id"])
        if existing:
            return existing
    m = store.create_meeting(body.get("title"), ev)
    meta = dict(m.get("meta") or {})
    if ev and ev.get("series_id"):  # recurring calendar meeting: groups its history even if the title changes
        meta["series_id"] = ev["series_id"]
    if body.get("call"):  # taken from a detected call: a call nobody answers is discarded when it stops
        meta["from_call"] = str(body["call"])[:40]
    if meta != (m.get("meta") or {}):
        m = store.update_meeting(m["id"], meta=meta)
    return m


@app.get("/meetings/{mid}/series")
def meeting_series(mid: str):
    """The other meetings of this one's recurring series (same calendar series or same title), newest first."""
    _check_id(mid)
    return series.history(store, mid)


def _meeting_or_404(mid):
    m = store.get_meeting(_check_id(mid), with_segments=True)
    if not m:
        raise HTTPException(404, "Reunión no encontrada")
    return m


@app.get("/meetings/{mid}")
def get_meeting(mid: str):
    m = _meeting_or_404(mid)
    m["has_audio"] = finalpass.has_audio(mid)
    m["speakers"] = [{"key": s["key"], "name": s["name"]} for s in store.speakers(mid)]
    return m


@app.patch("/meetings/{mid}/speakers/{key}")
def name_speaker(mid: str, key: str, body: dict = Body(...)):
    """Names a voice in this meeting and learns it as a profile so it is recognized next time."""
    _check_id(mid)
    sync.pull_meeting(mid)  # replace "Persona N" in the latest text, including edits made in Obsidian
    m = _meeting_or_404(mid)
    sp = next((s for s in store.speakers(mid) if s["key"] == key), None)
    if not sp:
        raise HTTPException(404, "Hablante no encontrado")
    name = (body.get("name") or "").strip()
    store.rename_speaker(mid, key, name)
    if name and sp["emb"] is not None:
        store.learn_voice(name, sp["emb"])
    # Notes already written with the placeholder ("Persona 2") or the previous name get the new one;
    # removing a wrong name puts the placeholder back.
    old_label = sp["name"] or f"Persona {key[1:]}"
    new_label = name or f"Persona {key[1:]}"
    if old_label != new_label:
        pattern = re.compile(rf"(?<!\w){re.escape(old_label)}(?!\w)")
        meta = dict(m.get("meta") or {})
        if isinstance(meta.get("resumen"), str):
            meta["resumen"] = pattern.sub(new_label, meta["resumen"])
        for k in ("decisiones", "personas"):
            if isinstance(meta.get(k), list):
                meta[k] = [pattern.sub(new_label, x) if isinstance(x, str) else x for x in meta[k]]
        store.update_meeting(mid, enhanced_md=pattern.sub(new_label, m.get("enhanced_md") or ""),
                             summary=pattern.sub(new_label, m.get("summary") or ""), meta=meta)
    if m.get("enhanced_md") and m.get("obsidian_path"):
        bg(write_note, store.get_meeting(mid))  # transcript in Obsidian shows the new name
    if name and store.get_daily(meeting_day(m)):
        request_daily(meeting_day(m))  # the journal's "Pendiente" lists people by name too
    hub.emit("transcript_corrected", {"meeting_id": mid})
    return {"ok": True}


@app.get("/voices")
def voices():
    return [name for name, _ in store.voices()]


@app.patch("/meetings/{mid}")
def patch_meeting(mid: str, body: dict = Body(...)):
    before = _meeting_or_404(mid)
    allowed = {k: v for k, v in body.items() if k in ("title", "notes_md", "attendees", "enhanced_md")}
    touches_note = ("enhanced_md" in allowed and allowed["enhanced_md"] != before.get("enhanced_md")) or \
                   ("title" in allowed and allowed["title"] != before["title"])
    # The note changed in Obsidian and the app has not imported it yet: import, and let the UI reload
    # instead of overwriting the user's edit with the (older) text the app was showing.
    if touches_note and before.get("obsidian_path") and sync.user_edited(before["obsidian_path"]):
        sync.pull_meeting(mid)
        raise HTTPException(409, "La nota ha cambiado en Obsidian: he cargado tu versión. Vuelve a aplicar el cambio.")
    updated = store.update_meeting(mid, **allowed)
    # Ticking a next step or renaming the meeting rewrites its note (and renames the files) in Obsidian.
    if touches_note and before.get("obsidian_path") and updated.get("enhanced_md"):
        bg(write_note, updated)
    return updated


@app.delete("/meetings/{mid}")
def delete_meeting(mid: str):
    _check_id(mid)
    if recorder.meeting_id == mid:
        raise HTTPException(409, "La reunión se está grabando")
    store.delete_meeting(mid)
    shutil.rmtree(config.AUDIO_DIR / mid, ignore_errors=True)
    return {"ok": True}


@app.get("/meetings/{mid}/audio")
def meeting_audio(mid: str):
    """Both tracks mixed, 0 s = meeting start (same timeline as the transcript). Supports Range for seeking."""
    m = _meeting_or_404(mid)
    path = finalpass.mixed_audio(m)
    if not path:
        raise HTTPException(404, "Esta reunión no tiene audio guardado")
    return FileResponse(path, media_type="audio/wav")


@app.post("/meetings/{mid}/record/start")
def record_start(mid: str):
    _meeting_or_404(mid)
    try:
        recorder.start(mid)
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


@app.post("/record/stop")
def record_stop(source: str = ""):
    """source says who asked (app, widget, suspend), to tell an accidental stop from a real one in the log."""
    mid = recorder.meeting_id
    if not mid:
        return {"ok": False}
    origin = {"app": "botón de la app", "widget": "botón flotante", "suspend": "el ordenador se suspende"}.get(
        source, source[:20] or "desconocido")
    print(f"grabación {mid} parada a mano ({origin})", flush=True)
    bg(stop_and_enhance, mid)
    return {"ok": True, "meeting_id": mid}


@app.patch("/segments/{seg_id}")
def correct_segment(seg_id: int, body: dict = Body(...)):
    """The user corrects a transcript line: saved, learned as replacement rules for future transcripts,
    and kept as a sample for measuring accuracy. The Obsidian transcript is rewritten."""
    seg = store.get_segment(seg_id)
    if not seg:
        raise HTTPException(404, "Frase no encontrada")
    text = (body.get("text") or "").strip()
    if not text or text == seg["text"]:
        return {"ok": True, "learned": []}
    learned = glossary.learn_from_edit(seg["text"], text)
    store.add_transcript_fix(seg["meeting_id"], seg["text"], text)
    store.update_segment_text(seg_id, text, user=True)
    m = store.get_meeting(seg["meeting_id"])
    if m and m.get("enhanced_md") and m.get("obsidian_path"):
        bg(write_note, m)
    return {"ok": True, "learned": [{"wrong": w, "right": r} for w, r in learned]}


def _fold(s):
    """Lowercase without accents, for searching ("revalidación" matches "revalidacion")."""
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn")


@app.get("/transcripts")
def transcripts(q: str = "", limit: int = 200):
    """Without q: every meeting that has a transcript. With q: matching lines across all transcripts."""
    meetings = {m["id"]: m for m in store.list_meetings()}
    if not q.strip():
        idx = store.transcript_index()
        return [{"id": mid, "title": meetings[mid]["title"], "start_ts": meetings[mid]["start_ts"],
                 "turns": i["n"], "duration": max(0, (i["last"] or 0) - (i["first"] or 0)),
                 "final": bool(i["has_final"]), "words": (i["chars"] or 0) // 6, "has_audio": finalpass.has_audio(mid)}
                for mid, i in sorted(idx.items(), key=lambda kv: -(meetings.get(kv[0]) or {}).get("start_ts", 0))
                if mid in meetings]
    needle = _fold(q.strip())
    hits = []
    for s in store.current_segments():
        text = s["text"]
        pos = _fold(text).find(needle)
        if pos < 0 or s["meeting_id"] not in meetings:
            continue
        m = meetings[s["meeting_id"]]
        a = max(0, pos - 60)
        hits.append({"segment_id": s["id"], "meeting_id": m["id"], "title": m["title"], "start_ts": m["start_ts"],
                     "offset": max(0, s["start"] - m["start_ts"]), "source": s["source"],
                     "speaker": s.get("speaker_name") or (f"Persona {s['speaker'][1:]}" if s.get("speaker") else None),
                     "snippet": ("…" if a else "") + text[a:pos + len(needle) + 90] + ("…" if pos + len(needle) + 90 < len(text) else ""),
                     "match": [pos - a + (1 if a else 0), len(needle)]})
    hits.sort(key=lambda h: (-h["start_ts"], h["offset"]))
    return hits[:limit]


def _day(day):
    """A YYYY-MM-DD from a URL, or a 400."""
    try:
        return date.fromisoformat(day)
    except (TypeError, ValueError):
        raise HTTPException(400, "Fecha no válida")


def _snippet(text, pos, n, before=70, after=110):
    a = max(0, pos - before)
    end = pos + n + after
    return {"snippet": ("…" if a else "") + text[a:end].replace("\n", " ") + ("…" if end < len(text) else ""),
            "match": [pos - a + (1 if a else 0), n]}


@app.get("/archive")
def archive(q: str = ""):
    """Every meeting (newest first). With q: those whose title, summary, notes or transcript match, with a snippet
    showing where (notes first; else the first transcript line, which the UI can jump to)."""
    meetings = store.list_meetings()
    idx = store.transcript_index()
    needle = _fold(q.strip())
    by_meeting = {}
    if needle:
        for s in store.current_segments():
            pos = _fold(s["text"]).find(needle)
            if pos >= 0:
                hit = by_meeting.setdefault(s["meeting_id"], {"count": 0, "first": None})
                hit["count"] += 1
                if hit["first"] is None:
                    hit["first"] = {"segment_id": s["id"], **_snippet(s["text"], pos, len(needle))}
    out = []
    for m in meetings:
        i = idx.get(m["id"], {})
        item = {"id": m["id"], "title": m["title"], "start_ts": m["start_ts"], "summary": m.get("summary") or "",
                "attendees": m.get("attendees") or [], "status": m["status"],
                "duration": max(0, (i.get("last") or 0) - (i.get("first") or 0)), "has_transcript": bool(i)}
        if needle:
            full = store.get_meeting(m["id"])
            match = None
            for field in ("title", "summary", "enhanced_md", "notes_md"):
                # Plain text for the snippet: no headings, bold, checkboxes or bullets.
                text = re.sub(r"(?m)^\s*(#+|[-*]\s+\[[ xX]\]|[-*])\s+|[*`>]", "", full.get(field) or "")
                pos = _fold(text).find(needle)
                if pos >= 0:
                    match = {"where": "notas" if field != "title" else "título", **_snippet(text, pos, len(needle))}
                    break
            tr = by_meeting.get(m["id"])
            if not match and not tr:
                continue
            item["match"] = match
            item["transcript_hits"] = tr["count"] if tr else 0
            item["transcript_first"] = tr["first"] if tr else None
        out.append(item)
    return out


@app.get("/transcription/accuracy")
def transcription_accuracy():
    """Word error rate of the transcription on the lines the user corrected (ground truth)."""
    import jiwer
    fixes = store.transcript_fixes()
    if not fixes:
        return {"samples": 0}
    norm = lambda s: re.sub(r"[^\w\s']", " ", s.lower()).split()  # noqa: E731
    ref = [" ".join(norm(f["fixed_text"])) for f in fixes]
    hyp = [" ".join(norm(f["model_text"])) for f in fixes]
    words = sum(len(r.split()) for r in ref)
    return {"samples": len(fixes), "words": words, "wer": jiwer.wer(ref, hyp),
            "rules": len(glossary.corrections())}


@app.post("/meetings/{mid}/retranscribe")
def retranscribe(mid: str, notes: bool = True):
    """Redo the final pass (transcript + voices) from the saved audio; with notes=false the notes are kept."""
    m = _meeting_or_404(mid)
    if not finalpass.has_audio(mid):
        raise HTTPException(409, "Esta reunión no tiene audio guardado")

    def run():
        status = lambda msg: hub.emit("enhance", {"meeting_id": mid, "state": "running", "message": msg})  # noqa: E731
        try:
            finalize_transcript(m, status, force=True)
        finally:
            hub.emit("enhance", {"meeting_id": mid, "state": "idle"})
        if notes:
            run_enhance(mid)
        else:
            current = store.get_meeting(mid)
            if current.get("enhanced_md") and current.get("obsidian_path"):
                write_note(current)  # new transcript in Obsidian, same notes
    bg(run)
    return {"ok": True}


@app.post("/meetings/{mid}/enhance")
def enhance(mid: str):
    _meeting_or_404(mid)
    bg(run_enhance, mid)
    return {"ok": True}


@app.get("/templates")
def list_templates():
    return {"templates": [{k: t[k] for k in ("id", "name", "prompt")} | {"custom": bool(t.get("custom"))}
                          for t in notes.templates()],
            "default": notes.template()["id"]}


@app.post("/meetings/{mid}/template")
def set_template(mid: str, body: dict = Body(...)):
    """Chooses the meeting's note template; with regenerate (default) the notes are rewritten with it."""
    m = _meeting_or_404(mid)
    tid = body.get("template")
    if tid not in {t["id"] for t in notes.templates()}:
        raise HTTPException(400, "Plantilla desconocida")
    store.update_meeting(mid, meta={**(m.get("meta") or {}), "template": tid})
    if body.get("regenerate", True) and (m["segments"] or (m.get("notes_md") or "").strip()) and not recorder.meeting_id == mid:
        bg(run_enhance, mid)
    return {"ok": True}


@app.post("/meetings/{mid}/followup")
def make_followup(mid: str):
    m = _meeting_or_404(mid)
    if not m.get("enhanced_md"):
        raise HTTPException(409, "Primero hay que escribir las notas")
    draft = notes.followup_email(m)
    store.update_meeting(mid, meta={**(store.get_meeting(mid).get("meta") or {}), "followup": draft})
    return draft


def _event_for(m):
    """The calendar event a meeting was created from, or the meeting itself as one (title, people, time)."""
    ev = next((e for e in calendar.events() if e["id"] == m.get("calendar_event_id")), None)
    return ev or {"id": f"meeting:{m['id']}", "title": m["title"], "start_ts": m["start_ts"],
                  "attendees": m.get("attendees") or []}


@app.get("/briefs")
def get_brief(event_id: str, refresh: bool = False):
    """Brief for an upcoming calendar event (cached; written now if missing). null when there is no prior context."""
    if not refresh and (cached := store.get_brief(event_id)):
        return cached
    ev = next((e for e in calendar.events() if e["id"] == event_id), None)
    if not ev:
        raise HTTPException(404, "Evento no encontrado")
    return briefs.generate(store, ev)


@app.get("/meetings/{mid}/brief")
def meeting_brief(mid: str, refresh: bool = False):
    m = _meeting_or_404(mid)
    ev = _event_for(m)
    if not refresh and (cached := store.get_brief(ev["id"])):
        return cached
    return briefs.generate(store, ev)


@app.delete("/segments/{seg_id}")
def delete_segment(seg_id: int):
    """Removes a transcript line (e.g. something said off the record); the Obsidian transcript is rewritten."""
    seg = store.get_segment(seg_id)
    if not seg:
        raise HTTPException(404, "Frase no encontrada")
    store.delete_segment(seg_id)
    m = store.get_meeting(seg["meeting_id"])
    if m and m.get("enhanced_md") and m.get("obsidian_path"):
        bg(write_note, m)
    return {"ok": True}


@app.get("/chat/scopes")
def chat_scopes():
    return chat.scopes(store)


@app.post("/detector/dismiss")
def dismiss(body: dict = Body(default={})):
    detector.dismiss(body.get("minutes", 30))
    return {"ok": True}


# ---------- calendar ----------
@app.get("/calendar/status")
def calendar_status():
    return calendar.status()


@app.get("/calendar/events")
def calendar_events(refresh: bool = False):
    return calendar.events(force=refresh)


@app.post("/calendar/login")
def calendar_login():
    def run():
        try:
            hub.emit("calendar", {"state": "ok", **calendar.login()})
        except Exception as e:
            hub.emit("calendar", {"state": "error", "message": str(e)})
    bg(run)
    return {"ok": True}


@app.post("/calendar/logout")
def calendar_logout():
    calendar.logout()
    return calendar.status()


# ---------- knowledge ----------
@app.get("/vault/graph")
def vault_graph(transcripts: bool = False):
    """Notes and links of the vault for the graph view."""
    return graph.build(include_transcripts=transcripts)


@app.get("/vault/maintenance")
def maintenance_status():
    s = vault_maintenance.state()
    return {"running": vault_maintenance.RUNNING.locked(), "last_run": s.get("last_run"),
            "last_llm": s.get("last_llm"), "report": s.get("report")}


@app.post("/vault/maintenance")
def maintenance_now(body: dict = Body(default={})):
    """Tidies the vault now (in the background; the result arrives as a "vault_maintenance" event)."""
    if vault_maintenance.RUNNING.locked():
        return {"ok": False, "running": True}
    if recorder.recording:
        raise HTTPException(409, "Espera a terminar la grabación")
    bg(run_maintenance, bool(body.get("llm", True)))
    return {"ok": True}


@app.post("/knowledge/reindex")
def reindex():
    def run():
        try:
            n = knowledge.reindex(lambda d, t: hub.emit("reindex", {"done": d, "total": t}) if d % 20 == 0 or d == t else None)
            hub.emit("reindex", {"state": "done", "files": n})
        except Exception as e:
            hub.emit("reindex", {"state": "error", "message": str(e)})
    bg(run)
    return {"ok": True}


@app.get("/daynotes/{day}")
def daynotes_get(day: str):
    _day(day)
    rec = daynotes.open_day(store, day)
    return {**rec, "today": daynotes.today(), "busy": day_notes_busy.locked()}


@app.put("/daynotes/{day}")
def daynotes_put(day: str, body: dict = Body(...)):
    _day(day)
    todos = body.get("todos")
    if todos is not None:
        todos = [{"id": t.get("id") or daynotes.new_todo("", day)["id"], "text": str(t.get("text", "")).strip(),
                  "done": bool(t.get("done")), "since": _valid_since(t.get("since"), day),
                  **({"meeting_id": t["meeting_id"], "meeting_title": t.get("meeting_title", "")} if t.get("meeting_id") else {})}
                 for t in todos if str(t.get("text", "")).strip()]
    return store.save_day_notes(day, todos=todos, notes_md=body.get("notes_md"))


def _valid_since(value, day):
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (TypeError, ValueError):
        return day


@app.post("/daynotes/add")
def daynotes_add(body: dict = Body(...)):
    """Adds tasks (e.g. a meeting's next steps) to today's TODO, skipping ones already there."""
    day = daynotes.today()
    rec = daynotes.open_day(store, day)
    existing = {t["text"].strip().lower() for t in rec["todos"]}
    added, skipped = [], 0
    for text in body.get("items", []):
        text = str(text).strip()
        if not text:
            continue
        if text.lower() in existing:
            skipped += 1
            continue
        t = daynotes.new_todo(text, day)
        if body.get("meeting_id"):
            t.update(meeting_id=body["meeting_id"], meeting_title=body.get("meeting_title", ""))
        added.append(t)
        existing.add(text.lower())
    if added:
        store.save_day_notes(day, todos=rec["todos"] + added)
        hub.emit("daynotes", {"date": day, "state": "updated"})
    return {"added": len(added), "skipped": skipped, "date": day}


@app.post("/daynotes/{day}/process")
def daynotes_process(day: str):
    _day(day)
    bg(process_day_notes, day)
    return {"ok": True}


@app.get("/daily")
def daily_days():
    """Days with meetings or with TODOs/notes in "Hoy", newest first, with whether their journal exists."""
    days = {}
    for m in store.list_meetings():
        days.setdefault(meeting_day(m), []).append(m["id"])
    for d in store.day_notes_dates():
        if d not in days and daily.day_has_content(store, date.fromisoformat(d)):
            days[d] = []
    return [{"date": d, "meetings": len(ids), "generated": store.get_daily(d) is not None}
            for d, ids in sorted(days.items(), reverse=True)]


@app.get("/daily/{day}")
def daily_get(day: str):
    try:
        d = date.fromisoformat(day)
    except ValueError:
        raise HTTPException(400, "Fecha no válida")
    rec = store.get_daily(day) or {}
    eligible = daily.meetings_of(store, d)
    a, b = daily.day_bounds(d)
    meetings = [{"id": m["id"], "title": m["title"], "start_ts": m["start_ts"], "status": m["status"]}
                for m in sorted(store.list_meetings(), key=lambda m: m["start_ts"]) if a <= m["start_ts"] < b]
    dn_ts = store.day_notes_dates().get(day)
    return {
        "date": day, "md": rec.get("md"), "updated_ts": rec.get("updated_ts"), "obsidian_path": rec.get("obsidian_path"),
        "meetings": meetings,
        # Out of date: a meeting was added/removed, or the day's TODOs/notes changed after it was written.
        "stale": bool(rec) and (set(rec["meeting_ids"]) != {m["id"] for m in eligible}
                                or bool(dn_ts and dn_ts > (rec.get("updated_ts") or 0))),
        "pending": day in daily_pending,
        "can_generate": daily.day_has_content(store, d),
    }


def _month(month):
    try:
        return monthly.parse_month(month)
    except ValueError:
        raise HTTPException(400, "Mes no válido")


@app.get("/monthly")
def monthly_list():
    """Months with journals, newest first, with whether their summary exists."""
    months = {}
    for d in store.all_dailies():
        months[d[:7]] = months.get(d[:7], 0) + 1
    return [{"month": m, "days": n, "generated": store.get_monthly(m) is not None}
            for m, n in sorted(months.items(), reverse=True)]


@app.get("/monthly/{month}")
def monthly_get(month: str):
    first = _month(month)
    rec = store.get_monthly(month) or {}
    journals = monthly.journals_of(store, month)
    newest = max((j.get("updated_ts") or 0 for j in journals), default=0)
    return {
        "month": month, "label": monthly.label(first), "md": rec.get("md"), "obsidian_path": rec.get("obsidian_path"),
        "days": [j["date"] for j in journals],
        # Out of date: a journal of the month was added or rewritten after the summary.
        "stale": bool(rec) and (rec["days"] != [j["date"] for j in journals] or newest > (rec.get("updated_ts") or 0)),
        "pending": month in daily_pending,
        "can_generate": bool(journals),
    }


@app.post("/monthly/{month}/generate")
def monthly_generate(month: str):
    _month(month)
    request_monthly(month, force=True)
    return {"ok": True}


@app.post("/daily/{day}/generate")
def daily_generate(day: str):
    _day(day)
    request_daily(day, force=True)
    return {"ok": True}


@app.post("/chat")
def chat_endpoint(body: dict = Body(...)):
    """NDJSON stream: {"type":"sources","sources":[…]} then {"type":"delta","text":…}…, {"type":"done"}."""
    def gen():
        try:
            for kind, data in chat.answer(store, knowledge, body["question"], body.get("history"), body.get("meeting_id"),
                                          body.get("meeting_ids"), body.get("person"), body.get("topic")):
                payload = {"type": "sources", "sources": data} if kind == "sources" else {"type": "delta", "text": data}
                yield json.dumps(payload, ensure_ascii=False) + "\n"
            yield json.dumps({"type": "done"}) + "\n"
        except Exception as e:
            traceback.print_exc()
            yield json.dumps({"type": "error", "message": str(e)}, ensure_ascii=False) + "\n"
    return StreamingResponse(gen(), media_type="application/x-ndjson")


@app.post("/knowledge/search")
def search(body: dict = Body(...)):
    return knowledge.search(body["query"], k=body.get("k", 5))


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8765, log_level="warning")
