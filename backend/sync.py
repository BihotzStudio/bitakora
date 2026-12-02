"""Two-way sync with the Obsidian vault.

Every file the app writes is tracked with the hash of what was written. A file whose content no longer
matches was edited in Obsidian:
- meeting notes: the edit is imported into the app (title, summary, decisions, notes and ticked tasks);
- daily journals: the edit is imported and the day is no longer regenerated automatically;
- transcripts: marked as edited (not imported) so they are not overwritten without a backup.
Before the app overwrites content the user changed, the file is copied to %APPDATA%/MeetingNotes/obsidian_backups.
"""
import hashlib
import os
import shutil
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

import config
import obsidian

BACKUP_DIR = config.APP_DIR / "obsidian_backups"
POLL_SECONDS = 30  # cheap (one stat per tracked file), and any app write imports pending edits first anyway


def sha(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


def _read(path):
    return Path(path).read_text("utf-8", errors="replace")


def _key(path):
    return str(Path(path))


class Sync:
    def __init__(self, store, emit, on_change=lambda kind, ref, path: None):
        self.store = store
        self.emit = emit
        self.on_change = on_change  # e.g. reindex the file for search
        self.lock = threading.RLock()

    # ---------- writing (app -> Obsidian) ----------
    def backup(self, path, text):
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        dest = BACKUP_DIR / f"{Path(path).stem} · {datetime.now():%Y-%m-%d %H%M%S}.md"
        dest.write_text(text, "utf-8")
        print(f"sync: copia de seguridad de tu versión editada → {dest}", flush=True)
        return dest

    def user_edited(self, path):
        """True if the file differs from what the app last wrote/imported (or exists but was never tracked)."""
        path = _key(path)
        if not os.path.exists(path):
            return False
        t = self.store.tracked(path)
        return t is None or sha(_read(path)) != t["hash"]

    def write(self, path, text, kind, ref):
        path = _key(path)
        with self.lock:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            if os.path.exists(path):
                current = _read(path)
                t = self.store.tracked(path)
                if current == text and t and t["hash"] == sha(text):
                    return  # nothing changed: no write (OneDrive would upload it again for nothing)
                # User text: changed since the app wrote it, or imported from Obsidian (edited=1), which may hold
                # parts the app does not parse (lines above "## Notas", extra sections…).
                if current != text and (t is None or sha(current) != t["hash"] or t["edited"]):
                    self.backup(path, current)  # we are about to replace something the user wrote
            Path(path).write_text(text, "utf-8")
            self.store.track_file(path, kind, ref, sha(text), os.path.getmtime(path))

    def remove(self, path):
        path = _key(path)
        with self.lock:
            if os.path.exists(path):
                if self.user_edited(path):
                    self.backup(path, _read(path))
                os.remove(path)
            self.store.untrack(path)

    def move(self, old, new):
        """Moves a file inside the vault keeping its tracking (hash, edited flag). Returns the new path."""
        old, new = _key(old), _key(new)
        with self.lock:
            if old == new or not os.path.exists(old):
                return old
            Path(new).parent.mkdir(parents=True, exist_ok=True)
            if os.path.exists(new):
                raise FileExistsError(new)
            os.replace(old, new)
            t = self.store.tracked(old)
            if t:
                self.store.untrack(old)
                self.store.track_file(new, t["kind"], t["ref"], t["hash"], os.path.getmtime(new), t["edited"])
            return new

    def retrack(self, path, text):
        """The app changed a tracked file in place (e.g. fixed its links): it is still in sync."""
        path = _key(path)
        t = self.store.tracked(path)
        if t:
            self.store.track_file(path, t["kind"], t["ref"], sha(text), os.path.getmtime(path), t["edited"])

    def io(self):
        sync = self

        class SyncIO(obsidian.PlainIO):
            def write(self, path, text, kind, ref):
                sync.write(path, text, kind, ref)

            def remove(self, path):
                sync.remove(path)
        return SyncIO()

    # ---------- reading (Obsidian -> app) ----------
    def pull_meeting(self, mid, path=None):
        """Imports pending Obsidian edits of a meeting note. Returns True if something was imported."""
        m = self.store.get_meeting(mid)
        if not m:
            return False
        path = path or m.get("obsidian_path")
        if not path or not os.path.exists(path) or not self.user_edited(path):
            return False
        with self.lock:
            text = _read(path)
            parsed = obsidian.parse_meeting_note(text)
            if not parsed:  # no longer in our format: keep it as the user left it, stop treating it as ours
                print(f"sync: {path} ya no tiene el formato de nota de reunión; no se importa", flush=True)
                self.store.track_file(_key(path), "meeting", mid, sha(text), os.path.getmtime(path), edited=1)
                return False
            meta = dict(m.get("meta") or {})
            meta.update({"resumen": parsed["resumen"], "decisiones": parsed["decisiones"],
                         "fm_extra": parsed["fm_extra"], "tags": parsed["tags"],
                         "obsidian_edited": True})  # regenerating must back this version up
            fields = {"enhanced_md": parsed["notes_md"], "summary": parsed["resumen"], "meta": meta}
            if parsed["title"] and parsed["title"] != m["title"]:
                fields["title"] = parsed["title"]
            self.store.update_meeting(mid, **fields)
            self.store.track_file(_key(path), "meeting", mid, sha(text), os.path.getmtime(path), edited=1)
        print(f"sync: importados cambios de Obsidian en «{parsed['title'] or m['title']}»", flush=True)
        self.emit("meeting_synced", {"meeting_id": mid, "title": fields.get("title", m["title"])})
        self.on_change("meeting", mid, path)
        return True

    def pull_daily(self, day, path):
        import daily
        with self.lock:
            text = _read(path)
            md = daily.parse_daily(text)
            rec = self.store.get_daily(day)
            if rec:
                self.store.save_daily(day, md, rec["meeting_ids"], _key(path))
            self.store.track_file(_key(path), "daily", day, sha(text), os.path.getmtime(path), edited=1)
        print(f"sync: importados cambios de Obsidian en el diario {day} (ya no se regenera solo)", flush=True)
        self.emit("daily", {"date": day, "state": "synced"})
        self.on_change("daily", day, path)

    def daily_edited(self, day):
        return self.file_edited("daily", day)

    def file_edited(self, kind, ref):
        """True if the app's file for (kind, ref) was changed in Obsidian (so it is not rewritten automatically)."""
        t = next((t for t in self.store.tracked() if t["kind"] == kind and t["ref"] == ref), None)
        return bool(t and (t["edited"] or self.user_edited(t["path"])))

    # ---------- watcher ----------
    def baseline(self):
        """Files written before sync existed are adopted as-is (assumed in sync with the app)."""
        v = obsidian.vault()
        for m in self.store.list_meetings():
            p = m.get("obsidian_path")
            if p and os.path.exists(p) and not self.store.tracked(_key(p)):
                self.store.track_file(_key(p), "meeting", m["id"], sha(_read(p)), os.path.getmtime(p))
                for tp in obsidian.transcript_candidates(v, Path(p)):
                    if tp.exists() and not self.store.tracked(_key(tp)):
                        self.store.track_file(_key(tp), "transcript", m["id"], sha(_read(tp)), os.path.getmtime(tp))
        for p in (v / obsidian.DAILY).rglob("*.md") if (v / obsidian.DAILY).is_dir() else []:
            if not self.store.tracked(_key(p)) and "type: diario" in _read(p)[:300]:
                self.store.track_file(_key(p), "daily", p.stem, sha(_read(p)), os.path.getmtime(p))

    def poll_once(self):
        tracked = self.store.tracked()
        missing = [t for t in tracked if not os.path.exists(t["path"])]
        vault_root = Path(config.get()["vault_path"])
        # The whole vault moved (renamed folder, OneDrive moving Documents) or most files vanished at once: that
        # is not the user deleting notes one by one. Wait until the vault is back or the setting is fixed.
        if missing and (not vault_root.is_dir() or (len(missing) >= 5 and len(missing) > len(tracked) // 2)):
            if not getattr(self, "_vault_warned", False):
                self._vault_warned = True
                print(f"sync: faltan {len(missing)} de {len(tracked)} archivos del vault ({vault_root}); "
                      "¿se ha movido la carpeta? No se marcan como borrados", flush=True)
                self.emit("vault_missing", {"path": str(vault_root), "missing": len(missing)})
            return
        self._vault_warned = False
        for t in tracked:
            path = t["path"]
            try:
                if not os.path.exists(path):
                    self._missing(t)
                    continue
                mtime = os.path.getmtime(path)
                if abs(mtime - (t["mtime"] or 0)) < 0.001:
                    continue
                text = _read(path)
                if sha(text) == t["hash"]:  # touched (e.g. OneDrive sync) but same content
                    self.store.track_file(path, t["kind"], t["ref"], t["hash"], mtime, t["edited"])
                    continue
                if t["kind"] == "meeting":
                    self.pull_meeting(t["ref"], path)
                elif t["kind"] == "daily":
                    self.pull_daily(t["ref"], path)
                else:  # transcript, recurring meeting…: remember it was edited so a rewrite keeps a backup
                    self.store.track_file(path, t["kind"], t["ref"], t["hash"], mtime, edited=1)
                    print(f"sync: {t['kind']} editado en Obsidian: {Path(path).name}", flush=True)
            except Exception:
                traceback.print_exc()

    def _missing(self, t):
        """A tracked file disappeared: renamed/moved (found again by id) or deleted in Obsidian."""
        self.store.untrack(t["path"])
        if t["kind"] != "meeting":
            return
        m = self.store.get_meeting(t["ref"])
        if not m or m.get("obsidian_path") != t["path"]:
            return
        found = obsidian.find_meeting_note(t["ref"])
        if found:
            print(f"sync: nota movida/renombrada en Obsidian → {found}", flush=True)
            meta = dict(m.get("meta") or {})
            meta["user_moved"] = True  # rewrites keep the user's file name and folder
            self.store.update_meeting(t["ref"], obsidian_path=str(found), meta=meta)
            self.store.track_file(_key(found), "meeting", t["ref"], "", 0)  # empty hash: next poll imports it
        else:
            print(f"sync: nota borrada en Obsidian: {t['path']} (no se volverá a crear sola)", flush=True)
            meta = dict(m.get("meta") or {})
            meta["obsidian_deleted"] = True
            self.store.update_meeting(t["ref"], obsidian_path=None, meta=meta)
            self.emit("meeting_synced", {"meeting_id": t["ref"], "title": m["title"]})

    def run_forever(self):
        try:
            self.baseline()
        except Exception:
            traceback.print_exc()
        while True:
            time.sleep(POLL_SECONDS)
            try:
                self.poll_once()
            except Exception:
                traceback.print_exc()
