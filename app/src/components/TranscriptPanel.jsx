import React, { useEffect, useRef, useState } from 'react';
import { authUrl } from '../api.js';
import { clock } from '../format.js';

const SPEEDS = [1, 1.25, 1.5, 2];

function Player({ src, audioRef, time, duration, playing, speed, setSpeed }) {
  const a = audioRef.current;
  return (
    <div className="player">
      <button className="play" onClick={() => (playing ? a?.pause() : a?.play())} title={playing ? 'Pausa' : 'Reproducir'}>
        {playing ? '❚❚' : '▶'}
      </button>
      <input
        type="range" min="0" max={duration || 0} step="0.1" value={time}
        onChange={(e) => { if (a) a.currentTime = Number(e.target.value); }}
      />
      <span className="player-time">{clock(time)} / {clock(duration)}</span>
      <button className="speed" onClick={() => setSpeed(SPEEDS[(SPEEDS.indexOf(speed) + 1) % SPEEDS.length])}>{speed}×</button>
      <audio ref={audioRef} src={src} preload="metadata" />
    </div>
  );
}

const speakerLabel = (key, name) => name || `Persona ${key.slice(1)}`;

function Speakers({ speakers, segments, knownNames, onPlay, onRename }) {
  const [editing, setEditing] = useState(null);
  const [value, setValue] = useState('');
  if (!speakers?.length) return null;
  const save = (key) => { onRename(key, value.trim()); setEditing(null); };
  return (
    <div className="speakers">
      <span className="muted">Voces:</span>
      {speakers.map((sp) => {
        // Sample to recognize the voice: that speaker's longest turn.
        const sample = segments.filter((s) => s.speaker === sp.key).sort((a, b) => (b.end - b.start) - (a.end - a.start))[0];
        return editing === sp.key ? (
          <input
            key={sp.key} autoFocus list="known-names" className="speaker-input" value={value} placeholder="Nombre"
            onChange={(e) => setValue(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') save(sp.key); if (e.key === 'Escape') setEditing(null); }}
            onBlur={() => save(sp.key)}
          />
        ) : (
          <span key={sp.key} className={`speaker-chip ${sp.name ? 'named' : ''}`}>
            {sample && onPlay && <button className="icon" title="Escuchar su voz" onClick={() => onPlay(sample)}>▶</button>}
            <button className="speaker-name" title="Poner nombre" onClick={() => { setEditing(sp.key); setValue(sp.name || ''); }}>
              {speakerLabel(sp.key, sp.name)} ✎
            </button>
          </span>
        );
      })}
      <datalist id="known-names">{knownNames.map((n) => <option key={n} value={n} />)}</datalist>
    </div>
  );
}

export default function TranscriptPanel({
  meetingId, hasAudio, segments, startTs, userName, live, onClose, speakers = [], knownNames = [], onRenameSpeaker,
  onCorrect, onDeleteSegment, page = false, focusId = null, focusKey = null, title,
}) {
  const [query, setQuery] = useState('');
  const [copied, setCopied] = useState(false);
  const fold = (s) => s.toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '');
  const needle = fold(query.trim());
  const who = (s) => (s.source === 'me' ? userName : s.speaker ? speakerLabel(s.speaker, s.speaker_name) : s.live_speaker || 'Ellos');
  const shown = needle ? segments.filter((s) => fold(s.text).includes(needle) || fold(who(s)).includes(needle)) : segments;
  const copyAll = () => {
    const text = segments.map((s) => `[${clock(s.start - startTs)}] ${who(s)}: ${s.text}`).join('\n');
    navigator.clipboard.writeText(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };
  // Highlights the search match inside a line.
  const mark = (text) => {
    if (!needle) return text;
    const i = fold(text).indexOf(needle);
    if (i < 0) return text;
    return <>{text.slice(0, i)}<mark>{text.slice(i, i + needle.length)}</mark>{text.slice(i + needle.length)}</>;
  };
  const end = useRef();
  const audioRef = useRef();
  const activeRef = useRef();
  const [time, setTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [editing, setEditing] = useState(null);
  const [draft, setDraft] = useState('');
  const saveEdit = (s) => {
    const text = draft.trim();
    setEditing(null);
    if (text && text !== s.text) onCorrect(s, text);
  };

  useEffect(() => { if (live) end.current?.scrollIntoView({ behavior: 'smooth' }); }, [segments.length, live]);
  // Jump to a line (search result in the Transcripts tab).
  const focusRef = useRef();
  useEffect(() => { if (focusId) focusRef.current?.scrollIntoView({ block: 'center' }); }, [focusId, focusKey, segments.length]);

  useEffect(() => {
    const a = audioRef.current;
    if (!a) return undefined;
    const on = {
      timeupdate: () => setTime(a.currentTime),
      loadedmetadata: () => setDuration(a.duration),
      play: () => setPlaying(true),
      pause: () => setPlaying(false),
      ended: () => setPlaying(false),
    };
    Object.entries(on).forEach(([k, f]) => a.addEventListener(k, f));
    return () => Object.entries(on).forEach(([k, f]) => a.removeEventListener(k, f));
  }, [hasAudio, live]);

  useEffect(() => { if (audioRef.current) audioRef.current.playbackRate = speed; }, [speed]);
  useEffect(() => { if (playing) activeRef.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); }, [playing, time]);

  const seek = (s) => {
    const a = audioRef.current;
    if (!a) return;
    a.currentTime = Math.max(0, s.start - startTs - 0.3);
    a.play();
  };
  const showPlayer = hasAudio && !live;

  return (
    <aside className={`transcript ${page ? 'page' : ''}`}>
      <div className="transcript-head">
        <span className="transcript-title">
          {title || 'Transcripción'} {live && <span className="live-tag">en directo</span>}
          {!live && segments[0]?.pass === 'final' && <span className="final-tag">final</span>}
        </span>
        {segments.length > 0 && (
          <button className="icon" title="Copiar toda la transcripción" onClick={copyAll}>{copied ? '✓' : '⧉'}</button>
        )}
        {onClose && <button className="icon" onClick={onClose}>✕</button>}
      </div>
      {segments.length > 0 && (
        <div className="transcript-search">
          <input value={query} placeholder="Buscar en la transcripción" onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Escape') setQuery(''); }} />
          {needle && <span className="muted">{shown.length}</span>}
        </div>
      )}
      {showPlayer && (
        <Player src={authUrl(`/meetings/${meetingId}/audio`)} audioRef={audioRef} time={time} duration={duration}
          playing={playing} speed={speed} setSpeed={setSpeed} />
      )}
      {!live && (
        <Speakers speakers={speakers} segments={segments} knownNames={knownNames}
          onPlay={showPlayer ? seek : null} onRename={onRenameSpeaker} />
      )}
      <div className="transcript-body">
        {segments.length === 0 && <p className="muted center">{live ? 'Escuchando…' : 'Sin transcripción.'}</p>}
        {needle && !shown.length && <p className="muted center">Nada coincide con «{query}».</p>}
        {shown.map((s) => {
          const t = time + startTs;
          const active = showPlayer && (playing || time > 0) && t >= s.start - 0.3 && t < s.end + 0.3;
          return (
            <div
              key={s.id}
              ref={s.id === focusId ? focusRef : active ? activeRef : undefined}
              className={`bubble ${s.source} ${showPlayer ? 'playable' : ''} ${active ? 'active' : ''} ${s.id === focusId ? 'focus' : ''}`}
              onClick={showPlayer ? () => seek(s) : undefined}
              title={showPlayer ? 'Escuchar desde aquí' : undefined}
            >
              <div className="bubble-meta">
                {who(s)} · {clock(s.start - startTs)}
                {!live && onDeleteSegment && (
                  <button className="bubble-del" title="Borrar este fragmento de la transcripción"
                    onClick={(e) => { e.stopPropagation(); if (confirm('¿Borrar este fragmento de la transcripción?')) onDeleteSegment(s); }}>✕</button>
                )}
              </div>
              {editing === s.id ? (
                <textarea
                  className="bubble-edit" autoFocus value={draft}
                  onClick={(e) => e.stopPropagation()}
                  onChange={(e) => setDraft(e.target.value)}
                  onBlur={() => saveEdit(s)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); saveEdit(s); }
                    if (e.key === 'Escape') setEditing(null);
                  }}
                />
              ) : (
                <div
                  className="bubble-text"
                  title={live ? undefined : 'Doble clic para corregir'}
                  onDoubleClick={live || !onCorrect ? undefined : (e) => {
                    e.stopPropagation();
                    audioRef.current?.pause();
                    setEditing(s.id);
                    setDraft(s.text);
                  }}
                >
                  {mark(s.text)}
                  {!!s.user_edited && <span className="edited-tag" title="Corregido por ti">✎</span>}
                </div>
              )}
            </div>
          );
        })}
        <div ref={end} />
      </div>
    </aside>
  );
}
