"""SQLite storage for meetings, transcript segments and knowledge embeddings."""
import json
import sqlite3
import threading
import time
import uuid

import numpy as np

from config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    start_ts REAL,
    end_ts REAL,
    calendar_event_id TEXT,
    attendees TEXT DEFAULT '[]',
    notes_md TEXT DEFAULT '',
    enhanced_md TEXT DEFAULT '',
    summary TEXT DEFAULT '',
    status TEXT DEFAULT 'idle',
    obsidian_path TEXT,
    created_ts REAL,
    updated_ts REAL
);
CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    meeting_id TEXT NOT NULL,
    source TEXT NOT NULL,
    start REAL,
    end REAL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_segments_meeting ON segments(meeting_id);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref TEXT NOT NULL,
    title TEXT,
    date TEXT,
    mtime REAL,
    text TEXT NOT NULL,
    emb BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_ref ON chunks(ref);
CREATE TABLE IF NOT EXISTS meeting_speakers (
    meeting_id TEXT NOT NULL,
    key TEXT NOT NULL,          -- 's1', 's2'… referenced by segments.speaker
    name TEXT,                  -- NULL until named (shown as "Persona N")
    emb BLOB,
    PRIMARY KEY (meeting_id, key)
);
CREATE TABLE IF NOT EXISTS daily (
    date TEXT PRIMARY KEY,      -- YYYY-MM-DD (local)
    md TEXT NOT NULL,
    meeting_ids TEXT,           -- JSON list of the meetings it summarizes
    obsidian_path TEXT,
    updated_ts REAL
);
CREATE TABLE IF NOT EXISTS monthly (
    month TEXT PRIMARY KEY,     -- YYYY-MM
    md TEXT NOT NULL,
    days TEXT,                  -- JSON list of the journal dates it summarizes
    obsidian_path TEXT,
    updated_ts REAL
);
CREATE TABLE IF NOT EXISTS transcript_fixes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    meeting_id TEXT,
    model_text TEXT NOT NULL,   -- what the transcription produced
    fixed_text TEXT NOT NULL,   -- what the user says was actually said
    ts REAL
);
CREATE TABLE IF NOT EXISTS day_notes (
    date TEXT PRIMARY KEY,      -- YYYY-MM-DD (local)
    todos TEXT DEFAULT '[]',    -- JSON [{id, text, done, since}]; pending ones are carried to the next day
    notes_md TEXT DEFAULT '',
    updated_ts REAL,
    processed_ts REAL,          -- last time the notes were distilled into the vault
    result TEXT                 -- JSON {resumen, temas, path}
);
CREATE TABLE IF NOT EXISTS obsidian_files (
    path TEXT PRIMARY KEY,      -- every vault file the app writes
    kind TEXT NOT NULL,         -- meeting | transcript | daily
    ref TEXT,                   -- meeting id or YYYY-MM-DD
    hash TEXT NOT NULL,         -- content the app last wrote or imported: a different file = user edit
    mtime REAL,
    edited INTEGER DEFAULT 0    -- user edit the app did not import (transcripts) or must not overwrite (daily)
);
CREATE TABLE IF NOT EXISTS voices (
    name TEXT PRIMARY KEY,      -- voice profile learned when the user names a speaker
    emb BLOB NOT NULL,
    n INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS briefs (
    event_id TEXT PRIMARY KEY,  -- calendar event the brief prepares
    md TEXT NOT NULL,
    sources TEXT DEFAULT '[]',  -- JSON [{meeting_id, title, start_ts}] it was written from
    ts REAL
);
CREATE TABLE IF NOT EXISTS speaker_timeline (
    meeting_id TEXT NOT NULL,   -- who Teams showed as speaking, sampled during the call
    ts REAL NOT NULL,
    name TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_timeline_meeting ON speaker_timeline(meeting_id);
"""

MEETING_FIELDS = {"title", "start_ts", "end_ts", "calendar_event_id", "attendees", "notes_md",
                  "enhanced_md", "summary", "status", "obsidian_path", "meta"}


class Store:
    def __init__(self, path=DB_PATH):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self._matrix = None  # cached (rows, matrix) for vector search
        with self.lock:
            self.db.executescript(SCHEMA)
            cols = {r["name"] for r in self.db.execute("PRAGMA table_info(segments)")}
            if "raw_text" not in cols:
                self.db.execute("ALTER TABLE segments ADD COLUMN raw_text TEXT")
            if "pass" not in cols:  # 'live' (during the call) or 'final' (re-transcribed afterwards)
                self.db.execute("ALTER TABLE segments ADD COLUMN pass TEXT DEFAULT 'live'")
            if "speaker" not in cols:  # meeting_speakers.key for remote voices (final pass only)
                self.db.execute("ALTER TABLE segments ADD COLUMN speaker TEXT")
            if "user_edited" not in cols:  # corrected by the user: a ground-truth sample for measuring accuracy
                self.db.execute("ALTER TABLE segments ADD COLUMN user_edited INTEGER DEFAULT 0")
            mcols = {r["name"] for r in self.db.execute("PRAGMA table_info(meetings)")}
            if "meta" not in mcols:  # topics/people/decisions, kept to rewrite the note without the LLM
                self.db.execute("ALTER TABLE meetings ADD COLUMN meta TEXT")
            # A crash mid-recording would otherwise leave a meeting stuck as "recording".
            self.db.execute("UPDATE meetings SET status='done' WHERE status='recording'")
            self.db.commit()

    # ---------- meetings ----------
    @staticmethod
    def _meeting(row):
        d = dict(row)
        d["attendees"] = json.loads(d.get("attendees") or "[]")
        if "meta" in d:
            d["meta"] = json.loads(d["meta"] or "{}")
        return d

    def create_meeting(self, title=None, event=None):
        ev = event or {}
        mid = uuid.uuid4().hex[:12]
        now = time.time()
        with self.lock:
            self.db.execute(
                "INSERT INTO meetings (id, title, start_ts, calendar_event_id, attendees, created_ts, updated_ts)"
                " VALUES (?,?,?,?,?,?,?)",
                (mid, ev.get("title") or title or "Nueva reunión", ev.get("start_ts") or now,
                 ev.get("id"), json.dumps(ev.get("attendees", []), ensure_ascii=False), now, now),
            )
            self.db.commit()
        return self.get_meeting(mid)

    def list_meetings(self):
        with self.lock:
            rows = self.db.execute(
                "SELECT id, title, start_ts, end_ts, status, summary, attendees, calendar_event_id,"
                " obsidian_path FROM meetings ORDER BY start_ts DESC"
            ).fetchall()
        return [self._meeting(r) for r in rows]

    def meeting_index(self):
        """Light rows for grouping recurring meetings: no notes, just what identifies the meeting."""
        with self.lock:
            rows = self.db.execute(
                "SELECT id, title, start_ts, status, summary, obsidian_path, calendar_event_id,"
                " json_extract(meta, '$.series_id') AS series_id, enhanced_md != '' AS has_notes"
                " FROM meetings ORDER BY start_ts"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_meeting(self, mid, with_segments=False):
        with self.lock:
            row = self.db.execute("SELECT * FROM meetings WHERE id=?", (mid,)).fetchone()
        if not row:
            return None
        d = self._meeting(row)
        if with_segments:
            d["segments"] = self.segments(mid)
        return d

    def find_by_event(self, event_id):
        with self.lock:
            row = self.db.execute("SELECT id FROM meetings WHERE calendar_event_id=? ORDER BY start_ts DESC",
                                  (event_id,)).fetchone()
        return self.get_meeting(row["id"]) if row else None

    def update_meeting(self, mid, **fields):
        fields = {k: v for k, v in fields.items() if k in MEETING_FIELDS}
        if not fields:
            return self.get_meeting(mid)
        for k in ("attendees", "meta"):
            if k in fields:
                fields[k] = json.dumps(fields[k], ensure_ascii=False)
        fields["updated_ts"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.lock:
            self.db.execute(f"UPDATE meetings SET {cols} WHERE id=?", (*fields.values(), mid))
            self.db.commit()
        return self.get_meeting(mid)

    def delete_meeting(self, mid):
        with self.lock:
            self.db.execute("DELETE FROM segments WHERE meeting_id=?", (mid,))
            self.db.execute("DELETE FROM meeting_speakers WHERE meeting_id=?", (mid,))
            self.db.execute("DELETE FROM speaker_timeline WHERE meeting_id=?", (mid,))
            self.db.execute("DELETE FROM meetings WHERE id=?", (mid,))
            self.db.commit()

    # ---------- transcript ----------
    def add_segment(self, mid, source, start, end, text):
        with self.lock:
            cur = self.db.execute("INSERT INTO segments (meeting_id, source, start, end, text) VALUES (?,?,?,?,?)",
                                  (mid, source, start, end, text))
            self.db.commit()
            return {"id": cur.lastrowid, "meeting_id": mid, "source": source, "start": start, "end": end,
                    "text": text}

    def update_segment_text(self, seg_id, text, user=False):
        """Keeps the first (Whisper) version in raw_text so corrections can be undone and measured."""
        with self.lock:
            self.db.execute("UPDATE segments SET raw_text=COALESCE(raw_text, text), text=?, "
                            "user_edited=MAX(COALESCE(user_edited,0), ?) WHERE id=?", (text, int(user), seg_id))
            self.db.commit()

    def get_segment(self, seg_id):
        with self.lock:
            row = self.db.execute("SELECT * FROM segments WHERE id=?", (seg_id,)).fetchone()
        return dict(row) if row else None

    def transcript_index(self):
        """Per meeting: number of turns, first/last time and whether the final transcript exists."""
        with self.lock:
            rows = self.db.execute(
                "SELECT meeting_id, COUNT(*) AS n, MIN(start) AS first, MAX(end) AS last, "
                "MAX(CASE WHEN pass='final' THEN 1 ELSE 0 END) AS has_final, SUM(LENGTH(text)) AS chars "
                "FROM segments GROUP BY meeting_id").fetchall()
        return {r["meeting_id"]: dict(r) for r in rows}

    def current_segments(self):
        """Every meeting's current transcript lines (final where it exists, else live) with speaker names."""
        with self.lock:
            rows = self.db.execute(
                "SELECT s.id, s.meeting_id, s.source, s.start, s.text, s.speaker, ms.name AS speaker_name "
                "FROM segments s LEFT JOIN meeting_speakers ms ON ms.meeting_id = s.meeting_id AND ms.key = s.speaker "
                "WHERE COALESCE(s.pass,'live')='final' OR NOT EXISTS "
                "(SELECT 1 FROM segments f WHERE f.meeting_id = s.meeting_id AND f.pass='final') "
                "ORDER BY s.meeting_id, s.start").fetchall()
        return [dict(r) for r in rows]

    def add_transcript_fix(self, meeting_id, model_text, fixed_text):
        """Ground truth for measuring accuracy; kept even if the meeting is re-transcribed later."""
        with self.lock:
            self.db.execute("INSERT INTO transcript_fixes (meeting_id, model_text, fixed_text, ts) VALUES (?,?,?,?)",
                            (meeting_id, model_text, fixed_text, time.time()))
            self.db.commit()

    def transcript_fixes(self):
        with self.lock:
            rows = self.db.execute("SELECT * FROM transcript_fixes ORDER BY ts").fetchall()
        return [dict(r) for r in rows]

    def delete_segment(self, seg_id):
        with self.lock:
            self.db.execute("DELETE FROM segments WHERE id=?", (seg_id,))
            self.db.commit()

    def segments(self, mid, which=None):
        """The final transcript if there is one, else the live one; `which` forces 'live' or 'final'."""
        with self.lock:
            if which is None:
                has_final = self.db.execute("SELECT 1 FROM segments WHERE meeting_id=? AND pass='final' LIMIT 1",
                                            (mid,)).fetchone()
                which = "final" if has_final else "live"
            rows = self.db.execute(
                "SELECT s.*, ms.name AS speaker_name FROM segments s LEFT JOIN meeting_speakers ms"
                " ON ms.meeting_id = s.meeting_id AND ms.key = s.speaker"
                " WHERE s.meeting_id=? AND COALESCE(s.pass,'live')=? ORDER BY s.start", (mid, which)).fetchall()
        return [dict(r) for r in rows]

    def replace_final(self, mid, segs):
        """segs: dicts with source, start, end, text (absolute epoch times, like live segments) and optional speaker."""
        with self.lock:
            self.db.execute("DELETE FROM segments WHERE meeting_id=? AND pass='final'", (mid,))
            self.db.executemany(
                "INSERT INTO segments (meeting_id, source, start, end, text, pass, speaker) VALUES (?,?,?,?,?, 'final', ?)",
                [(mid, s["source"], s["start"], s["end"], s["text"], s.get("speaker")) for s in segs])
            self.db.commit()

    # ---------- day notes (TODO + notes) ----------
    @staticmethod
    def _day(row):
        d = dict(row)
        d["todos"] = json.loads(d["todos"] or "[]")
        d["result"] = json.loads(d["result"]) if d.get("result") else None
        return d

    def get_day_notes(self, day):
        with self.lock:
            row = self.db.execute("SELECT * FROM day_notes WHERE date=?", (day,)).fetchone()
        return self._day(row) if row else None

    def last_day_notes_before(self, day):
        with self.lock:
            row = self.db.execute("SELECT * FROM day_notes WHERE date<? ORDER BY date DESC LIMIT 1", (day,)).fetchone()
        return self._day(row) if row else None

    def save_day_notes(self, day, todos=None, notes_md=None):
        with self.lock:  # read and write together: a TODO added from a meeting can't be lost to the autosave
            cur = self.get_day_notes(day) or {"todos": [], "notes_md": ""}
            todos = cur["todos"] if todos is None else todos
            notes_md = cur["notes_md"] if notes_md is None else notes_md
            self.db.execute(
                "INSERT INTO day_notes (date, todos, notes_md, updated_ts) VALUES (?,?,?,?) "
                "ON CONFLICT(date) DO UPDATE SET todos=excluded.todos, notes_md=excluded.notes_md, updated_ts=excluded.updated_ts",
                (day, json.dumps(todos, ensure_ascii=False), notes_md, time.time()))
            self.db.commit()
        return self.get_day_notes(day)

    def mark_day_processed(self, day, result):
        with self.lock:
            self.db.execute("UPDATE day_notes SET processed_ts=?, result=? WHERE date=?",
                            (time.time(), json.dumps(result, ensure_ascii=False), day))
            self.db.commit()

    def day_notes_to_process(self, before_day):
        """Past days whose notes changed since they were last saved to the vault."""
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM day_notes WHERE date<? AND TRIM(COALESCE(notes_md,''))<>'' "
                "AND (processed_ts IS NULL OR updated_ts>processed_ts) ORDER BY date", (before_day,)).fetchall()
        return [self._day(r) for r in rows]

    # ---------- Obsidian file tracking (two-way sync) ----------
    def track_file(self, path, kind, ref, hash_, mtime, edited=0):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO obsidian_files (path, kind, ref, hash, mtime, edited) VALUES (?,?,?,?,?,?)",
                            (path, kind, ref, hash_, mtime, edited))
            self.db.commit()

    def tracked(self, path=None):
        with self.lock:
            if path:
                row = self.db.execute("SELECT * FROM obsidian_files WHERE path=?", (path,)).fetchone()
                return dict(row) if row else None
            return [dict(r) for r in self.db.execute("SELECT * FROM obsidian_files").fetchall()]

    def untrack(self, path):
        with self.lock:
            self.db.execute("DELETE FROM obsidian_files WHERE path=?", (path,))
            self.db.commit()

    # ---------- daily journal ----------
    def save_daily(self, day, md, meeting_ids, obsidian_path):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO daily (date, md, meeting_ids, obsidian_path, updated_ts) VALUES (?,?,?,?,?)",
                            (day, md, json.dumps(meeting_ids), obsidian_path, time.time()))
            self.db.commit()

    def all_dailies(self):
        with self.lock:
            return [r["date"] for r in self.db.execute("SELECT date FROM daily ORDER BY date").fetchall()]

    def repoint_file(self, old, new):
        """A vault file moved (vault clean-up): meetings, journals and day notes that point to it follow."""
        with self.lock:
            self.db.execute("UPDATE meetings SET obsidian_path=? WHERE obsidian_path=?", (new, old))
            self.db.execute("UPDATE daily SET obsidian_path=? WHERE obsidian_path=?", (new, old))
            self.db.execute("UPDATE monthly SET obsidian_path=? WHERE obsidian_path=?", (new, old))
            for r in self.db.execute("SELECT date, result FROM day_notes WHERE result IS NOT NULL").fetchall():
                res = json.loads(r["result"])
                if isinstance(res, dict) and res.get("path") == old:
                    res["path"] = new
                    self.db.execute("UPDATE day_notes SET result=? WHERE date=?",
                                    (json.dumps(res, ensure_ascii=False), r["date"]))
            self.db.commit()

    # ---------- monthly summary ----------
    def save_monthly(self, month, md, days, obsidian_path):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO monthly (month, md, days, obsidian_path, updated_ts) VALUES (?,?,?,?,?)",
                            (month, md, json.dumps(days), obsidian_path, time.time()))
            self.db.commit()

    def get_monthly(self, month):
        with self.lock:
            row = self.db.execute("SELECT * FROM monthly WHERE month=?", (month,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["days"] = json.loads(d["days"] or "[]")
        return d

    def dailies_before(self, day, n):
        """The n most recent journals before `day` (newest first), as context for a new one."""
        with self.lock:
            rows = self.db.execute("SELECT date, md FROM daily WHERE date<? ORDER BY date DESC LIMIT ?", (day, n)).fetchall()
        return [dict(r) for r in rows]

    def day_notes_dates(self):
        with self.lock:
            rows = self.db.execute("SELECT date, updated_ts FROM day_notes").fetchall()
        return {r["date"]: r["updated_ts"] for r in rows}

    def get_daily(self, day):
        with self.lock:
            row = self.db.execute("SELECT * FROM daily WHERE date=?", (day,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["meeting_ids"] = json.loads(d["meeting_ids"] or "[]")
        return d

    # ---------- speakers & voice profiles ----------
    def set_speakers(self, mid, speakers):
        """speakers: [{key, name, emb}] — replaces this meeting's voices."""
        with self.lock:
            self.db.execute("DELETE FROM meeting_speakers WHERE meeting_id=?", (mid,))
            self.db.executemany("INSERT INTO meeting_speakers (meeting_id, key, name, emb) VALUES (?,?,?,?)",
                                [(mid, s["key"], s.get("name"), np.asarray(s["emb"], dtype=np.float32).tobytes())
                                 for s in speakers])
            self.db.commit()

    def speakers(self, mid):
        with self.lock:
            rows = self.db.execute("SELECT key, name, emb FROM meeting_speakers WHERE meeting_id=? ORDER BY key",
                                   (mid,)).fetchall()
        return [{"key": r["key"], "name": r["name"], "emb": np.frombuffer(r["emb"], dtype=np.float32) if r["emb"] else None}
                for r in rows]

    def rename_speaker(self, mid, key, name):
        with self.lock:
            self.db.execute("UPDATE meeting_speakers SET name=? WHERE meeting_id=? AND key=?", (name or None, mid, key))
            self.db.commit()

    def voices(self):
        with self.lock:
            rows = self.db.execute("SELECT name, emb FROM voices").fetchall()
        return [(r["name"], np.frombuffer(r["emb"], dtype=np.float32)) for r in rows]

    def learn_voice(self, name, emb):
        """Running mean of the voice embedding for a named person."""
        emb = np.asarray(emb, dtype=np.float32)
        with self.lock:
            row = self.db.execute("SELECT emb, n FROM voices WHERE name=?", (name,)).fetchone()
            if row:
                old, n = np.frombuffer(row["emb"], dtype=np.float32), row["n"]
                emb = (old * n + emb) / (n + 1)
                emb /= np.linalg.norm(emb) + 1e-9
                self.db.execute("UPDATE voices SET emb=?, n=? WHERE name=?", (emb.tobytes(), n + 1, name))
            else:
                self.db.execute("INSERT INTO voices (name, emb, n) VALUES (?,?,1)", (name, emb.tobytes()))
            self.db.commit()

    # ---------- briefs ----------
    def get_brief(self, event_id):
        with self.lock:
            row = self.db.execute("SELECT * FROM briefs WHERE event_id=?", (event_id,)).fetchone()
        return {**dict(row), "sources": json.loads(row["sources"] or "[]")} if row else None

    def save_brief(self, event_id, md, sources):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO briefs (event_id, md, sources, ts) VALUES (?,?,?,?)",
                            (event_id, md, json.dumps(sources, ensure_ascii=False), time.time()))
            self.db.commit()

    # ---------- who Teams showed as speaking ----------
    def add_speaking(self, mid, ts, names):
        with self.lock:
            self.db.executemany("INSERT INTO speaker_timeline (meeting_id, ts, name) VALUES (?,?,?)",
                                [(mid, ts, n) for n in names])
            self.db.commit()

    def speaking(self, mid):
        """[(ts, name)] in time order."""
        with self.lock:
            rows = self.db.execute("SELECT ts, name FROM speaker_timeline WHERE meeting_id=? ORDER BY ts",
                                   (mid,)).fetchall()
        return [(r["ts"], r["name"]) for r in rows]

    # ---------- knowledge chunks ----------
    def chunk_refs(self):
        with self.lock:
            rows = self.db.execute("SELECT ref, MAX(mtime) AS mtime FROM chunks GROUP BY ref").fetchall()
        return {r["ref"]: r["mtime"] for r in rows}

    def replace_chunks(self, ref, title, date, mtime, items):
        """items: list of (text, normalized float32 vector)."""
        with self.lock:
            self.db.execute("DELETE FROM chunks WHERE ref=?", (ref,))
            self.db.executemany(
                "INSERT INTO chunks (ref, title, date, mtime, text, emb) VALUES (?,?,?,?,?,?)",
                [(ref, title, date, mtime, text, np.asarray(v, dtype=np.float32).tobytes()) for text, v in items],
            )
            self.db.commit()
            self._matrix = None

    def clear_chunks(self):
        with self.lock:
            self.db.execute("DELETE FROM chunks")
            self.db.commit()
            self._matrix = None

    def delete_chunks(self, ref):
        with self.lock:
            self.db.execute("DELETE FROM chunks WHERE ref=?", (ref,))
            self.db.commit()
            self._matrix = None

    def chunk_matrix(self, dim):
        """Returns (rows, matrix) of all chunks whose embedding has `dim` dimensions."""
        with self.lock:
            if self._matrix is None or self._matrix[2] != dim:
                rows = self.db.execute("SELECT id, ref, title, date, text, emb FROM chunks").fetchall()
                keep, vecs = [], []
                for r in rows:
                    v = np.frombuffer(r["emb"], dtype=np.float32)
                    if v.shape[0] == dim:
                        keep.append({k: r[k] for k in ("id", "ref", "title", "date", "text")})
                        vecs.append(v)
                mat = np.vstack(vecs) if vecs else np.zeros((0, dim), dtype=np.float32)
                self._matrix = (keep, mat, dim)
            return self._matrix[0], self._matrix[1]
