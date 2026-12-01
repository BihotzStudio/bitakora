"""Post-meeting pipeline: enhance notes with the local LLM, extract metadata, write to Obsidian, index."""
import re
from datetime import datetime

import config
import glossary
import llm
import obsidian

# Notes, summaries and the vault are work records that other people may read: keep them professional.
DISCRETION = """Omite por completo lo personal y lo que no es trabajo: vida privada, salud, familia, planes personales,
bromas, cotilleos y comentarios sobre otras personas. Omite también las críticas, quejas o juicios negativos sobre alguien
(compañeros, clientes, proveedores). Si un problema es relevante para el trabajo, descríbelo de forma neutra y centrada
en el hecho técnico o el siguiente paso, sin atribuir culpas ni calificar a nadie. No menciones que has omitido algo."""

NOTES_SYSTEM = """Eres un asistente que redacta notas de reuniones técnicas, al estilo de Granola.
Las reuniones son en español, con mucho vocabulario técnico en inglés (deploy, pull request, endpoint, nombres de librerías, servicios, etc.).
Recibes las notas que el usuario escribió durante la reunión (pueden ser telegráficas o estar vacías), un glosario técnico y la transcripción.
Tu tarea es devolver unas notas mejoradas en Markdown:
{structure}
- Usa viñetas concisas. Incluye cifras, versiones, fechas, nombres, problemas, soluciones y compromisos concretos.
- Mantén los términos técnicos en inglés tal cual; no los traduzcas. Pon en `código` identificadores, comandos, rutas, endpoints, nombres de ramas o de variables.
- La transcripción automática puede escribir mal términos en inglés (p. ej. "pul request", "di ploi", "ríact"): corrígelos usando el glosario y el contexto.
- Conserva TODAS las ideas que el usuario anotó, con sus mismas palabras siempre que sea posible, y amplíalas con el contexto de la transcripción.
- Si el usuario anotó algo que no aparece en la transcripción, mantenlo igualmente.
- No inventes nada que no esté en las notas o en la transcripción.
- No te refieras a los hablantes como "Ellos" o "Yo": usa nombres si se conocen o redacta en impersonal.
- No añadas título principal, ni resumen, ni sección de decisiones (se generan aparte).
- Termina SIEMPRE con una sección `### Próximos pasos`: la lista de lo que hay que hacer después de la reunión,
  una acción concreta por línea como tarea `- [ ]`. Si se sabe quién la hace, empieza con su nombre real en negrita
  (p. ej. `- [ ] **Ana**: subir las variables a Vercel (antes del viernes)`); si no se sabe, escribe solo la acción
  (`- [ ] Revisar la caché de Vercel`). Nunca escribas la palabra "Responsable" como nombre.
  Incluye también lo que el usuario se comprometió a hacer.
  Si no hay ninguna acción pendiente, escribe `- Sin próximos pasos definidos`.
- Escribe en el idioma de la reunión.
{sources}Devuelve únicamente el Markdown.
""" + DISCRETION

SOURCES_RULE = """- Al final de cada viñeta (salvo en «Próximos pasos») añade entre corchetes el minuto de la transcripción del que sale,
  tal como aparece en ella, p. ej. `[12:34]`. Si sale de varios momentos, pon el principal. Si viene solo de las notas del
  usuario, no pongas ninguno.
"""

# Note templates: how the notes are organized for each kind of meeting (like Granola's templates).
# Only the structure changes; the rules above (terms, names, next steps, discretion) apply to all of them.
TEMPLATES = [
    {"id": "general", "name": "General",
     "prompt": "- Organiza el contenido en secciones con encabezados `###` por tema técnico, en el orden en que se trataron."},
    {"id": "daily", "name": "Daily / seguimiento",
     "prompt": "- Organiza por persona: una sección `###` por participante con lo que hizo, lo que va a hacer y sus bloqueos.\n"
               "- Si no está claro quién dijo algo, ponlo en `### Temas comunes`; no crees secciones de personas sin contenido. Sé muy breve."},
    {"id": "one_on_one", "name": "1:1",
     "prompt": "- Secciones `###`: «Temas tratados», «Feedback» (solo sobre trabajo, en tono constructivo), «Acuerdos»."},
    {"id": "client", "name": "Cliente / externa",
     "prompt": "- Secciones `###`: «Contexto del cliente», «Necesidades y requisitos», «Lo que propusimos», «Dudas y objeciones», «Acuerdos»."},
    {"id": "tech_review", "name": "Revisión técnica / diseño",
     "prompt": "- Secciones `###`: «Problema», «Opciones valoradas» (con pros y contras de cada una), «Decisión y motivo», «Riesgos y dudas abiertas»."},
    {"id": "planning", "name": "Planificación / sprint",
     "prompt": "- Secciones `###`: «Objetivos», «Trabajo planificado» (tarea, responsable y estimación si se dijo), «Dependencias y riesgos»."},
    {"id": "interview", "name": "Entrevista",
     "prompt": "- Secciones `###`: «Perfil y experiencia», «Respuestas técnicas», «Puntos fuertes», «Dudas», «Siguiente fase». Sin juicios personales."},
]


def templates():
    s = config.get()
    custom = [t for t in s.get("custom_templates") or [] if t.get("id") and t.get("prompt")]
    return TEMPLATES + [{**t, "custom": True} for t in custom]


def template(tid=None):
    all_ = templates()
    tid = tid or config.get().get("default_template") or "general"
    return next((t for t in all_ if t["id"] == tid), all_[0])


def profile_line():
    p = (config.get().get("profile") or "").strip()
    return f"Sobre el usuario: {p}\n" if p else ""


META_SYSTEM = """Analizas reuniones y devuelves SOLO un objeto JSON válido con esta forma:
{
  "titulo": "título breve y descriptivo de la reunión",
  "resumen": "2-3 frases con lo esencial",
  "temas": [{"nombre": "Tema concreto y reutilizable (p. ej. nombre de proyecto, cliente o asunto)", "contexto": "una frase sobre qué se dijo de este tema en esta reunión"}],
  "personas": ["nombres propios de personas mencionadas o participantes (nunca \"Yo\" ni \"Ellos\")"],
  "decisiones": ["decisiones tomadas"],
  "terminos": ["términos técnicos y nombres propios que aparecen: tecnologías, librerías, servicios, productos, componentes internos, clientes"]
}
Los temas deben ser entidades técnicas estables y reutilizables entre reuniones (sistemas, productos, integraciones, proyectos,
clientes, prácticas del equipo), con un nombre corto (1-4 palabras). Máximo 4 temas, solo los centrales de la reunión.
NO son temas: una PR o tarea concreta ("PR de Alfonso"), un estado ("Despliegues inminentes"), una persona, un detalle de
código ("useEffect", "Endpoint"), una frase. Prefiere el tema general que ya existe ("Tests", no "Tests de Browser";
"Sentry", no "Pull requests en Sentry"): el matiz va en "contexto".
Si se te da una lista de "Temas existentes", reutiliza el nombre EXACTO del tema existente que corresponda en vez de crear una variante:
nada de siglas con su expansión ("CLS (Cumulative Layout Shift)" → "CLS"), plurales, mayúsculas distintas ni combinaciones
("CLS e INP en Stores" → "CLS" y, si hace falta, "INP" aparte). Un tema = una entidad; el matiz va en "contexto".
Escribe los términos técnicos con su grafía correcta en inglés (p. ej. "Next.js", "GraphQL", "Supabase").
No inventes información.
""" + DISCRETION

CORRECT_SYSTEM = """Revisas una transcripción automática de una reunión técnica en español con términos en inglés.
Detecta términos técnicos o nombres propios mal transcritos (p. ej. "pul request" -> "pull request", "di ploi" -> "deploy",
"ríact" -> "React", "superbase" -> "Supabase") usando el glosario y el contexto.
Responde SOLO con JSON: {"correcciones": {"texto tal como aparece": "forma correcta"}}
Incluye únicamente errores claros, cada uno una sola vez y como máximo 25. Si no hay, devuelve {"correcciones": {}}."""

_PAIR_RE = re.compile(r'"([^"\n]{2,60})"\s*:\s*"([^"\n]{1,60})"')

CHUNK_SYSTEM = """Resume esta parte de la transcripción de una reunión en viñetas detalladas.
Conserva cifras, nombres, fechas, decisiones y compromisos. Escribe en el idioma de la reunión. Devuelve solo las viñetas.
Termina cada viñeta con el minuto `[mm:ss]` de la transcripción del que sale.
""" + DISCRETION


def format_transcript(segments, start_ts, me_label, them_label="Ellos"):
    lines, last_src, line_t = [], None, 0
    for s in segments:
        if s["source"] == "me":
            who = me_label
        elif s.get("speaker"):
            who = s.get("speaker_name") or f"Persona {s['speaker'][1:]}"
        else:
            who = them_label
        t = max(0, int(s["start"] - start_ts))
        stamp = f"{t // 60:02d}:{t % 60:02d}"
        # A long turn is split every minute so each line's [mm:ss] stays a useful source mark for the notes.
        if who == last_src and lines and t - line_t < 60:
            lines[-1] += " " + s["text"]
        else:
            lines.append(f"[{stamp}] **{who}:** {s['text']}")
            line_t = t
        last_src = who
    return "\n\n".join(lines)


def _condense(transcript, budget_chars, on_status):
    """Map step for long meetings: summarize transcript pieces so everything fits in the context window."""
    if len(transcript) <= budget_chars:
        return transcript, False
    s = config.get()
    size = 12000
    parts = [transcript[i:i + size] for i in range(0, len(transcript), size)]
    out = []
    for i, part in enumerate(parts):
        on_status(f"Resumiendo transcripción ({i + 1}/{len(parts)})…")
        out.append(llm.chat([{"role": "system", "content": CHUNK_SYSTEM}, {"role": "user", "content": part}],
                            model=s["fast_llm_model"], num_ctx=8192, max_tokens=1500))
    return "\n\n".join(out), True


def find_corrections(segments, on_status):
    """Asks the fast model for a misspelling -> term map (small output, so it is quick even for long meetings)."""
    s = config.get()
    text = "\n".join(seg["text"] for seg in segments)
    if not text.strip():
        return {}
    known = glossary.terms() + glossary.BASE_TERMS
    allowed = {t.lower() for t in known}
    terms = ", ".join(known[-150:])
    fixes = {}
    parts = [text[i:i + 12000] for i in range(0, len(text), 12000)]
    for i, part in enumerate(parts):
        on_status(f"Corrigiendo términos técnicos ({i + 1}/{len(parts)})…")
        try:
            res = llm.chat([{"role": "system", "content": CORRECT_SYSTEM},
                            {"role": "user", "content": f"Glosario: {terms}\n\nTranscripción:\n{part}"}],
                           model=s["fast_llm_model"], json_mode=True, num_ctx=8192, temperature=0.1,
                           timeout=180, max_tokens=500)
        except Exception as e:
            # Corrections are a nice-to-have: never let them block the notes.
            print("corrections skipped:", e)
            continue
        res = res if isinstance(res, dict) else {}
        pairs = res.get("correcciones") if isinstance(res.get("correcciones"), dict) else {}
        if "_raw" in res:  # truncated JSON: salvage the complete pairs
            pairs = dict(_PAIR_RE.findall(res["_raw"]))
        for wrong, right in pairs.items():
            wrong, right = str(wrong).strip(), str(right).strip()
            # Only swap a short misspelling for a term that is already in the glossary: free-form guesses
            # ("pulgar" -> "pull request" when it was "purgar") did more harm than good.
            if (len(wrong) > 1 and len(wrong.split()) <= 4 and right.lower() in allowed
                    and wrong.lower() != right.lower() and wrong.lower() in part.lower()):
                fixes[wrong] = right
    return fixes


def apply_corrections(text, fixes):
    for wrong, right in sorted(fixes.items(), key=lambda kv: -len(kv[0])):
        text = re.sub(rf"(?<!\w){re.escape(wrong)}(?!\w)", right, text, flags=re.I)
    return text


STAMP_RE = re.compile(r" ?\[(\d{1,3}:\d{2})\]")  # "[12:34]": the transcript minute a point comes from


def strip_sources(md):
    return STAMP_RE.sub("", md or "")


def notes_system(template_id=None, sources=None):
    s = config.get()
    sources = s["note_sources"] if sources is None else sources
    return (NOTES_SYSTEM.replace("{structure}", template(template_id)["prompt"])
            .replace("{sources}", SOURCES_RULE if sources else ""))


def existing_topics_line(limit=250):
    """The vault's topic notes, so the model reuses their names instead of creating near-duplicates."""
    try:
        topics = [stem for stem, _ in obsidian.notes_in(obsidian.TOPICS)]
    except Exception:
        topics = []
    return f"Temas existentes: {', '.join(topics[-limit:])}\n" if topics else ""


def enhance(meeting, segments, on_status, on_delta):
    s = config.get()
    me = s["user_name"] or "Yo"
    transcript = format_transcript(segments, meeting["start_ts"], me)
    budget = max(8000, (s["llm_ctx"] - 6000) * 3)
    material, condensed = _condense(transcript, budget, on_status)
    label = "Resumen detallado de la transcripción" if condensed else "Transcripción"
    when = datetime.fromtimestamp(meeting["start_ts"]).strftime("%d/%m/%Y %H:%M")
    terms = glossary.terms()
    context = (f"{profile_line()}Reunión: {meeting['title']}\nFecha: {when}\n"
               f"Asistentes: {', '.join(meeting.get('attendees') or []) or 'desconocidos'}\n"
               f"Glosario técnico: {', '.join(terms[-150:] + glossary.BASE_TERMS)}\n"
               f"En la transcripción, \"{me}\" es el usuario; los demás aparecen con su nombre, como \"Persona N\" "
               f"(participante aún sin identificar) o como \"Ellos\".")
    user_notes = (meeting.get("notes_md") or "").strip() or "(el usuario no tomó notas)"

    on_status("Escribiendo notas…")
    enhanced = llm.chat_stream([
        {"role": "system", "content": notes_system((meeting.get("meta") or {}).get("template"))},
        {"role": "user", "content": f"{context}\n\n## Notas del usuario\n{user_notes}\n\n## {label}\n{material}"},
    ], on_delta)

    # "Ellos"/"Responsable" are speaker labels or the prompt's placeholder, not owners: keep just the action.
    enhanced = re.sub(r"^(\s*[-*]\s+\[[ xX]\]\s+)\*\*(Ellos|Responsable|Yo)\*\*\s*:\s*", r"\1", enhanced, flags=re.M | re.I)

    enhanced = strip_media(enhanced)

    on_status("Extrayendo temas y personas…")
    try:
        meta = llm.chat([
            {"role": "system", "content": META_SYSTEM},
            {"role": "user", "content": f"{context}\n{existing_topics_line()}\n## Notas\n{strip_sources(enhanced)}"},
        ], json_mode=True, num_ctx=16384)
    except Exception:
        # The notes took minutes to write: a failed metadata step must not throw them away.
        import traceback
        traceback.print_exc()
        meta = {}
    return enhanced, clean_meta(meta), transcript


# Images, iframes and other embeds the model might write (e.g. steered by something said in the meeting) would
# be loaded by Obsidian from any web address, which can leak the notes in the URL. Notes are text only.
_MEDIA_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)|<\s*(img|iframe|video|audio|object|embed|script|link|svg)\b[^>]*>(</\s*\1\s*>)?",
                       re.I)


def strip_media(md):
    return _MEDIA_RE.sub("", md or "")


def _text(v):
    return strip_media(v if isinstance(v, str) else " ".join(map(str, v)) if isinstance(v, list) else "").strip()


def _strings(v):
    if isinstance(v, str):
        v = [v]
    return [strip_media(str(x)).strip() for x in v if isinstance(x, (str, int, float)) and str(x).strip()] \
        if isinstance(v, list) else []


def clean_meta(meta):
    """The metadata as the rest of the app expects it, whatever shape the model returned (a list instead of an
    object, a string instead of a list…)."""
    if not isinstance(meta, dict):
        return {}
    topics = []
    for t in meta.get("temas") or []:
        if isinstance(t, dict) and str(t.get("nombre", "")).strip():
            topics.append({"nombre": strip_media(str(t["nombre"])).strip(), "contexto": _text(t.get("contexto", ""))})
        elif isinstance(t, str) and t.strip():
            topics.append({"nombre": strip_media(t).strip(), "contexto": ""})
    return {"titulo": _text(meta.get("titulo", "")), "resumen": _text(meta.get("resumen", "")), "temas": topics[:6],
            "personas": _strings(meta.get("personas")), "decisiones": _strings(meta.get("decisiones")),
            "terminos": _strings(meta.get("terminos"))}


def save_to_obsidian(meeting, enhanced, meta, transcript, io=None, series=None):
    # The [mm:ss] source marks link to the transcript inside the app; in Obsidian they would only be noise.
    return obsidian.write_meeting(meeting, strip_sources(enhanced), meta, transcript, io, series=series)


FOLLOWUP_SYSTEM = """Redactas el correo de seguimiento que el usuario enviará a los asistentes después de una reunión de trabajo.
Devuelve SOLO JSON: {"asunto": "…", "cuerpo": "…"}.
El cuerpo, en texto plano y en el idioma de la reunión: un saludo breve, 2-4 frases con lo tratado y lo decidido, la lista de
próximos pasos con su responsable si se sabe (una línea por paso, empezando por "- "), y una despedida breve sin firma.
Tono profesional y cercano, sin relleno. No inventes nada que no esté en las notas.
""" + DISCRETION


def followup_email(meeting):
    """{"asunto", "cuerpo"} drafted from the meeting's notes (not the transcript: quicker, and already filtered)."""
    s = config.get()
    when = datetime.fromtimestamp(meeting["start_ts"]).strftime("%d/%m/%Y")
    res = llm.chat([
        {"role": "system", "content": FOLLOWUP_SYSTEM},
        {"role": "user", "content": f"{profile_line()}Remitente: {s['user_name']}\nReunión: {meeting['title']} ({when})\n"
                                    f"Asistentes: {', '.join(meeting.get('attendees') or []) or 'desconocidos'}\n"
                                    f"Resumen: {meeting.get('summary') or ''}\n\n## Notas\n{strip_sources(meeting.get('enhanced_md'))}"},
    ], model=s["fast_llm_model"], json_mode=True, num_ctx=8192, max_tokens=900)
    res = res if isinstance(res, dict) else {}
    return {"asunto": _text(res.get("asunto")) or f"Seguimiento: {meeting['title']}", "cuerpo": _text(res.get("cuerpo"))}
