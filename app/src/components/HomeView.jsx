import React, { useEffect, useMemo, useRef, useState } from 'react';
import Icon from './Icon.jsx';
import { groupByDay, time } from '../format.js';
import { api } from '../api.js';
import { renderMarkdown } from '../markdown.js';

const MONTHS = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre'];
const WEEKDAYS = ['dom', 'lun', 'mar', 'mié', 'jue', 'vie', 'sáb'];
const DAYS_PER_PAGE = 3;
const EVENTS_PER_DAY = 3;
const RECENT_DAYS = 14;

const dayKey = (ts) => { const d = new Date(ts * 1000); return `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`; };

/** Upcoming calendar events grouped by day, like Granola's "Coming up" card. */
function ComingUp({ events, onOpenEvent, calendarConnected, calStatus, onRefresh, onSettings, showBriefs }) {
  const [page, setPage] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const refresh = async () => { setRefreshing(true); try { await onRefresh?.(); } finally { setRefreshing(false); } };
  const synced = calStatus?.last_sync ? time(calStatus.last_sync) : null;
  const [expanded, setExpanded] = useState({});
  // ✦ on an event: a brief from previous meetings with the same people or the same recurring meeting.
  const [briefs, setBriefs] = useState({});
  const toggleBrief = (e) => {
    const cur = briefs[e.id];
    if (cur?.open) { setBriefs((x) => ({ ...x, [e.id]: { ...cur, open: false } })); return; }
    if (cur && !cur.loading) { setBriefs((x) => ({ ...x, [e.id]: { ...cur, open: true } })); return; }
    setBriefs((x) => ({ ...x, [e.id]: { open: true, loading: true } }));
    api.get(`/briefs?event_id=${encodeURIComponent(e.id)}`)
      .then((data) => setBriefs((x) => ({ ...x, [e.id]: { ...x[e.id], loading: false, data } })))
      .catch(() => setBriefs((x) => ({ ...x, [e.id]: { ...x[e.id], loading: false, data: null } })));
  };
  const now = Date.now() / 1000;
  const days = useMemo(() => {
    const out = [];
    for (const e of events.filter((x) => x.end_ts > now).sort((a, b) => a.start_ts - b.start_ts)) {
      const k = dayKey(e.start_ts);
      if (out.length && out[out.length - 1].key === k) out[out.length - 1].events.push(e);
      else out.push({ key: k, ts: e.start_ts, events: [e] });
    }
    return out;
  }, [events, now]);
  const pages = Math.max(1, Math.ceil(days.length / DAYS_PER_PAGE));
  const shown = days.slice(page * DAYS_PER_PAGE, page * DAYS_PER_PAGE + DAYS_PER_PAGE);
  const todayKey = dayKey(now);

  return (
    <section className="coming">
      <div className="coming-head">
        <h1>Próximamente</h1>
        <div className="coming-nav">
          {calendarConnected && (
            <button className={`icon cal-sync${refreshing ? ' spinning' : ''}${calStatus?.error ? ' warn' : ''}`} onClick={refresh}
              title={`${synced ? `Calendario actualizado a las ${synced}` : 'Calendario sin actualizar'}${calStatus?.error ? ` · ${calStatus.error}` : ''} · Pulsa para actualizar ahora`}>
              ↻
            </button>
          )}
          <button className="icon" disabled={page === 0} onClick={() => setPage((p) => p - 1)}><Icon name="left" /></button>
          <button className="icon" disabled={page >= pages - 1} onClick={() => setPage((p) => p + 1)}><Icon name="right" /></button>
        </div>
      </div>
      <div className="coming-card">
        {!calendarConnected && (
          <div className="coming-empty">
            Conecta tu calendario de Outlook para ver aquí tus próximas reuniones.
            <button className="btn" onClick={onSettings}>Abrir ajustes</button>
          </div>
        )}
        {calendarConnected && calStatus?.error && (
          <div className="cal-error">
            ⚠ No se ha podido actualizar el calendario ({calStatus.error}).
            {synced ? ` Ves la copia de las ${synced}; se reintenta solo.` : ' Se reintenta solo.'}
            {calStatus.expired && <button className="btn" onClick={onSettings}>Reconectar</button>}
          </div>
        )}
        {calendarConnected && !days.length && <div className="coming-empty">No tienes más reuniones esta semana.</div>}
        {shown.map((d) => {
          const date = new Date(d.ts * 1000);
          return (
            <div key={d.key} className="coming-day">
              <div className="coming-date">
                <span className="coming-num">{date.getDate()}</span>
                <span className="coming-month">
                  <span>{MONTHS[date.getMonth()]}{d.key === todayKey && <i className="today-dot" />}</span>
                  <small>{WEEKDAYS[date.getDay()]}</small>
                </span>
              </div>
              <div className="coming-events">
                {(expanded[d.key] ? d.events : d.events.slice(0, EVENTS_PER_DAY)).map((e) => {
                  const live = e.start_ts <= now && now <= e.end_ts;
                  const b = briefs[e.id];
                  return (
                    <div key={e.id} className="coming-item">
                      <div className="coming-row">
                        <button className="coming-event" onClick={() => onOpenEvent(e)} title="Abrir o crear la nota de esta reunión">
                          <span className="coming-title">{e.title}</span>
                          <span className={`coming-time ${live ? 'live' : ''}`}>
                            {live && 'Ahora · '}{time(e.start_ts)} – {time(e.end_ts)}
                          </span>
                        </button>
                        {showBriefs && (
                          <button className={`brief-toggle ${b?.open ? 'on' : ''}`} title="Lo que se habló la última vez" onClick={() => toggleBrief(e)}>✦</button>
                        )}
                      </div>
                      {b?.open && (
                        <div className="coming-brief">
                          {b.loading ? <span className="muted"><span className="spinner small" /> Preparando…</span>
                            : b.data ? <div dangerouslySetInnerHTML={{ __html: renderMarkdown(b.data.md) }} />
                              : <span className="muted">No hay reuniones anteriores con estas personas ni de este tema.</span>}
                        </div>
                      )}
                    </div>
                  );
                })}
                {d.events.length > EVENTS_PER_DAY && !expanded[d.key] && (
                  <button className="coming-more" onClick={() => setExpanded((x) => ({ ...x, [d.key]: true }))}>
                    +{d.events.length - EVENTS_PER_DAY} más
                  </button>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}

function subtitle(m, recordingId, enhancing) {
  if (m.id === recordingId) return <span className="rec-label"><span className="rec-dot" /> Grabando</span>;
  if (enhancing[m.id]?.state === 'running') return 'Escribiendo notas…';
  if (m.attendees?.length) return m.attendees.slice(0, 3).join(', ') + (m.attendees.length > 3 ? ` +${m.attendees.length - 3}` : '');
  return m.summary ? m.summary.slice(0, 90) + (m.summary.length > 90 ? '…' : '') : 'Yo';
}

export default function HomeView({
  online, meetings, events, calendarConnected, calStatus, onRefreshCalendar, recordingId, enhancing, searchSignal,
  onOpen, onOpenEvent, onAsk, onSettings, onShowAll, showBriefs = true, backendError = null,
}) {
  const [query, setQuery] = useState('');
  const [showSearch, setShowSearch] = useState(false);
  const [question, setQuestion] = useState('');
  const searchRef = useRef();

  useEffect(() => {
    if (searchSignal) { setShowSearch(true); setTimeout(() => searchRef.current?.focus(), 0); }
  }, [searchSignal]);

  // Home shows the last two weeks; the full history lives in "Reuniones". A search looks at everything.
  const recentFrom = Date.now() / 1000 - RECENT_DAYS * 86400;
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return meetings.filter((m) => m.start_ts >= recentFrom);
    return meetings.filter((m) => `${m.title} ${m.summary || ''} ${(m.attendees || []).join(' ')}`.toLowerCase().includes(q));
  }, [meetings, query, recentFrom]);
  const older = query.trim() ? 0 : meetings.length - filtered.length;
  const groups = useMemo(() => groupByDay(filtered), [filtered]);

  const ask = (q) => { const text = (q ?? question).trim(); if (text) { onAsk(text); setQuestion(''); } };

  if (!online) {
    return backendError
      ? <div className="empty"><p className="error-line">⚠ {backendError}</p></div>
      : <div className="empty"><div className="spinner" /><p>Arrancando el motor local…</p></div>;
  }

  return (
    <div className="home">
      <div className="home-scroll">
        <div className="home-col">
          <ComingUp events={events} onOpenEvent={onOpenEvent} calendarConnected={calendarConnected} calStatus={calStatus}
            onRefresh={onRefreshCalendar} onSettings={onSettings}
            showBriefs={showBriefs} />

          {showSearch && (
            <div className="home-search">
              <Icon name="search" />
              <input ref={searchRef} value={query} placeholder="Buscar en tus notas"
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Escape') { setQuery(''); setShowSearch(false); } }} />
            </div>
          )}

          {groups.map((g) => (
            <section key={g.label} className="note-group">
              <h4>{g.label}</h4>
              {g.items.map((m) => (
                <button key={m.id} className="note-row" onClick={() => onOpen(m.id)}>
                  <span className="note-icon"><Icon name="doc" /></span>
                  <span className="note-text">
                    <span className="note-title">{m.title}</span>
                    <span className="note-sub">{subtitle(m, recordingId, enhancing)}</span>
                  </span>
                  <span className="note-time">{time(m.start_ts)}</span>
                </button>
              ))}
            </section>
          ))}
          {meetings.length > 0 && (
            <button className="show-all" onClick={onShowAll}>
              Ver todas las reuniones{older > 0 ? ` (${older} anteriores)` : ''} →
            </button>
          )}
          {!meetings.length && <p className="muted center">Tus reuniones aparecerán aquí.</p>}
          {meetings.length > 0 && !filtered.length && <p className="muted center">Ninguna nota coincide con «{query}».</p>}
        </div>
      </div>

      <div className="ask-bar">
        <input
          value={question}
          placeholder="Pregunta lo que quieras sobre tus reuniones"
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') ask(); }}
        />
        {question.trim() ? (
          <button className="ask-chip primary" onClick={() => ask()}><Icon name="send" /></button>
        ) : (
          <>
            <button className="ask-chip" onClick={() => ask('¿Qué tareas tengo pendientes?')}><Icon name="check" /> Tareas pendientes</button>
            <button className="ask-chip" onClick={() => ask('Resume lo que se habló hoy en mis reuniones')}><Icon name="sparkle" /> Resumen de hoy</button>
          </>
        )}
      </div>
    </div>
  );
}
