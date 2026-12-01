"""Day notes ("Hoy"): a TODO list carried over day to day, plus free notes distilled into the vault at day's end."""
import re
import uuid
from datetime import date as Date, datetime
from pathlib import Path

import llm
import obsidian
from notes import DISCRETION

FOLDER = obsidian.DAYNOTES

SYSTEM = """Revisas las notas personales que el usuario tomó durante su día de trabajo (desarrollo y gestión técnica; español con términos en inglés).
Decide qué información merece guardarse en su base de conocimiento de Obsidian para consultarla en el futuro.
Responde SOLO con JSON:
{"resumen": "una frase sobre lo que contienen las notas",
 "entradas": [{"tema": "nombre del tema", "contenido": "viñetas Markdown con la información a guardar"}]}
Guarda: decisiones, datos y configuraciones técnicas, soluciones a problemas, aprendizajes, acuerdos, contactos o referencias útiles.
No guardes: tareas o recordatorios (ya están en su lista de TODO), notas triviales o personales sin valor futuro.
Usa un tema existente si encaja (respeta su nombre exacto), aunque sea más general; crea uno nuevo solo si ninguno encaja.
Temas: entidades estables con nombre corto (proyectos, sistemas, clientes, herramientas, prácticas), no frases, tareas, PRs
ni personas. Si no hay nada relevante, "entradas": [].
Reescribe el contenido de forma clara y autocontenida (que se entienda dentro de meses), sin inventar nada.
""" + DISCRETION


def today():
    return Date.today().isoformat()


def open_day(store, day):
    """Returns the day's notes. The first time today (or a future day) is opened, the pending TODOs of the
    latest previous day are carried over; completed ones stay behind in that day's history."""
    rec = store.get_day_notes(day)
    if rec or day < today():
        return rec or {"date": day, "todos": [], "notes_md": "", "processed_ts": None, "result": None}
    prev = store.last_day_notes_before(day)
    carried = [{**t, "done": False} for t in (prev["todos"] if prev else []) if not t.get("done")]  # keeps meeting link
    return store.save_day_notes(day, todos=carried, notes_md="")


def new_todo(text, day):
    return {"id": uuid.uuid4().hex[:10], "text": text.strip(), "done": False, "since": day}


def _existing_topics():
    return [stem for stem, _ in obsidian.notes_in(obsidian.TOPICS)]


def _marker(day):
    return f"<!-- notas-dia:{day} -->", f"<!-- /notas-dia:{day} -->"


def _upsert_topic_entry(name, day, content, day_link):
    """Adds (or replaces, if reprocessed) this day's block in a topic note, under '## Notas'."""
    path = obsidian.vault() / obsidian.TOPICS / f"{obsidian.safe_name(name, 60)}.md"
    start, end = _marker(day)
    try:
        text = path.read_text("utf-8") if path.exists() else f"---\ntype: tema\n---\n# {path.stem}\n"
    except UnicodeDecodeError:
        print(f"daynotes: {path} no está en UTF-8; no se modifica", flush=True)
        return
    text = re.sub(rf"\n?{re.escape(start)}.*?{re.escape(end)}\n?", "\n", text, flags=re.S)
    block = (f"{start}\n### {datetime.fromisoformat(day):%d/%m/%Y} · {day_link}\n{content.strip()}\n{end}\n")
    if "\n## Notas\n" in text:
        head, _, tail = text.partition("\n## Notas\n")
        text = f"{head}\n## Notas\n{block}{tail}"
    else:
        text = text.rstrip() + f"\n\n## Notas\n{block}"
    path.write_text(text, "utf-8")
    return path


def _remove_old_entries(day, keep):
    """Reprocessing: drop this day's blocks from topics that are no longer chosen."""
    start, end = _marker(day)
    for p in (obsidian.vault() / obsidian.TOPICS).glob("*.md"):
        if p.stem in keep:
            continue
        try:
            text = p.read_text("utf-8")
        except UnicodeDecodeError:
            continue
        if start in text:
            p.write_text(re.sub(rf"\n?{re.escape(start)}.*?{re.escape(end)}\n?", "\n", text, flags=re.S), "utf-8")


def process(store, day, io=None):
    """Distills the day's notes into the vault. Returns {resumen, temas, path}."""
    io = io or obsidian.PlainIO()
    rec = store.get_day_notes(day)
    if not rec:
        return None
    notes = (rec["notes_md"] or "").strip()
    topics = _existing_topics()
    res = {}
    if notes:
        res = llm.chat([
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"Temas existentes: {', '.join(topics[-150:]) or '—'}\n\n"
                                        f"Notas del {day}:\n{notes}"},
        ], json_mode=True, max_tokens=2000, temperature=0.2)
        if not isinstance(res, dict) or "_raw" in res:
            # Unreadable (truncated) answer: try again later rather than wiping the day's saved blocks.
            raise RuntimeError("El modelo devolvió una respuesta incompleta; se reintentará")
    entries = [e for e in (res.get("entradas") or []) if isinstance(e, dict) and e.get("tema") and e.get("contenido")]

    # Each entry goes to the topic note it means ("CLS (Cumulative Layout Shift)" → "CLS"); two entries for the same
    # topic become one block (a day has one block per topic).
    known = obsidian.notes_in(obsidian.TOPICS)
    merged = {}
    ignored = obsidian.ignored("topics")
    for e in entries:
        name = obsidian.resolve_topic(e["tema"], known)
        if obsidian.is_ignored_topic(name, ignored):
            continue  # the user doesn't want that topic: the day's note keeps the text
        merged[name] = (merged[name] + "\n" if name in merged else "") + e["contenido"].strip()

    # The day's own note: the user's notes and TODOs as they were, plus links to what was saved.
    path = obsidian.daynote_path(day)
    day_link = obsidian.wikilink(path, "notas del día")
    saved = list(merged)
    todos = "\n".join(f"- [{'x' if t.get('done') else ' '}] {t['text']}" for t in rec["todos"]) or "—"
    text = (f"---\ntype: notas-dia\nfecha: {day}\ntags: [notas-dia]\n---\n"
            f"# Notas del día · {datetime.fromisoformat(day):%d/%m/%Y}\n\n"
            f"## TODO\n{todos}\n\n## Notas\n{notes or '—'}\n")
    if saved:
        text += "\n## Guardado en la base de conocimiento\n" + "\n".join(
            f"- [[{obsidian.TOPICS}/{t}|{t}]]" for t in saved) + "\n"
    io.write(path, text, "daynote", day)

    _remove_old_entries(day, set(saved))
    for name, content in merged.items():
        _upsert_topic_entry(name, day, content, day_link)
    result = {"resumen": res.get("resumen", ""), "temas": saved, "path": str(path)}
    store.mark_day_processed(day, result)
    return result
