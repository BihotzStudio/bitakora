import React, { useCallback, useEffect, useRef, useState } from 'react';
import { api, connectEvents, desktop } from './api.js';
import Sidebar from './components/Sidebar.jsx';
import MeetingView from './components/MeetingView.jsx';
import Notifications from './components/Notifications.jsx';
import Settings from './components/Settings.jsx';
import HomeView from './components/HomeView.jsx';
import Icon from './components/Icon.jsx';
import ChatPanel from './components/ChatPanel.jsx';
import DailyView from './components/DailyView.jsx';
import DayNotesView from './components/DayNotesView.jsx';
import MeetingsArchiveView from './components/MeetingsArchiveView.jsx';
import GraphView from './components/GraphView.jsx';

const NOTES_KEY = 'bitakora.notifications';
const URGENT = new Set(['detected', 'starting', 'ended', 'recall', 'suggestion', 'error']);
// Calls and events are only worth acting on for a while; the rest is kept for a few days.
const MAX_AGE = { detected: 2 * 3600, starting: 2 * 3600, ended: 12 * 3600 };

function loadNotes() {
  try {
    const now = Date.now() / 1000;
    const items = JSON.parse(localStorage.getItem(NOTES_KEY) || '[]');
    return items.filter((n) => now - n.ts < (MAX_AGE[n.kind] || 3 * 86400) && n.kind !== 'update');
  } catch { return []; }
}

function notify(title, body, onClick) {
  if (!('Notification' in window)) return;
  const n = new Notification(title, { body, silent: false });
  n.onclick = () => { desktop.focus(); onClick?.(); };
}

export default function App() {
  const [online, setOnline] = useState(false);
  const [meetings, setMeetings] = useState([]);
  const [events, setEvents] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const [current, setCurrent] = useState(null);
  const [rec, setRec] = useState({ id: null, state: null, since: null });
  const [levels, setLevels] = useState({ me: 0, them: 0 });
  const [enhance, setEnhance] = useState({});
  const [toasts, setToasts] = useState(loadNotes); // the notification centre (the bell)
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [chatOpen, setChatOpen] = useState(false);
  const [view, setView] = useState('home'); // 'home' | 'meeting' | 'daily' | 'chat'
  const [dailyKey, setDailyKey] = useState(0);
  const [dayNotesKey, setDayNotesKey] = useState(0);
  const [transcriptsKey, setTranscriptsKey] = useState(0);
  const [searchSignal, setSearchSignal] = useState(0);
  const [pendingQuestion, setPendingQuestion] = useState(null);
  const [calStatus, setCalStatus] = useState(null); // provider, account, last_sync, error, expired
  const calendarConnected = !!calStatus?.provider;
  // Navigation history for the "Atrás" button (Alt+← and the mouse back button too).
  const [history, setHistory] = useState([]);
  const locRef = useRef({ view: 'home', id: null });
  locRef.current = { view, id: selectedId };
  const historyRef = useRef(history);
  historyRef.current = history;
  const go = useCallback((v, id) => {
    const cur = locRef.current;
    const next = { view: v, id: v === 'meeting' ? id : cur.id };
    if (cur.view === next.view && (v !== 'meeting' || cur.id === next.id)) return;
    setHistory((h) => [...h.slice(-49), cur]);
    setView(v);
    if (v === 'meeting') setSelectedId(id);
    else setChatOpen(false);
  }, []);
  const goBack = useCallback(() => {
    const h = historyRef.current;
    if (!h.length) return;
    const prev = h[h.length - 1];
    setHistory(h.slice(0, -1));
    setView(prev.view);
    if (prev.id) setSelectedId(prev.id);
    if (prev.view !== 'meeting') setChatOpen(false);
  }, []);
  useEffect(() => {
    // Alt+← (Windows), Cmd+[ (macOS, as in Finder and Safari).
    const onKey = (e) => {
      if ((e.altKey && e.key === 'ArrowLeft') || (e.metaKey && e.key === '[')) { e.preventDefault(); goBack(); }
    };
    const onMouse = (e) => { if (e.button === 3) { e.preventDefault(); goBack(); } };
    window.addEventListener('keydown', onKey);
    window.addEventListener('mouseup', onMouse);
    return () => { window.removeEventListener('keydown', onKey); window.removeEventListener('mouseup', onMouse); };
  }, [goBack]);
  const openMeeting = useCallback((id) => go('meeting', id), [go]);
  const [settings, setSettings] = useState(null);
  const [transcriber, setTranscriber] = useState(null);
  const selectedRef = useRef(null);
  selectedRef.current = selectedId;
  const meetingsRef = useRef([]);
  meetingsRef.current = meetings;
  const speakingRef = useRef(null); // who Teams last showed as speaking
  const [backendError, setBackendError] = useState(null);
  useEffect(() => window.desktop?.onBackendDown?.(setBackendError), []);
  useEffect(() => { if (online) setBackendError(null); }, [online]);

  const loadMeetings = useCallback(() => api.get('/meetings').then(setMeetings).catch(() => {}), []);
  const loadCalStatus = useCallback(() => api.get('/calendar/status').then(setCalStatus).catch(() => {}), []);
  const loadEvents = useCallback((refresh = false) =>
    api.get(`/calendar/events${refresh ? '?refresh=true' : ''}`).then(setEvents).catch(() => {}).then(loadCalStatus), [loadCalStatus]);
  const loadCurrent = useCallback((id) => {
    if (!id) return setCurrent(null);
    api.get(`/meetings/${id}`).then((m) => { if (selectedRef.current === id) setCurrent(m); }).catch(() => setCurrent(null));
  }, []);

  useEffect(() => { loadCurrent(selectedId); }, [selectedId, loadCurrent]);

  // A notification with the same key replaces the previous one (a download's progress, the same call detected…).
  // quiet: an update of the same thing (a download's %) doesn't count as new again.
  const pushToast = useCallback((t) => setToasts((ts) => {
    const prev = ts.find((x) => x.key === t.key);
    const read = !!(t.quiet && prev?.read);
    return [
      { ...t, id: Math.random(), ts: Date.now() / 1000, read, urgent: URGENT.has(t.type === 'recall' ? 'recall' : t.kind) },
      ...ts.filter((x) => x.key !== t.key),
    ].slice(0, 60);
  }), []);
  const dropToast = useCallback((id) => setToasts((ts) => ts.filter((t) => t.id !== id)), []);
  const dropKey = useCallback((key) => setToasts((ts) => ts.filter((t) => t.key !== key)), []);
  const markRead = useCallback(() => setToasts((ts) => (ts.some((t) => !t.read) ? ts.map((t) => ({ ...t, read: true })) : ts)), []);
  useEffect(() => {
    try { localStorage.setItem(NOTES_KEY, JSON.stringify(toasts)); } catch { /* private mode, full storage */ }
  }, [toasts]);

  const createMeeting = useCallback(async (body = {}) => {
    const m = await api.post('/meetings', body);
    await loadMeetings();
    go('meeting', m.id);
    return m;
  }, [loadMeetings, go]);

  const startRecording = useCallback(async (id) => {
    try {
      await api.post(`/meetings/${id}/record/start`);
    } catch (e) {
      pushToast({ key: 'err', kind: 'error', title: 'No se pudo empezar a transcribir', body: e.message });
    }
  }, [pushToast]);

  const takeNotes = useCallback(async ({ event, app, title }) => {
    // Calendar event > meeting window name (e.g. "Sync Frontend & QA") > placeholder. A call whose window has another
    // name than the event (a 1:1 right after a meeting, "Ana García") is a new meeting, not the event's.
    const norm = (s) => (s || '').trim().toLowerCase();
    const ev = event && !(app && title && norm(title) !== norm(event.title)) ? event : null;
    const m = await createMeeting({ ...(ev ? { event: ev } : { title: title || (app ? `Reunión en ${app}` : 'Nueva reunión') }), ...(app ? { call: app } : {}) });
    await startRecording(m.id);
  }, [createMeeting, startRecording]);

  // A new version downloaded in the background (installer builds): offer to restart now.
  useEffect(() => {
    const show = (version) => version && pushToast({ key: 'update', kind: 'update', version });
    window.desktop?.updateState?.().then(show);
    return window.desktop?.onUpdateReady?.(show);
  }, [pushToast]);

  // "Transcribir" on the floating button: same as taking notes from the "Reunión detectada" toast.
  useEffect(() => window.desktop?.onTakeNotes?.((call) => {
    dropKey('detected');
    takeNotes(call);
  }), [takeNotes, dropKey]);

  const onEvent = useCallback((type, data) => {
    switch (type) {
      case 'hello':
        setRec({ id: data.recording, state: data.recording ? 'recording' : null, since: Date.now() / 1000 });
        loadMeetings();
        break;
      case 'recording':
        setRec((r) => ({
          id: data.state === 'stopped' ? null : data.meeting_id,
          state: data.state === 'stopped' ? null : data.state,
          since: data.state === 'recording' ? Date.now() / 1000 : r.since,
        }));
        if (data.state !== 'finishing') loadMeetings();
        if (data.state === 'recording') dropKey('detected'); // the detected call is being transcribed
        if (data.meeting_id === selectedRef.current) loadCurrent(data.meeting_id);
        break;
      case 'levels':
        setLevels(data);
        break;
      case 'transcriber':
        setTranscriber(data.status);
        break;
      case 'speaking':
        speakingRef.current = { names: data.names, at: Date.now() };
        break;
      case 'transcript': {
        // While Teams says who is talking, the live line from the call audio carries that name.
        const sp = speakingRef.current;
        const seg = data.source === 'them' && sp && Date.now() - sp.at < 5000 ? { ...data, live_speaker: sp.names.join(', ') } : data;
        if (data.meeting_id === selectedRef.current) {
          setCurrent((c) => (c && c.id === data.meeting_id ? { ...c, segments: [...(c.segments || []), seg] } : c));
        }
        break;
      }
      case 'segment_removed':
        setCurrent((c) => (c && c.id === data.meeting_id ? { ...c, segments: c.segments.filter((s) => s.id !== data.id) } : c));
        break;
      case 'enhance_delta':
        setEnhance((e) => ({ ...e, [data.meeting_id]: { ...e[data.meeting_id], draft: (e[data.meeting_id]?.draft || '') + data.delta } }));
        break;
      case 'enhance':
        setEnhance((e) => {
          const prev = e[data.meeting_id] || {};
          if (data.state === 'done') { const { [data.meeting_id]: _, ...rest } = e; return rest; }
          return { ...e, [data.meeting_id]: { ...prev, state: data.state, message: data.message, draft: prev.state === 'running' ? prev.draft : '' } };
        });
        if (data.state === 'done') {
          loadMeetings();
          if (data.meeting_id === selectedRef.current) setCurrent((c) => ({ ...data.meeting, segments: c?.segments || [] }));
          if (document.hidden) notify('Notas listas', data.meeting.title);
        }
        if (data.state === 'error') pushToast({ key: `enh-${data.meeting_id}`, kind: 'error', title: 'Error al mejorar las notas', body: data.message });
        break;
      case 'recall':
        // The backend's `kind` (meeting | doc) is kept; `type` marks this as a recall toast.
        pushToast({ key: `recall-${data.ref}`, type: 'recall', ...data });
        if (document.hidden) notify(data.kind === 'doc' ? 'Ya está documentado' : 'Ya se habló de esto', data.message);
        break;
      case 'suggestion':
        pushToast({ key: `sug-${data.meeting_id}-${data.doubt}`, kind: 'suggestion', ...data });
        if (document.hidden) notify(data.tipo === 'debate' ? 'Sugerencia para el debate' : 'Sugerencia', data.message);
        break;
      case 'meeting_discarded':
        // A call nobody answered: the backend didn't keep it.
        dropKey(`auto-${data.meeting_id}`);
        dropKey(`ended-${data.meeting_id}`);
        if (selectedRef.current === data.meeting_id) { setSelectedId(null); setView('home'); }
        setHistory((h) => h.filter((e) => !(e.view === 'meeting' && e.id === data.meeting_id)));
        loadMeetings();
        pushToast({ key: `disc-${data.meeting_id}`, kind: 'discarded', title: `No se ha guardado «${data.title}»`,
          body: `La grabación se ha descartado porque ${data.reason}.` });
        break;
      case 'transcript_corrected':
        setTranscriptsKey((k) => k + 1);
        if (data.meeting_id === selectedRef.current) loadCurrent(data.meeting_id);
        break;
      case 'mic_silent':
        pushToast({ key: 'mic', kind: 'error', title: 'No llega audio de tu micrófono',
          body: `${data.mic || 'Micrófono'}: lleva más de un minuto en silencio. ¿Está silenciado o es el dispositivo equivocado? (Ajustes → Micrófono)` });
        if (document.hidden) notify('No llega audio de tu micrófono', data.mic || '');
        break;
      case 'audio_restarted':
        pushToast({ key: 'audio', kind: 'info', title: 'Audio reconectado', body: `Se ha vuelto a abrir ${data.mic || 'el micrófono'}.` });
        break;
      case 'meeting_synced':
        // Edited in Obsidian and imported: show the new version (the editor remounts via its key).
        loadMeetings();
        if (data.meeting_id === selectedRef.current) loadCurrent(data.meeting_id);
        break;
      case 'meeting_updated': {
        // The title (from the call window) or the attendees (from the Teams call), whichever came.
        const { meeting_id: mid, ...fields } = data;
        setMeetings((ms) => ms.map((x) => (x.id === mid ? { ...x, ...fields } : x)));
        setCurrent((c) => (c && c.id === mid ? { ...c, ...fields } : c));
        break;
      }
      case 'daynotes':
        if (data.state !== 'running') setDayNotesKey((k) => k + 1);
        if (data.state === 'error') pushToast({ key: `daynotes-${data.date}`, kind: 'error', title: 'No se pudieron guardar las notas del día', body: data.message });
        break;
      case 'daily':
        setDailyKey((k) => k + 1);
        if (data.state === 'error') pushToast({ key: `daily-${data.date}`, kind: 'error', title: 'Error al escribir el diario', body: data.message });
        break;
      case 'monthly':
        setDailyKey((k) => k + 1);
        if (data.state === 'error') pushToast({ key: `monthly-${data.month}`, kind: 'error', title: 'Error al escribir el resumen del mes', body: data.message });
        break;
      case 'model_download':
        // A model chosen in Ajustes (or missing) is being downloaded: one toast per model, updated in place.
        if (data.state === 'downloading') {
          pushToast({ key: `model-${data.model}`, kind: 'info', quiet: (data.pct || 0) > 0, title: `Descargando ${data.model}`,
            body: `${data.pct || 0}% · Lo que use este modelo esperará a que termine.` });
        } else if (data.state === 'done') {
          pushToast({ key: `model-${data.model}`, kind: 'info', title: `${data.model} listo`, body: 'Modelo descargado.' });
        } else {
          pushToast({ key: `model-${data.model}`, kind: 'error', title: `No se pudo descargar ${data.model}`, body: data.error });
        }
        break;
      case 'meeting_ended':
        pushToast({ key: `ended-${data.meeting_id}`, kind: 'ended', meeting_id: data.meeting_id, reason: data.reason,
          title: meetingsRef.current.find((m) => m.id === data.meeting_id)?.title });
        notify('Reunión terminada', `He dejado de transcribir: ${data.reason}. Estoy escribiendo las notas.`);
        break;
      case 'meeting_detected':
        pushToast({ key: 'detected', kind: 'detected', ...data });
        notify(`Reunión detectada · ${data.app}`, data.event ? data.event.title : 'Pulsa para empezar a tomar notas', () => {});
        break;
      case 'meeting_autostarted':
        dropKey('detected');
        loadMeetings();
        go('meeting', data.meeting_id);
        pushToast({ key: `auto-${data.meeting_id}`, kind: 'info', meeting_id: data.meeting_id, title: 'Transcribiendo', body: `Reunión detectada en ${data.app}: he empezado a tomar notas.` });
        notify(`Transcribiendo · ${data.app}`, data.title);
        break;
      case 'event_starting':
        pushToast({ key: `ev-${data.event.id}`, kind: 'starting', event: data.event });
        notify('Tu reunión empieza en 1 minuto', data.event.title);
        break;
      case 'calendar':
        if (data.state === 'ok') loadEvents(true);
        else pushToast({ key: 'cal', kind: 'error', title: 'Calendario', body: data.message });
        break;
      default:
        break;
    }
  }, [loadMeetings, loadCurrent, loadEvents, pushToast, dropKey, go]);

  useEffect(() => connectEvents(onEvent, setOnline), [onEvent]);

  useEffect(() => {
    if (!online) return undefined;
    loadMeetings();
    loadEvents();
    api.get('/settings').then(setSettings).catch(() => {});
    if ('Notification' in window && Notification.permission === 'default') Notification.requestPermission();
    // The backend refreshes the calendar in the background; this picks up its latest copy. Coming back to the
    // window also asks for it, so a meeting moved in Outlook shows up without waiting.
    const t = setInterval(() => loadEvents(), 60 * 1000);
    const onFocus = () => loadEvents();
    window.addEventListener('focus', onFocus);
    return () => { clearInterval(t); window.removeEventListener('focus', onFocus); };
  }, [online, loadMeetings, loadEvents]);

  const patchCurrent = useCallback(async (id, patch) => {
    try {
      const m = await api.patch(`/meetings/${id}`, patch);
      if ('title' in patch) setMeetings((ms) => ms.map((x) => (x.id === id ? { ...x, title: m.title } : x)));
    } catch (e) {
      // 409: the note changed in Obsidian; the backend imported it, show that version.
      pushToast({ key: `sync-${id}`, kind: 'error', title: 'Cambios en Obsidian', body: e.message });
      loadCurrent(id);
      loadMeetings();
    }
  }, [pushToast, loadCurrent, loadMeetings]);

  // Correcting a transcript line (from a meeting or the Transcripts tab) also teaches replacement rules.
  const correctSegment = useCallback(async (seg, text) => {
    try {
      const r = await api.patch(`/segments/${seg.id}`, { text });
      if (r.learned?.length) {
        pushToast({ key: 'learned', kind: 'info', title: 'Aprendido para próximas reuniones',
          body: r.learned.map((l) => `«${l.wrong}» → «${l.right}»`).join(' · ') });
      }
    } catch (e) {
      pushToast({ key: 'learned', kind: 'error', title: 'No se pudo guardar la corrección', body: e.message });
    }
  }, [pushToast]);

  // A meeting's next steps -> today's TODO (from the meeting page or the history).
  const addTodos = useCallback(async (meeting, items) => {
    const r = await api.post('/daynotes/add', { items, meeting_id: meeting.id, meeting_title: meeting.title });
    const msg = r.added
      ? `${r.added === 1 ? 'Tarea añadida' : `${r.added} tareas añadidas`} a tu TODO de Hoy${r.skipped ? ` (${r.skipped} ya estaba${r.skipped > 1 ? 'n' : ''})` : ''}.`
      : 'Ya estaba en tu TODO de Hoy.';
    pushToast({ key: 'todo-add', kind: 'info', title: 'Hoy', body: msg });
  }, [pushToast]);

  const deleteMeeting = useCallback(async (id) => {
    await api.del(`/meetings/${id}`);
    // A deleted meeting can't be gone back to.
    setHistory((h) => h.filter((e) => !(e.view === 'meeting' && e.id === id)));
    if (locRef.current.view !== 'meetings') setView('home'); // deleting from the history stays in the history
    setSelectedId(null);
    loadMeetings();
  }, [loadMeetings]);

  const openEvent = useCallback(async (ev) => {
    await createMeeting({ event: ev });
  }, [createMeeting]);

  // The editable meeting (title, notes, next steps, transcript, recording…): used by the meeting page and the history.
  const meetingEditor = (focusSegmentId = null) => current && (
    <MeetingView
      key={current.id}
      meeting={current}
      settings={settings}
      recording={rec.id === current.id ? rec : null}
      busy={!!rec.id && rec.id !== current.id}
      levels={levels}
      transcriberStatus={transcriber}
      enhance={enhance[current.id]}
      focusSegmentId={focusSegmentId}
      onPatch={(p) => patchCurrent(current.id, p)}
      onStart={() => startRecording(current.id)}
      onStop={() => api.post('/record/stop?source=app')}
      onEnhance={() => {
        if (current.meta?.obsidian_edited && !confirm('Has editado esta nota en Obsidian. Al regenerarla se reemplazará (se guarda una copia de tu versión). ¿Continuar?')) return;
        api.post(`/meetings/${current.id}/enhance`);
      }}
      onDelete={() => deleteMeeting(current.id)}
      onAsk={() => setChatOpen(true)}
      onCorrectSegment={(seg, text) => correctSegment(seg, text).then(() => loadCurrent(current.id))}
      onReload={() => loadCurrent(current.id)}
      onAddTodos={(items) => addTodos(current, items)}
      onOpenMeeting={openMeeting}
    />
  );

  const recordingMeeting = rec.id ? meetings.find((m) => m.id === rec.id) : null;
  const vaultName = settings?.vault_path?.split(/[\\/]/).filter(Boolean).pop();

  return (
    <div className="app">
      <Sidebar
        online={online}
        view={view}
        onNavigate={(v) => go(v)}
        onSearch={() => { go('home'); setSearchSignal((n) => n + 1); }}
        onSettings={() => setSettingsOpen(true)}
        recording={recordingMeeting}
        onOpenRecording={() => openMeeting(rec.id)}
        vaultName={vaultName}
      />
      <main className="main">
        <div className="titlebar-drag">
          {view !== 'home' && history.length > 0 && (
            <button className="btn-back" onClick={goBack} title="Volver a la página anterior (Alt+←)">
              <Icon name="left" size={16} /> Atrás
            </button>
          )}
          <button className="btn-new-note" onClick={() => createMeeting()}>
            <Icon name="plus" size={14} /> Nueva nota
          </button>
          <Notifications
            items={toasts}
            meetings={meetings}
            onOpen={markRead}
            onClear={() => setToasts([])}
            onDismiss={dropToast}
            onTakeNotes={(t) => { dropToast(t.id); takeNotes(t); }}
            onIgnoreDetection={(t) => { dropToast(t.id); api.post('/detector/dismiss', { minutes: 30 }); }}
            onOpenMeeting={openMeeting}
            onResume={(id) => { openMeeting(id); startRecording(id); }}
          />
        </div>
        {view === 'home' || (view === 'meeting' && !current) ? (
          <HomeView
            online={online}
            meetings={meetings}
            events={events}
            calendarConnected={calendarConnected}
            calStatus={calStatus}
            onRefreshCalendar={() => loadEvents(true)}
            recordingId={rec.id}
            enhancing={enhance}
            searchSignal={searchSignal}
            onOpen={openMeeting}
            onOpenEvent={openEvent}
            onAsk={(q) => { setPendingQuestion(q); go('chat'); }}
            onSettings={() => setSettingsOpen(true)}
            onShowAll={() => go('meetings')}
            showBriefs={settings?.briefs !== false}
            backendError={backendError}
          />
        ) : view === 'daily' ? (
          <DailyView refreshKey={dailyKey} onOpenMeeting={openMeeting} />
        ) : view === 'today' ? (
          <DayNotesView refreshKey={dayNotesKey} onOpenMeeting={openMeeting} />
        ) : view === 'meetings' ? (
          // The history shows the same editable meeting view as opening a meeting.
          <MeetingsArchiveView refreshKey={transcriptsKey} selectedId={selectedId}
            onSelect={(id) => setSelectedId(id)} renderMeeting={(focus) => meetingEditor(focus)} />
        ) : view === 'graph' ? (
          <GraphView meetings={meetings} onOpenMeeting={openMeeting} />
        ) : view === 'chat' ? null : meetingEditor()}
        {/* The Chat page stays mounted (hidden) so the conversation survives navigating away. */}
        <div className="chat-page" hidden={view !== 'chat'}>
          <ChatPanel page meeting={null} meetings={meetings} onOpenMeeting={openMeeting}
            pendingQuestion={pendingQuestion} onConsumed={() => setPendingQuestion(null)} />
        </div>
      </main>
      {chatOpen && (view === 'meeting' || view === 'meetings') && (
        <ChatPanel
          meeting={current}
          meetings={meetings}
          onClose={() => setChatOpen(false)}
          onOpenMeeting={openMeeting}
        />
      )}
      {settingsOpen && (
        <Settings
          onClose={() => setSettingsOpen(false)}
          onSaved={(s) => { setSettings(s); loadEvents(true); }}
        />
      )}
    </div>
  );
}
