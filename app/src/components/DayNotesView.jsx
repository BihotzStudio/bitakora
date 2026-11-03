import React, { useCallback, useEffect, useRef, useState } from 'react';
import { api, desktop, obsidianUrl } from '../api.js';
import NoteEditor from './NoteEditor.jsx';
import Icon from './Icon.jsx';
import { dayLabel } from '../format.js';

const toTs = (day) => new Date(`${day}T12:00:00`).getTime() / 1000;
// Local calendar dates (toISOString would use UTC and jump a day around midnight).
const localIso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const shift = (day, n) => { const d = new Date(`${day}T12:00:00`); d.setDate(d.getDate() + n); return localIso(d); };
const short = (day) => new Date(`${day}T12:00:00`).toLocaleDateString('es-ES', { day: 'numeric', month: 'numeric' });
const newId = () => Math.random().toString(36).slice(2, 12);

function TodoItem({ todo, day, onChange, onDelete, onOpenMeeting }) {
  const [text, setText] = useState(todo.text);
  useEffect(() => setText(todo.text), [todo.text]);
  const commit = () => { if (text.trim() && text !== todo.text) onChange({ ...todo, text: text.trim() }); else setText(todo.text); };
  return (
    <li className={`todo ${todo.done ? 'done' : ''}`}>
      <input type="checkbox" checked={todo.done} onChange={() => onChange({ ...todo, done: !todo.done })} />
      <div className="todo-main">
        {/* Grows to as many lines as the task needs (long next steps from meetings). */}
        <textarea
          className="todo-text" rows={1} value={text}
          onChange={(e) => setText(e.target.value.replace(/\n/g, ' '))}
          onBlur={commit}
          onKeyDown={(e) => {
            if (e.key === 'Enter') { e.preventDefault(); e.currentTarget.blur(); }
            if (e.key === 'Escape') { setText(todo.text); e.currentTarget.blur(); }
          }}
        />
        {(todo.meeting_id || (todo.since && todo.since !== day)) && (
          <div className="todo-meta">
            {todo.meeting_id && (
              <button className="todo-meeting" title="Abrir la reunión de donde viene" onClick={() => onOpenMeeting(todo.meeting_id)}>
                {todo.meeting_title || 'reunión'}
              </button>
            )}
            {todo.since && todo.since !== day && <span className="todo-since" title="Pendiente desde ese día">desde el {short(todo.since)}</span>}
          </div>
        )}
      </div>
      <button className="icon todo-del" title="Borrar" onClick={onDelete}>✕</button>
    </li>
  );
}

/** "Hoy": TODO list carried over day to day + free notes that are distilled into Obsidian at day's end. */
export default function DayNotesView({ refreshKey, onOpenMeeting }) {
  const [day, setDay] = useState(() => localIso(new Date()));
  const [rec, setRec] = useState(null);
  const [adding, setAdding] = useState('');
  const recRef = useRef(null);
  recRef.current = rec;

  useEffect(() => {
    // Arrows clicked quickly: only the answer for the day now shown counts.
    let current = true;
    setRec((r) => (r && r.date === day ? r : null));
    api.get(`/daynotes/${day}`).then((x) => { if (current) setRec(x); }).catch(() => {});
    return () => { current = false; };
  }, [day, refreshKey]);

  // Saved to the day those todos belong to (rec.date), not the day being switched to.
  const saveTodos = (todos) => {
    const r = recRef.current;
    if (!r) return;
    setRec((x) => (x && x.date === r.date ? { ...x, todos } : x));
    api.put(`/daynotes/${r.date}`, { todos }).catch(() => {});
  };
  const saveNotes = useCallback((md) => {
    const r = recRef.current;
    if (!r) return;
    setRec((x) => (x && x.date === r.date ? { ...x, notes_md: md } : x));
    api.put(`/daynotes/${r.date}`, { notes_md: md }).catch(() => {});
  }, []);

  if (!rec) return <div className="empty"><div className="spinner" /></div>;
  const isToday = rec.date === rec.today;
  const pending = rec.todos.filter((t) => !t.done);
  const done = rec.todos.filter((t) => t.done);
  const update = (t) => saveTodos(rec.todos.map((x) => (x.id === t.id ? t : x)));
  const remove = (id) => saveTodos(rec.todos.filter((x) => x.id !== id));
  const add = () => {
    const text = adding.trim();
    if (!text) return;
    saveTodos([...rec.todos, { id: newId(), text, done: false, since: rec.date }]);
    setAdding('');
  };

  return (
    <div className="meeting">
      <div className="meeting-scroll">
        <div className="doc">
          <div className="daily-nav">
            <button className="icon" onClick={() => setDay(shift(rec.date, -1))} title="Día anterior"><Icon name="left" size={20} /></button>
            <h1 className="title daily-title">{dayLabel(toTs(rec.date))}</h1>
            <button className="icon" disabled={isToday} onClick={() => setDay(shift(rec.date, 1))} title="Día siguiente"><Icon name="right" size={20} /></button>
            <div className="spacer" />
            {!isToday && <button className="chip" onClick={() => setDay(rec.today)}>Hoy</button>}
          </div>

          <section className="day-section">
            <h2>TODO <span className="muted">{pending.length ? `· ${pending.length} pendientes` : ''}</span></h2>
            <ul className="todo-list">
              {pending.map((t) => <TodoItem key={t.id} todo={t} day={rec.date} onChange={update} onDelete={() => remove(t.id)} onOpenMeeting={onOpenMeeting} />)}
              <li className="todo add">
                <Icon name="plus" size={15} />
                <input className="todo-text" value={adding} placeholder="Añadir tarea"
                  onChange={(e) => setAdding(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') add(); }} onBlur={add} />
              </li>
              {done.map((t) => <TodoItem key={t.id} todo={t} day={rec.date} onChange={update} onDelete={() => remove(t.id)} onOpenMeeting={onOpenMeeting} />)}
            </ul>
            <p className="field-hint">
              {isToday ? 'Mañana empezarás con las tareas que sigan pendientes; las marcadas se quedan en este día.'
                : 'Las tareas que quedaron pendientes pasaron al día siguiente.'}
            </p>
          </section>

          <section className="day-section">
            <h2>Notas</h2>
            <NoteEditor key={rec.date} value={rec.notes_md} onChange={saveNotes}
              placeholder="Apunta lo que quieras. Al acabar el día guardaré en Obsidian lo que sea relevante." />
          </section>

          <div className="day-footer">
            {rec.busy ? (
              <span className="enhance-status"><span className="spinner small" /> Guardando lo relevante en Obsidian…</span>
            ) : rec.result ? (
              <span className="muted">
                Guardado en Obsidian{rec.result.temas?.length ? `: ${rec.result.temas.join(', ')}` : ' (nada relevante para la base de conocimiento)'}.
                {' '}{rec.result.path && <button className="chip link" onClick={() => desktop.openExternal(obsidianUrl(rec.result.path))}>↗ Abrir</button>}
              </span>
            ) : (
              <span className="muted">Se guardará en Obsidian al acabar el día.</span>
            )}
            <div className="spacer" />
            <button className="btn" disabled={rec.busy || !rec.notes_md?.trim()} onClick={() => api.post(`/daynotes/${rec.date}/process`)}>
              Guardar ahora en Obsidian
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
