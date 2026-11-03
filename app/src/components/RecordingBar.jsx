import React from 'react';

function Bars({ level }) {
  const h = [0.55, 1, 0.75].map((k) => 3 + Math.round(level * k * 13));
  return (
    <span className="bars">
      {h.map((v, i) => <i key={i} style={{ height: v }} />)}
    </span>
  );
}

/** Granola-style floating pill at the bottom of the note. */
export default function RecordingBar({
  recording, busy, levels, transcriberStatus, hasTranscript, canEnhance, enhanced, transcriptOpen,
  onToggleTranscript, onStart, onStop, onEnhance, onAsk,
}) {
  if (recording) {
    const finishing = recording.state === 'finishing';
    return (
      <div className="pill-wrap">
        <div className="pill recording">
          <button className="pill-main" onClick={onToggleTranscript} title="Ver transcripción">
            <Bars level={levels.me || 0} />
            <Bars level={levels.them || 0} />
            <span>
              {finishing ? 'Terminando transcripción…' : transcriberStatus === 'loading' ? 'Cargando modelo…' : 'Transcribiendo'}
            </span>
            <span className="chev">{transcriptOpen ? '›' : '‹'}</span>
          </button>
          {!finishing && <button className="pill-stop" onClick={onStop} title="Terminar">■</button>}
        </div>
      </div>
    );
  }
  return (
    <div className="pill-wrap">
      <div className="pill">
        {hasTranscript && (
          <button className="pill-sec" onClick={onToggleTranscript}>{transcriptOpen ? 'Ocultar' : 'Transcripción'}</button>
        )}
        {(hasTranscript || enhanced) && <button className="pill-sec" onClick={onAsk}>💬 Preguntar</button>}
        <button className="pill-sec" onClick={onStart} disabled={busy} title={busy ? 'Ya hay otra reunión grabándose' : ''}>
          ● {hasTranscript ? 'Reanudar' : 'Empezar a transcribir'}
        </button>
        {canEnhance && (
          <button className="pill-primary" onClick={onEnhance}>✦ {enhanced ? 'Regenerar notas' : 'Mejorar notas'}</button>
        )}
      </div>
    </div>
  );
}
