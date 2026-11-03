"""Writes meeting notes, people and topics into the Obsidian vault."""
import re
from datetime import datetime
from pathlib import Path

import config

MEETINGS, PEOPLE, TOPICS, TRANSCRIPTS = "Reuniones", "Personas", "Temas", "Transcripciones"


def safe_name(name, maxlen=90):
    name = re.sub(r'[<>:"/\\|?*#^\[\]\n\r\t]', " ", name or "").strip().strip(".")
    return re.sub(r"\s+", " ", name)[:maxlen].strip() or "Sin título"


def vault():
    v = Path(config.get()["vault_path"])
    for sub in ("", ".obsidian", MEETINGS, PEOPLE, TOPICS, TRANSCRIPTS):
        (v / sub).mkdir(parents=True, exist_ok=True)
    return v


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


def _is_entry(line, link_prefix):
    """A line the app wrote for a meeting: "- [[Reuniones/<stem>|…]]…". Lines the user wrote that merely
    mention the meeting are kept."""
    return line.lstrip().startswith(f"- {link_prefix}")


def _append_backlink(path: Path, header: str, link: str, context: str):
    """Adds `- link — context` to a person/topic note, creating it if needed (idempotent per link)."""
    if path.exists():
        text = _read_user_note(path)
        if text is None:
            return
    else:
        text = f"---\ntype: {header}\n---\n# {path.stem}\n\n## Historial\n"
    lines = [l for l in text.splitlines() if not _is_entry(l, link)]  # replace previous entry for this meeting
    text = "\n".join(lines).rstrip() + "\n"
    entry = f"- {link}" + (f" — {context.strip()}" if context and context.strip() else "") + "\n"
    if "## Historial\n" not in text:
        text += "\n## Historial\n" + entry
    else:
        # Insert at the end of the Historial section (other sections, e.g. "## Notas" from day notes, may follow).
        head, _, tail = text.partition("## Historial\n")
        nxt = tail.find("\n## ")
        body, rest = (tail, "") if nxt < 0 else (tail[:nxt + 1], tail[nxt + 1:])
        text = head + "## Historial\n" + body.rstrip("\n") + ("\n" if body.strip() else "") + entry + ("\n" + rest if rest else "")
    path.write_text(text, "utf-8")


def _remove_backlinks(v: Path, stems):
    needles = [f"[[{MEETINGS}/{s}|" for s in stems]
    for folder in (PEOPLE, TOPICS):
        for p in (v / folder).glob("*.md"):
            text = _read_user_note(p)
            if text is None:
                continue
            lines = [l for l in text.splitlines() if not any(_is_entry(l, n) for n in needles)]
            if len(lines) != len(text.splitlines()):
                p.write_text("\n".join(lines).rstrip() + "\n", "utf-8")


class PlainIO:
    """Default file writer; the app passes sync.SyncIO, which tracks files and protects user edits."""

    def write(self, path, text, kind, ref):
        Path(path).write_text(text, "utf-8")

    def remove(self, path):
        Path(path).unlink(missing_ok=True)


# Frontmatter keys the app owns; any other property the user adds in Obsidian is kept.
MANAGED_FM = {"type", "id", "fecha", "hora", "asistentes", "temas", "tags"}
_FM_RE = re.compile(r"^---\n(.*?)\n---\n?", re.S)


def _parse_list(value):
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        return [x.strip().strip('"\'') for x in value[1:-1].split(",") if x.strip()]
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


def write_meeting(meeting, enhanced_md, meta, transcript_md, io=None):
    io = io or PlainIO()
    v = vault()
    s = config.get()
    start = datetime.fromtimestamp(meeting["start_ts"])
    date = start.strftime("%Y-%m-%d")
    base = f"{date} {start.strftime('%H%M')} - {safe_name(meeting['title'])}"
    id_line = f"id: {meeting['id']}"

    def owned(p: Path):
        return p.exists() and id_line in p.read_text("utf-8", errors="ignore")[:400]

    # Re-enhancing a meeting overwrites its own previous note (renaming it if the title changed);
    # a note that belongs to another meeting is never overwritten.
    old = Path(meeting["obsidian_path"]) if meeting.get("obsidian_path") else None
    note_path = v / MEETINGS / f"{base}.md"
    n = 2
    while note_path.exists() and not owned(note_path):
        note_path = v / MEETINGS / f"{base} ({n}).md"
        n += 1
    if old and meta.get("user_moved") and owned(old):
        note_path = old  # moved or renamed in Obsidian: stays where the user put it
    if old and old != note_path and owned(old) and v in old.parents:
        io.remove(old)
        io.remove(v / TRANSCRIPTS / old.name)
    stem = note_path.stem
    # Drop this meeting's previous backlinks (old name, or topics/people it no longer has) before re-adding.
    _remove_backlinks(v, {stem, old.stem} if old else {stem})
    transcript_path = v / TRANSCRIPTS / f"{stem}.md"

    people = []
    for p in [*meeting.get("attendees", []), *meta.get("personas", [])]:
        p = safe_name(str(p), 60)
        if p and p.lower() not in {x.lower() for x in people} and p.lower() not in {s["user_name"].lower(), "yo", "ellos"}:
            people.append(p)
    topics = []
    for t in meta.get("temas", []):
        name = safe_name(t.get("nombre") if isinstance(t, dict) else str(t), 60)
        if name and name.lower() not in {x["nombre"].lower() for x in topics}:
            topics.append({"nombre": name, "contexto": t.get("contexto", "") if isinstance(t, dict) else ""})

    decisions = meta.get("decisiones", [])
    link = f"[[{MEETINGS}/{stem}|{stem}]]"

    out = [
        "---",
        "type: reunion",
        id_line,
        f"fecha: {date}",
        f"hora: {start.strftime('%H:%M')}",
        f"asistentes: {_yaml_list(people)}",
        f"temas: {_yaml_list([t['nombre'] for t in topics])}",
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
    if people:
        out.append("- Personas: " + ", ".join(f"[[{PEOPLE}/{p}|{p}]]" for p in people))
    if topics:
        out.append("- Temas: " + ", ".join(f"[[{TOPICS}/{t['nombre']}|{t['nombre']}]]" for t in topics))
    out.append(f"- Transcripción: [[{TRANSCRIPTS}/{stem}|ver transcripción]]")
    io.write(note_path, "\n".join(out) + "\n", "meeting", meeting["id"])

    io.write(transcript_path,
             f"---\ntype: transcripcion\nfecha: {date}\nreunion: \"{link}\"\n---\n# Transcripción — {meeting['title']}\n\n"
             f"{transcript_md}\n", "transcript", meeting["id"])

    for p in people:
        _append_backlink(v / PEOPLE / f"{p}.md", "persona", link, "")
    for t in topics:
        _append_backlink(v / TOPICS / f"{t['nombre']}.md", "tema", link, t["contexto"])
    return str(note_path)
