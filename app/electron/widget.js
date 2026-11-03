// Floating start/stop button. The main process sends the state; clicks go back to it.
const pill = document.getElementById('pill');
const act = document.getElementById('act');
const PLAY = '<svg width="14" height="14" viewBox="0 0 14 14"><path d="M3.5 1.8v10.4a.8.8 0 0 0 1.2.7l8.4-5.2a.8.8 0 0 0 0-1.4L4.7 1.1a.8.8 0 0 0-1.2.7z" fill="#fff"/></svg>';
const STOP = '<svg width="12" height="12" viewBox="0 0 12 12"><rect width="12" height="12" rx="2.5" fill="var(--red)"/></svg>';
let state = {};
// Stopping needs a second click within 3 s: the button is always on top and a stray click ended a meeting.
let confirmUntil = 0;
let confirmTimer = null;

const clock = (s) => {
  const m = Math.floor(s / 60);
  return m >= 60 ? `${Math.floor(m / 60)}:${String(m % 60).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
    : `${m}:${String(s % 60).padStart(2, '0')}`;
};

function render() {
  const { call, recording, since, pending } = state;
  const where = call ? (call.event?.title || call.title || call.app) : '';
  pill.classList.toggle('rec', !!recording);
  if (recording) {
    const confirming = Date.now() < confirmUntil && !pending;
    act.innerHTML = STOP;
    act.className = confirming ? 'stop confirm' : 'stop';
    const secs = since ? Math.max(0, Math.floor(Date.now() / 1000 - since)) : 0;
    act.title = pending === 'stop' ? 'Parando…' : confirming ? 'Pulsa otra vez para parar'
      : `Parar la transcripción (${clock(secs)})`;
  } else {
    act.innerHTML = PLAY;
    act.className = '';
    act.title = pending === 'start' ? 'Empezando…' : `Transcribir${where ? ` · ${where}` : ''}`;
  }
  pill.title = recording ? `Bitakora · transcribiendo${where ? ` · ${where}` : ''}` : 'Bitakora';
  act.disabled = !!pending;
}

window.widget.onState((s) => { state = s; render(); });
act.addEventListener('click', () => {
  if (!state.recording) { window.widget.act('start'); return; }
  if (Date.now() < confirmUntil) {
    confirmUntil = 0;
    window.widget.act('stop');
    return;
  }
  confirmUntil = Date.now() + 3000;
  clearTimeout(confirmTimer);
  confirmTimer = setTimeout(render, 3100);
  render();
});
setInterval(() => { if (state.recording) render(); }, 1000);
