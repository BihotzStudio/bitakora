"""Who is speaking: diarization of the "them" track (sherpa-onnx, local) and voice profiles that remember names.

The system-audio track mixes every remote participant; diarization splits it into voices (Persona 1, 2…).
When the user names a voice, its embedding is stored as a profile and recognized in later meetings.
"""
import re

import numpy as np

import config

MODELS = config.APP_DIR / "models"
SEG_MODEL = MODELS / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
EMB_MODEL = MODELS / "wespeaker_en_voxceleb_resnet34_LM.onnx"
CLUSTER_THRESHOLD = 0.6  # tuned on a real Teams meeting: 0.5 over-splits, 0.7 merges two people
MIN_SPEAKER_SECONDS = 20  # voices with less total speech are folded into the closest one
# Measured on a real Teams call: two different people scored 0.866, the same person (two halves) 0.99.
# High thresholds on purpose: better to leave a voice unnamed than to put someone else's name on it.
MERGE_SAME = 0.92  # a 56-min call split one person into voices at 0.92-0.93; distinct people were 0.75-0.90
# Auto-naming from a saved profile: a different person scored 0.931 against a profile, real matches 0.98+.
MATCH_PROFILE = 0.95
MATCH_MARGIN = 0.03  # and clearly ahead of the second-best profile (two profiles at 0.932 / 0.927 is a guess)
MATCH_SESSION = 0.93  # same voice across recording sessions of one meeting


def available():
    return SEG_MODEL.exists() and EMB_MODEL.exists()


def _sherpa():
    import sherpa_onnx
    return sherpa_onnx


def _diarizer():
    so = _sherpa()
    cfg = so.OfflineSpeakerDiarizationConfig(
        segmentation=so.OfflineSpeakerSegmentationModelConfig(
            pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(SEG_MODEL)), num_threads=6),
        embedding=so.SpeakerEmbeddingExtractorConfig(model=str(EMB_MODEL), num_threads=6),
        clustering=so.FastClusteringConfig(num_clusters=-1, threshold=CLUSTER_THRESHOLD),
        min_duration_on=0.3, min_duration_off=0.5)
    return so.OfflineSpeakerDiarization(cfg)


def _extractor():
    so = _sherpa()
    return so.SpeakerEmbeddingExtractor(so.SpeakerEmbeddingExtractorConfig(model=str(EMB_MODEL), num_threads=6))


def _embed(extractor, samples, sr=16000):
    stream = extractor.create_stream()
    stream.accept_waveform(sr, samples)
    stream.input_finished()
    v = np.asarray(extractor.compute(stream), dtype=np.float32)
    return v / (np.linalg.norm(v) + 1e-9)


def cos(a, b):
    return float(np.dot(a, b))


def diarize(samples, sr=16000):
    """Runs _diarize in a separate process (diarize_worker.py): sherpa-onnx holds the GIL while it computes, which
    froze the whole backend (API, WebSocket, UI) for minutes on long meetings."""
    import pickle
    import subprocess
    import sys
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory(dir=config.APP_DIR) as tmp:
        src, out = Path(tmp) / "samples.npy", Path(tmp) / "result.pickle"
        np.save(src, np.asarray(samples, dtype=np.float32))
        r = subprocess.run([sys.executable, str(Path(__file__).with_name("diarize_worker.py")), str(src), str(out)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           cwd=str(Path(__file__).parent), creationflags=0x08000000)
        if r.returncode != 0:
            raise RuntimeError(f"La separación de voces falló: {r.stderr.strip()[-500:]}")
        with open(out, "rb") as f:
            return pickle.load(f)


def _diarize(samples, sr=16000):
    """Returns (turns, voices): turns = [(start_s, end_s, local_id)], voices = {local_id: embedding}.
    Tiny voices are folded into the most similar big one."""
    res = _diarizer().process(samples).sort_by_start_time()
    turns = [(r.start, r.end, r.speaker) for r in res]
    if not turns:
        return [], {}
    extractor = _extractor()
    voices, total = {}, {}
    for spk in {t[2] for t in turns}:
        mine = sorted((t for t in turns if t[2] == spk), key=lambda t: t[1] - t[0], reverse=True)
        total[spk] = sum(e - s for s, e, _ in mine)
        clip, got = [], 0.0  # up to ~40 s of that voice's longest turns
        for s, e, _ in mine:
            clip.append(samples[int(s * sr):int(e * sr)])
            got += e - s
            if got > 40:
                break
        voices[spk] = _embed(extractor, np.concatenate(clip))
    # Clustering over-splits one person into several voices (Teams' codec makes everyone sound alike):
    # merge voices that are as similar as the same person (≥ MERGE_SAME), most similar pair first.
    while len(voices) > 1:
        a, b = max(((x, y) for x in voices for y in voices if x < y), key=lambda p: cos(voices[p[0]], voices[p[1]]))
        if cos(voices[a], voices[b]) < MERGE_SAME:
            break
        keep, drop = (a, b) if total[a] >= total[b] else (b, a)
        v = voices[keep] * total[keep] + voices[drop] * total[drop]
        voices[keep] = v / (np.linalg.norm(v) + 1e-9)
        total[keep] += total.pop(drop)
        del voices[drop]
        turns = [(s, e, keep if k == drop else k) for s, e, k in turns]
    big = [k for k in voices if total[k] >= MIN_SPEAKER_SECONDS] or [max(total, key=total.get)]
    remap = {k: (k if k in big else max(big, key=lambda b: cos(voices[k], voices[b]))) for k in voices}
    turns = [(s, e, remap[k]) for s, e, k in turns]
    return turns, {k: voices[k] for k in big}


def speaker_at(turns, start, end, max_gap=2.0):
    """Local voice id with the most overlap with [start, end] (seconds in the same timeline as turns).
    Words that fall in a gap between turns go to the nearest turn (within max_gap seconds)."""
    best, best_ov = None, 0.0
    for s, e, k in turns:
        ov = min(e, end) - max(s, start)
        if ov > best_ov:
            best, best_ov = k, ov
    if best is None and turns:
        mid = (start + end) / 2
        dist, k = min((max(s - mid, mid - e, 0.0), k) for s, e, k in turns)
        if dist <= max_gap:
            best = k
    return best


def same_person(profile_name, person):
    """A saved voice name ("Ana", "Ana García") refers to a participant ("Ana García López")."""
    a, b = profile_name.lower().split(), person.lower().split()
    return bool(a) and b[:len(a)] == a


def name_voices(voices, profiles, people):
    """{key: name or None} for this meeting's voices, and [(name, emb)] to learn as new profiles.
    With the participant list known (Teams call, calendar), only their saved voices are candidates.
    A call with one other participant and one voice: that voice is them."""
    if people:
        profiles = [p for p in profiles if any(same_person(p[0], n) for n in people)]
    names = {v["key"]: match_profile(v["emb"], profiles) for v in voices}
    learn = []
    if len(people) == 1 and len(voices) == 1 and not names[voices[0]["key"]]:
        person = people[0]
        name = next((p for p, _ in profiles if same_person(p, person)), None) or _short(person)
        names[voices[0]["key"]] = name
        learn.append((name, voices[0]["emb"]))
    return names, learn


TEAMS_MIN_SAMPLES = 4  # active-speaker samples (~1.5 s apart) a voice needs before taking a name from Teams
TEAMS_MIN_SHARE = 0.6  # and that name must be most of what Teams showed while that voice spoke


def names_from_teams(segments, timeline, me=None):
    """{voice key: name} from who Teams showed as speaking while each voice talked (like Granola's speaker tags).
    segments: final 'them' segments with a speaker key; timeline: [(ts, name)]."""
    me = (me or "").lower()
    timeline = [(t, n) for t, n in timeline if n.lower() != me]
    votes = {}
    for seg in segments:
        if seg.get("source") != "them" or not seg.get("speaker"):
            continue
        for t, n in timeline:
            if seg["start"] <= t <= seg["end"]:
                votes.setdefault(seg["speaker"], {}).setdefault(n, 0)
                votes[seg["speaker"]][n] += 1
    out = {}
    for key, counts in votes.items():
        name, n = max(counts.items(), key=lambda kv: kv[1])
        if n >= TEAMS_MIN_SAMPLES and n / sum(counts.values()) >= TEAMS_MIN_SHARE:
            out[key] = _short(name)
    # Two voices given the same name: keep it only on the one with more evidence.
    best = {}
    for key, name in out.items():
        if name not in best or max(votes[key].values()) > max(votes[best[name]].values()):
            best[name] = key
    return {k: n for k, n in out.items() if best[n] == k}


def _short(full):
    """«Ana García López (Externo)» → «Ana García»."""
    return " ".join(re.sub(r"\(.*?\)", " ", full).split()[:2])


def match_profile(emb, profiles):
    """profiles: [(name, embedding)]. Returns the name of the best match above MATCH_PROFILE and at least
    MATCH_MARGIN ahead of the runner-up, or None."""
    scored = sorted(((cos(emb, v), name) for name, v in profiles), reverse=True)
    if not scored:
        return None
    score, name = scored[0]
    runner_up = scored[1][0] if len(scored) > 1 else -1.0
    return name if score >= MATCH_PROFILE and score - runner_up >= MATCH_MARGIN else None
