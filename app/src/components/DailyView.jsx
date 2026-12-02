import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { renderMarkdown } from '../markdown.js';
import { api, desktop, obsidianUrl } from '../api.js';
import { dayLabel, time } from '../format.js';

const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const toTs = (day) => new Date(`${day}T12:00:00`).getTime() / 1000;

/** "Diario": one page per day summarizing all of that day's meetings, or one per month ("Mes"). */
export default function DailyView({ refreshKey, onOpenMeeting }) {
  const [mode, setMode] = useState('day');
  const tabs = (
    <div className="tabs">
      <button className={mode === 'day' ? 'on' : ''} onClick={() => setMode('day')}>Día</button>
      <button className={mode === 'month' ? 'on' : ''} onClick={() => setMode('month')}>Mes</button>
    </div>
  );
  return mode === 'month'
    ? <MonthlyView refreshKey={refreshKey} tabs={tabs} />
    : <DayView refreshKey={refreshKey} onOpenMeeting={onOpenMeeting} tabs={tabs} />;
}

function DayView({ refreshKey, onOpenMeeting, tabs }) {
  const [days, setDays] = useState([]);
  const [day, setDay] = useState(iso(new Date()));
  const [data, setData] = useState(null);

  const load = useCallback(() => {
    api.get('/daily').then(setDays).catch(() => {});
    api.get(`/daily/${day}`).then(setData).catch(() => setData(null));
  }, [day]);
  useEffect(load, [load, refreshKey]);

  // Days with meetings, so the arrows jump between them instead of walking through empty days.
  const withMeetings = days.map((d) => d.date);
  const idx = withMeetings.indexOf(day);
  const older = idx >= 0 ? withMeetings[idx + 1] : withMeetings.find((d) => d < day);
  const newer = idx > 0 ? withMeetings[idx - 1] : [...withMeetings].reverse().find((d) => d > day);
  const html = useMemo(() => (data?.md ? renderMarkdown(data.md) : ''), [data]);
  const busy = data?.pending;

  return (
    <div className="meeting">
      <div className="meeting-scroll">
        <div className="doc">
          {tabs}
          <div className="daily-nav">
            <button className="icon" disabled={!older} onClick={() => setDay(older)} title="Día anterior con reuniones">‹</button>
            <h1 className="title daily-title">{dayLabel(toTs(day))}</h1>
            <button className="icon" disabled={!newer} onClick={() => setDay(newer)} title="Día siguiente con reuniones">›</button>
            <div className="spacer" />
            {day !== iso(new Date()) && <button className="chip" onClick={() => setDay(iso(new Date()))}>Hoy</button>}
          </div>
          <div className="meta">
            <span className="chip">📓 Diario · {new Date(`${day}T12:00:00`).toLocaleDateString('es-ES')}</span>
            {data?.meetings?.map((m) => (
              <button key={m.id} className="chip person" onClick={() => onOpenMeeting(m.id)} title="Abrir la reunión">
                {time(m.start_ts)} · {m.title}
              </button>
            ))}
            {data?.obsidian_path && (
              <button className="chip link" onClick={() => desktop.openExternal(obsidianUrl(data.obsidian_path))}>↗ Obsidian</button>
            )}
            <div className="spacer" />
            {data?.can_generate && (
              <button className="chip ghost" disabled={busy} onClick={() => api.post(`/daily/${day}/generate`).then(load)}>
                {busy ? 'Escribiendo…' : data?.md ? 'Regenerar' : 'Generar'}
              </button>
            )}
          </div>

          {busy && <div className="enhance-status"><span className="spinner small" /> Escribiendo el diario del día…</div>}
          {data?.stale && !busy && (
            <div className="summary">Hay cambios de este día (reuniones, tareas o notas) que aún no están en el diario. Pulsa «Regenerar» para incluirlos.</div>
          )}
          {data?.md ? (
            <div className="enhanced daily" dangerouslySetInnerHTML={{ __html: html }} />
          ) : !busy && (
            <p className="muted">
              {data?.can_generate ? 'Todavía no hay diario para este día.'
                : data?.meetings?.length ? 'Las reuniones de este día aún no tienen notas.'
                : 'Este día no hubo reuniones, tareas ni notas.'}
            </p>
          )}
        </div>
      </div>
    </div>
  );
}

const thisMonth = () => iso(new Date()).slice(0, 7);
const lastMonth = () => { const d = new Date(); d.setDate(1); d.setMonth(d.getMonth() - 1); return iso(d).slice(0, 7); };

/** "Mes": the month told as a story, written from that month's journals. */
function MonthlyView({ refreshKey, tabs }) {
  const [months, setMonths] = useState([]);
  const [month, setMonth] = useState(lastMonth());
  const [data, setData] = useState(null);

  const load = useCallback(() => {
    api.get('/monthly').then(setMonths).catch(() => {});
    api.get(`/monthly/${month}`).then(setData).catch(() => setData(null));
  }, [month]);
  useEffect(load, [load, refreshKey]);

  // Months with journals, newest first: the arrows jump between them.
  const list = months.map((m) => m.month);
  const older = list.find((m) => m < month);
  const newer = [...list].reverse().find((m) => m > month);
  const html = useMemo(() => (data?.md ? renderMarkdown(data.md) : ''), [data]);
  const busy = data?.pending;
  const current = month === thisMonth();

  return (
    <div className="meeting">
      <div className="meeting-scroll">
        <div className="doc">
          {tabs}
          <div className="daily-nav">
            <button className="icon" disabled={!older} onClick={() => setMonth(older)} title="Mes anterior con diarios">‹</button>
            <h1 className="title daily-title">{data?.label || month}</h1>
            <button className="icon" disabled={!newer} onClick={() => setMonth(newer)} title="Mes siguiente con diarios">›</button>
          </div>
          <div className="meta">
            <span className="chip">🗓️ Resumen mensual · {data?.days?.length || 0} días con diario</span>
            {data?.obsidian_path && (
              <button className="chip link" onClick={() => desktop.openExternal(obsidianUrl(data.obsidian_path))}>↗ Obsidian</button>
            )}
            <div className="spacer" />
            {data?.can_generate && (
              <button className="chip ghost" disabled={busy} onClick={() => api.post(`/monthly/${month}/generate`).then(load)}>
                {busy ? 'Escribiendo…' : data?.md ? 'Regenerar' : 'Generar'}
              </button>
            )}
          </div>

          {busy && <div className="enhance-status"><span className="spinner small" /> Escribiendo el resumen del mes…</div>}
          {data?.stale && !busy && (
            <div className="summary">Hay diarios de este mes nuevos o reescritos después del resumen. Pulsa «Regenerar» para incluirlos.</div>
          )}
          {data?.md ? (
            <div className="enhanced daily" dangerouslySetInnerHTML={{ __html: html }} />
          ) : !busy && (
            <p className="muted">
              {!data?.can_generate ? 'Este mes no tiene diarios.'
                : current ? 'El resumen de este mes se escribe solo cuando acabe. Puedes generar uno provisional ahora.'
                : 'Todavía no hay resumen de este mes.'}
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
