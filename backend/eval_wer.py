"""Measure transcription accuracy (WER) on a hand-corrected excerpt of a real meeting.

1) Export an excerpt to correct by hand (writes %APPDATA%/Bitakora/eval/<id>_<start>-<end>.txt):
     python eval_wer.py export <meeting_id> 12:00 17:00
2) Edit that file so the text is exactly what was said (keep the "# " header lines).
3) Compare the live transcript, the saved final one and several re-transcription configs:
     python eval_wer.py run <file.txt> [--configs live,final,turbo,large-v3,large-v3-noglossary,large-v3-batched]
"""
import argparse
import re
import sys
import time
import unicodedata
from collections import Counter
from pathlib import Path

import jiwer

import audio
import config
import finalpass
from store import Store

CONFIGS = {
    # name: (model, use_glossary, batched)
    "turbo": ("large-v3-turbo", True, False),
    "large-v3": ("large-v3", True, False),
    "large-v3-noglossary": ("large-v3", False, False),
    "large-v3-batched": ("large-v3", True, True),
}
_LINE_PREFIX = re.compile(r"^\s*\[\d+:\d+\]\s*[^:]{1,40}:\s*")


def clock(s):
    m, sec = s.split(":")
    return int(m) * 60 + int(sec)


def fmt(sec):
    sec = max(0, int(sec))
    return f"{sec // 60:02d}:{sec % 60:02d}"


def normalize(text):
    """Lowercase, no punctuation, no accents: we measure words, not spelling details like tildes."""
    text = unicodedata.normalize("NFD", text.lower())
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    text = re.sub(r"[^\w\s']", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def in_window(segs, a, b):
    return [s for s in segs if a <= s["start"] < b]


def export(store, mid, start, end):
    m = store.get_meeting(mid)
    if not m:
        sys.exit(f"Reunión {mid} no encontrada")
    a, b = m["start_ts"] + clock(start), m["start_ts"] + clock(end)
    segs = in_window(store.segments(mid), a, b)
    me = config.get()["user_name"] or "Yo"
    config.EVAL_DIR.mkdir(parents=True, exist_ok=True)
    path = config.EVAL_DIR / f"{mid}_{start.replace(':', '')}-{end.replace(':', '')}.txt"
    lines = [
        f"# meeting: {mid}", f"# window: {start}-{end}", f"# title: {m['title']}",
        "# Corrige el texto para que sea EXACTAMENTE lo que se dijo (palabra por palabra, sin resumir).",
        "# Puedes dejar las marcas [mm:ss] Nombre: — se ignoran al medir. No borres estas líneas con #.",
        "",
    ]
    lines += [f"[{fmt(s['start'] - m['start_ts'])}] {me if s['source'] == 'me' else 'Ellos'}: {s['text']}" for s in segs]
    path.write_text("\n".join(lines) + "\n", "utf-8")
    print(path)


def read_reference(path):
    header, body = {}, []
    for line in Path(path).read_text("utf-8").splitlines():
        if line.startswith("#"):
            k, _, v = line[1:].partition(":")
            header[k.strip()] = v.strip()
        elif line.strip():
            body.append(_LINE_PREFIX.sub("", line))
    return header, " ".join(body)


def hypothesis_from_audio(m, a, b, model, use_glossary, batched):
    opts = finalpass.options(m, use_glossary)
    if batched:
        from faster_whisper import BatchedInferencePipeline
        model = BatchedInferencePipeline(model=model)
        opts.pop("condition_on_previous_text", None)
        opts["batch_size"] = 8
    segs = []
    for t0, tracks in finalpass.sessions(m["id"]):
        for src, path in tracks.items():
            clip = audio.read_wav(path, a - t0, b - t0)
            if len(clip) > audio.TARGET_SR:
                segs += finalpass.transcribe_track(model, clip, max(a, t0), src, opts)
    segs = finalpass.merge_utterances(finalpass.drop_echo(segs))
    return " ".join(s["text"] for s in segs)


def score(ref, hyp):
    r, h = normalize(ref), normalize(hyp)
    out = jiwer.process_words(r, h)
    subs = Counter()
    for chunk in out.alignments[0]:
        if chunk.type == "substitute":
            rw = " ".join(out.references[0][chunk.ref_start_idx:chunk.ref_end_idx])
            hw = " ".join(out.hypotheses[0][chunk.hyp_start_idx:chunk.hyp_end_idx])
            subs[f"{rw} → {hw}"] += 1
    return out.wer, out.substitutions, out.deletions, out.insertions, subs


def run(store, ref_path, configs):
    header, ref = read_reference(ref_path)
    mid = header["meeting"]
    start, end = header["window"].split("-")
    m = store.get_meeting(mid)
    a, b = m["start_ts"] + clock(start), m["start_ts"] + clock(end)
    print(f"Referencia: {len(normalize(ref).split())} palabras · {m['title']} · {start}-{end}\n")
    results = []
    models = {}
    for name in configs:
        t = time.time()
        if name == "live":
            hyp = " ".join(s["text"] for s in in_window(store.segments(mid, "live"), a, b))
        elif name == "final":
            hyp = " ".join(s["text"] for s in in_window(store.segments(mid, "final"), a, b))
        else:
            if not finalpass.has_audio(mid):
                print(f"{name}: sin audio guardado para esta reunión")
                continue
            model_name, use_glossary, batched = CONFIGS[name]
            if model_name not in models:
                models.clear()  # one model in VRAM at a time
                models[model_name] = finalpass.load_model(model_name)
            hyp = hypothesis_from_audio(m, a, b, models[model_name], use_glossary, batched)
        if not hyp.strip():
            print(f"{name}: sin texto")
            continue
        wer, s, d, i, subs = score(ref, hyp)
        results.append((wer, name))
        print(f"== {name}: WER {wer:.1%} (sust {s}, omis {d}, inserc {i}) · {time.time() - t:.0f}s")
        for pair, n in subs.most_common(8):
            print(f"     {n}× {pair}")
    print("\nRanking:")
    for wer, name in sorted(results):
        print(f"  {wer:6.1%}  {name}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("meeting_id")
    e.add_argument("start")
    e.add_argument("end")
    r = sub.add_parser("run")
    r.add_argument("reference")
    r.add_argument("--configs", default="live,final,turbo,large-v3,large-v3-noglossary,large-v3-batched")
    args = p.parse_args()
    store = Store()
    if args.cmd == "export":
        export(store, args.meeting_id, args.start, args.end)
    else:
        run(store, args.reference, [c.strip() for c in args.configs.split(",") if c.strip()])


if __name__ == "__main__":
    main()
