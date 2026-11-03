"""Local knowledge base: indexes Markdown notes (Obsidian vaults) with embeddings for semantic recall."""
import os
import re
import traceback
from datetime import datetime
from pathlib import Path

import numpy as np

import config
import llm

SKIP_DIRS = {".obsidian", ".trash", ".git"}  # transcripts are indexed for the chat; live recall skips them
_FRONTMATTER_RE = re.compile(r"^---\n.*?\n---\n", re.S)
_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _chunks(text, size=1100, overlap=150):
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out, cur = [], ""
    for p in paras:
        if len(cur) + len(p) + 2 > size and cur:
            out.append(cur)
            cur = cur[-overlap:] + "\n\n" + p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
        while len(cur) > size * 1.6:  # very long paragraph
            out.append(cur[:size])
            cur = cur[size - overlap:]
    if cur.strip():
        out.append(cur)
    return out


class Knowledge:
    def __init__(self, store):
        self.store = store

    def roots(self):
        s = config.get()
        return [p for p in [s["vault_path"], *s["extra_index_paths"]] if p and os.path.isdir(p)]

    def index_file(self, path, mtime=None):
        path = str(Path(path))
        mtime = mtime or os.path.getmtime(path)
        raw = Path(path).read_text("utf-8", errors="ignore")
        body = _FRONTMATTER_RE.sub("", raw).strip()
        title = Path(path).stem
        m = _DATE_RE.search(title) or _DATE_RE.search(raw[:400])
        date = m.group(1) if m else datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")
        if len(body) < 40:
            self.store.delete_chunks(path)
            return 0
        pieces = _chunks(body)
        vecs = llm.embed([f"{title}\n{p}" for p in pieces])
        self.store.replace_chunks(path, title, date, mtime, list(zip(pieces, vecs)))
        return len(pieces)

    def reindex(self, progress=lambda done, total: None):
        # Vectors from another embeddings model can't be compared with the new ones: start over.
        marker = config.APP_DIR / "index_model.txt"
        model = config.get()["embed_model"]
        if not marker.exists() or marker.read_text("utf-8").strip() != model:
            if marker.exists():
                print(f"knowledge: nuevo modelo de búsqueda ({model}), se reindexa todo", flush=True)
                self.store.clear_chunks()
            marker.write_text(model, "utf-8")
        known = self.store.chunk_refs()
        files = []
        for root in self.roots():
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
                files += [os.path.join(dirpath, f) for f in filenames if f.lower().endswith(".md")]
        seen = set()
        for i, f in enumerate(files):
            f = str(Path(f))
            seen.add(f)
            try:
                mt = os.path.getmtime(f)
                if known.get(f) is None or abs(known[f] - mt) > 1:
                    self.index_file(f, mt)
            except Exception:
                traceback.print_exc()
            progress(i + 1, len(files))
        for ref in set(known) - seen:
            self.store.delete_chunks(ref)
        return len(files)

    def search(self, text, k=5, exclude_refs=()):
        q = llm.embed([text])[0]
        rows, mat = self.store.chunk_matrix(q.shape[0])
        if not rows:
            return []
        scores = mat @ q
        best, out, used = np.argsort(-scores), [], set()
        for idx in best:
            r = rows[idx]
            if r["ref"] in exclude_refs or r["ref"] in used:
                continue
            used.add(r["ref"])
            out.append({**r, "score": float(scores[idx])})
            if len(out) >= k:
                break
        return out
