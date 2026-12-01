"""Keeps the Obsidian vault tidy.

- Files every dated note in its folder: Reuniones/ and Transcripciones/ by year/month/day, Diario/ and
  Notas del día/ by year/month (a vault from before the folders is moved over the first time).
- Merges duplicate people ("Ana", "Ana García" → "Ana García López") and topics ("CLS",
  "CLS (Cumulative Layout Shift)" → "CLS") into one note; the merged names become its `aliases`, so the app keeps
  writing to that note, and the duplicates go to the vault's .trash folder (recoverable).
- Once a week (and on the first run) the local model also groups topics that are the same thing under different
  names ("CLS e INP en Stores", "Caché de Vercel" / "Vercel Cache").
- Merges by hand too: a name added to a note's `aliases` merges the note with that name into it.
- Removes what isn't a person or a topic: rooms and teams ("Meeting Room …", "Sysops"), names in Ajustes →
  «No crear notas para», and history lines that point to meetings that no longer exist.
- Rewrites the app's meeting notes so links, people, topics and recurring-meeting pages point to the right notes,
  fixes links in the rest of the vault to files that moved, relinks the journals' ← → to the journals that exist,
  and removes empty notes, placeholders and folders.
- A one-off curation (vault_cure.json in the app's folder, written by hand or by a support session) is applied once:
  topic/people merges, names to ignore from now on and meetings to delete.

Runs at start-up when the vault still has the old layout, then once a day in the background; Ajustes can run it
by hand. Nothing the user wrote is deleted: merged notes keep every section, and removed files go to .trash."""
import json
import os
import re
import shutil
import threading
import time
import traceback
from datetime import date as Date, datetime
from pathlib import Path

import config
import llm
import obsidian
import series

LAYOUT = 3  # 1: flat folders; 2: year/month/day folders, aliases, recurring-meeting pages; 3: alias merges,
# ignored names, dead history lines, journal links to existing journals, 1:1 pages
STATE_PATH = config.APP_DIR / "vault_maintenance.json"
CURE_PATH = config.APP_DIR / "vault_cure.json"
DAILY_EVERY_S = 20 * 3600
LLM_EVERY_S = 6.5 * 86400
RUNNING = threading.Lock()

_DATE_NAME = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_ENTRY_STEM = obsidian.ENTRY_STEM


# ---------- state ----------
def state():
    try:
        return json.loads(STATE_PATH.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def due():
    """'full' (with the model) when the layout is old or a week has passed, 'daily', or None."""
    s, now = state(), time.time()
    if s.get("layout") != LAYOUT or now - s.get("last_llm", 0) > LLM_EVERY_S:
        return "full"
    if now - s.get("last_run", 0) > DAILY_EVERY_S:
        return "daily"
    return None


# ---------- helpers ----------
def _read(p):
    try:
        return Path(p).read_text("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _trash(v: Path, p: Path, sync=None):
    """Moves a file to the vault's .trash (Obsidian's own bin): recoverable, out of the graph and search."""
    dest_dir = v / ".trash"
    dest_dir.mkdir(exist_ok=True)
    dest = dest_dir / p.name
    if dest.exists():
        dest = dest_dir / f"{p.stem} · {datetime.now():%Y%m%d-%H%M%S}{p.suffix}"
    shutil.move(str(p), str(dest))
    if sync:
        sync.store.untrack(str(p))
    return dest


def _split(text):
    """(frontmatter or '', [(heading or None, [lines])]) of a note; the '# Title' line is dropped."""
    m = obsidian._FM_RE.match(text)
    fm, body = (text[:m.end()], text[m.end():]) if m else ("", text)
    sections, cur = [(None, [])], None
    for line in body.splitlines():
        if line.startswith("## "):
            cur = line[3:].strip()
            sections.append((cur, []))
        elif line.startswith("# ") and cur is None and not any(l.strip() for l in sections[0][1]):
            continue
        else:
            sections[-1][1].append(line)
    return fm, sections


def _entry_stem(line):
    m = _ENTRY_STEM.match(line)
    return m.group(1).strip() if m else None


def _entry_count(text):
    return sum(1 for l in (text or "").splitlines() if _entry_stem(l))


def _join(fm, title, sections):
    out = [fm.rstrip("\n")] if fm else []
    out.append(f"# {title}")
    pre = "\n".join(sections[0][1]).strip()
    if pre:
        out += ["", pre]
    for heading, lines in sections[1:]:
        body = "\n".join(lines).strip("\n")
        out += ["", f"## {heading}"] + ([body] if body.strip() else [])
    return "\n".join(out).rstrip() + "\n"


def merge_note_texts(canon_stem, canon_text, dups):
    """One note out of several: every section of the duplicates is kept (Historial entries once per meeting,
    sorted by date; other sections appended if not already there). dups: [(stem, text)]."""
    fm, secs = _split(canon_text or f"# {canon_stem}\n")  # a new canonical note takes a duplicate's frontmatter
    aliases = obsidian.aliases_of(canon_text or "")
    order = [h for h, _ in secs]
    by = {h: lines for h, lines in secs}
    for stem, text in dups:
        aliases += [stem, *obsidian.aliases_of(text)]
        dfm, dsecs = _split(text)
        if not fm and dfm:
            fm = dfm
        for heading, lines in dsecs:
            block = "\n".join(lines).strip()
            if not block:
                continue
            if heading not in by:
                order.append(heading)
                by[heading] = list(lines)
            elif heading == "Historial":
                by[heading] += lines
            elif block not in "\n".join(by[heading]):
                by[heading] += [""] + lines
    if "Historial" in by:  # one entry per meeting, oldest first (stems start with the date)
        seen, entries, other = set(), [], []
        for line in by["Historial"]:
            stem = _entry_stem(line)
            if stem is None:
                if line.strip():
                    other.append(line)
            elif stem not in seen:
                seen.add(stem)
                entries.append((stem, line))
        by["Historial"] = [l for _, l in sorted(entries, key=lambda e: e[0])] + other
    canon_low = canon_stem.lower()
    aliases = [a for a in dict.fromkeys(aliases) if a.lower() != canon_low]
    text = _join(fm, canon_stem, [(h, by[h]) for h in order])
    return obsidian.set_aliases(text, aliases)


# ---------- planning merges ----------
def _score(stem, text):
    """Which note of a group keeps its name: a capitalised name ('Cross Selling' over 'cross-selling'), then the
    one with more meetings, then the shorter ('CLS' over 'CLS (Cumulative Layout Shift)')."""
    return (stem[:1].isupper(), _entry_count(text), -len(stem))


def person_groups(notes):
    """{canonical: [duplicates]} for people. A name merges into another when it is the same name (accents, case)
    or a shorter form of exactly one longer name ("Ana" → "Ana García" → "Ana García López");
    "Cristian" with two different Cristians stays as it is."""
    toks = {stem: obsidian.person_tokens(stem) for stem in notes}
    target = {}
    for a, ta in toks.items():
        if not ta:
            continue
        same = [b for b, tb in toks.items() if b != a and tb == ta]
        longer = [b for b, tb in toks.items() if len(tb) > len(ta) and tb[:len(ta)] == ta]
        if longer:
            # The longer names must form one chain (each a prefix of the next): then the longest is the person.
            longest = max(longer, key=lambda b: len(toks[b]))
            if all(toks[longest][:len(toks[b])] == toks[b] for b in longer):
                target[a] = longest
        elif same:
            best = max([a, *same], key=lambda s: _score(s, notes[s]))
            if best != a:
                target[a] = best
    groups = {}
    for a in target:
        t = target[a]
        while t in target:  # follow the chain to the final name
            t = target[t]
        groups.setdefault(t, []).append(a)
    return groups


def alias_groups(notes, people=False):
    """{note: [notes merged into it]} from aliases added by hand: "Tests" with `aliases: [Tests de Browser]` takes
    the note "Tests de Browser". Two notes naming each other are left alone (the user hasn't decided)."""
    key = (lambda n: " ".join(obsidian.person_tokens(n))) if people else obsidian.topic_key
    by_key = {key(stem): stem for stem in notes}
    claims = {stem: {key(a) for a in obsidian.aliases_of(text)} - {key(stem), ""} for stem, text in notes.items()}
    out = {}
    for stem, keys in claims.items():
        for k in keys:
            other = by_key.get(k)
            if other and other != stem and key(stem) not in claims.get(other, set()):
                out.setdefault(stem, []).append(other)
    return out


def topic_groups(notes):
    """{canonical: [duplicates]} for topics with the same key ('CLS (Cumulative Layout Shift)' == 'CLS',
    'cross-selling' == 'Cross Selling', 'Content Stack' == 'Contentstack')."""
    by_key = {}
    for stem in notes:
        by_key.setdefault(obsidian.topic_key(stem), []).append(stem)
    out = {}
    for stems in by_key.values():
        if len(stems) > 1:
            best = max(stems, key=lambda s: _score(s, notes[s]))
            out[best] = [s for s in stems if s != best]
    return out


LLM_SYSTEM = """Ordenas la base de conocimiento de Obsidian de un equipo de desarrollo web. Recibes la lista de notas de "temas".
Agrupa las que tratan de la MISMA cosa y deberían ser una sola nota:
- variantes de nombre, siglas y su expansión, plurales, idiomas ("Caché de Vercel" / "Vercel Cache");
- un tema y sus combinaciones o matices menores ("CLS", "CLS e INP", "CLS e INP en Stores" → "CLS";
  "Freeze de desarrollo" / "Freeze temporal" → "Freeze de desarrollo");
- un caso concreto o un aspecto de un tema más general de la lista ("Tests de Browser", "Tests end-to-end" → "Tests";
  "Pull requests en Sentry", "Sentry POC" → "Sentry"; "Outlet Shop" → "Outlet"): una base con 100 temas de una sola
  reunión no sirve, una con 30 temas que se repiten sí.
NO agrupes cosas distintas aunque estén relacionadas: un producto y otro producto de la misma marca ("Vercel" y "Vercel Toolbar",
"GitHub" y "GitHub Copilot" son distintos), ni temas que solo comparten una palabra.
Responde SOLO con JSON: {"grupos": [{"nombre": "el miembro con el nombre más claro y general", "miembros": ["…", "…"]}]}
Cada grupo tiene 2 o más miembros copiados EXACTAMENTE de la lista. Si no hay nada que agrupar: {"grupos": []}."""


def llm_topic_groups(stems):
    """Groups proposed by the local model, checked against the real note names."""
    if len(stems) < 2 or not llm.available():
        return {}
    res = llm.chat([{"role": "system", "content": LLM_SYSTEM},
                    {"role": "user", "content": "Temas:\n" + "\n".join(f"- {s}" for s in stems)}],
                   json_mode=True, num_ctx=16384, max_tokens=3000, temperature=0.1)
    real = {s.lower(): s for s in stems}
    used, out = set(), {}
    for g in (res.get("grupos") if isinstance(res, dict) else None) or []:
        if not isinstance(g, dict):
            continue
        members = [real[m.strip().lower()] for m in g.get("miembros") or [] if isinstance(m, str) and m.strip().lower() in real]
        members = [m for m in dict.fromkeys(members) if m not in used]
        if len(members) < 2 or len(members) > 10:  # more: the model lumping unrelated things together
            continue
        name = real.get(str(g.get("nombre", "")).strip().lower())
        canon = name if name in members else min(members, key=len)
        used.update(members)
        out[canon] = [m for m in members if m != canon]
    return out


def _combine(*group_maps):
    """Several {canonical: [dups]} maps as one, following chains (a canonical that another map merges away)."""
    target = {}
    for gm in group_maps:
        for canon, dups in gm.items():
            for d in dups:
                if d != canon:
                    target[d] = canon

    def final(x, seen=()):
        while x in target and x not in seen:
            seen = (*seen, x)
            x = target[x]
        return x
    groups = {}
    for d in target:
        f = final(d)
        if f != d:
            groups.setdefault(f, []).append(d)
    return groups


# ---------- the run ----------
class Run:
    def __init__(self, store, sync, write_note, log=print):
        self.store, self.sync, self.write_note, self.log = store, sync, write_note, log
        self.v = obsidian.vault()
        self.link_map = {}  # old vault-relative link target → new one
        self.report = {"moved": 0, "merged": [], "removed": [], "rewritten": 0, "links_fixed": 0, "series": 0,
                       "errors": []}

    def _rel(self, p):
        return obsidian.rel(p)

    def moved(self, old, new):
        if str(old) != str(new):
            self.link_map[self._rel(old)] = self._rel(new)
            self.report["moved"] += 1

    # -- people and topics --
    def merge_folder(self, folder, use_llm):
        d = self.v / folder
        notes = {p.stem: _read(p) for p in d.glob("*.md")}
        notes = {k: t for k, t in notes.items() if t is not None}
        rename = {}
        if folder == obsidian.PEOPLE:
            me = (config.get()["user_name"] or "").strip().lower()
            for stem in list(notes):
                if stem.lower() == me or not obsidian.valid_person(stem, attendee=True):
                    _trash(self.v, d / f"{stem}.md")
                    self.report["removed"].append(f"{folder}/{stem}")
                    rename[stem] = None
                    notes.pop(stem)
            groups = _combine(person_groups(notes), alias_groups(notes, people=True))
        else:
            ignored = obsidian.ignored("topics")
            for stem in list(notes):
                if obsidian.is_ignored_topic(stem, ignored):
                    _trash(self.v, d / f"{stem}.md")
                    self.report["removed"].append(f"{folder}/{stem}")
                    rename[stem] = None
                    notes.pop(stem)
            groups = _combine(topic_groups(notes), alias_groups(notes))
            if use_llm:
                try:
                    groups = _combine(groups, llm_topic_groups(sorted(n for n in notes
                                                                      if n not in {d for ds in groups.values() for d in ds})))
                except Exception as e:
                    traceback.print_exc()
                    self.report["errors"].append(f"agrupar temas con el modelo: {e}")
        for canon, dups in groups.items():
            # Windows: "Scroll" and "scroll" are the same file, never a duplicate of itself.
            dups = [x for x in dups if x in notes and x.lower() != canon.lower()]
            if not dups:
                continue
            path = d / f"{canon}.md"
            text = merge_note_texts(canon, notes.get(canon), [(x, notes[x]) for x in dups])
            path.write_text(text, "utf-8")
            for x in dups:
                _trash(self.v, d / f"{x}.md")
                self.link_map[f"{folder}/{x}"] = f"{folder}/{canon}"
                rename[x] = canon
            self.report["merged"].append({"carpeta": folder, "nota": canon, "duplicados": dups})
            self.log(f"vault: {folder}/{canon} ← {', '.join(dups)}")
        return rename

    def update_meta(self, people, topics):
        """The app's own record of each meeting's people and topics uses the merged names too (chat scopes,
        briefs, the next rewrite). A name mapped to None is removed."""
        pl = {k.lower(): v for k, v in people.items()}
        tl = {k.lower(): v for k, v in topics.items()}
        if not pl and not tl:
            return
        for row in self.store.list_meetings():
            m = self.store.get_meeting(row["id"])
            meta = dict(m.get("meta") or {})
            changed = False
            new_people = []
            for p in meta.get("personas") or []:
                q = pl[str(p).lower()] if str(p).lower() in pl else p
                changed |= q != p
                if q and q not in new_people:
                    new_people.append(q)
            new_topics, seen = [], set()
            for t in meta.get("temas") or []:
                name = t.get("nombre") if isinstance(t, dict) else str(t)
                q = tl[str(name).lower()] if str(name).lower() in tl else name
                changed |= q != name
                if q and q.lower() not in seen:
                    seen.add(q.lower())
                    new_topics.append({**t, "nombre": q} if isinstance(t, dict) else q)
            if changed:
                meta["personas"], meta["temas"] = new_people, new_topics
                self.store.update_meeting(m["id"], meta=meta)

    # -- dated notes --
    def rewrite_meetings(self):
        for row in sorted(self.store.list_meetings(), key=lambda r: r["start_ts"]):  # history entries in date order
            m = self.store.get_meeting(row["id"])
            meta = m.get("meta") or {}
            if not (m.get("enhanced_md") and m.get("obsidian_path")) or meta.get("obsidian_deleted"):
                continue
            old = m["obsidian_path"]
            old_transcripts = [t for t in obsidian.transcript_candidates(self.v, Path(old)) if t.exists()]
            try:
                new = self.write_note(m)
            except Exception as e:
                traceback.print_exc()
                self.report["errors"].append(f"{m['title']}: {e}")
                continue
            if new and str(Path(new)) != str(Path(old)):
                self.moved(old, new)
                new_t = obsidian.transcript_candidates(self.v, Path(new))[0]
                for t in old_transcripts:
                    self.link_map[self._rel(t)] = self._rel(new_t)
            self.report["rewritten"] += 1

    def rewrite_dailies(self):
        import daily
        io = self.sync.io()
        for day in self.store.all_dailies():
            rec = self.store.get_daily(day)
            old = rec.get("obsidian_path")
            target = obsidian.daily_path(day)
            try:
                if self.sync.daily_edited(day):
                    # Edited in Obsidian: moved as it is (its links are fixed with the rest of the vault).
                    if old and os.path.exists(old) and str(Path(old)) != str(target):
                        new = self.sync.move(old, target)
                        self.store.repoint_file(str(Path(old)), new)
                        self.moved(old, new)
                    continue
                d = Date.fromisoformat(day)
                meetings = [m for m in (self.store.get_meeting(i) for i in rec["meeting_ids"]) if m]
                new = daily.write_obsidian(d, rec["md"], meetings, io, has_day_notes=bool(self.store.get_day_notes(day)),
                                           old_path=old)
                if str(Path(new)) != str(Path(old or "")):
                    self.store.save_daily(day, rec["md"], rec["meeting_ids"], new)
                    if old:
                        self.moved(old, new)
            except Exception as e:
                traceback.print_exc()
                self.report["errors"].append(f"diario {day}: {e}")

    def file_loose(self):
        """Any dated note (name starting with YYYY-MM-DD) outside its year/month(/day) folder is moved there:
        leftovers, notes written before this version, files the user dropped in."""
        user_moved = {str(Path(m["obsidian_path"])) for m in map(lambda r: self.store.get_meeting(r["id"]),
                                                                  self.store.list_meetings())
                      if m.get("obsidian_path") and (m.get("meta") or {}).get("user_moved")}
        for folder, by_day in ((obsidian.MEETINGS, True), (obsidian.TRANSCRIPTS, True),
                               (obsidian.DAILY, False), (obsidian.DAYNOTES, False)):
            root = self.v / folder
            if not root.is_dir():
                continue
            for p in list(root.rglob("*.md")):
                m = _DATE_NAME.match(p.name)
                if not m or str(p) in user_moved:
                    continue
                d = Date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                dest = root / (obsidian.day_dir(d) if by_day else obsidian.month_dir(d)) / p.name
                if dest == p:
                    continue
                if dest.exists():
                    self.report["errors"].append(f"no se mueve {folder}/{p.name}: ya existe en {self._rel(dest)}")
                    continue
                new = self.sync.move(p, dest)
                self.store.repoint_file(str(p), new)
                self.moved(p, new)

    # -- links, series, leftovers --
    def fix_links(self):
        if not self.link_map:
            return
        keys = sorted(self.link_map, key=len, reverse=True)
        pat = re.compile(r"\[\[(" + "|".join(re.escape(k) for k in keys) + r")(?=[|#\]])")
        for p in self.v.rglob("*.md"):
            if any(part.startswith(".") for part in p.relative_to(self.v).parts):
                continue
            text = _read(p)
            if not text or "[[" not in text:
                continue
            new = pat.sub(lambda m: "[[" + self.link_map[m.group(1)], text)
            if new != text:
                p.write_text(new, "utf-8")
                self.sync.retrack(p, new)
                self.report["links_fixed"] += 1

    def write_series(self):
        written = series.all_notes(self.store, self.sync.io())
        self.report["series"] = len(written)
        for t in self.store.tracked():
            if t["kind"] == "series" and str(Path(t["path"])) not in written:
                self.sync.remove(t["path"])  # a series renamed or gone (backed up if the user edited it)
        return written

    def apply_cure(self):
        """vault_cure.json, once: {"topics": {note: [names merged into it]}, "people": {…}, "ignore_topics": […],
        "ignore_people": […], "delete_meetings": [ids]}. Merges become aliases (the merge step does the rest)."""
        if not CURE_PATH.exists():
            return
        try:
            cure = json.loads(CURE_PATH.read_text("utf-8"))
        except (OSError, ValueError) as e:
            self.report["errors"].append(f"vault_cure.json: {e}")
            return
        for key, folder, kind in (("topics", obsidian.TOPICS, "tema"), ("people", obsidian.PEOPLE, "persona")):
            for canon, dups in (cure.get(key) or {}).items():
                canon = obsidian.safe_name(canon, 60)
                # An existing note with other capitals ("scroll" for "Scroll") is that note.
                canon = next((p.stem for p in (self.v / folder).glob("*.md") if p.stem.lower() == canon.lower()), canon)
                dups = [x for x in dups if x.lower() != canon.lower()]
                path = self.v / folder / f"{canon}.md"
                text = _read(path) if path.exists() else f"---\ntype: {kind}\n---\n# {canon}\n"
                if text is None:
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(obsidian.set_aliases(text, [*obsidian.aliases_of(text), *dups]), "utf-8")
        s = config.get()
        patch = {}
        for key, setting in (("ignore_topics", "ignored_topics"), ("ignore_people", "ignored_people")):
            names = [n for n in cure.get(key) or [] if n not in (s.get(setting) or [])]
            if names:
                patch[setting] = [*(s.get(setting) or []), *names]
        if patch:
            config.update(patch)
        for mid in cure.get("delete_meetings") or []:
            self.delete_meeting(mid)
        CURE_PATH.replace(CURE_PATH.with_name("vault_cure.applied.json"))
        self.log(f"vault: curación aplicada ({len(cure.get('topics') or {})} temas, "
                 f"{len(cure.get('delete_meetings') or [])} reuniones borradas)")

    def delete_meeting(self, mid):
        """A meeting that isn't one (a call nobody answered): out of the app, its notes to the vault's .trash."""
        m = self.store.get_meeting(mid)
        if not m:
            return
        for p in [m.get("obsidian_path")] + ([str(t) for t in obsidian.transcript_candidates(self.v, Path(m["obsidian_path"]))]
                                             if m.get("obsidian_path") else []):
            if p and os.path.exists(p):
                _trash(self.v, Path(p), self.sync)
        self.store.delete_meeting(mid)
        shutil.rmtree(config.AUDIO_DIR / mid, ignore_errors=True)
        self.report["removed"].append(f"reunión {m['title']} ({datetime.fromtimestamp(m['start_ts']):%d/%m %H:%M})")

    def drop_dead_entries(self):
        """History lines of people/topic notes that point to a meeting note that no longer exists (deleted in the app
        or in Obsidian, a call discarded): a dead link and a ghost node in the graph."""
        link = re.compile(r"^\s*- \[\[([^\]|#]+)")
        for folder in (obsidian.PEOPLE, obsidian.TOPICS):
            for p in (self.v / folder).glob("*.md"):
                text = _read(p)
                if not text:
                    continue
                keep, dropped = [], 0
                for line in text.split("\n"):
                    m = link.match(line)
                    target = m.group(1).strip() if m else ""
                    if "/" in target and target.startswith((obsidian.MEETINGS + "/", obsidian.TRANSCRIPTS + "/")) \
                            and not (self.v / f"{target}.md").exists():
                        dropped += 1
                        continue
                    keep.append(line)
                if dropped:
                    new = "\n".join(keep)
                    p.write_text(new, "utf-8")
                    self.sync.retrack(p, new)
                    self.report["links_fixed"] += 1

    def relink_journals(self):
        import daily
        self.report["links_fixed"] += daily.relink_nav(self.sync.retrack)

    def drop_empty_notes(self):
        """People/topic notes with nothing in them (no meetings, no notes) are leftovers of merges or renames."""
        for folder in (obsidian.PEOPLE, obsidian.TOPICS):
            for p in (self.v / folder).glob("*.md"):
                text = _read(p)
                if text is None:
                    continue
                fm, secs = _split(text)
                if obsidian.aliases_of(text) or "type:" not in fm:
                    continue
                if not any(l.strip() for _, lines in secs for l in lines):
                    _trash(self.v, p)
                    self.report["removed"].append(f"{folder}/{p.stem}")

    def drop_empty_dirs(self):
        for folder in (obsidian.MEETINGS, obsidian.TRANSCRIPTS, obsidian.DAILY, obsidian.DAYNOTES, obsidian.SERIES):
            root = self.v / folder
            if not root.is_dir():
                continue
            for d in sorted((x for x in root.rglob("*") if x.is_dir()), key=lambda x: len(x.parts), reverse=True):
                try:
                    if not any(d.iterdir()):
                        d.rmdir()
                except OSError:
                    pass

    def run(self, use_llm):
        self.sync.poll_once()  # edits made in Obsidian are imported before anything is rewritten
        self.apply_cure()
        people = self.merge_folder(obsidian.PEOPLE, False)
        topics = self.merge_folder(obsidian.TOPICS, use_llm)
        self.update_meta(people, topics)
        self.rewrite_meetings()
        self.rewrite_dailies()
        self.file_loose()
        self.fix_links()
        self.relink_journals()
        self.drop_dead_entries()
        self.write_series()
        self.drop_empty_notes()
        self.drop_empty_dirs()
        return self.report


def run(store, sync, write_note, use_llm=False, log=print):
    """One clean-up pass. write_note(meeting) rewrites a meeting's note (server.write_note). Returns the report."""
    with RUNNING:
        started = time.time()
        report = Run(store, sync, write_note, log).run(use_llm)
        s = state()
        s.update({"layout": LAYOUT, "last_run": time.time(), "report": report,
                  "seconds": round(time.time() - started, 1)})
        if use_llm:
            s["last_llm"] = time.time()
        STATE_PATH.write_text(json.dumps(s, ensure_ascii=False, indent=1), "utf-8")
        log(f"vault: limpieza hecha en {s['seconds']} s · {report['moved']} movidos · "
            f"{len(report['merged'])} fusiones · {len(report['removed'])} quitados · {report['links_fixed']} notas con enlaces "
            f"arreglados · {report['series']} reuniones recurrentes" + (f" · errores: {report['errors']}" if report['errors'] else ""))
        return report
