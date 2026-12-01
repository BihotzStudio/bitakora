"""Writes meeting notes, people and topics into the Obsidian vault.

Layout (dated notes are filed by year/month/day; people, topics and recurring meetings are flat):
    Reuniones/2026/11/13/2026-11-13 1033 - X-Team Daily.md
    Transcripciones/2026/11/13/2026-11-13 1033 - X-Team Daily.md
    Diario/2026/11/2026-11-13.md
    Notas del día/2026/11/2026-11-13.md
    Reuniones recurrentes/X-Team Daily.md
    Personas/<nombre>.md · Temas/<tema>.md

People and topics are written under one canonical note: a name that matches an existing note or one of its
`aliases` (frontmatter), with accents, case, plurals or an expansion in brackets aside, goes to that note.
"""
import re
import unicodedata
from datetime import date as Date, datetime
from pathlib import Path

import config

MEETINGS, PEOPLE, TOPICS, TRANSCRIPTS = "Reuniones", "Personas", "Temas", "Transcripciones"
SERIES, DAILY, DAYNOTES = "Reuniones recurrentes", "Diario", "Notas del día"


def safe_name(name, maxlen=90):
    name = re.sub(r'[<>:"/\\|?*#^\[\]\n\r\t]', " ", name or "").strip().strip(".")
    return re.sub(r"\s+", " ", name)[:maxlen].strip() or "Sin título"


def vault():
    v = Path(config.get()["vault_path"])
    for sub in ("", ".obsidian", MEETINGS, PEOPLE, TOPICS, TRANSCRIPTS):
        (v / sub).mkdir(parents=True, exist_ok=True)
    return v


# ---------- paths and links ----------
def _as_date(d):
    if isinstance(d, str):
        return Date.fromisoformat(d[:10])
    return d.date() if isinstance(d, datetime) else d


def day_dir(d):
    """'2026/11/13': folder of a day's meetings and transcripts."""
    d = _as_date(d)
    return f"{d:%Y}/{d:%m}/{d:%d}"


def month_dir(d):
    d = _as_date(d)
    return f"{d:%Y}/{d:%m}"


def daily_path(d):
    d = _as_date(d)
    return vault() / DAILY / month_dir(d) / f"{d.isoformat()}.md"


def daynote_path(d):
    d = _as_date(d)
    return vault() / DAYNOTES / month_dir(d) / f"{d.isoformat()}.md"


def rel(path):
    """Vault-relative link target of a note: 'Reuniones/2026/11/13/2026-11-13 1033 - X'."""
    p = Path(path)
    try:
        p = p.relative_to(Path(config.get()["vault_path"]))
    except ValueError:
        pass
    return p.with_suffix("").as_posix()


def wikilink(path, label=None):
    return f"[[{rel(path)}|{label or Path(path).stem}]]"


# ---------- canonical people and topics ----------
_FM_RE = re.compile(r"^---\n(.*?)\n---\n?", re.S)
_PLACEHOLDER = re.compile(r"^(persona\s*(\d+|n)?|yo|ellos|responsable|sin asignar|participante\s*\d*)$", re.I)


def fold(s):
    """Lowercase without accents: 'Bermúdez' == 'bermudez'."""
    s = unicodedata.normalize("NFKD", str(s or ""))
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def topic_key(name):
    """'CLS (Cumulative Layout Shift)', 'cls' → 'cls'; 'Cross Selling', 'cross-selling' → 'crossselling';
    'Feature Flags' == 'Feature Flag'; 'Content Stack' == 'Contentstack'."""
    s = re.sub(r"\([^)]*\)", " ", fold(name))
    words = re.findall(r"[a-z0-9]+", s)
    words = [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words]
    return "".join(words) or fold(name).strip()


def person_tokens(name):
    return tuple(re.findall(r"[a-z0-9]+", fold(name)))


def is_placeholder_person(name):
    return bool(_PLACEHOLDER.match((name or "").strip()))


# Not people: rooms booked in the invitation, teams and roles ("Sysops", "Frontend", "Backends").
_NOT_PERSON = re.compile(r"\b(meeting room|sala( de reuniones)?|room|aula|sysops|devops|backends?|frontends?|equipo|team"
                         r"|soporte|support|infra(estructura)?|negocio|dise[nñ]o|qa)\b", re.I)
# Not topics: a pull request, a task, a status or a code detail ("PR de Alfonso", "Despliegues inminentes",
# "useEffect", "Endpoint"); the meeting note keeps that, a topic note is for something that comes back.
_NOT_TOPIC = re.compile(r"^(prs?|pull requests?) (de|del|para)\b|^(tarea|reuni[oó]n|llamada)\b|^(endpoint|bug|error)$"
                        r"|\b(inminentes?|urgentes?|de hoy)$", re.I)
MAX_TOPIC_WORDS = 5


def ignored(kind):
    """Names the user doesn't want as notes (Ajustes → Obsidian): {key} for people or topics."""
    s = config.get()
    names = s.get("ignored_people" if kind == "people" else "ignored_topics") or []
    return {(" ".join(person_tokens(n)) if kind == "people" else topic_key(n)) for n in names if str(n).strip()}


def is_ignored_person(name, ignored_set=None):
    key = " ".join(person_tokens(name))
    return key in (ignored_set if ignored_set is not None else ignored("people"))


def is_ignored_topic(name, ignored_set=None):
    return topic_key(name) in (ignored_set if ignored_set is not None else ignored("topics"))


def valid_person(name, attendee=False, notes=None):
    """Whether a name may have a person note. Attendees (calendar, Teams) are people; a name only mentioned in the
    talk needs a surname or an existing note: one-word mentions are mostly mis-heard words ("Telepoco")."""
    name = (name or "").strip()
    if not name or is_placeholder_person(name) or _NOT_PERSON.search(name) or is_ignored_person(name):
        return False
    if attendee or len(person_tokens(name)) >= 2:
        return True
    toks = person_tokens(name)
    for stem, aliases in notes if notes is not None else notes_in(PEOPLE):
        if any(person_tokens(x)[:len(toks)] == toks for x in (stem, *aliases)):
            return True
    return False


def valid_topic(name):
    """A topic is a short name of something stable (a system, product, project, practice), not a sentence, a task or
    a one-off (a cut-off "Identificación del listado donde se añade un producto a la b" is a sentence)."""
    name = (name or "").strip()
    words = name.split()
    if not words or len(words) > MAX_TOPIC_WORDS or len(name) > 48 or _NOT_TOPIC.search(name):
        return False
    return not is_ignored_topic(name)


def aliases_of(text):
    """`aliases` of a note's frontmatter (inline [a, b] or a YAML block list)."""
    m = _FM_RE.match(text or "")
    if not m:
        return []
    lines = m.group(1).splitlines()
    for i, line in enumerate(lines):
        if re.match(r"^(aliases|alias)\s*:", line):
            value = line.split(":", 1)[1].strip()
            if value:
                return [a for a in _parse_list(value) if a]
            out = []
            for nxt in lines[i + 1:]:
                if not nxt.startswith((" ", "-")):
                    break
                out.append(nxt.strip().lstrip("-").strip().strip('"\''))
            return [a for a in out if a]
    return []


def set_aliases(text, aliases):
    """The note with `aliases: [...]` in its frontmatter (created if missing)."""
    aliases = list(dict.fromkeys(a for a in aliases if a))
    line = "aliases: " + _yaml_list(aliases)
    m = _FM_RE.match(text)
    if not m:
        return f"---\n{line}\n---\n" + text
    lines, out, skip = m.group(1).splitlines(), [], False
    for l in lines:
        if re.match(r"^(aliases|alias)\s*:", l):
            skip = True
            continue
        if skip and l.startswith((" ", "-")):
            continue
        skip = False
        out.append(l)
    if aliases:
        out.append(line)
    return "---\n" + "\n".join(out) + "\n---\n" + text[m.end():]


def notes_in(folder):
    """[(stem, aliases)] of the notes in Personas/ or Temas/."""
    out = []
    d = Path(config.get()["vault_path"]) / folder
    for p in sorted(d.glob("*.md")) if d.is_dir() else []:
        try:
            head = p.read_text("utf-8", errors="ignore")[:1500]
        except OSError:
            continue
        out.append((p.stem, aliases_of(head)))
    return out


def resolve_topic(name, notes=None):
    """The existing topic note this name means (same key as its name or an alias), else the name itself."""
    name = safe_name(name, 60)
    k = topic_key(name)
    for stem, aliases in notes if notes is not None else notes_in(TOPICS):
        if topic_key(stem) == k or any(topic_key(a) == k for a in aliases):
            return stem
    return name


def resolve_person(name, notes=None):
    """'Ana García' or 'ana' → 'Ana García López' when that is the only person note it can be.
    A shorter existing note is never chosen for a longer name (the full name gets its own note; the weekly
    clean-up merges the short one into it)."""
    name = safe_name(name, 60)
    toks = person_tokens(name)
    if not toks:
        return name
    notes = notes if notes is not None else notes_in(PEOPLE)
    for stem, aliases in notes:
        if person_tokens(stem) == toks or any(person_tokens(a) == toks for a in aliases):
            return stem
    longer = {stem for stem, aliases in notes
              for t in [person_tokens(stem), *map(person_tokens, aliases)] if len(t) > len(toks) and t[:len(toks)] == toks}
    return next(iter(longer)) if len(longer) == 1 else name


def _yaml_list(items):
    return "[" + ", ".join('"' + str(i).replace('"', "'") + '"' for i in items) + "]"


def _read_user_note(path: Path):
    """Text of a person/topic note, or None if it isn't UTF-8 (a file the user saved in another encoding is left
    alone instead of breaking every meeting note write)."""
    try:
        return path.read_text("utf-8")
    except UnicodeDecodeError:
        print(f"obsidian: {path} no está en UTF-8; no se modifica", flush=True)
        return None


def entry_re(stem):
    """A line the app wrote for a meeting: "- [[Reuniones/…/<stem>|…]]…" (any folder). Lines the user wrote that
    merely mention the meeting are kept."""
    return re.compile(r"^\s*- \[\[(?:[^\]|]*/)?" + re.escape(stem) + r"(\|[^\]]*)?\]\]")


ENTRY_STEM = re.compile(r"^\s*- \[\[(?:[^\]|]*/)?([^\]|/]+)(?:\|[^\]]*)?\]\]")


def sort_history(lines):
    """Meeting entries oldest first (their names start with the date); other lines the user wrote stay after."""
    entries = [l for l in lines if ENTRY_STEM.match(l)]
    others = [l for l in lines if not ENTRY_STEM.match(l) and l.strip()]
    return sorted(entries, key=lambda l: ENTRY_STEM.match(l).group(1)) + others


def add_history_entry(text, entry):
    """Adds `entry` to the note's '## Historial' section, in date order (other sections may follow)."""
    text = text.rstrip() + "\n"
    if "## Historial\n" not in text:
        return text + "\n## Historial\n" + entry
    head, _, tail = text.partition("## Historial\n")
    nxt = tail.find("\n## ")
    body, rest = (tail, "") if nxt < 0 else (tail[:nxt + 1], tail[nxt + 1:])
    lines = sort_history(body.splitlines() + [entry.rstrip("\n")])
    return head + "## Historial\n" + "\n".join(lines) + "\n" + ("\n" + rest if rest else "")


def _sync_backlinks(v: Path, stems, targets):
    """Drops this meeting's entries ("- [[…/stem|…]]", old names too) from every person/topic note and adds the
    current one to `targets` {path: (type, entry)}. A note is only written if its text changes."""
    pats = [entry_re(s) for s in stems]
    pending = {str(p).lower(): (p, t) for p, t in targets.items()}
    for folder in (PEOPLE, TOPICS):
        for p in (v / folder).glob("*.md"):
            text = _read_user_note(p)
            if text is None:
                pending.pop(str(p).lower(), None)
                continue
            new = "\n".join(l for l in text.splitlines() if not any(r.match(l) for r in pats)).rstrip() + "\n"
            hit = pending.pop(str(p).lower(), None)
            if hit:
                new = add_history_entry(new, hit[1][1])
            if new != text:
                p.write_text(new, "utf-8")
    for p, (kind, entry) in pending.values():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"---\ntype: {kind}\n---\n# {p.stem}\n\n## Historial\n{entry}", "utf-8")


class PlainIO:
    """Default file writer; the app passes sync.SyncIO, which tracks files and protects user edits."""

    def write(self, path, text, kind, ref):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        if Path(path).exists() and Path(path).read_text("utf-8", errors="replace") == text:
            return
        Path(path).write_text(text, "utf-8")

    def remove(self, path):
        Path(path).unlink(missing_ok=True)


# Frontmatter keys the app owns; any other property the user adds in Obsidian is kept.
MANAGED_FM = {"type", "id", "fecha", "hora", "asistentes", "temas", "tags", "serie"}


def _parse_list(value):
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        # Quoted items may hold commas: ["Agentes IA (Lagam, Scalidero)", CLS]
        items = re.findall(r'\s*(?:"([^"]*)"|\'([^\']*)\'|([^,]+))', value[1:-1])
        return [(a or b or c).strip() for a, b, c in items if (a or b or c).strip()]
    return [value.strip('"\'')] if value else []


def parse_meeting_note(text):
    """Reads back a meeting note written by write_meeting (and maybe edited in Obsidian).
    Returns {title, resumen, decisiones, notes_md, fm_extra, tags} or None if it is not in that format."""
    fm_extra, tags = [], []
    m = _FM_RE.match(text)
    if m:
        lines = m.group(1).splitlines()
        i = 0
        while i < len(lines):
            line = lines[i]
            key = line.split(":", 1)[0].strip() if ":" in line and not line.startswith((" ", "-")) else None
            block = [line]
            while i + 1 < len(lines) and lines[i + 1].startswith((" ", "-")):  # multi-line YAML value
                i += 1
                block.append(lines[i])
            if key == "tags":
                inline = line.split(":", 1)[1]
                tags = _parse_list(inline) + [b.strip().lstrip("-").strip() for b in block[1:]]
            elif key not in MANAGED_FM:
                fm_extra += block
            i += 1
        text = text[m.end():]
    if "\n## Notas" not in "\n" + text:
        return None
    title = next((l[2:].strip() for l in text.splitlines() if l.startswith("# ")), None)
    head, _, rest = ("\n" + text).partition("\n## Notas\n")
    # Notes run until the app's last "## Relacionado" section, so user-added "##" sections stay in the notes.
    notes, sep, _ = rest.rpartition("\n## Relacionado")
    if not sep:
        notes = rest
    resumen = "\n".join(l[1:].strip() for l in head.splitlines() if l.startswith(">") and "[!summary]" not in l).strip()
    decisiones = []
    if "\n## Decisiones" in head:
        dec = head.split("\n## Decisiones", 1)[1].split("\n## ", 1)[0]
        decisiones = [l.strip()[2:].strip() for l in dec.splitlines() if l.strip().startswith(("- ", "* "))]
    return {"title": title, "resumen": resumen, "decisiones": decisiones, "notes_md": notes.strip(),
            "fm_extra": fm_extra, "tags": [t for t in tags if t and t != "reunion"]}


def find_meeting_note(meeting_id):
    """A meeting note the user renamed or moved inside Reuniones/ is found again by its `id:` property."""
    needle = f"id: {meeting_id}"
    for p in (vault() / MEETINGS).rglob("*.md"):
        try:
            if needle in p.read_text("utf-8", errors="ignore")[:500]:
                return p
        except OSError:
            continue
    return None


def transcript_candidates(v: Path, note: Path):
    """Where the transcript of a meeting note may be: next to it in the dated tree, or in the old flat folder."""
    out = [v / TRANSCRIPTS / note.name]
    try:
        out.insert(0, v / TRANSCRIPTS / note.relative_to(v / MEETINGS))
    except ValueError:
        pass
    return out


def meeting_people(meeting, meta, notes=None):
    """Canonical person names of a meeting (attendees + people mentioned), without the user or placeholders."""
    me = (config.get()["user_name"] or "").lower()
    notes = notes if notes is not None else notes_in(PEOPLE)
    people = []
    attendees = [str(a) for a in meeting.get("attendees", [])]
    for p in [*attendees, *meta.get("personas", [])]:
        if not str(p).strip() or str(p).strip().lower() == me:
            continue
        if not valid_person(str(p), attendee=str(p) in attendees, notes=notes):
            continue
        p = resolve_person(str(p), notes)
        if p.lower() not in {x.lower() for x in people} and p.lower() != me:
            people.append(p)
    return people


def meeting_topics(meta, notes=None):
    notes = notes if notes is not None else notes_in(TOPICS)
    topics = []
    for t in meta.get("temas", []):
        raw = t.get("nombre") if isinstance(t, dict) else str(t)
        if not (raw or "").strip():
            continue
        name = resolve_topic(raw, notes)
        if is_ignored_topic(name) or (not valid_topic(name) and not any(stem == name for stem, _ in notes)):
            continue  # not a topic (an existing note, even a long-named one, is kept unless the user ignored it)
        ctx = t.get("contexto", "") if isinstance(t, dict) else ""
        same = next((x for x in topics if x["nombre"].lower() == name.lower()), None)
        if same:  # "CLS" and "CLS (Cumulative Layout Shift)" in one meeting: one entry, both contexts
            if ctx and ctx not in same["contexto"]:
                same["contexto"] = f"{same['contexto']} {ctx}".strip()
        else:
            topics.append({"nombre": name, "contexto": ctx})
    return topics


def write_meeting(meeting, enhanced_md, meta, transcript_md, io=None, series=None):
    """series: {"name", "path"} of the recurring meeting it belongs to, if any."""
    io = io or PlainIO()
    v = vault()
    start = datetime.fromtimestamp(meeting["start_ts"])
    date = start.strftime("%Y-%m-%d")
    base = f"{date} {start.strftime('%H%M')} - {safe_name(meeting['title'])}"
    id_line = f"id: {meeting['id']}"
    folder = v / MEETINGS / day_dir(start)

    def owned(p: Path):
        return p.exists() and id_line in p.read_text("utf-8", errors="ignore")[:400]

    # Re-enhancing a meeting overwrites its own previous note (renaming it if the title changed);
    # a note that belongs to another meeting is never overwritten.
    old = Path(meeting["obsidian_path"]) if meeting.get("obsidian_path") else None
    note_path = folder / f"{base}.md"
    n = 2
    while note_path.exists() and not owned(note_path):
        note_path = folder / f"{base} ({n}).md"
        n += 1
    if old and meta.get("user_moved") and owned(old):
        note_path = old  # moved or renamed in Obsidian: stays where the user put it
    stem = note_path.stem
    transcript_path = v / TRANSCRIPTS / day_dir(start) / f"{stem}.md"
    if old and old != note_path and owned(old) and v in old.parents:
        io.remove(old)
        for t in transcript_candidates(v, old):
            if t != transcript_path:
                io.remove(t)

    people = meeting_people(meeting, meta)
    topics = meeting_topics(meta)
    decisions = meta.get("decisiones", [])
    link = wikilink(note_path, stem)

    out = [
        "---",
        "type: reunion",
        id_line,
        f"fecha: {date}",
        f"hora: {start.strftime('%H:%M')}",
        f"asistentes: {_yaml_list(people)}",
        f"temas: {_yaml_list([t['nombre'] for t in topics])}",
        *([f"serie: {_yaml_list([series['name']])[1:-1]}"] if series else []),
        "tags: " + _yaml_list(["reunion", *meta.get("tags", [])]).replace('"', ""),
        *meta.get("fm_extra", []),  # properties the user added in Obsidian
        "---",
        f"# {meeting['title']}",
        "",
    ]
    if meta.get("resumen"):
        out += ["> [!summary] Resumen", *[f"> {l}" for l in meta["resumen"].splitlines()], ""]
    if decisions:
        out += ["## Decisiones", *[f"- {d}" for d in decisions], ""]
    # The notes end with "### Próximos pasos" as `- [ ]` tasks, so they work with Obsidian task queries.
    out += ["## Notas", enhanced_md.strip(), ""]
    out += ["## Relacionado"]
    if series:
        out.append(f"- Reunión recurrente: {wikilink(series['path'], series['name'])}")
    if people:
        out.append("- Personas: " + ", ".join(f"[[{PEOPLE}/{p}|{p}]]" for p in people))
    if topics:
        out.append("- Temas: " + ", ".join(f"[[{TOPICS}/{t['nombre']}|{t['nombre']}]]" for t in topics))
    out.append(f"- Transcripción: {wikilink(transcript_path, 'ver transcripción')}")
    io.write(note_path, "\n".join(out) + "\n", "meeting", meeting["id"])

    io.write(transcript_path,
             f"---\ntype: transcripcion\nfecha: {date}\nreunion: \"{link}\"\n---\n# Transcripción — {meeting['title']}\n\n"
             f"{transcript_md}\n", "transcript", meeting["id"])

    targets = {v / PEOPLE / f"{p}.md": ("persona", f"- {link}\n") for p in people}
    for t in topics:
        ctx = (t["contexto"] or "").strip()
        targets[v / TOPICS / f"{t['nombre']}.md"] = ("tema", f"- {link}" + (f" — {ctx}" if ctx else "") + "\n")
    _sync_backlinks(v, {stem, old.stem} if old else {stem}, targets)
    return str(note_path)
