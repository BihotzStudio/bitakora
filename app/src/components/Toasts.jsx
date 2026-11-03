import React, { useEffect } from 'react';
import { desktop, obsidianUrl } from '../api.js';
import { time } from '../format.js';

function Toast({ t, meetings, onDismiss, onTakeNotes, onIgnoreDetection, onOpenMeeting, onResume }) {
  useEffect(() => {
    if (t.sticky) return undefined;
    const id = setTimeout(() => onDismiss(t.id), t.type === 'recall' ? 45000 : 10000);
    return () => clearTimeout(id);
  }, [t, onDismiss]);

  if (t.kind === 'detected' || t.kind === 'starting') {
    const ev = t.event;
    return (
      <div className="toast detected">
        <div className="toast-kicker">{t.kind === 'starting' ? 'Empieza en 1 minuto' : `Reunión detectada · ${t.app}`}</div>
        <div className="toast-title">{ev ? ev.title : t.title || 'Llamada en curso'}</div>
        {ev && <div className="toast-body">{time(ev.start_ts)} – {time(ev.end_ts)}</div>}
        <div className="toast-actions">
          <button className="btn primary" onClick={() => onTakeNotes(t)}>Tomar notas</button>
          <button className="btn" onClick={() => (t.kind === 'detected' ? onIgnoreDetection(t) : onDismiss(t.id))}>Ignorar</button>
        </div>
      </div>
    );
  }

  if (t.kind === 'ended') {
    return (
      <div className="toast detected">
        <div className="toast-kicker">Reunión terminada</div>
        <div className="toast-body">He dejado de transcribir porque {t.reason}. Estoy escribiendo las notas.</div>
        <div className="toast-actions">
          <button className="btn" onClick={() => onDismiss(t.id)}>Vale</button>
          <button className="btn ghost" onClick={() => { onDismiss(t.id); onResume(t.meeting_id); }}>Seguir grabando</button>
        </div>
      </div>
    );
  }

  if (t.kind === 'update') {
    const install = async () => {
      const r = await desktop.installUpdate?.();
      if (r && !r.ok) alert(`Ahora no se puede reiniciar: ${r.reason} Se instalará al cerrar Bitakora.`);
    };
    return (
      <div className="toast detected">
        <div className="toast-kicker">Actualización lista</div>
        <div className="toast-body">Bitakora {t.version} se ha descargado. Se instalará al cerrar la app, o ahora si reinicias.</div>
        <div className="toast-actions">
          <button className="btn primary" onClick={install}>Reiniciar y actualizar</button>
          <button className="btn ghost" onClick={() => onDismiss(t.id)}>Más tarde</button>
        </div>
      </div>
    );
  }

  if (t.type === 'recall') {
    const own = meetings.find((m) => m.obsidian_path === t.ref);
    return (
      <div className="toast recall">
        <div className="toast-kicker">
          {t.kind === 'doc' ? `📄 Ya está documentado · ${t.title}` : `↺ Ya se resolvió en una reunión · ${t.date}`}
        </div>
        {t.doubt && <div className="toast-doubt">{t.doubt}</div>}
        <div className="toast-body">{t.message}</div>
        <div className="toast-actions">
          <button className="btn" onClick={() => (own ? onOpenMeeting(own.id) : desktop.openExternal(obsidianUrl(t.ref)))}>
            Abrir «{t.title}»
          </button>
          <button className="btn ghost" onClick={() => onDismiss(t.id)}>Cerrar</button>
        </div>
      </div>
    );
  }

  return (
    <div className={`toast ${t.kind}`} onClick={() => onDismiss(t.id)}>
      <div className="toast-title">{t.title}</div>
      {t.body && <div className="toast-body">{t.body}</div>}
    </div>
  );
}

export default function Toasts(props) {
  return (
    <div className="toasts">
      {props.toasts.map((t) => <Toast key={t.id} t={t} {...props} />)}
    </div>
  );
}
