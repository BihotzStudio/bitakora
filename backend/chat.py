"""Ask questions about your meetings: one meeting (notes + full transcript) or all of them (semantic search)."""
import re
from datetime import datetime
from pathlib import Path

import config
import llm
import notes
import obsidian
import speakers

SYSTEM = """Eres el asistente de las reuniones del usuario (reuniones técnicas en español con términos en inglés).
Respondes en español usando SOLO la información del contexto que se te da. Si la respuesta no está en el contexto, dilo claramente.
- Sé concreto: decisiones, cifras, nombres, fechas, responsables.
- Mantén los términos técnicos en inglés tal cual; pon en `código` identificadores, endpoints o comandos.
- Cita las fuentes con [n] usando la numeración del contexto.
- Usa Markdown breve (viñetas cuando ayuden). No repitas la pregunta."""

_TASK_RE = re.compile(r"^\s*[-*]\s+\[ \]\s+(.+)$", re.M)


def _date(ts):
    return datetime.fromtimestamp(ts).strftime("%d/%m/%Y %H:%M")


def _meeting_by_ref(store):
    """Maps vault note/transcript paths to meetings, so search hits can link back to the app."""
    by_stem = {}
    for m in store.list_meetings():
        if m.get("obsidian_path"):
            by_stem[Path(m["obsidian_path"]).stem] = m
    return lambda ref: by_stem.get(Path(ref).stem)


def _topics(m):
    return [t.get("nombre", "") if isinstance(t, dict) else str(t) for t in (m.get("meta") or {}).get("temas") or []]


def scopes(store):
    """People and topics that can scope a question, with how many meetings each has (most first)."""
    people, topics = {}, {}
    labels = {"yo", "ellos", "responsable", (config.get()["user_name"] or "").lower()}
    for m in store.list_meetings():
        full = store.get_meeting(m["id"])
        for p in set(full.get("attendees") or []) | set((full.get("meta") or {}).get("personas") or []):
            if p.lower() not in labels and not re.match(r"persona \d+$", p, re.I):
                people[p] = people.get(p, 0) + 1
        for t in set(_topics(full)):
            if t:
                topics[t] = topics.get(t, 0) + 1
    rank = lambda d: [{"name": k, "count": v} for k, v in sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))]  # noqa: E731
    return {"people": rank(people), "topics": rank(topics)}


def scoped_meetings(store, meeting_ids=None, person=None, topic=None):
    """Meetings a question is limited to: picked by hand, with a person, or about a topic (newest first)."""
    out = []
    for m in store.list_meetings():
        if meeting_ids and m["id"] not in meeting_ids:
            continue
        full = store.get_meeting(m["id"])
        if person:
            names = (full.get("attendees") or []) + ((full.get("meta") or {}).get("personas") or [])
            if not any(speakers.same_person(person, n) or speakers.same_person(n, person) for n in names):
                continue
        if topic and topic.lower() not in (t.lower() for t in _topics(full)):
            continue
        out.append(full)
    return out


def _build_many(meetings, budget):
    """Notes of several meetings, newest first, until the context is full."""
    sources, blocks, used = [], [], 0
    for m in meetings:
        body = notes.strip_sources(m.get("enhanced_md") or m.get("notes_md") or "")
        block = (f"[{len(sources) + 1}] Reunión «{m['title']}» ({_date(m['start_ts'])})\n"
                 f"Asistentes: {', '.join(m.get('attendees') or []) or '—'}\nResumen: {m.get('summary') or '—'}\n{body}")
        if used + len(block) > budget:
            if blocks:
                break
            block = block[:budget]
        sources.append({"n": len(sources) + 1, "title": m["title"], "date": _date(m["start_ts"]),
                        "meeting_id": m["id"], "kind": "meeting"})
        blocks.append(block)
        used += len(block)
    return "\n\n".join(blocks) or "(No hay reuniones con notas en este ámbito.)", sources


def build(store, knowledge, question, meeting_id=None, meeting_ids=None, person=None, topic=None):
    """Returns (context_text, sources). sources: [{n, title, date, meeting_id?, ref?, kind}]"""
    s = config.get()
    me = s["user_name"] or "Yo"
    budget = max(12000, (s["llm_ctx"] - 5000) * 3)
    if meeting_id:
        m = store.get_meeting(meeting_id)
        transcript = notes.format_transcript(store.segments(meeting_id), m["start_ts"], me)
        notes_md = m.get("enhanced_md") or m.get("notes_md") or ""
        room = budget - len(notes_md) - 500
        if len(transcript) > room:  # keep the start and the end; the middle is summarized in the notes
            transcript = transcript[:room // 2] + "\n\n[…]\n\n" + transcript[-room // 2:]
        ctx = (f"[1] Reunión «{m['title']}» ({_date(m['start_ts'])})\n"
               f"Asistentes: {', '.join(m.get('attendees') or []) or '—'}\n\n"
               f"## Notas\n{notes_md}\n\n## Transcripción\n{transcript}")
        return ctx, [{"n": 1, "title": m["title"], "date": _date(m["start_ts"]), "meeting_id": meeting_id, "kind": "meeting"}]

    if meeting_ids or person or topic:
        if meeting_ids and len(meeting_ids) == 1:
            return build(store, knowledge, question, meeting_id=meeting_ids[0])
        return _build_many(scoped_meetings(store, meeting_ids, person, topic), budget)

    find_meeting = _meeting_by_ref(store)
    meetings_dir = str(obsidian.vault() / obsidian.MEETINGS)
    sources, blocks = [], []
    for h in knowledge.search(question, k=10):
        m = find_meeting(h["ref"])
        kind = "transcript" if f"\\{obsidian.TRANSCRIPTS}\\" in h["ref"] else (
            "meeting" if h["ref"].startswith(meetings_dir) else "doc")
        n = len(sources) + 1
        label = {"meeting": "Notas de reunión", "transcript": "Transcripción", "doc": "Documento"}[kind]
        sources.append({"n": n, "title": m["title"] if m else h["title"], "date": h["date"], "kind": kind,
                        "meeting_id": m["id"] if m else None, "ref": h["ref"]})
        blocks.append(f"[{n}] {label} «{sources[-1]['title']}» ({h['date']}):\n{h['text']}")

    # Overview so it can answer "what meetings did I have…" or "what is still pending".
    recent = store.list_meetings()[:30]
    overview = "\n".join(f"- {_date(m['start_ts'])} · {m['title']}" + (f": {m['summary']}" if m.get("summary") else "")
                         for m in recent)
    tasks = []
    for m in recent:
        full = store.get_meeting(m["id"])
        tasks += [f"- {t.strip()} (reunión «{m['title']}», {_date(m['start_ts'])[:10]})"
                  for t in _TASK_RE.findall(full.get("enhanced_md") or "")]
    ctx = ("## Fragmentos relevantes\n" + "\n\n".join(blocks) +
           "\n\n## Reuniones recientes\n" + overview +
           "\n\n## Próximos pasos abiertos\n" + ("\n".join(tasks[:60]) or "—"))
    return ctx[:budget], sources


def answer(store, knowledge, question, history=None, meeting_id=None, meeting_ids=None, person=None, topic=None):
    """Yields ('sources', list) once, then ('delta', text) chunks."""
    ctx, sources = build(store, knowledge, question, meeting_id, meeting_ids, person, topic)
    yield "sources", sources
    msgs = [{"role": "system", "content": SYSTEM + "\n" + notes.profile_line()}]
    for h in (history or [])[-6:]:
        if h.get("role") in ("user", "assistant") and h.get("content"):
            msgs.append({"role": h["role"], "content": h["content"]})
    msgs.append({"role": "user", "content": f"# Contexto\n{ctx}\n\n# Pregunta\n{question}"})
    for delta in llm.stream(msgs, max_tokens=1500):
        yield "delta", delta
