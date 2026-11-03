"""High-quality second pass: re-transcribes the saved audio of each track once the meeting has ended.

The live pass works on 2-5 s chunks so it can show text immediately; here Whisper gets the whole
recording, so every 30 s window has the previous text as context, plus the glossary as hotwords.
"""
import difflib
import gc
import re
import shutil
import time
import traceback
from collections import Counter

import config
import glossary
from transcriber import _HALLU_RE  # also loads the CUDA DLLs

SOURCES = ("me", "them")


def sessions(mid):
    """[(t0_epoch, {"me": path, "them": path})] — one entry per start/stop of the recording."""
    folder = config.AUDIO_DIR / mid
    found = {}
    for p in sorted(folder.glob("*_*.wav")) if folder.is_dir() else []:
        ms, name = p.stem.split("_", 1)
        if name in SOURCES and p.stat().st_size > 44:
            found.setdefault(int(ms), {})[name] = p
    return [(ms / 1000, tracks) for ms, tracks in sorted(found.items())]


def has_audio(mid):
    return bool(sessions(mid))


def load_model(name=None):
    from faster_whisper import WhisperModel
    name = name or config.get()["final_model"]
    import models
    models.wait_ready(name)
    if config.get()["whisper_device"] == "cuda":
        try:
            return WhisperModel(name, device="cuda", compute_type="float16")
        except Exception:
            traceback.print_exc()
    return WhisperModel(name, device="cpu", compute_type="int8")


def options(meeting, use_glossary=True):
    lang = config.get()["language"]
    opts = dict(
        language=None if lang == "auto" else lang,
        beam_size=5,
        vad_filter=True,
        vad_parameters=dict(min_silence_duration_ms=600, speech_pad_ms=300),
        # Conditioning on the previous text made Whisper loop on a real 20-min meeting (the same sentence every
        # ~35 s). Without it each 30 s window stands alone; the glossary still reaches every window via hotwords.
        condition_on_previous_text=False,
        compression_ratio_threshold=2.2,  # stricter than default: repeated loops get re-decoded
        no_speech_threshold=0.6,
        word_timestamps=True,  # per-word speaker assignment
    )
    if use_glossary:
        # Names first (attendees, voices the user has named), then the user's glossary, then generic jargon.
        terms = list(dict.fromkeys([*meeting.get("attendees", []), *meeting.get("_names", []),
                                    *reversed(glossary.terms()), *glossary.BASE_TERMS]))
        opts["hotwords"] = ", ".join(terms)[:600]
        opts["initial_prompt"] = (f"Reunión técnica: {meeting['title']}. Hablamos en español "
                                  f"con términos técnicos en inglés.")
    return opts


_REPEAT_RE = re.compile(r"((?<![\w¡¿])[¡¿]?\w[\w¡!¿?,.' ]{0,38}?)(?:[\s,.;]*\1){2,}", re.I)


def collapse_repeats(text):
    """'¡Vale! ¡Vale! ¡Vale! ¡Vale!' -> '¡Vale!' (3+ consecutive repetitions of the same phrase)."""
    prev = None
    while prev != text:
        prev = text
        text = _REPEAT_RE.sub(lambda m: m.group(1), text)
    return re.sub(r"\s{2,}", " ", text).strip()


def transcribe_track(model, samples, offset, source, opts):
    """samples: float32 16 kHz; offset: epoch time of samples[0]. Returns segment dicts."""
    segs, _ = model.transcribe(samples, **opts)
    out = []
    for s in segs:
        text = collapse_repeats(s.text.strip())
        if not text or _HALLU_RE.match(text) or s.no_speech_prob > 0.8:
            continue
        text = glossary.apply_corrections(text)
        seg = {"source": source, "start": offset + s.start, "end": offset + s.end, "text": text}
        if s.words:  # word timings let us split a segment where the speaker changes
            seg["words"] = [(offset + w.start, offset + w.end, w.word) for w in s.words]
        out.append(seg)
    return out


def split_by_speaker(seg, turns, t0, keymap):
    """Assigns a voice to every word and cuts the segment where the voice changes.
    Whisper segments often span two people in a quick exchange ("¿vale? — Sí, comparte")."""
    words = seg.get("words")
    if not words:
        lid = speakers_at(turns, seg["start"] - t0, seg["end"] - t0)
        return [{**seg, "speaker": keymap.get(lid)}] if lid in keymap else [seg]
    pieces, current = [], None
    for ws, we, w in words:
        lid = speakers_at(turns, ws - t0, we - t0)
        key = keymap.get(lid) if lid is not None else (current["speaker"] if current else None)
        if current is None or key != current["speaker"]:
            current = {"source": seg["source"], "start": ws, "end": we, "speaker": key, "words": []}
            pieces.append(current)
        current["words"].append(w)
        current["end"] = we
    # Smoothing: 1-2 words attributed to someone else in the middle of a turn are diarization jitter.
    for i in range(1, len(pieces) - 1):
        if len(pieces[i]["words"]) <= 2 and pieces[i - 1]["speaker"] == pieces[i + 1]["speaker"]:
            pieces[i]["speaker"] = pieces[i - 1]["speaker"]
    merged = []
    for p in pieces:
        if merged and merged[-1]["speaker"] == p["speaker"]:
            merged[-1]["words"] += p["words"]
            merged[-1]["end"] = p["end"]
        else:
            merged.append(p)
    # Voice changes are detected a bit late: 1-3 words after the last punctuation of a turn
    # ("…estamos muertos. Por" | "eso estábamos…") belong to the next speaker's sentence.
    for i in range(len(merged) - 1):
        ws = merged[i]["words"]
        last_punct = max((j for j, w in enumerate(ws) if re.search(r"[.?!…]$", w.strip())), default=None)
        if last_punct is not None and 1 <= len(ws) - 1 - last_punct <= 3:
            tail = ws[last_punct + 1:]
            merged[i]["words"] = ws[:last_punct + 1]
            merged[i + 1]["words"] = tail + merged[i + 1]["words"]
    out = []
    for p in merged:
        text = glossary.apply_corrections(collapse_repeats("".join(p.pop("words")).strip()))
        if not text:
            continue
        if not p["speaker"]:
            p.pop("speaker")
        out.append({**p, "text": text})
    return out


def speakers_at(turns, start, end):
    import speakers
    return speakers.speaker_at(turns, start, end)


def merge_utterances(segs, gap=1.2, max_len=40.0):
    """Joins consecutive Whisper segments of the same track (and same voice) into readable turns."""
    out = []
    for s in sorted(segs, key=lambda x: x["start"]):
        last = out[-1] if out else None
        if (last is not None and last["source"] == s["source"] and last.get("speaker") == s.get("speaker")
                and s["start"] - last["end"] <= gap and s["end"] - last["start"] <= max_len):
            last["text"] += " " + s["text"]
            last["end"] = s["end"]
        else:
            out.append(dict(s))
    return out


def drop_echo(segs, ratio=0.6):
    """Without headphones the mic re-records the speakers: drop 'me' turns that duplicate overlapping 'them' turns."""
    them = [s for s in segs if s["source"] == "them"]
    keep = []
    for s in segs:
        if s["source"] == "me":
            echo = any(t["start"] < s["end"] + 1 and s["start"] < t["end"] + 1 and
                       difflib.SequenceMatcher(None, s["text"].lower(), t["text"].lower()).ratio() > ratio
                       for t in them)
            if echo:
                continue
        keep.append(s)
    return keep


def looks_broken(final, live):
    """Sanity check against the live transcript: a final pass that lost much of the text or repeats itself
    (Whisper hallucination loop) must not replace it."""
    words = lambda segs: sum(len(s["text"].split()) for s in segs)
    if not final:
        return "sin texto"
    if live and words(final) < 0.7 * words(live):
        return f"{words(final)} palabras frente a {words(live)} en directo"
    sentences = [x.strip().lower() for s in final for x in re.split(r"(?<=[.?!])\s+", s["text"]) if len(x.split()) >= 6]
    repeated = [x for x, n in Counter(sentences).items() if n >= 3]
    if repeated:
        return f"frase repetida {Counter(sentences)[repeated[0]]} veces: «{repeated[0][:60]}…»"
    return None


def run(meeting, on_status=lambda m: None, model=None):
    """Transcribes all sessions of a meeting. Returns (segments, voices):
    merged, time-ordered segments ('them' ones carry a speaker key) and [{key, emb}] for each remote voice."""
    import audio
    import speakers
    own_model = model is None
    model = model or load_model()
    try:
        opts = options(meeting)
        all_segs = []
        tracks = [(t0, src, path) for t0, ts in sessions(meeting["id"]) for src, path in ts.items()]
        for i, (t0, src, path) in enumerate(tracks):
            on_status(f"Mejorando la transcripción ({i + 1}/{len(tracks)})…")
            all_segs += transcribe_track(model, audio.read_wav(path), t0, src, opts)
    finally:
        if own_model:
            del model
            gc.collect()

    voices = []  # global voices across sessions: {key, emb}
    if speakers.available():
        them = [(t0, path) for t0, ts in sessions(meeting["id"]) for src, path in ts.items() if src == "them"]
        for i, (t0, path) in enumerate(them):
            on_status(f"Identificando quién habla ({i + 1}/{len(them)})…")
            try:
                turns, local = speakers.diarize(audio.read_wav(path))
            except Exception:
                traceback.print_exc()
                continue
            keymap = {}
            earlier = list(voices)  # voices of the same session are already distinct: only match earlier sessions
            for lid, emb in local.items():
                match = max(earlier, key=lambda v: speakers.cos(v["emb"], emb), default=None)
                if match and speakers.cos(match["emb"], emb) >= speakers.MATCH_SESSION:
                    keymap[lid] = match["key"]
                else:
                    voices.append({"key": f"s{len(voices) + 1}", "emb": emb})
                    keymap[lid] = voices[-1]["key"]
            # Only this session's "them" segments: they start after t0 and before the next session.
            nxt = min((t for t, _ in them if t > t0), default=float("inf"))
            labelled = []
            for s in all_segs:
                if s["source"] == "them" and t0 <= s["start"] < nxt:
                    labelled += split_by_speaker(s, turns, t0, keymap)
                else:
                    labelled.append(s)
            all_segs = labelled
    for s in all_segs:
        s.pop("words", None)
    return merge_utterances(drop_echo(all_segs)), voices


def mixed_audio(meeting):
    """Path to a single WAV with both tracks mixed, on the meeting timeline (0 = meeting start_ts).
    Cached as mix.wav and rebuilt when a new recording session is added."""
    import wave
    import numpy as np
    import audio
    sess = sessions(meeting["id"])
    if not sess:
        return None
    mix_path = config.AUDIO_DIR / meeting["id"] / "mix.wav"
    newest = max(p.stat().st_mtime for _, tracks in sess for p in tracks.values())
    if mix_path.exists() and mix_path.stat().st_mtime >= newest:
        return mix_path
    sr = audio.TARGET_SR
    parts = []
    for t0, tracks in sess:
        tr = [audio.read_wav(p) for p in tracks.values()]
        n = max(len(x) for x in tr)
        mixed = np.zeros(n, dtype=np.float32)
        for x in tr:
            mixed[:len(x)] += x
        parts.append((max(0, int((t0 - meeting["start_ts"]) * sr)), mixed))
    out = np.zeros(max(off + len(x) for off, x in parts), dtype=np.float32)
    for off, x in parts:
        out[off:off + len(x)] += x
    with wave.open(str(mix_path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(sr)
        f.writeframes((np.clip(out, -1, 1) * 32767).astype(np.int16).tobytes())
    return mix_path


def cleanup_old_audio():
    """Deletes saved audio older than keep_audio_days (0 = keep forever)."""
    days = config.get()["keep_audio_days"]
    if not days or not config.AUDIO_DIR.is_dir():
        return
    limit = time.time() - days * 86400
    for folder in config.AUDIO_DIR.iterdir():
        if folder.is_dir() and max((p.stat().st_mtime for p in folder.iterdir()), default=0) < limit:
            shutil.rmtree(folder, ignore_errors=True)
