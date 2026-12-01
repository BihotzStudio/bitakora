"""Live meeting session: audio capture -> segmentation -> transcription, plus live recall of past topics."""
import difflib
import re
import threading
import time
import traceback
from pathlib import Path

import numpy as np

import audio
import config
import glossary
import llm
import obsidian
from transcriber import Transcriber

DOUBT_SYSTEM = """Lees la transcripción en directo de una reunión técnica (español con términos técnicos en inglés; puede
tener errores de transcripción). Decide si en el TRAMO FINAL hay una duda técnica o un debate abiertos de verdad:
- alguien pregunta cómo funciona, cómo se hace o qué se decidió sobre algo técnico o del proyecto, o dice que no lo sabe
  o no lo recuerda;
- se discute qué opción tomar (dos posturas, "¿y si mejor…?", "yo creo que no…").
NO cuentan: preguntas de coordinación o retóricas ("¿vale?", "¿no?", "¿me oís?", "¿dónde estamos?", "¿quién comparte?"),
contar avances o estado, repasar tareas, ni dudas que se responden ahí mismo en la conversación.
Responde SOLO con JSON: {"hay_duda": true|false, "tipo": "duda"|"debate",
"pregunta": "la duda o el punto de debate como una pregunta autocontenida y concreta, con los nombres de sistemas y
términos técnicos (vacío si no hay)",
"atascados": true si dan vueltas sin llegar a nada (repiten argumentos, nadie sabe la respuesta, "no sé, habría que
mirarlo"), false si avanzan,
"importancia": 1-5 (5 = bloquea una decisión o un trabajo del equipo; 1 = curiosidad o detalle menor)}"""

SUGGEST_SYSTEM = """Ayudas en directo en una reunión técnica de un equipo de desarrollo web. Se ha atascado una duda o un
debate. Recibes la duda, el final de la conversación y, a veces, fragmentos de notas anteriores del usuario relacionados
(no la resuelven, pero pueden dar contexto).
Aporta SOLO algo concreto que desbloquee: un criterio para decidir, la opción que encaja mejor y por qué, un dato
técnico que falta, un riesgo que nadie ha mencionado o la pregunta exacta que habría que hacer y a quién.
NO repitas lo que ya han dicho, no resumas la conversación, no des consejos genéricos ("documentadlo", "hablad con el
equipo", "hay que analizarlo"), no inventes datos del proyecto que no estén en el texto.
Si no tienes nada concreto y útil que añadir, no sugieras: es mejor callar que molestar.
Responde SOLO con JSON: {"sugerir": true|false, "mensaje": "1-2 frases directas", "puntos": ["hasta 3 viñetas
muy cortas, opcional"], "fuentes": [números de los fragmentos que has usado]}
Términos técnicos en inglés."""

ANSWER_SYSTEM = """Durante una reunión ha surgido una duda. Recibes la duda y fragmentos numerados de notas anteriores del
usuario (de REUNIONES pasadas o de DOCUMENTACIÓN). Decide si alguno YA RESPONDE esa duda de forma concreta y cerrada: una
decisión tomada, una explicación de cómo funciona, o la solución que se aplicó.
No basta con que hable del mismo tema o del mismo sistema. Si quedó abierto, pendiente o "a revisar", no la responde.
Responde SOLO con JSON: {"fuente": <número del fragmento, o 0 si ninguno la responde>,
"estado": "cerrado" si el fragmento da una respuesta o decisión firme, "abierto" si quedó pendiente o sin definir,
"cita": "la frase del fragmento que da la respuesta, COPIADA LITERALMENTE (vacío si fuente es 0)",
"mensaje": "1-2 frases para el usuario con la respuesta: qué se decidió o explicó entonces. Términos técnicos en inglés."}
La mayoría de las veces ningún fragmento la responde: entonces fuente 0."""

# Cheap gate before asking the model: questions, hesitation or disagreement in what was just said.
DOUBT_RE = re.compile(
    r"[¿?]|\bno (lo )?s[eé]\b|no estoy segur|no me acuerdo|no recuerdo|c[oó]mo era|qu[eé] (decidimos|quedamos|dijimos)"
    r"|\bduda|alguien sabe|por qu[eé]\b|deber[ií]amos|habr[ií]a que|o mejor|no creo|yo creo que|pero entonces"
    r"|no tengo claro|no est[aá] claro|lo hablamos|lo vimos", re.I)

OPEN_RE = re.compile(r"\b(a[uú]n no|todav[ií]a no|no (est[aá]|qued[oó]|se ha) (claro|clara|definid|decidid|resuelt)"
                     r"|sin (definir|decidir|resolver)|pendiente de|a revisar|por (definir|decidir|confirmar))", re.I)


def _norm(s):
    return re.sub(r"[^\w]+", " ", s.lower()).strip()


def _quoted_in(quote, source):
    """The model's quote really is in the earlier note (literally, or almost: it may trim or re-punctuate)."""
    q, src = _norm(quote), _norm(source)
    if len(q) < 15:
        return False
    if q in src:
        return True
    words = src.split()
    n = len(q.split())
    return any(difflib.SequenceMatcher(None, q, " ".join(words[i:i + n])).ratio() >= 0.85
               for i in range(max(1, len(words) - n + 1)))


def find_doubt(text, model):
    """The open question or debate at the end of `text`: {"pregunta", "tipo", "atascados", "importancia"}; None if
    there is none. Most of a meeting just continues earlier topics, which is not worth an alert."""
    res = llm.chat([
        {"role": "system", "content": DOUBT_SYSTEM},
        {"role": "user", "content": text[-2500:]},
    ], model=model, json_mode=True, num_ctx=4096, temperature=0.1, timeout=120, max_tokens=250)
    q = (res.get("pregunta") or "").strip()
    if res.get("hay_duda") is not True or len(q.split()) < 4:
        return None
    try:
        importance = max(1, min(5, int(res.get("importancia") or 0)))
    except (TypeError, ValueError):
        importance = 1
    return {"pregunta": q, "tipo": "debate" if res.get("tipo") == "debate" else "duda",
            "atascados": res.get("atascados") is True, "importancia": importance}


GENERIC_RE = re.compile(r"\b(document(ad|ar)lo|hablad(lo)? con|analizar(lo)? (con calma|bien)|consultar con el equipo"
                        r"|revisar(lo)? m[aá]s adelante|depende del caso|evaluar (las )?opciones)\b", re.I)


def suggest(doubt, text, hits, model):
    """{"message", "points", "sources"} with something concrete for a stuck doubt or debate, or None when the
    model has nothing worth interrupting for."""
    ctx = "\n\n".join(f"[{i + 1}] «{h['title']}» ({h['date']}):\n{h['text'][:700]}" for i, h in enumerate(hits))
    prompt = (f"## {doubt['tipo'].capitalize()}\n{doubt['pregunta']}\n\n## Final de la conversación\n{text[-1800:]}"
              + (f"\n\n## Notas anteriores relacionadas\n{ctx}" if ctx else ""))
    res = llm.chat([
        {"role": "system", "content": SUGGEST_SYSTEM},
        {"role": "user", "content": prompt},
    ], model=model, json_mode=True, num_ctx=6144, temperature=0.2, timeout=120, max_tokens=350)
    message = (res.get("mensaje") or "").strip()
    if res.get("sugerir") is not True or len(message.split()) < 6:
        return None
    if GENERIC_RE.search(message) and len(message.split()) < 25:  # "habría que analizarlo" is not a suggestion
        return None
    points = [str(x).strip() for x in res.get("puntos") or [] if str(x).strip()][:3]
    used = []
    for n in res.get("fuentes") or []:
        try:
            h = hits[int(n) - 1]
        except (TypeError, ValueError, IndexError):
            continue
        if h["ref"] not in {u["ref"] for u in used}:
            used.append({"ref": h["ref"], "title": h["title"]})
    return {"message": message, "points": points, "sources": used}


def answer_from_notes(question, hits, model):
    """(hit, message) if one of `hits` already settles `question`, quoting it; None otherwise."""
    ctx = "\n\n".join(
        f"[{i + 1}] {'REUNIÓN' if h['kind'] == 'meeting' else 'DOCUMENTACIÓN'} «{h['title']}» ({h['date']}):\n{h['text'][:900]}"
        for i, h in enumerate(hits))
    res = llm.chat([
        {"role": "system", "content": ANSWER_SYSTEM},
        {"role": "user", "content": f"## Duda\n{question}\n\n## Notas anteriores\n{ctx}"},
    ], model=model, json_mode=True, num_ctx=8192, temperature=0.1, timeout=120, max_tokens=300)
    try:
        src = int(res.get("fuente") or 0)
    except (TypeError, ValueError):
        return None
    if not 1 <= src <= len(hits) or res.get("estado") != "cerrado":
        return None
    hit, quote, message = hits[src - 1], (res.get("cita") or "").strip(), (res.get("mensaje") or "").strip()
    if not _quoted_in(quote, hit["text"][:900]):  # an answer the model made up, not one in the note
        return None
    if OPEN_RE.search(f"{quote} {message}"):  # "it was left open" is not an answer
        return None
    return hit, message or quote


def check_recall(text, recent, knowledge, exclude, s):
    """Live recall: {"doubt", "hits", "found": (hit, message) or None} when the last minute raises a doubt or debate
    (found: an earlier note already settles it); None when there is no doubt. `text` is the last ~2.5 min, `recent`
    the last ~1.5 min."""
    if not DOUBT_RE.search(recent):
        return None
    doubt = find_doubt(text, s["fast_llm_model"])
    if not doubt:
        return None
    question = doubt["pregunta"]
    # Search with the question, not the whole talk: we want the answer, not just the same topic.
    # Transcripts are indexed for the chat, but recall points to notes and docs (what was concluded);
    # journals restate meetings, so point to the meeting itself.
    hits = [h for h in knowledge.search(question, k=8, exclude_refs=exclude)
            if h["score"] >= s["recall_threshold"] and f"\\{obsidian.TRANSCRIPTS}\\" not in h["ref"]
            and "\\Diario\\" not in h["ref"]][:4]
    meetings_dir = str(Path(obsidian.vault() / obsidian.MEETINGS))
    for h in hits:
        h["kind"] = "meeting" if h["ref"].startswith(meetings_dir) else "doc"
    found = answer_from_notes(question, hits, s["fast_llm_model"]) if hits else None
    return {"doubt": doubt, "hits": hits, "found": found}


# Suggestions are rare on purpose: only for a doubt that matters, that the meeting has been stuck on for a while
# (seen in two checks in a row, or a stuck debate that blocks something), at most every few minutes.
SUGGEST_MIN_IMPORTANCE = 4
SUGGEST_COOLDOWN_S = 8 * 60
SUGGEST_MAX = 4  # per meeting
SAME_DOUBT = 0.72  # cosine similarity of two questions about the same thing


def _similar(a, b):
    va, vb = llm.embed([a, b])
    va, vb = np.asarray(va, dtype=float), np.asarray(vb, dtype=float)
    return float(va @ vb / ((np.linalg.norm(va) * np.linalg.norm(vb)) or 1))


class Recorder:
    def __init__(self, store, knowledge, emit):
        self.store = store
        self.knowledge = knowledge
        self.emit = emit
        self.meeting_id = None
        self.started_at = None
        self.sources = []
        self.segmenters = {}
        self.writers = {}
        self.mic_name = self.loop_name = None
        self.last_speech = None
        self.last_restart = 0.0
        self.mic_silent_since, self.mic_warned = None, False
        self.recent = []  # (time, source, text, seg_id) for echo removal and recall
        self.shown_refs = set()
        self._reset_suggestions()
        self.lock = threading.Lock()
        self.transcriber = Transcriber(self._on_text, lambda st: self.emit("transcriber", {"status": st}))
        self._stop_evt = threading.Event()

    @property
    def recording(self):
        return self.meeting_id is not None

    def start(self, meeting_id):
        with self.lock:
            if self.recording:
                raise RuntimeError("Ya hay una grabación en curso")
            meeting = self.store.get_meeting(meeting_id)
            if not meeting:
                raise RuntimeError("Reunión no encontrada")
            self.title, self.attendees = meeting["title"], meeting.get("attendees", [])
            self.meeting_id = meeting_id
            self.recent, self.shown_refs = [], set()
            self._reset_suggestions()
            self.segmenters = {name: audio.Segmenter(name, self._on_segment) for name in ("me", "them")}
            # Each recording session (start → stop) keeps both tracks for the high-quality final pass.
            t0 = time.time()
            self.started_at = t0
            folder = config.AUDIO_DIR / meeting_id
            folder.mkdir(parents=True, exist_ok=True)
            self.writers = {name: audio.TrackWriter(folder / f"{int(t0 * 1000)}_{name}.wav", t0, fill_gaps=name == "them")
                            for name in ("me", "them")}
            self.sources = []
            self.mic_silent_since, self.mic_warned = None, False
            self.last_speech = None
            try:
                self._open_sources()
            except Exception:
                for w in self.writers.values():
                    w.close()
                self.meeting_id = None
                raise
            fields = {"status": "recording", "end_ts": None}
            if not self.store.segments(meeting_id) and not (folder / "mix.wav").exists() and len(list(folder.glob("*_me.wav"))) <= 1:
                fields["start_ts"] = t0  # the audio's own start: playback and transcript stay in sync
            self.store.update_meeting(meeting_id, **fields)
            self._stop_evt.clear()
            threading.Thread(target=self.transcriber.load, daemon=True).start()
            threading.Thread(target=self._ticker, daemon=True, name="ticker").start()
        self.emit("recording", {"meeting_id": meeting_id, "state": "recording"})

    def _open_sources(self):
        """Opens mic + system loopback by name (re-enumerating devices). Caller holds self.lock."""
        s = config.get()
        audio.pa(reset=True)  # pick up devices plugged in since last time
        mic, self.mic_name = audio.resolve("mics", s["mic_device"])
        loop, self.loop_name = audio.resolve("loopbacks", s["loopback_device"])
        sources = []
        try:
            if mic is not None:
                sources.append(audio.AudioSource("me", mic, self._on_audio))
            if loop is not None:
                sources.append(audio.AudioSource("them", loop, self._on_audio))
            if not sources:
                raise RuntimeError("No se encontró ningún dispositivo de audio")
            for src in sources:
                src.start()
        except Exception:
            for src in sources:
                src.stop()
            raise
        self.sources = sources
        self.last_restart = time.time()
        print(f"audio: mic={self.mic_name!r} loopback={self.loop_name!r}", flush=True)

    def _watchdog(self):
        """A mic stream that stops calling back (device unplugged, switched or reset by Windows) is reopened."""
        mic = next((src for src in self.sources if src.name == "me"), None)
        now = time.time()
        if mic and now - mic.last_cb > 5 and now - self.last_restart > 10:
            print(f"audio: el micrófono dejó de enviar datos hace {now - mic.last_cb:.0f}s, reabriendo", flush=True)
            with self.lock:
                # stop() may have run while waiting for the lock: never reopen streams nothing would close.
                if not self.recording or self._stop_evt.is_set() or not self.sources:
                    return
                for src in self.sources:
                    src.stop()
                self.sources = []
                try:
                    self._open_sources()
                    self.emit("audio_restarted", {"meeting_id": self.meeting_id, "mic": self.mic_name})
                except Exception as e:
                    self.last_restart = now  # retry in 10 s
                    print("audio: no se pudo reabrir:", e, flush=True)
        # Long digital silence on the mic usually means a muted or wrong device.
        if self.mic_silent_since and now - self.mic_silent_since > 90 and not self.mic_warned:
            self.mic_warned = True
            self.emit("mic_silent", {"meeting_id": self.meeting_id, "mic": self.mic_name})

    def stop(self):
        with self.lock:
            mid = self.meeting_id
            if not mid:
                return None
            for src in self.sources:
                src.stop()
            for w in self.writers.values():
                w.close()
            for seg in self.segmenters.values():
                seg.flush()
            self.sources = []
            self._stop_evt.set()
        self.emit("recording", {"meeting_id": mid, "state": "finishing"})
        self.transcriber.drain()
        with self.lock:
            self.meeting_id = None
        self.store.update_meeting(mid, status="done", end_ts=time.time())
        self.emit("recording", {"meeting_id": mid, "state": "stopped"})
        return mid

    # ---------- audio path ----------
    def _on_audio(self, name, samples):
        w = self.writers.get(name)
        if w:
            w.write(samples, time.time())
        if name == "me":
            if len(samples) and float(np.abs(samples).max()) < 0.003:
                self.mic_silent_since = self.mic_silent_since or time.time()
            else:
                self.mic_silent_since, self.mic_warned = None, False
        seg = self.segmenters.get(name)
        if seg:
            seg.feed(samples)

    def _on_segment(self, source, start, end, samples):
        self.last_speech = time.time()  # for auto-stop after a long silence
        if self.meeting_id:
            previous = " ".join(r[2] for r in self.recent[-3:])
            prompt = glossary.whisper_prompt(self.title, self.attendees, previous)
            self.transcriber.submit({"meeting_id": self.meeting_id, "source": source, "start": start, "end": end,
                                     "audio": samples, "prompt": prompt})

    def _on_text(self, job, text):
        text = glossary.apply_corrections(text)  # the user's learned fixes, live too
        now = time.time()
        src = job["source"]
        if job["meeting_id"] != self.meeting_id:
            # Transcribed after its meeting ended (slow queue): saved, but kept out of the new meeting's echo
            # removal and recall.
            self.store.add_segment(job["meeting_id"], src, job["start"], job["end"], text)
            return
        # Without headphones the mic also picks up the speakers: drop "me" lines that echo "them".
        for t, s, txt, sid in list(self.recent):
            if now - t > 20 or s == src:
                continue
            if difflib.SequenceMatcher(None, txt.lower(), text.lower()).ratio() > 0.65:
                if src == "me":
                    return
                self.store.delete_segment(sid)
                self.recent.remove((t, s, txt, sid))
                self.emit("segment_removed", {"meeting_id": job["meeting_id"], "id": sid})
        seg = self.store.add_segment(job["meeting_id"], src, job["start"], job["end"], text)
        self.recent.append((now, src, text, seg["id"]))
        self.recent = [r for r in self.recent if now - r[0] < 300]
        self.emit("transcript", seg)

    # ---------- live UI + recall ----------
    def _ticker(self):
        last_recall = time.time()
        recall_busy = threading.Event()
        while not self._stop_evt.wait(0.12):
            self.emit("levels", {k: round(min(1.0, s.level * 12), 3) for k, s in self.segmenters.items()})
            try:
                self._watchdog()
            except Exception:
                traceback.print_exc()
            s = config.get()
            if (s["recall_enabled"] or s.get("suggestions_enabled", True)) and time.time() - last_recall > s["recall_interval_s"] and not recall_busy.is_set():
                last_recall = time.time()
                recall_busy.set()

                def run():
                    try:
                        self._recall()
                    except Exception:
                        traceback.print_exc()
                    finally:
                        recall_busy.clear()

                threading.Thread(target=run, daemon=True).start()

    def _recall(self):
        mid = self.meeting_id
        if not mid:
            return
        s = config.get()
        now = time.time()
        text = " ".join(r[2] for r in self.recent if now - r[0] < 150)
        if len(text) < 200:
            return
        recent = " ".join(r[2] for r in self.recent if now - r[0] < 90)
        meeting = self.store.get_meeting(mid)
        res = check_recall(text, recent, self.knowledge, {meeting.get("obsidian_path")} | self.shown_refs, s)
        if not res:
            self._last_doubt = None
            return
        doubt = res["doubt"]
        if res["found"]:
            hit, message = res["found"]
            self.shown_refs.add(hit["ref"])
            self._suggested.append(doubt["pregunta"])  # answered: no suggestion for it later
            if self.meeting_id == mid and s["recall_enabled"]:
                self.emit("recall", {"meeting_id": mid, "ref": hit["ref"], "title": hit["title"], "date": hit["date"],
                                     "kind": hit["kind"], "message": message, "doubt": doubt["pregunta"],
                                     "score": hit["score"]})
            return
        if s.get("suggestions_enabled", True):
            self._maybe_suggest(mid, doubt, text, res["hits"], s)

    def _reset_suggestions(self):
        self._last_doubt = None  # (time, question) of the previous check's doubt
        self._suggested = []  # questions already suggested on (or answered by recall)
        self._suggestions = 0
        self._last_suggestion = 0.0

    def _maybe_suggest(self, mid, doubt, text, hits, s):
        """A suggestion for a doubt or debate the meeting is stuck on. Rare on purpose (see SUGGEST_*)."""
        now, q = time.time(), doubt["pregunta"]
        prev, self._last_doubt = self._last_doubt, (now, q)
        if doubt["importancia"] < SUGGEST_MIN_IMPORTANCE:
            return
        if self._suggestions >= SUGGEST_MAX or now - self._last_suggestion < SUGGEST_COOLDOWN_S:
            return
        if any(_similar(q, old) >= SAME_DOUBT for old in self._suggested[-6:]):
            return  # already helped with this one (or recall answered it)
        persistent = bool(prev and now - prev[0] < 3 * s["recall_interval_s"] and _similar(q, prev[1]) >= SAME_DOUBT)
        blocking = doubt["atascados"] and doubt["importancia"] >= 5
        if not (persistent or blocking):
            return  # wait: most doubts get answered in the conversation within a minute
        sug = suggest(doubt, text, hits[:3], s["fast_llm_model"])
        self._suggested.append(q)
        if not sug or self.meeting_id != mid:
            return
        self._suggestions += 1
        self._last_suggestion = now
        self._last_doubt = None
        print(f"sugerencia en {mid}: {q}", flush=True)
        self.emit("suggestion", {"meeting_id": mid, "doubt": q, "tipo": doubt["tipo"], **sug})
