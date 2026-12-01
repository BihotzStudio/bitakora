"""Recurring meetings: the meetings of one calendar series, or with the same title ("X-Team Daily", "Sync TL #12" and
"Sync TL #13"), grouped so a meeting can show its history, plus one page per series in Obsidian."""
import re
from datetime import datetime
from pathlib import Path

import obsidian

_GENERIC = re.compile(r"^(nueva reunion|reunion en .*|sin titulo|reunion)$")
_TASK = re.compile(r"^\s*[-*] \[ \] (.+)$", re.M)


def title_key(title):
    """'Sync TL #12 (semana 44)' → 'sync tl semana'; generic titles ('Nueva reunión') have no key."""
    t = " ".join(re.sub(r"[^a-z]+", " ", obsidian.fold(title or "")).split())
    return "" if not t or _GENERIC.match(t) else t


def groups(store):
    """[[row, …]] of meetings that belong together (same series id or same title), oldest first; only groups of 2+."""
    rows = store.meeting_index()
    parent = {r["id"]: r["id"] for r in rows}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    first = {}
    for r in rows:
        for k in (f"t:{title_key(r['title'])}" if title_key(r["title"]) else None,
                  f"s:{r['series_id']}" if r.get("series_id") else None):
            if not k:
                continue
            if k in first:
                parent[find(r["id"])] = find(first[k])
            else:
                first[k] = r["id"]
    out = {}
    for r in rows:
        out.setdefault(find(r["id"]), []).append(r)
    return [g for g in out.values() if len(g) > 1]


def name_of(group):
    """The latest title of the series (calendar titles change; the newest is the one people use). Calls with one
    person are titled with their name ("Ana García López"): their page is "Llamadas con …", so it isn't confused
    with (or linked instead of) the person's own note."""
    title = obsidian.safe_name(group[-1]["title"], 80)
    if not any(r.get("series_id") for r in group) and (obsidian.vault() / obsidian.PEOPLE / f"{title}.md").exists():
        return f"Llamadas con {title}"
    return title


def note_path(name):
    return obsidian.vault() / obsidian.SERIES / f"{obsidian.safe_name(name, 80)}.md"


def series_of(store, mid):
    """{"name", "path", "meetings": [rows oldest first]} of the meeting's series, or None if it is a one-off."""
    for g in groups(store):
        if any(r["id"] == mid for r in g):
            name = name_of(g)
            return {"name": name, "path": note_path(name), "meetings": g}
    return None


def pending_tasks(md, limit=5):
    return [t.strip() for t in _TASK.findall(md or "")][:limit]


def history(store, mid, limit=30):
    """What the app shows on a meeting: the other meetings of its series, newest first."""
    ser = series_of(store, mid)
    if not ser:
        return {"name": None, "meetings": []}
    out = []
    for r in reversed(ser["meetings"]):
        if r["id"] == mid:
            continue
        full = store.get_meeting(r["id"]) or {}
        out.append({"id": r["id"], "title": r["title"], "start_ts": r["start_ts"], "status": r["status"],
                    "summary": full.get("summary") or "", "pending": pending_tasks(full.get("enhanced_md"))})
        if len(out) >= limit:
            break
    return {"name": ser["name"], "total": len(ser["meetings"]), "meetings": out}


def write_note(store, ser, io=None):
    """Reuniones recurrentes/<name>.md: every meeting of the series with notes, newest first, with its summary,
    decisions and open next steps. Returns the path, or None when no meeting of the series has notes yet."""
    io = io or obsidian.PlainIO()
    items = []
    for r in reversed(ser["meetings"]):
        if not r.get("obsidian_path"):
            continue
        m = store.get_meeting(r["id"]) or {}
        when = datetime.fromtimestamp(r["start_ts"])
        block = [f"### {when:%d/%m/%Y} · {obsidian.wikilink(r['obsidian_path'], f'{when:%H:%M} · ' + r['title'])}"]
        if m.get("summary"):
            block += [f"> {l}" for l in m["summary"].splitlines() if l.strip()]
        for d in (m.get("meta") or {}).get("decisiones") or []:
            block.append(f"- **Decisión**: {d}")
        block += [f"- [ ] {t}" for t in pending_tasks(m.get("enhanced_md"))]
        items.append("\n".join(block))
    if not items:
        return None
    first, last = (datetime.fromtimestamp(ser["meetings"][i]["start_ts"]) for i in (0, -1))
    path = note_path(ser["name"])
    text = (f"---\ntype: reunion-recurrente\nreuniones: {len(items)}\nultima: {last:%Y-%m-%d}\n"
            f"tags: [reunion-recurrente]\n---\n# {ser['name']}\n\n"
            f"Reunión recurrente · {len(items)} reuniones con notas · desde el {first:%d/%m/%Y}\n\n"
            "## Historial\n" + "\n\n".join(items) + "\n")
    io.write(path, text, "series", title_key(ser["name"]) or ser["name"])
    return str(path)


def all_notes(store, io=None):
    """Writes every series page; returns the set of paths written (the rest of the folder is stale)."""
    written = set()
    for g in groups(store):
        name = name_of(g)
        p = write_note(store, {"name": name, "path": note_path(name), "meetings": g}, io)
        if p:
            written.add(str(Path(p)))
    return written
