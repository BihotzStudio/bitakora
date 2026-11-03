import React, { useEffect, useMemo, useState } from 'react';
import { api } from '../api.js';
import Icon from './Icon.jsx';
import { dayLabel, time } from '../format.js';

const monthLabel = (ts) => {
  const s = new Date(ts * 1000).toLocaleDateString('es-ES', { month: 'long', year: 'numeric' });
  return s.charAt(0).toUpperCase() + s.slice(1);
};

/**
 * "Reuniones": the full history. Left: every meeting by month, searchable across notes and transcripts.
 * Right: the same editable meeting view as opening a meeting (renderMeeting, provided by App).
 */
export default function MeetingsArchiveView({ refreshKey, selectedId, onSelect, renderMeeting }) {
  const [items, setItems] = useState([]);
  const [query, setQuery] = useState('');
  const [focus, setFocus] = useState(null); // transcript line to jump to (search hit found only in the transcript)

  useEffect(() => {
    const q = query.trim();
    const t = setTimeout(() => {
      api.get(`/archive${q.length >= 2 ? `?q=${encodeURIComponent(q)}` : ''}`).then(setItems).catch(() => {});
    }, q ? 250 : 0);
    return () => clearTimeout(t);
  }, [query, refreshKey]);

  const searching = query.trim().length >= 2;
  const pick = (m) => {
    setFocus(searching && !m.match && m.transcript_first ? m.transcript_first.segment_id : null);
    onSelect(m.id);
  };

  // Show something useful: the newest meeting with notes, or the first search result if the current one isn't in it.
  useEffect(() => {
    if (!items.length) return;
    if (!selectedId || !items.some((m) => m.id === selectedId)) {
      pick(searching ? items[0] : (items.find((m) => m.summary) || items[0]));
    }
  }, [items]); // eslint-disable-line react-hooks/exhaustive-deps

  const groups = useMemo(() => {
    const out = [];
    for (const m of items) {
      const label = monthLabel(m.start_ts);
      if (out.length && out[out.length - 1].label === label) out[out.length - 1].items.push(m);
      else out.push({ label, items: [m] });
    }
    return out;
  }, [items]);

  return (
    <div className="transcripts-view">
      <aside className="transcripts-list">
        <div className="home-search">
          <Icon name="search" />
          <input value={query} placeholder="Buscar en notas y transcripciones" onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Escape') setQuery(''); }} />
        </div>
        <p className="field-hint">
          {searching ? `${items.length} reunion${items.length === 1 ? '' : 'es'} con «${query.trim()}»` : `${items.length} reuniones`}
        </p>
        {groups.map((g) => (
          <section key={g.label}>
            <h4 className="archive-month">{g.label}</h4>
            {g.items.map((m) => (
              // Only the title; the full title, date and (when searching) where it matched show on hover.
              <button key={m.id} className={`archive-item ${selectedId === m.id ? 'on' : ''}`} onClick={() => pick(m)}
                title={[m.title, `${dayLabel(m.start_ts)} · ${time(m.start_ts)}`,
                  searching && (m.match?.snippet || (m.transcript_first && `Transcripción: ${m.transcript_first.snippet}`))]
                  .filter(Boolean).join('\n')}>
                {m.title}
              </button>
            ))}
          </section>
        ))}
        {!items.length && !searching && <p className="muted center">Aún no hay reuniones.</p>}
      </aside>

      <section className="transcripts-reader archive-reader">
        {renderMeeting(focus) || <p className="muted center">Elige una reunión.</p>}
      </section>
    </div>
  );
}
