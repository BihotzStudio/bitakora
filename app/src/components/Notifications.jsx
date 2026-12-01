import React, { useEffect, useRef, useState } from 'react';
import { desktop, obsidianUrl } from '../api.js';
import { time } from '../format.js';

/* The notification centre: everything the app has to say (detected calls, recall, suggestions, errors…) goes to
   the bell instead of floating over the page. Nothing stays on screen: the bell counts what is new and the panel
   shows it in detail, with its actions. The system (push) notifications are unchanged. */

const ICON = { detected: '📞', starting: '⏰', ended: '⏹', update: '⬆', recall: '↺', suggestion: '💡',
  error: '⚠', info: 'ℹ', discarded: '🗑' };

function ago(ts) {
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return 'ahora';
  if (s < 3600) return `hace ${Math.floor(s / 60)} min`;
  const d = new Date(ts * 1000);
  return new Date().toDateString() === d.toDateString() ? time(ts) : `${d.getDate()}/${d.getMonth() + 1} ${time(ts)}`;
}

function Item({ n, meetings, onDismiss, onTakeNotes, onIgnoreDetection, onOpenMeeting, onResume, close }) {
  const kind = n.type === 'recall' ? 'recall' : n.kind;
  let kicker = n.kicker;
  let title = n.title;
  let body = n.body;
  let actions = null;

  if (n.kind === 'detected' || n.kind === 'starting') {
    const ev = n.event;
    kicker = n.kind === 'starting' ? 'Empieza en 1 minuto' : `Reunión detectada · ${n.app}`;
    title = ev ? ev.title : n.title || 'Llamada en curso';
    body = ev ? `${time(ev.start_ts)} – ${time(ev.end_ts)}` : null;
    actions = (
      <>
        <button className="btn primary" onClick={() => { close(); onTakeNotes(n); }}>Tomar notas</button>
        <button className="btn" onClick={() => (n.kind === 'detected' ? onIgnoreDetection(n) : onDismiss(n.id))}>Ignorar</button>
      </>
    );
  } else if (n.kind === 'ended') {
    kicker = 'Reunión terminada';
    title = n.title || null;
    body = `He dejado de transcribir porque ${n.reason}. Las notas se escriben solas.`;
    actions = (
      <>
        <button className="btn" onClick={() => { close(); onOpenMeeting(n.meeting_id); }}>Abrir</button>
        <button className="btn ghost" onClick={() => { onDismiss(n.id); close(); onResume(n.meeting_id); }}>Seguir grabando</button>
      </>
    );
  } else if (n.kind === 'update') {
    kicker = 'Actualización lista';
    title = `Bitakora ${n.version}`;
    body = 'Se instalará al cerrar la app, o ahora si reinicias.';
    const install = async () => {
      const r = await desktop.installUpdate?.();
      if (r && !r.ok) alert(`Ahora no se puede reiniciar: ${r.reason} Se instalará al cerrar Bitakora.`);
    };
    actions = <button className="btn primary" onClick={install}>Reiniciar y actualizar</button>;
  } else if (n.type === 'recall') {
    const own = meetings.find((m) => m.obsidian_path === n.ref);
    kicker = n.kind === 'doc' ? `Ya está documentado · ${n.title}` : `Ya se resolvió en una reunión · ${n.date}`;
    title = n.doubt || null;
    body = n.message;
    actions = (
      <button className="btn" onClick={() => { close(); own ? onOpenMeeting(own.id) : desktop.openExternal(obsidianUrl(n.ref)); }}>
        Abrir «{n.title}»
      </button>
    );
  } else if (n.kind === 'suggestion') {
    kicker = n.tipo === 'debate' ? 'Sugerencia para el debate' : 'Sugerencia para la duda';
    title = n.doubt;
    body = null;
    actions = (n.sources || []).map((src) => {
      const own = meetings.find((m) => m.obsidian_path === src.ref);
      return (
        <button key={src.ref} className="btn" onClick={() => { close(); own ? onOpenMeeting(own.id) : desktop.openExternal(obsidianUrl(src.ref)); }}>
          Ver «{src.title}»
        </button>
      );
    });
  } else if (n.meeting_id && n.kind !== 'discarded') {
    actions = <button className="btn" onClick={() => { close(); onOpenMeeting(n.meeting_id); }}>Abrir</button>;
  }

  return (
    <div className={`notif ${kind}${n.read ? '' : ' unread'}`}>
      <div className="notif-icon" aria-hidden="true">{ICON[kind] || ICON.info}</div>
      <div className="notif-main">
        <div className="notif-head">
          {kicker && <span className="notif-kicker">{kicker}</span>}
          <span className="notif-time">{ago(n.ts)}</span>
        </div>
        {title && <div className="notif-title">{title}</div>}
        {body && <div className="notif-body">{body}</div>}
        {n.kind === 'suggestion' && (
          <div className="notif-body">
            {n.message}
            {n.points?.length > 0 && <ul>{n.points.map((p, i) => <li key={i}>{p}</li>)}</ul>}
          </div>
        )}
        {actions && <div className="notif-actions">{actions}</div>}
      </div>
      <button className="notif-x" title="Quitar" onClick={() => onDismiss(n.id)}>×</button>
    </div>
  );
}

export default function Notifications({ items, onOpen, onClear, ...props }) {
  const [open, setOpen] = useState(false);
  const ref = useRef();
  const unread = items.filter((n) => !n.read).length;
  const urgent = items.some((n) => !n.read && n.urgent);

  useEffect(() => {
    if (!open) return undefined;
    onOpen(); // opening the panel marks everything as seen
    const onDown = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false); };
    const onKey = (e) => { if (e.key === 'Escape') setOpen(false); };
    window.addEventListener('mousedown', onDown);
    window.addEventListener('keydown', onKey);
    return () => { window.removeEventListener('mousedown', onDown); window.removeEventListener('keydown', onKey); };
  }, [open, items.length, onOpen]);

  return (
    <div className="bell-wrap" ref={ref}>
      <button className={`bell${urgent ? ' urgent' : ''}`} onClick={() => setOpen((o) => !o)}
        title={unread ? `${unread} notificaci${unread === 1 ? 'ón nueva' : 'ones nuevas'}` : 'Notificaciones'}
        aria-label="Notificaciones">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"
          strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M6 8a6 6 0 1 1 12 0c0 7 3 9 3 9H3s3-2 3-9M10.3 21a1.94 1.94 0 0 0 3.4 0" />
        </svg>
        {unread > 0 && <span className="bell-badge">{unread > 9 ? '9+' : unread}</span>}
      </button>
      {open && (
        <div className="notif-panel" role="dialog" aria-label="Notificaciones">
          <div className="notif-panel-head">
            <strong>Notificaciones</strong>
            {items.length > 0 && <button className="btn ghost" onClick={onClear}>Borrar todo</button>}
          </div>
          <div className="notif-list">
            {items.length === 0 && <div className="notif-empty">No hay nada nuevo.</div>}
            {items.map((n) => <Item key={n.id} n={n} close={() => setOpen(false)} {...props} />)}
          </div>
        </div>
      )}
    </div>
  );
}
