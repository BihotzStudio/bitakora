import React, { useCallback, useEffect, useState } from 'react';
import NoteEditor from './NoteEditor.jsx';
import EnhancedView from './EnhancedView.jsx';
import TranscriptPanel from './TranscriptPanel.jsx';
import RecordingBar from './RecordingBar.jsx';
import { dayLabel, time } from '../format.js';
import { api, desktop, obsidianUrl } from '../api.js';
import { renderMarkdown } from '../markdown.js';

/** Follow-up email drafted from the notes: copy it or open it in the mail app. */
function FollowUp({ meeting }) {
  const [draft, setDraft] = useState(meeting.meta?.followup || null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  useEffect(() => { setDraft(meeting.meta?.followup || null); }, [meeting.meta?.followup]);
  const make = async () => {
    setBusy(true);
    try { setDraft(await api.post(`/meetings/${meeting.id}/followup`)); } finally { setBusy(false); }
  };
  if (!draft) {
    return (
      <div className="followup empty-followup">
        <p className="muted">Borrador de correo para los asistentes, a partir de las notas.</p>
        <button className="btn primary" disabled={busy} onClick={make}>{busy ? 'Redactando…' : '✉ Redactar correo'}</button>
      </div>
    );
  }
  const text = `${draft.asunto}\n\n${draft.cuerpo}`;
  return (
    <div className="followup">
      <input className="followup-subject" value={draft.asunto} onChange={(e) => setDraft({ ...draft, asunto: e.target.value })} />
      <textarea className="followup-body" value={draft.cuerpo} rows={14} onChange={(e) => setDraft({ ...draft, cuerpo: e.target.value })} />
      <div className="row">
        <button className="btn primary" onClick={() => desktop.openExternal(`mailto:?subject=${encodeURIComponent(draft.asunto)}&body=${encodeURIComponent(draft.cuerpo)}`)}>Abrir en el correo</button>
        <button className="btn" onClick={() => { navigator.clipboard.writeText(text); setCopied(true); setTimeout(() => setCopied(false), 1500); }}>{copied ? 'Copiado' : 'Copiar'}</button>
        <button className="btn ghost" disabled={busy} onClick={make}>{busy ? 'Redactando…' : 'Volver a redactar'}</button>
      </div>
    </div>
  );
}

// Recurring meeting (same calendar series or same title): the previous meetings, newest first, with their
// summary and what was left pending. Open before the meeting; folded once this one has notes.
function SeriesHistory({ meeting, onOpenMeeting }) {
  const [data, setData] = useState(null);
  const [open, setOpen] = useState(!meeting.enhanced_md);
  const [all, setAll] = useState(false);
  useEffect(() => {
    setData(null);
    api.get(`/meetings/${meeting.id}/series`).then(setData).catch(() => setData(null));
  }, [meeting.id, meeting.title]);
  if (!data?.meetings?.length) return null;
  const items = all ? data.meetings : data.meetings.slice(0, 5);
  const date = (ts) => new Date(ts * 1000).toLocaleDateString('es-ES', { weekday: 'short', day: 'numeric', month: 'short' });
  return (
    <div className="series">
      <button className="series-head" onClick={() => setOpen((o) => !o)}>
        <span>↻ Reunión recurrente · {data.meetings.length} {data.meetings.length === 1 ? 'anterior' : 'anteriores'}</span>
        <span className="series-toggle">{open ? '▾' : '▸'}</span>
      </button>
      {open && (
        <ul className="series-list">
          {items.map((m) => (
            <li key={m.id}>
              <button className="series-item" onClick={() => onOpenMeeting?.(m.id)}>
                <span className="series-date">{date(m.start_ts)} · {time(m.start_ts)}</span>
                {m.title !== meeting.title && <span className="series-title">{m.title}</span>}
                {m.summary
                  ? <span className="series-summary">{m.summary}</span>
                  : <span className="series-summary muted">{m.status === 'done' ? 'Sin notas' : 'Sin empezar'}</span>}
                {m.pending?.length > 0 && (
                  <span className="series-pending">
                    {m.pending.map((t, i) => <span key={i}>☐ {t.replace(/\*\*/g, '')}</span>)}
                  </span>
                )}
              </button>
            </li>
          ))}
          {data.meetings.length > items.length && (
            <li><button className="chip ghost" onClick={() => setAll(true)}>Ver las {data.meetings.length}</button></li>
          )}
        </ul>
      )}
    </div>
  );
}

export default function MeetingView({
  meeting, settings, recording, busy, levels, transcriberStatus, enhance,
  onPatch, onStart, onStop, onEnhance, onDelete, onAsk, onAddTodos, onCorrectSegment, onReload, onOpenMeeting,
  focusSegmentId = null,
}) {
  const [title, setTitle] = useState(meeting.title);
  const [notes, setNotes] = useState(meeting.notes_md || '');
  const running = enhance?.state === 'running';
  const hasEnhanced = !!meeting.enhanced_md || running;
  const [tab, setTab] = useState(hasEnhanced && !recording ? 'enhanced' : 'mine');
  const [showTranscript, setShowTranscript] = useState(!!focusSegmentId);
  // A search hit in the transcript (from the history page) opens the transcript on that line.
  useEffect(() => { if (focusSegmentId) setShowTranscript(true); }, [focusSegmentId]);
  // A [mm:ss] link in the notes opens the transcript on the line said at that moment.
  const [sourceFocus, setSourceFocus] = useState(null);
  const openSource = (sec) => {
    const t = meeting.start_ts + sec;
    const segs = meeting.segments || [];
    const seg = segs.filter((s) => s.start <= t + 1).pop() || segs[0];
    if (!seg) return;
    setSourceFocus({ id: seg.id, n: Date.now() });
    setShowTranscript(true);
  };

  const [templates, setTemplates] = useState(null);
  useEffect(() => { api.get('/templates').then(setTemplates).catch(() => {}); }, []);
  const templateId = meeting.meta?.template || templates?.default;
  const chooseTemplate = (id) => api.post(`/meetings/${meeting.id}/template`, { template: id, regenerate: !!meeting.enhanced_md })
    .then(onReload);

  // Before the meeting: what was said last time with the same people or in the same recurring meeting.
  const [brief, setBrief] = useState(undefined);
  const segCount = (meeting.segments || []).length;
  const wantsBrief = settings?.briefs !== false && !meeting.enhanced_md && segCount === 0;
  useEffect(() => {
    if (!wantsBrief) return;
    setBrief(undefined);
    api.get(`/meetings/${meeting.id}/brief`).then(setBrief).catch(() => setBrief(null));
  }, [meeting.id, wantsBrief]);

  useEffect(() => { setTitle(meeting.title); }, [meeting.title]);
  useEffect(() => { if (running) setTab('enhanced'); }, [running]);
  useEffect(() => { if (recording) setTab('mine'); }, [recording]);

  const [knownVoices, setKnownVoices] = useState([]);
  useEffect(() => { api.get('/voices').then(setKnownVoices).catch(() => {}); }, [meeting.speakers]);
  const [enhanced, setEnhanced] = useState(meeting.enhanced_md || '');
  useEffect(() => { setEnhanced(meeting.enhanced_md || ''); }, [meeting.enhanced_md]);

  const saveNotes = (md) => { setNotes(md); onPatch({ notes_md: md }); };
  const saveEnhanced = useCallback((md) => { setEnhanced(md); onPatch({ enhanced_md: md }); }, [onPatch]);
  const segments = meeting.segments || [];

  return (
    <div className={`meeting ${showTranscript ? 'with-panel' : ''}`}>
      <div className="meeting-scroll">
        <div className="doc">
          {/* Wraps onto several lines for long titles (an <input> would cut them off). */}
          <textarea
            className="title"
            rows={1}
            value={title}
            placeholder="Nueva reunión"
            onChange={(e) => setTitle(e.target.value.replace(/\n/g, ' '))}
            onBlur={() => title !== meeting.title && onPatch({ title })}
            onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); e.currentTarget.blur(); } }}
          />
          <div className="meta">
            <span className="chip">📅 {dayLabel(meeting.start_ts)} · {time(meeting.start_ts)}</span>
            {meeting.attendees?.slice(0, 6).map((a) => <span key={a} className="chip person">{a}</span>)}
            {meeting.attendees?.length > 6 && <span className="chip">+{meeting.attendees.length - 6}</span>}
            {meeting.obsidian_path && (
              <button className="chip link" onClick={() => desktop.openExternal(obsidianUrl(meeting.obsidian_path))}>
                ↗ Obsidian
              </button>
            )}
            <div className="spacer" />
            <button
              className="chip ghost"
              onClick={() => { if (confirm('¿Borrar esta nota de la app? (la nota de Obsidian se mantiene)')) onDelete(); }}
            >
              Borrar
            </button>
          </div>

          <SeriesHistory meeting={meeting} onOpenMeeting={onOpenMeeting} />

          {wantsBrief && brief !== null && (
            <div className="brief">
              <div className="brief-head">✦ Antes de la reunión {brief === undefined && <span className="spinner small" />}</div>
              {brief && <div className="brief-body" dangerouslySetInnerHTML={{ __html: renderMarkdown(brief.md) }} />}
              {brief?.sources?.length > 0 && (
                <div className="brief-sources">
                  De: {brief.sources.map((s) => `${s.title} (${new Date(s.start_ts * 1000).toLocaleDateString('es-ES', { day: 'numeric', month: 'numeric' })})`).join(' · ')}
                </div>
              )}
            </div>
          )}

          <div className="tabs-row">
            {hasEnhanced && (
              <div className="tabs">
                <button className={tab === 'enhanced' ? 'on' : ''} onClick={() => setTab('enhanced')}>✦ Notas mejoradas</button>
                <button className={tab === 'mine' ? 'on' : ''} onClick={() => setTab('mine')}>Mis notas</button>
                {(meeting.meta?.followup || settings?.followup_email !== false) && !running && (
                  <button className={tab === 'email' ? 'on' : ''} onClick={() => setTab('email')}>✉ Correo</button>
                )}
              </div>
            )}
            <div className="spacer" />
            {templates && (
              <select className="template-select" value={templateId} disabled={running || !!recording}
                title={meeting.enhanced_md ? 'Plantilla de las notas (al cambiarla se vuelven a escribir)' : 'Plantilla de las notas'}
                onChange={(e) => chooseTemplate(e.target.value)}>
                {templates.templates.map((t) => <option key={t.id} value={t.id}>Plantilla: {t.name}</option>)}
              </select>
            )}
          </div>

          {meeting.summary && tab === 'enhanced' && !running && <div className="summary">{meeting.summary}</div>}

          {tab === 'email' && hasEnhanced && !running ? (
            <FollowUp meeting={meeting} />
          ) : tab === 'enhanced' && hasEnhanced ? (
            <>
              {running && <div className="enhance-status"><span className="spinner small" /> {enhance.message}</div>}
              <EnhancedView
                markdown={running ? enhance.draft : enhanced}
                userNotes={notes}
                streaming={running}
                onChange={running ? undefined : saveEnhanced}
                onAddTodos={running ? undefined : onAddTodos}
                onSource={segCount ? openSource : undefined}
              />
            </>
          ) : (
            <NoteEditor
              value={notes}
              onChange={saveNotes}
              placeholder={recording ? 'Escribe lo importante; yo me encargo del resto…' : 'Escribe notas…'}
            />
          )}
          {enhance?.state === 'error' && <div className="error-line">⚠ {enhance.message}</div>}
        </div>
      </div>

      {showTranscript && (
        <TranscriptPanel
          meetingId={meeting.id}
          hasAudio={!!meeting.has_audio}
          speakers={meeting.speakers}
          knownNames={[...new Set([...(meeting.attendees || []), ...knownVoices])]}
          onRenameSpeaker={(key, name) => api.patch(`/meetings/${meeting.id}/speakers/${key}`, { name })}
          onCorrect={onCorrectSegment}
          focusId={sourceFocus?.id ?? focusSegmentId}
          focusKey={sourceFocus?.n}
          onDeleteSegment={(s) => api.del(`/segments/${s.id}`).then(onReload)}
          segments={segments}
          startTs={meeting.start_ts}
          userName={settings?.user_name || 'Yo'}
          live={!!recording}
          onClose={() => setShowTranscript(false)}
        />
      )}

      <RecordingBar
        recording={recording}
        busy={busy}
        levels={levels}
        transcriberStatus={transcriberStatus}
        hasTranscript={segments.length > 0}
        canEnhance={(segments.length > 0 || notes.trim().length > 0) && !running}
        enhanced={!!meeting.enhanced_md}
        transcriptOpen={showTranscript}
        onToggleTranscript={() => setShowTranscript((v) => !v)}
        onStart={onStart}
        onStop={onStop}
        onEnhance={onEnhance}
        onAsk={onAsk}
      />
    </div>
  );
}
