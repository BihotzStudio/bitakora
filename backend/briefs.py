"""Pre-meeting briefs: what was said last time with the same people or in the same recurring meeting.

Like Granola's briefs, but written locally from the user's own past meetings (no web search)."""
import re
from datetime import datetime

import config
import llm
import notes
import speakers

MAX_SOURCES = 4

SYSTEM = """Preparas al usuario para una reunión que va a empezar. Recibes las notas de reuniones anteriores con las mismas
personas o del mismo tema. Devuelve SOLO de 2 a 4 viñetas Markdown (`- `), muy breves:
lo último que se trató, lo que quedó pendiente (y de quién) y lo que conviene tener en cuenta hoy.
Indica entre paréntesis la fecha de la reunión de la que sale cada punto (p. ej. «(28/10)»).
No inventes nada que no esté en las notas. Si no hay nada útil, devuelve exactamente: - Sin contexto previo relevante.
""" + notes.DISCRETION

_NORM = re.compile(r"[\W\d_]+")


def _key(title):
    """'Sync TL #12 (semana 44)' and 'Sync TL #13' → 'sync tl semana' / 'sync tl': recurring meeting names."""
    return " ".join(_NORM.sub(" ", (title or "").lower()).split()[:4])


def related(store, event, me=None):
    """Past meetings with notes that share the event's title (recurring) or any of its attendees, newest first."""
    me = (me or config.get()["user_name"] or "").lower()
    people = [a for a in event.get("attendees") or [] if a and a.lower() != me]
    key = _key(event.get("title"))
    scored = []
    for m in store.list_meetings():
        if m["start_ts"] >= event["start_ts"] - 60 or m["status"] == "recording":
            continue
        same_title = bool(key) and _key(m["title"]) == key
        shared = [p for p in people if any(speakers.same_person(p, a) or speakers.same_person(a, p)
                                           for a in m.get("attendees") or [])]
        if same_title or shared:
            scored.append((2 * same_title + len(shared), m["start_ts"], m))
    scored.sort(key=lambda x: (x[0] >= 2, x[1]), reverse=True)  # the same recurring meeting first, then newest
    out = []
    for _, _, m in scored:
        full = store.get_meeting(m["id"])
        if full.get("enhanced_md"):
            out.append(full)
        if len(out) >= MAX_SOURCES:
            break
    return out


def generate(store, event):
    """Writes (and caches) the brief for a calendar event. Returns {md, sources} or None without prior meetings."""
    past = related(store, event)
    if not past:
        return None
    blocks = []
    for m in past:
        when = datetime.fromtimestamp(m["start_ts"]).strftime("%d/%m/%Y")
        body = notes.strip_sources(m["enhanced_md"])[:3500]
        blocks.append(f"### {m['title']} ({when})\nResumen: {m.get('summary') or ''}\n{body}")
    s = config.get()
    md = llm.chat([
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"{notes.profile_line()}Próxima reunión: {event['title']} "
                                    f"({datetime.fromtimestamp(event['start_ts']).strftime('%d/%m/%Y %H:%M')})\n"
                                    f"Asistentes: {', '.join(event.get('attendees') or []) or 'desconocidos'}\n\n"
                                    + "\n\n".join(blocks)},
    ], model=s["fast_llm_model"], num_ctx=8192, max_tokens=500)
    md = notes.strip_media(md).strip()
    sources = [{"meeting_id": m["id"], "title": m["title"], "start_ts": m["start_ts"]} for m in past]
    store.save_brief(event["id"], md, sources)
    return {"md": md, "sources": sources}
