import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, desktop, obsidianUrl } from '../api.js';

/* The vault as a graph, like Obsidian's graph view: every note is a dot, every [[link]] a line. A small
   force simulation (no library): notes repel each other, links pull them together, everything drifts to the
   centre. Drag the background to move, the wheel to zoom, a dot to rearrange; a click opens the note. */

const COLORS = {
  Reuniones: '#5b8def', Personas: '#e0913b', Temas: '#4caf7a', Diario: '#a77bd6',
  'Reuniones recurrentes': '#e05d5d', 'Notas del día': '#38b2ac', Transcripciones: '#9a9a9a',
};
const OTHER = '#8c8c8c';
const color = (g) => COLORS[g] || OTHER;
const LABEL = { '': 'Raíz del vault' };

function useThemeColors() {
  const read = () => {
    const cs = getComputedStyle(document.documentElement);
    const v = (n, d) => cs.getPropertyValue(n).trim() || d;
    return { ink: v('--ink', '#222'), muted: v('--muted', '#777'), line: v('--line-2', '#ccc'), bg: v('--bg', '#fff') };
  };
  const [c, setC] = useState(read);
  useEffect(() => {
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const on = () => setC(read());
    mq.addEventListener('change', on);
    return () => mq.removeEventListener('change', on);
  }, []);
  return c;
}

export default function GraphView({ meetings, onOpenMeeting }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [transcripts, setTranscripts] = useState(false);
  const [hidden, setHidden] = useState(() => new Set());
  const [orphans, setOrphans] = useState(true);
  const [query, setQuery] = useState('');
  const [hover, setHover] = useState(null);
  const [counts, setCounts] = useState({ nodes: 0, edges: 0 });
  const theme = useThemeColors();

  const canvasRef = useRef();
  const wrapRef = useRef();
  const sim = useRef({ nodes: [], edges: [], byId: new Map(), alpha: 1 });
  const view = useRef({ x: 0, y: 0, k: 1 });
  const drag = useRef(null);
  const hoverRef = useRef(null);
  const frame = useRef(0);
  const drawRef = useRef(() => {});
  const fitRef = useRef(() => {});

  const load = useCallback(() => {
    setError(null);
    api.get(`/vault/graph${transcripts ? '?transcripts=true' : ''}`).then(setData).catch((e) => setError(e.message));
  }, [transcripts]);
  useEffect(() => { load(); }, [load]);

  const groups = useMemo(() => {
    const out = new Map();
    for (const n of data?.nodes || []) out.set(n.group, (out.get(n.group) || 0) + 1);
    return [...out.entries()].sort((a, b) => b[1] - a[1]);
  }, [data]);

  // (Re)build the simulation when the data or the filters change; positions survive a filter change.
  useEffect(() => {
    if (!data) return;
    const old = sim.current.byId;
    const keep = data.nodes.filter((n) => !hidden.has(n.group));
    const ids = new Set(keep.map((n) => n.id));
    const edges = data.edges.filter(([a, b]) => ids.has(a) && ids.has(b));
    const deg = new Map();
    for (const [a, b] of edges) { deg.set(a, (deg.get(a) || 0) + 1); deg.set(b, (deg.get(b) || 0) + 1); }
    const nodes = keep.filter((n) => orphans || deg.get(n.id)).map((n, i) => {
      const prev = old.get(n.id);
      const angle = i * 2.399963; // golden angle: a spread-out start instead of a pile
      const r0 = 12 * Math.sqrt(i + 1);
      return {
        ...n, deg: deg.get(n.id) || 0, r: 3 + Math.sqrt(deg.get(n.id) || 0) * 1.7,
        x: prev?.x ?? Math.cos(angle) * r0, y: prev?.y ?? Math.sin(angle) * r0, vx: 0, vy: 0,
      };
    });
    const byId = new Map(nodes.map((n) => [n.id, n]));
    const links = edges.filter(([a, b]) => byId.has(a) && byId.has(b)).map(([a, b]) => [byId.get(a), byId.get(b)]);
    const neighbours = new Map(nodes.map((n) => [n.id, new Set()]));
    for (const [a, b] of links) { neighbours.get(a.id).add(b.id); neighbours.get(b.id).add(a.id); }
    sim.current = { nodes, edges: links, byId, neighbours, alpha: old.size ? 0.5 : 1 };
    setCounts({ nodes: nodes.length, edges: links.length });
  }, [data, hidden, orphans]);

  const matches = useMemo(() => {
    const q = query.trim().toLowerCase();
    return q ? new Set((data?.nodes || []).filter((n) => n.name.toLowerCase().includes(q)).map((n) => n.id)) : null;
  }, [query, data]);

  // Physics + drawing loop.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return undefined;
    const ctx = canvas.getContext('2d');
    let running = true;

    const step = () => {
      const s = sim.current;
      const { nodes, edges } = s;
      if (s.alpha < 0.004 && !drag.current?.node) return;
      const a = s.alpha;
      for (let i = 0; i < nodes.length; i++) {
        const p = nodes[i];
        for (let j = i + 1; j < nodes.length; j++) {
          const q = nodes[j];
          let dx = p.x - q.x;
          let dy = p.y - q.y;
          let d2 = dx * dx + dy * dy;
          if (d2 > 160000) continue; // far apart: no push (keeps big vaults fast)
          if (d2 < 1) { dx = Math.random() - 0.5; dy = Math.random() - 0.5; d2 = 1; }
          const f = (140 * a) / d2;
          p.vx += dx * f; p.vy += dy * f; q.vx -= dx * f; q.vy -= dy * f;
        }
      }
      for (const [p, q] of edges) {
        const dx = q.x - p.x;
        const dy = q.y - p.y;
        const d = Math.sqrt(dx * dx + dy * dy) || 1;
        const f = ((d - 38) / d) * 0.09 * a;
        p.vx += dx * f; p.vy += dy * f; q.vx -= dx * f; q.vy -= dy * f;
      }
      for (const n of nodes) {
        if (drag.current?.node === n) { n.vx = n.vy = 0; continue; }
        n.vx -= n.x * 0.01 * a; n.vy -= n.y * 0.01 * a;
        n.vx *= 0.55; n.vy *= 0.55;
        n.x += Math.max(-30, Math.min(30, n.vx)); n.y += Math.max(-30, Math.min(30, n.vy));
      }
      s.alpha *= 0.985;
      if (!s.fitted && s.alpha < 0.08) { s.fitted = true; fit(); } // frame the graph once it has settled
    };

    const draw = () => {
      const dpr = window.devicePixelRatio || 1;
      const w = canvas.clientWidth;
      const h = canvas.clientHeight;
      if (canvas.width !== w * dpr || canvas.height !== h * dpr) { canvas.width = w * dpr; canvas.height = h * dpr; }
      const { x, y, k } = view.current;
      const { nodes, edges, neighbours } = sim.current;
      const hov = hoverRef.current;
      const near = hov ? neighbours.get(hov.id) : null;
      const lit = (n) => (!hov && !matches) || n === hov || near?.has(n.id) || (!hov && matches?.has(n.id));
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      ctx.translate(w / 2 + x, h / 2 + y);
      ctx.scale(k, k);
      ctx.lineWidth = 1 / k;
      for (const [p, q] of edges) {
        const on = hov ? (p === hov || q === hov) : (!matches || (matches.has(p.id) && matches.has(q.id)));
        ctx.strokeStyle = on && (hov || matches) ? color(hov ? hov.group : p.group) : theme.line;
        ctx.globalAlpha = on ? (hov || matches ? 0.9 : 0.55) : 0.12;
        ctx.beginPath(); ctx.moveTo(p.x, p.y); ctx.lineTo(q.x, q.y); ctx.stroke();
      }
      for (const n of nodes) {
        ctx.globalAlpha = lit(n) ? 1 : 0.18;
        ctx.fillStyle = color(n.group);
        ctx.beginPath(); ctx.arc(n.x, n.y, n === hov ? n.r + 2 : n.r, 0, Math.PI * 2); ctx.fill();
      }
      // Names: the hovered note and its links, search hits, and the busiest notes once zoomed in a little.
      ctx.font = `${12 / k}px Segoe UI, system-ui, sans-serif`;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'top';
      for (const n of nodes) {
        const show = n === hov || near?.has(n.id) || matches?.has(n.id) || (!hov && (k > 1.8 || (k > 1.1 && n.deg >= 8)));
        if (!show) continue;
        ctx.globalAlpha = lit(n) ? 1 : 0.25;
        ctx.fillStyle = n === hov ? theme.ink : theme.muted;
        const label = n.name.length > 42 ? `${n.name.slice(0, 40)}…` : n.name;
        ctx.fillText(label, n.x, n.y + n.r + 2 / k);
      }
      ctx.globalAlpha = 1;
    };
    drawRef.current = draw;

    function fit() {
      const { nodes } = sim.current;
      if (!nodes.length) return;
      let x0 = Infinity; let y0 = Infinity; let x1 = -Infinity; let y1 = -Infinity;
      for (const n of nodes) { x0 = Math.min(x0, n.x); y0 = Math.min(y0, n.y); x1 = Math.max(x1, n.x); y1 = Math.max(y1, n.y); }
      const w = canvas.clientWidth; const h = canvas.clientHeight;
      const k = Math.max(0.15, Math.min(2, (w - 60) / (x1 - x0 + 1), (h - 60) / (y1 - y0 + 1)));
      view.current = { k, x: -((x0 + x1) / 2) * k, y: -((y0 + y1) / 2) * k };
    }
    fitRef.current = fit;

    const loop = () => {
      if (!running) return;
      step();
      if (sim.current.alpha > 0.1) step(); // settle faster at the start
      draw();
      frame.current = requestAnimationFrame(loop);
    };
    loop();
    return () => { running = false; cancelAnimationFrame(frame.current); };
  }, [theme, matches]);

  // Screen → graph coordinates, and the note under the pointer.
  const toGraph = (e) => {
    const rect = canvasRef.current.getBoundingClientRect();
    const { x, y, k } = view.current;
    return [(e.clientX - rect.left - rect.width / 2 - x) / k, (e.clientY - rect.top - rect.height / 2 - y) / k];
  };
  const nodeAt = (e) => {
    const [gx, gy] = toGraph(e);
    let best = null;
    let bestD = Infinity;
    for (const n of sim.current.nodes) {
      const d = (n.x - gx) ** 2 + (n.y - gy) ** 2;
      const hit = (n.r + 4 / view.current.k) ** 2;
      if (d < hit && d < bestD) { best = n; bestD = d; }
    }
    return best;
  };

  const open = (n) => {
    const own = n.meeting_id && meetings.find((m) => m.id === n.meeting_id);
    if (own) onOpenMeeting(own.id);
    else desktop.openExternal(obsidianUrl(n.path));
  };

  const onDown = (e) => {
    const n = nodeAt(e);
    drag.current = { node: n, sx: e.clientX, sy: e.clientY, vx: view.current.x, vy: view.current.y, moved: false };
    if (n) sim.current.alpha = Math.max(sim.current.alpha, 0.3);
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const onMove = (e) => {
    const d = drag.current;
    if (d) {
      if (Math.abs(e.clientX - d.sx) + Math.abs(e.clientY - d.sy) > 3) d.moved = true;
      if (d.node) {
        const [gx, gy] = toGraph(e);
        d.node.x = gx; d.node.y = gy;
        sim.current.alpha = Math.max(sim.current.alpha, 0.2);
      } else {
        view.current.x = d.vx + e.clientX - d.sx;
        view.current.y = d.vy + e.clientY - d.sy;
      }
      return;
    }
    const n = nodeAt(e);
    if (n !== hoverRef.current) { hoverRef.current = n; setHover(n); }
  };
  const onUp = (e) => {
    const d = drag.current;
    drag.current = null;
    if (d && !d.moved && d.node) open(d.node);
    e.currentTarget.releasePointerCapture?.(e.pointerId);
  };
  const onWheel = (e) => {
    const rect = canvasRef.current.getBoundingClientRect();
    const v = view.current;
    const k = Math.min(6, Math.max(0.15, v.k * Math.exp(-e.deltaY * 0.0015)));
    // Zoom around the pointer.
    const px = e.clientX - rect.left - rect.width / 2;
    const py = e.clientY - rect.top - rect.height / 2;
    v.x = px - ((px - v.x) * k) / v.k;
    v.y = py - ((py - v.y) * k) / v.k;
    v.k = k;
  };
  useEffect(() => {
    const c = canvasRef.current;
    if (!c) return undefined;
    const h = (e) => { e.preventDefault(); onWheel(e); };
    c.addEventListener('wheel', h, { passive: false });
    return () => c.removeEventListener('wheel', h);
  }, []);

  const recenter = () => fitRef.current();
  const toggle = (g) => setHidden((h) => { const n = new Set(h); if (n.has(g)) n.delete(g); else n.add(g); return n; });

  return (
    <div className="graph-page" ref={wrapRef}>
      <div className="graph-bar">
        <h1>Grafo</h1>
        <input className="graph-search" placeholder="Buscar una nota…" value={query} onChange={(e) => setQuery(e.target.value)} />
        <button className="btn ghost" onClick={recenter} title="Encuadrar todo el grafo">Encuadrar</button>
        <button className="btn ghost" onClick={load} title="Volver a leer el vault">↻</button>
      </div>
      <div className="graph-body">
        <canvas ref={canvasRef} className={`graph-canvas${hover ? ' pointing' : ''}`}
          onPointerDown={onDown} onPointerMove={onMove} onPointerUp={onUp}
          onPointerLeave={() => { hoverRef.current = null; setHover(null); }} />
        {!data && !error && <div className="graph-empty"><div className="spinner" /></div>}
        {error && <div className="graph-empty error-line">⚠ {error}</div>}
        {data && !data.nodes.length && <div className="graph-empty">El vault aún no tiene notas.</div>}
        <aside className="graph-legend">
          {groups.map(([g, count]) => (
            <label key={g || 'root'} className="graph-group">
              <input type="checkbox" checked={!hidden.has(g)} onChange={() => toggle(g)} />
              <span className="graph-dot" style={{ background: color(g) }} />
              {LABEL[g] ?? g} <span className="muted">{count}</span>
            </label>
          ))}
          <hr />
          <label className="graph-group">
            <input type="checkbox" checked={transcripts} onChange={(e) => setTranscripts(e.target.checked)} /> Transcripciones
          </label>
          <label className="graph-group">
            <input type="checkbox" checked={orphans} onChange={(e) => setOrphans(e.target.checked)} /> Notas sin enlaces
          </label>
          <div className="muted graph-count">{counts.nodes} notas · {counts.edges} enlaces</div>
        </aside>
        {hover && (
          <div className="graph-tip">
            <strong>{hover.name}</strong>
            <span className="muted">{LABEL[hover.group] ?? hover.group} · {hover.deg} enlace{hover.deg === 1 ? '' : 's'}</span>
            <span className="muted">Clic para abrir{hover.meeting_id ? '' : ' en Obsidian'}</span>
          </div>
        )}
      </div>
    </div>
  );
}
