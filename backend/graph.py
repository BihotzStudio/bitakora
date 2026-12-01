"""The vault as a graph, like Obsidian's graph view: one node per note, one edge per [[link]] between notes."""
import os
import re
from pathlib import Path

import obsidian

_LINK = re.compile(r"\[\[([^\]|#^]+)(?:[#^][^\]|]*)?(?:\|[^\]]*)?\]\]")
_ID = re.compile(r"^id:\s*(\S+)", re.M)
_TYPE = re.compile(r"^type:\s*(\S+)", re.M)
MAX_NOTES = 4000  # a huge vault would freeze the view: the newest notes are kept


def build(include_transcripts=False):
    """{"nodes": [{id, name, group, type, meeting_id, path}], "edges": [[source, target]]}. A node's id is its path
    inside the vault without ".md"; its group is the top folder ("Temas", "Personas"…, "" for the root)."""
    v = obsidian.vault()
    files = []
    if v.is_dir():
        for dirpath, dirnames, filenames in os.walk(v):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            files += [Path(dirpath) / f for f in filenames if f.lower().endswith(".md")]
    if not include_transcripts:
        files = [f for f in files if f.relative_to(v).parts[0] != obsidian.TRANSCRIPTS]
    if len(files) > MAX_NOTES:
        files = sorted(files, key=lambda f: f.stat().st_mtime)[-MAX_NOTES:]

    nodes, texts = {}, {}
    by_path, by_stem = {}, {}
    for f in files:
        rel = f.relative_to(v).with_suffix("").as_posix()
        try:
            text = f.read_text("utf-8", errors="ignore")
        except OSError:
            continue
        head = text[:600]
        m_id, m_type = _ID.search(head), _TYPE.search(head)
        parts = rel.split("/")
        nodes[rel] = {"id": rel, "name": f.stem, "group": parts[0] if len(parts) > 1 else "",
                      "type": m_type.group(1) if m_type else None,
                      "meeting_id": m_id.group(1) if m_id and m_type and m_type.group(1) == "reunion" else None,
                      "path": str(f)}
        texts[rel] = text
        by_path[rel.lower()] = rel
        by_stem.setdefault(f.stem.lower(), []).append(rel)
        for a in obsidian.aliases_of(head) if parts[0] in (obsidian.PEOPLE, obsidian.TOPICS) else []:
            by_stem.setdefault(a.lower(), []).append(rel)

    def resolve(target):
        t = target.strip().removesuffix(".md")
        if t.lower() in by_path:
            return by_path[t.lower()]
        cands = by_stem.get(t.split("/")[-1].lower())
        return min(cands, key=len) if cands else None  # Obsidian picks the shortest path

    edges = set()
    for rel, text in texts.items():
        for target in _LINK.findall(text):
            dest = resolve(target)
            if dest and dest != rel:
                edges.add((rel, dest) if rel < dest else (dest, rel))
    return {"nodes": list(nodes.values()), "edges": [list(e) for e in sorted(edges)]}
