"""Monthly summary: one page per month, written from that month's daily journals (app + Obsidian Diario/<año>/<mes>/)."""
import re
from datetime import date as Date
from pathlib import Path

import llm
import obsidian
from notes import DISCRETION, strip_media

MONTHS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre"]

SYSTEM = """Escribes el resumen mensual del trabajo del usuario a partir de sus diarios de cada día (reuniones técnicas,
tareas y notas; español con términos técnicos en inglés). No es una lista de lo que pasó cada día: cuenta el mes como
una historia, agrupando por temas lo que se repite a lo largo de las semanas.

Devuelve SOLO Markdown con esta forma:

## El hilo conductor: <lo que marcó el mes>
Un párrafo (5-8 frases). El hilo conductor es el acontecimiento alrededor del cual giró el mes (un lanzamiento, un
freeze, una campaña, un incidente grave, una migración), no necesariamente el tema técnico que más se nombra: busca
lo que condicionó el trabajo de todos. Cuenta cómo se preparó, qué pasó durante (incidentes con su fecha, 9/11, y cómo
se resolvieron) y cómo queda al cerrar el mes.

Después, de 3 a 6 secciones `## <Título descriptivo del tema>` (p. ej. «El rendimiento web, la preocupación de
fondo», «La caché, el problema que no se cierra», «Equipo y forma de trabajar», «Mirando a <año siguiente>»). Cada una
es UN párrafo de 4-7 frases que explica el problema o la iniciativa, qué se probó o decidió (con fechas, cifras, nombres
y sistemas concretos), qué funcionó y en qué estado queda a final de mes. No repitas en una sección lo que ya contaste
en el hilo conductor ni en otra sección: cada hecho aparece una sola vez. Ordénalas de más a menos importante; si hubo
cambios de equipo, de organización o planes para el futuro, ponlos al final.

Termina con un párrafo suelto (sin título) que empiece por `En pocas palabras:` y cierre el mes en 2-3 frases: cómo
fue, qué ha dejado claro y qué reto abre el mes siguiente.

Reglas de estilo: prosa en párrafos, sin viñetas, tablas, negritas, cursivas ni `código`; frases claras y directas, sin
adornos ni frases hechas ("un desafío constante", "persisten pendientes críticos", "experiencia óptima"): di qué queda
pendiente en concreto. No expliques siglas que el equipo ya conoce (CLS, INP, PR). Tono de informe interno, en pasado.
Fechas como 9/11 o 26/11.
Reglas de contenido: no inventes nada que no esté en los diarios; si algo quedó pendiente o sin cerrar, dilo; no
menciones los diarios ni "el usuario" (habla de lo que pasó); mantén los términos técnicos en inglés.
""" + DISCRETION

PER_DAY = 2400      # characters of each journal sent to the model (shrunk when the month is long)
TOTAL = 45000       # ~13k tokens of journals, so prompt + answer fit in the configured context (llm_ctx)


def month_key(d):
    return f"{d:%Y-%m}"


def parse_month(s):
    """'2026-11' -> date(2026, 11, 1); ValueError if malformed."""
    if not re.fullmatch(r"\d{4}-\d{2}", s or ""):
        raise ValueError(s)
    return Date(int(s[:4]), int(s[5:]), 1)


def label(first):
    return f"{MONTHS[first.month - 1].capitalize()} {first.year}"


def previous(first):
    return Date(first.year - 1, 12, 1) if first.month == 1 else Date(first.year, first.month - 1, 1)


def journals_of(store, month):
    """The month's daily journals, oldest first: [{date, md, updated_ts}]."""
    out = []
    for d in store.all_dailies():
        if d.startswith(month + "-"):
            rec = store.get_daily(d)
            if rec and (rec.get("md") or "").strip():
                out.append(rec)
    return out


_KEEP = ("Resumen del día", "Reuniones", "Decisiones", "Evolución", "A tener en cuenta", "Pendiente de las reuniones")


def _digest(md, limit):
    """The parts of a journal that matter for a month view (the task list is left out), cut to `limit` chars."""
    sections = re.split(r"(?m)^(?=## )", md or "")
    kept = [s.strip() for s in sections if any(s.startswith(f"## {k}") for k in _KEEP)]
    text = "\n\n".join(kept) or (md or "").strip()
    return text if len(text) <= limit else text[:limit].rsplit("\n", 1)[0] + "\n[…]"


def path_of(first):
    """Diario/<año>/<mes>/Resumen de <mes> <año>.md, next to the month's journals (not a dated name, so the
    vault clean-up and the journal navigation leave it alone)."""
    return obsidian.vault() / obsidian.DAILY / obsidian.month_dir(first) / f"Resumen de {MONTHS[first.month - 1]} {first.year}.md"


def generate(store, month, io=None):
    """Writes the summary of `month` ('YYYY-MM'). Returns the record dict, or None if the month has no journals."""
    first = parse_month(month)
    journals = journals_of(store, month)
    if not journals:
        return None
    per_day = max(600, min(PER_DAY, TOTAL // len(journals)))
    blocks = []
    for j in journals:
        d = Date.fromisoformat(j["date"])
        blocks.append(f"# {d:%d/%m} ({['lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado', 'domingo'][d.weekday()]})\n"
                      + _digest(j["md"], per_day))
    prev = store.get_monthly(month_key(previous(first)))
    parts = [f"Mes: {label(first)} ({len(journals)} días con diario)"]
    if prev:
        parts.append("# RESUMEN DEL MES ANTERIOR (solo contexto, no lo repitas)\n" + _closing(prev["md"]))
    parts.append("# DIARIOS DEL MES\n\n" + "\n\n---\n\n".join(blocks))
    md = llm.chat([
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": "\n\n".join(parts)},
    ], max_tokens=3000, temperature=0.3)
    md = _clean(md)
    old = store.get_monthly(month)
    path = write_obsidian(first, md, [j["date"] for j in journals], io, old_path=(old or {}).get("obsidian_path"))
    store.save_monthly(month, md, [j["date"] for j in journals], path)
    return store.get_monthly(month)


def _closing(md):
    """The 'En pocas palabras' paragraph of a previous summary (short context)."""
    m = re.search(r"En pocas palabras:.*", md or "", re.S)
    return (m.group(0) if m else (md or "")[:600]).strip()[:800]


def _clean(md):
    md = strip_media(md)
    md = re.sub(r"^\s*#\s+.*\n", "", md, count=1) if md.lstrip().startswith("# ") else md  # title is ours
    md = re.sub(r"\*\*(.+?)\*\*", r"\1", md)  # plain prose: no bold, italics or inline code
    md = re.sub(r"(?<![\w*])\*([^*\n]+?)\*(?![\w*])", r"\1", md)
    md = re.sub(r"`([^`\n]+)`", r"\1", md)
    md = re.sub(r"(?m)^##\s*En pocas palabras:?\s*\n+", "En pocas palabras: ", md)  # closing paragraph has no heading
    md = re.sub(r"En pocas palabras:[ \t]*\n+[ \t]*", "En pocas palabras: ", md)  # …and runs on the same line
    return md.strip()


def write_obsidian(first, md, days, io=None, old_path=None):
    io = io or obsidian.PlainIO()
    path = path_of(first)
    links = " · ".join(obsidian.wikilink(obsidian.daily_path(Date.fromisoformat(d)), f"{Date.fromisoformat(d):%d/%m}")
                       for d in days)
    text = (f"---\ntype: resumen-mensual\nmes: {month_key(first)}\ndias: {len(days)}\ntags: [diario, resumen-mensual]\n---\n"
            f"# {label(first)}\n\n{md.strip()}\n\n## Diarios del mes\n{links}\n")
    io.write(path, text, "monthly", month_key(first))
    if old_path and Path(old_path) != path and Path(old_path).exists():
        io.remove(old_path)
    return str(path)
