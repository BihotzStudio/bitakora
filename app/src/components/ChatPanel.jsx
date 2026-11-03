import React, { useEffect, useMemo, useRef, useState } from 'react';
import { renderMarkdown } from '../markdown.js';
import { BASE, api, authHeaders, desktop, obsidianUrl } from '../api.js';

const SUGGESTIONS = {
  all: ['¿Qué tareas tengo pendientes?', '¿Qué decidimos sobre la caché de Vercel?', '¿De qué se habló esta semana?'],
  meeting: ['Resume la reunión en 5 puntos', '¿Qué tareas me tocan a mí?', '¿Qué dudas quedaron abiertas?'],
};

/** Streams NDJSON events from POST /chat. */
async function ask(body, onEvent, signal) {
  const res = await fetch(`${BASE}/chat`, {
    method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }), body: JSON.stringify(body), signal,
  });
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch { /* not json */ }
    throw new Error(msg || `Error ${res.status}`);
  }
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, i).trim();
      buf = buf.slice(i + 1);
      if (line) onEvent(JSON.parse(line));
    }
  }
  if (buf.trim()) onEvent(JSON.parse(buf)); // a last line without a newline
}

function Sources({ sources, onOpenMeeting }) {
  if (!sources?.length) return null;
  return (
    <div className="chat-sources">
      {sources.map((s) => (
        <button
          key={s.n}
          className="chip"
          title={s.ref || s.title}
          onClick={() => (s.meeting_id ? onOpenMeeting(s.meeting_id) : s.ref && desktop.openExternal(obsidianUrl(s.ref)))}
        >
          [{s.n}] {s.kind === 'doc' ? '📄 ' : ''}{s.title}{s.kind === 'transcript' ? ' (transcripción)' : ''}
        </button>
      ))}
    </div>
  );
}

/**
 * page=false: drawer next to a meeting (scope: this meeting or all).
 * page=true: the full "Chat" page from the sidebar; pendingQuestion (from Home's ask bar) is sent on arrival.
 */
/** Picker for the "Persona", "Tema" and "Reuniones" scopes. */
function ScopePicker({ scope, scopes, meetings, value, onChange }) {
  if (scope === 'person' || scope === 'topic') {
    const list = scope === 'person' ? scopes?.people : scopes?.topics;
    return (
      <select className="chat-scope-pick" value={value || ''} onChange={(e) => onChange(e.target.value || null)}>
        <option value="">{scope === 'person' ? 'Elige una persona…' : 'Elige un tema…'}</option>
        {(list || []).map((x) => <option key={x.name} value={x.name}>{x.name} ({x.count})</option>)}
      </select>
    );
  }
  if (scope === 'pick') {
    const picked = new Set(value || []);
    const toggle = (id) => { const n = new Set(picked); if (n.has(id)) n.delete(id); else n.add(id); onChange([...n]); };
    return (
      <div className="chat-pick-list">
        {(meetings || []).slice(0, 60).map((m) => (
          <label key={m.id} className="check">
            <input type="checkbox" checked={picked.has(m.id)} onChange={() => toggle(m.id)} />
            {new Date(m.start_ts * 1000).toLocaleDateString('es-ES', { day: 'numeric', month: 'short' })} · {m.title}
          </label>
        ))}
      </div>
    );
  }
  return null;
}

export default function ChatPanel({ meeting, onClose, onOpenMeeting, page = false, pendingQuestion, onConsumed, meetings }) {
  // Scope: one meeting (notes + full transcript), everything (semantic search), a person, a topic or picked meetings.
  const [scope, setScope] = useState(meeting ? 'meeting' : 'all');
  const [pick, setPick] = useState({ person: null, topic: null, pick: [] });
  const [scopes, setScopes] = useState(null);
  const [recipes, setRecipes] = useState([]);
  const [threads, setThreads] = useState({}); // key -> messages, so each scope keeps its own conversation
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const abort = useRef();
  const bottom = useRef();
  useEffect(() => {
    api.get('/settings').then((s) => setRecipes(s.recipes || [])).catch(() => {});
  }, []);
  useEffect(() => {
    if ((scope === 'person' || scope === 'topic') && !scopes) api.get('/chat/scopes').then(setScopes).catch(() => {});
  }, [scope, scopes]);
  const key = scope === 'meeting' && meeting ? meeting.id
    : scope === 'all' ? 'all' : `${scope}:${JSON.stringify(pick[scope])}`;
  const messages = threads[key] || [];
  const scopeReady = scope === 'all' || scope === 'meeting' || (scope === 'pick' ? pick.pick.length > 0 : !!pick[scope]);
  // "/" at the start of the input lists the recipes (saved prompts).
  const slash = input.startsWith('/') ? input.slice(1).toLowerCase() : null;
  const recipeHits = slash === null ? [] : recipes.filter((r) => r.name.toLowerCase().includes(slash));

  useEffect(() => { if (!meeting && scope === 'meeting') setScope('all'); }, [meeting, scope]);
  useEffect(() => { bottom.current?.scrollIntoView({ block: 'end' }); }, [messages]);
  useEffect(() => () => abort.current?.abort(), []);

  const setMsgs = (fn) => setThreads((t) => ({ ...t, [key]: fn(t[key] || []) }));

  const send = async (text) => {
    const q = (text ?? input).trim();
    if (!q || busy || !scopeReady) return;
    setInput('');
    setBusy(true);
    const history = messages.map(({ role, content }) => ({ role, content }));
    setMsgs((m) => [...m, { role: 'user', content: q }, { role: 'assistant', content: '', pending: true }]);
    const patchLast = (fn) => setMsgs((m) => [...m.slice(0, -1), fn(m[m.length - 1])]);
    abort.current = new AbortController();
    try {
      await ask({
        question: q, history,
        meeting_id: scope === 'meeting' ? meeting?.id : null,
        meeting_ids: scope === 'pick' ? pick.pick : null,
        person: scope === 'person' ? pick.person : null,
        topic: scope === 'topic' ? pick.topic : null,
      }, (ev) => {
        if (ev.type === 'sources') patchLast((x) => ({ ...x, sources: ev.sources }));
        if (ev.type === 'delta') patchLast((x) => ({ ...x, content: x.content + ev.text }));
        if (ev.type === 'error') patchLast((x) => ({ ...x, content: `⚠ ${ev.message}` }));
      }, abort.current.signal);
    } catch (e) {
      if (e.name !== 'AbortError') patchLast((x) => ({ ...x, content: `⚠ ${e.message}` }));
    } finally {
      patchLast((x) => ({ ...x, pending: false }));
      setBusy(false);
    }
  };

  useEffect(() => {
    if (pendingQuestion && !busy) {
      onConsumed?.();
      send(pendingQuestion);
    }
  }, [pendingQuestion]); // eslint-disable-line react-hooks/exhaustive-deps

  const rendered = useMemo(() => messages.map((m) => (m.role === 'assistant' ? renderMarkdown(m.content) : null)), [messages]);

  return (
    <aside className={`chat ${page ? 'page' : ''}`}>
      {page ? (
        <div className="chat-page-head"><h1>Chat</h1><p className="muted">Pregunta sobre tus reuniones, tu diario y tu documentación.</p></div>
      ) : (
        <div className="transcript-head">
          <span>Preguntar</span>
          <button className="icon" onClick={onClose}>✕</button>
        </div>
      )}
      <div className="chat-scope">
        <button className={scope === 'all' ? 'on' : ''} onClick={() => setScope('all')}>Todo</button>
        {meeting && (
          <button className={scope === 'meeting' ? 'on' : ''} onClick={() => setScope('meeting')} title={meeting.title}>
            Esta reunión
          </button>
        )}
        <button className={scope === 'person' ? 'on' : ''} onClick={() => setScope('person')}>Persona</button>
        <button className={scope === 'topic' ? 'on' : ''} onClick={() => setScope('topic')}>Tema</button>
        {meetings?.length > 0 && <button className={scope === 'pick' ? 'on' : ''} onClick={() => setScope('pick')}>Reuniones…</button>}
      </div>
      <ScopePicker scope={scope} scopes={scopes} meetings={meetings} value={pick[scope]}
        onChange={(v) => setPick((p) => ({ ...p, [scope]: v }))} />
      <div className="chat-body">
        {messages.length === 0 && (
          <div className="chat-empty">
            <p className="muted">
              {scope === 'meeting' ? `Pregunta sobre «${meeting.title}».`
                : scope === 'person' ? (pick.person ? `Pregunta sobre tus reuniones con ${pick.person}.` : 'Elige una persona.')
                  : scope === 'topic' ? (pick.topic ? `Pregunta sobre «${pick.topic}».` : 'Elige un tema.')
                    : scope === 'pick' ? (pick.pick.length ? `Pregunta sobre ${pick.pick.length} reuniones.` : 'Marca las reuniones.')
                      : 'Pregunta sobre tus reuniones y tu documentación.'}
            </p>
            {scopeReady && (SUGGESTIONS[scope] || []).map((s) => <button key={s} className="btn" onClick={() => send(s)}>{s}</button>)}
            {scopeReady && recipes.length > 0 && (
              <div className="recipe-row">
                {recipes.map((r) => (
                  <button key={r.name} className="chip" title={r.prompt} onClick={() => send(r.prompt)}>/{r.name}</button>
                ))}
              </div>
            )}
          </div>
        )}
        {messages.map((m, i) => (
          <div key={i} className={`chat-msg ${m.role}`}>
            {m.role === 'user' ? (
              <div className="chat-user">{m.content}</div>
            ) : (
              <>
                {m.pending && !m.content && <div className="muted"><span className="spinner small" /> Buscando…</div>}
                <div className="chat-answer" dangerouslySetInnerHTML={{ __html: rendered[i] }} />
                {!m.pending && <Sources sources={m.sources} onOpenMeeting={onOpenMeeting} />}
              </>
            )}
          </div>
        ))}
        <div ref={bottom} />
      </div>
      <div className="chat-input">
        {recipeHits.length > 0 && (
          <div className="recipe-menu">
            {recipeHits.map((r) => (
              <button key={r.name} onClick={() => send(r.prompt)}><b>/{r.name}</b> <span className="muted">{r.prompt}</span></button>
            ))}
          </div>
        )}
        <textarea
          rows={2}
          value={input}
          placeholder={recipes.length ? 'Escribe tu pregunta… («/» para recetas)' : 'Escribe tu pregunta…'}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              if (recipeHits.length) send(recipeHits[0].prompt);
              else send();
            }
            if (e.key === 'Escape' && slash !== null) setInput('');
          }}
        />
        <button className="btn primary" disabled={busy || !input.trim() || !scopeReady} onClick={() => send()}>Enviar</button>
      </div>
    </aside>
  );
}
