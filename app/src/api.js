export const BASE = 'http://127.0.0.1:8765';

// The local API only answers the Bitakora app: the desktop shell hands the per-launch token to the page.
// (In a plain browser during development, set localStorage.bitakoraToken to the contents of api_token.)
export const TOKEN = window.desktop?.apiToken || (import.meta.env.DEV ? localStorage.getItem('bitakoraToken') || '' : '');
export const authHeaders = (h = {}) => ({ ...h, 'X-Bitakora-Token': TOKEN });
/** For URLs the browser fetches by itself (audio), where no header can be set. */
export const authUrl = (path) => `${BASE}${path}${path.includes('?') ? '&' : '?'}token=${encodeURIComponent(TOKEN)}`;

async function req(method, path, body) {
  const res = await fetch(BASE + path, {
    method,
    headers: authHeaders(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch { /* not json */ }
    throw new Error(msg);
  }
  return res.json();
}

export const api = {
  get: (p) => req('GET', p),
  post: (p, b = {}) => req('POST', p, b),
  put: (p, b) => req('PUT', p, b),
  patch: (p, b) => req('PATCH', p, b),
  del: (p) => req('DELETE', p),
};

/** Reconnecting WebSocket to the backend; returns a disposer. */
export function connectEvents(onEvent, onStatus) {
  let ws;
  let closed = false;
  let retry;
  const open = () => {
    ws = new WebSocket(`${BASE.replace('http', 'ws')}/ws?token=${encodeURIComponent(TOKEN)}`);
    ws.onopen = () => onStatus(true);
    ws.onmessage = (e) => {
      const { type, data } = JSON.parse(e.data);
      onEvent(type, data);
    };
    ws.onclose = () => {
      onStatus(false);
      if (!closed) retry = setTimeout(open, 1500);
    };
  };
  open();
  return () => { closed = true; clearTimeout(retry); ws?.close(); };
}

export const desktop = window.desktop || {
  focus: async () => window.focus(),
  openExternal: async (u) => window.open(u, '_blank'),
};

export function obsidianUrl(path) {
  return `obsidian://open?path=${encodeURIComponent(path)}`;
}
