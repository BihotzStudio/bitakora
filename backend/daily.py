"""Daily journal: one page per day summarizing all of that day's meetings (app + Obsidian Diario/)."""
import re
from datetime import date as Date, datetime, timedelta
from pathlib import Path

import config
import llm
import obsidian
from notes import DISCRETION, strip_media

DAILY = obsidian.DAILY
WEEKDAYS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]

SYSTEM = """Escribes el diario de trabajo del usuario: una página que resume su día (reuniones técnicas, sus tareas y sus notas;
español con términos técnicos en inglés). Recibes las reuniones del día, su lista de TODO (con lo completado y lo pendiente,
y cuántos días lleva pendiente cada tarea), sus notas del día y los diarios de los días anteriores como contexto.
Devuelve SOLO Markdown con estas secciones, omitiendo las que no tengan contenido:

## Resumen del día
3-5 frases: lo más importante del día en conjunto (reuniones y trabajo), qué avanzó y qué preocupa. Menciona
continuidad con días anteriores solo si está en la lista comprobada.

## Reuniones
Para cada reunión, en orden: `### HH:MM · Título` y 2-4 viñetas con lo esencial (decisiones, conclusiones, problemas).

## Mis tareas
`**Completadas**:` lo que el usuario marcó hoy como hecho (omite este apartado si no completó nada).
`**Pendientes**:` lo que sigue abierto. Solo para las que llevan más de un día pendientes indica cuánto
("desde el 25/10 · 3 días"); no añadas nada a las de hoy. Usa viñetas normales `- `, no casillas. No inventes tareas.

## Decisiones
Viñetas con las decisiones tomadas en el día (indica entre paréntesis de qué reunión).

## Pendiente de las reuniones
Próximos pasos que salieron de las reuniones, agrupados por responsable: `**Nombre**: tarea (reunión)`; los que no tienen
responsable claro, al final bajo `**Sin asignar**`. No repitas aquí lo que ya está en "Mis tareas".

## Evolución
2-4 viñetas comparando con días anteriores, usando SOLO: (a) los temas de la lista "Temas de hoy que ya salieron en días
anteriores (comprobado)", con su fecha, y (b) las tareas que llevan varios días pendientes. Para (a) explica qué cambia
hoy respecto a entonces si se ve en el contexto. Omite la sección si no hay ni (a) ni (b).
NUNCA afirmes que un tema "sigue" o "viene de" otro día si no está en esa lista: es un error grave.

## A tener en cuenta
Riesgos, bloqueos o dudas abiertas.

Reglas: no inventes nada; usa los días anteriores solo como contexto (no los resumas de nuevo); sé concreto (nombres,
cifras, sistemas); mantén los términos técnicos en inglés; no uses "Ellos" ni "Responsable" como nombre.
""" + DISCRETION

HISTORY_DAYS = 5


def day_bounds(day):
    """Local midnight to the next midnight (23 or 25 h on daylight-saving days)."""
    start = datetime.combine(day, datetime.min.time())
    return start.timestamp(), (start + timedelta(days=1)).timestamp()


def meetings_of(store, day):
    a, b = day_bounds(day)
    out = []
    for m in sorted(store.list_meetings(), key=lambda m: m["start_ts"]):
        if a <= m["start_ts"] < b and m["status"] == "done":
            full = store.get_meeting(m["id"])
            if full.get("enhanced_md") or full.get("summary"):
                out.append(full)
    return out


def _brief(m, limit=3500):
    when = datetime.fromtimestamp(m["start_ts"]).strftime("%H:%M")
    voices = [s["name"] for s in m.get("_speakers", []) if s.get("name")]
    people = ", ".join(dict.fromkeys([*(m.get("attendees") or []), *voices])) or "—"
    notes = (m.get("enhanced_md") or "")[:limit]
    return f"# {when} · {m['title']}\nAsistentes: {people}\nResumen: {m.get('summary') or '—'}\n\n{notes}"


def day_has_content(store, day):
    """A journal makes sense if the day had meetings with notes, or TODOs / notes in "Hoy"."""
    if meetings_of(store, day):
        return True
    dn = store.get_day_notes(day.isoformat())
    return bool(dn and (dn["todos"] or (dn["notes_md"] or "").strip()))


def _todos_block(day, dn):
    """TODO list with the day's state; ages are computed here so the model doesn't have to guess them."""
    if not dn or not dn["todos"]:
        return "—"
    lines = []
    for t in dn["todos"]:
        try:
            since = Date.fromisoformat(str(t.get("since") or day.isoformat())).isoformat()
        except ValueError:
            since = day.isoformat()
        age = (day - Date.fromisoformat(since)).days
        src = f" (de la reunión «{t['meeting_title']}»)" if t.get("meeting_title") else ""
        state = "HECHA HOY" if t.get("done") else (f"pendiente desde el {Date.fromisoformat(since):%d/%m} · {age + 1} días"
                                                   if age > 0 else "pendiente")
        lines.append(f"- [{state}] {t['text']}{src}")
    return "\n".join(lines)


def _topics(meeting):
    return [(t.get("nombre") if isinstance(t, dict) else str(t)).strip()
            for t in (meeting.get("meta") or {}).get("temas", []) if t]


def _same_topic(a, b):
    import difflib
    a, b = a.lower(), b.lower()
    return a == b or (len(a) > 4 and len(b) > 4 and (a in b or b in a)) or difflib.SequenceMatcher(None, a, b).ratio() >= 0.85


def _continuity(store, day, meetings):
    """Topics of today's meetings that also appeared in meetings of the previous days (computed, not guessed):
    [(today's topic, [(date, meeting title), ...])]."""
    today = [(t, m["title"]) for m in meetings for t in _topics(m)]
    if not today:
        return []
    start = day - timedelta(days=HISTORY_DAYS + 2)
    earlier = []
    for m in store.list_meetings():
        d = datetime.fromtimestamp(m["start_ts"]).date()
        if start <= d < day:
            full = store.get_meeting(m["id"])
            earlier += [(t, d, m["title"]) for t in _topics(full)]
    out = []
    for t in {t.lower(): t for t, _ in today}.values():  # each topic once, even if several meetings had it
        seen = sorted({(d, title) for et, d, title in earlier if _same_topic(t, et)})
        if seen:
            out.append((t, seen))
    return out


def _summary_of(md):
    """The "Resumen del día" paragraph of a previous journal (short context, not the whole page)."""
    m = re.search(r"##\s*Resumen del día\s*\n(.+?)(?:\n## |\Z)", md or "", re.S)
    return (m.group(1) if m else (md or "")[:400]).strip()[:500]


def _history_block(store, day, meetings):
    prev = store.dailies_before(day.isoformat(), HISTORY_DAYS)
    cont = _continuity(store, day, meetings)
    lines = ["## Temas de hoy que ya salieron en días anteriores (comprobado)"]
    lines += [f"- «{t}»: " + "; ".join(f"{d:%d/%m} en «{title}»" for d, title in seen) for t, seen in cont] or ["- Ninguno."]
    if prev:
        lines.append("\n## Resumen de los días anteriores")
        lines += [f"- {Date.fromisoformat(d['date']):%d/%m} ({WEEKDAYS[Date.fromisoformat(d['date']).weekday()]}): {_summary_of(d['md'])}"
                  for d in reversed(prev)]
    return "\n".join(lines) if (cont or prev) else None


def generate(store, day, io=None):
    """Writes the journal for `day` (a date): meetings, TODOs and notes of the day, with recent days as context.
    Returns the record dict, or None if the day had nothing to summarize."""
    if not day_has_content(store, day):
        return None
    meetings = meetings_of(store, day)
    for m in meetings:
        m["_speakers"] = store.speakers(m["id"])
    dn = store.get_day_notes(day.isoformat())
    parts = [f"Día: {WEEKDAYS[day.weekday()]} {day.strftime('%d/%m/%Y')}",
             "# REUNIONES DEL DÍA\n" + ("\n\n---\n\n".join(_brief(m) for m in meetings) if meetings else "Ninguna."),
             "# MI TODO DEL DÍA\n" + _todos_block(day, dn),
             "# MIS NOTAS DEL DÍA\n" + (((dn or {}).get("notes_md") or "").strip()[:3000] or "—")]
    history = _history_block(store, day, meetings)
    if history:
        parts.append("# CONTEXTO DE LOS DÍAS ANTERIORES\n" + history)
    md = llm.chat([
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": "\n\n".join(parts)},
    ], num_ctx=24576, max_tokens=3000, temperature=0.2)
    md = strip_media(md)  # text only: an image URL would be loaded by Obsidian
    md = re.sub(r"^\s*#\s+.*\n", "", md, count=1) if md.lstrip().startswith("# ") else md  # title is ours
    md = re.sub(r"(?m)^\s*[-*]\s*$\n?", "", md)  # empty bullets ("Completadas: -")
    md = re.sub(r"(?m)^\*\*Completadas:?\*\*:?\s*\n(?=\s*(\*\*|$|##))", "", md)  # heading left with nothing under it
    md = re.sub(r"\s*\((añadida|pendiente \(añadida) hoy\)\)?", "", md)
    prev_rec = store.get_daily(day.isoformat())
    path = write_obsidian(day, md, meetings, io, has_day_notes=bool(dn),
                          old_path=(prev_rec or {}).get("obsidian_path"))
    store.save_daily(day.isoformat(), md, [m["id"] for m in meetings], path)
    return store.get_daily(day.isoformat())


_LINKS_HEADER = "## Notas de las reuniones"


def parse_daily(text):
    """The journal body as edited in Obsidian (without frontmatter, title, day links and meeting links)."""
    text = re.sub(r"^---\n.*?\n---\n?", "", text, flags=re.S)
    lines = text.splitlines()
    while lines and (not lines[0].strip() or lines[0].startswith("# Diario") or lines[0].startswith(f"[[{DAILY}/")):
        lines.pop(0)
    body = "\n".join(lines)
    return body.split(f"\n{_LINKS_HEADER}", 1)[0].strip()


def write_obsidian(day, md, meetings, io=None, has_day_notes=False, old_path=None):
    """Diario/<año>/<mes>/<día>.md. A copy at an older location (before the year/month folders) is removed."""
    io = io or obsidian.PlainIO()
    path = obsidian.daily_path(day)
    links = [f"- {obsidian.wikilink(obsidian.daynote_path(day), 'Notas del día y TODO')}"] if has_day_notes else []
    for m in meetings:
        if m.get("obsidian_path"):
            label = f"{datetime.fromtimestamp(m['start_ts']):%H:%M} · {m['title']}"
            links.append(f"- {obsidian.wikilink(m['obsidian_path'], label)}")
    prev, nxt = neighbours(day)
    nav = nav_line(prev, nxt)
    text = (f"---\ntype: diario\nfecha: {day.isoformat()}\nreuniones: {len(meetings)}\ntags: [diario]\n---\n"
            f"# Diario · {day.strftime('%d/%m/%Y')}\n\n{nav}\n\n"
            f"{md.strip()}\n\n{_LINKS_HEADER}\n" + "\n".join(links) + "\n")
    io.write(path, text, "daily", day.isoformat())
    if old_path and Path(old_path) != path and Path(old_path).exists():
        io.remove(old_path)
    return str(path)


_JOURNAL = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# The ← → line under the title (also the old one, which pointed to the calendar days around).
_NAV = re.compile(r"^(\[\[Diario/[^\]]+\]\])?( · )?(\[\[Diario/[^\]]+\]\])?$")


def journal_days():
    root = obsidian.vault() / DAILY
    return sorted({Date.fromisoformat(p.stem) for p in root.rglob("*.md") if _JOURNAL.match(p.stem)}) \
        if root.is_dir() else []


def neighbours(day, days=None):
    """The journals written before and after `day` (weekends and days without meetings have none)."""
    days = days if days is not None else journal_days()
    before = [d for d in days if d < day]
    after = [d for d in days if d > day]
    return (before[-1] if before else None), (after[0] if after else None)


def nav_line(prev, nxt):
    parts = []
    if prev:
        parts.append(obsidian.wikilink(obsidian.daily_path(prev), "← " + prev.strftime("%d/%m")))
    if nxt:
        parts.append(obsidian.wikilink(obsidian.daily_path(nxt), nxt.strftime("%d/%m") + " →"))
    return " · ".join(parts)


def relink_nav(retrack=None):
    """Points every journal's ← → line to the journals before and after it (a new journal changes its neighbours').
    Only that line is touched; retrack(path, text) keeps the sync from taking it for an edit. Returns files changed."""
    days = journal_days()
    changed = 0
    for d in days:
        path = obsidian.daily_path(d)
        if not path.exists():
            continue
        try:
            text = path.read_text("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        lines = text.split("\n")
        title = next((i for i, l in enumerate(lines) if l.startswith("# Diario")), None)
        if title is None:
            continue
        i = title + 1
        while i < len(lines) and not lines[i].strip():
            i += 1
        nav = nav_line(*neighbours(d, days))
        first = lines[i].strip() if i < len(lines) else ""
        if first.startswith("[[") and "Diario/" in first and not (first.startswith("[[Diario/") and _NAV.match(first)):
            continue  # a line of journal links in another shape: left as it is
        has_nav = first.startswith("[[Diario/")
        if not has_nav:
            # The first journal of a vault was written with no neighbours, so without a ← → line: add it under
            # the title (one blank line around it), leaving the journal's content as it is.
            if not nav:
                continue
            lines[title + 1:i] = ["", nav, ""]
        elif lines[i] == nav:
            continue
        elif nav:
            lines[i] = nav
        else:
            del lines[i]
        new = "\n".join(lines)
        path.write_text(new, "utf-8")
        if retrack:
            retrack(path, new)
        changed += 1
    return changed


def parse_day(s):
    return Date.fromisoformat(s) if s else Date.today()
