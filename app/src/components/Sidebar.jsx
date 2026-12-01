import React from 'react';
import Icon from './Icon.jsx';
import logo from '../../assets/icon.svg';

const NAV = [
  { view: 'home', label: 'Inicio', icon: 'home' },
  { view: 'today', label: 'Hoy', icon: 'check' },
  { view: 'meetings', label: 'Reuniones', icon: 'doc' },
  { view: 'chat', label: 'Chat', icon: 'chat' },
  { view: 'daily', label: 'Diario', icon: 'book' },
  { view: 'graph', label: 'Grafo', icon: 'graph' },
];

/** Granola-style sidebar: a few destinations; the notes list lives on the Home page. */
export default function Sidebar({ online, view, onNavigate, onSearch, onSettings, recording, onOpenRecording, vaultName }) {
  return (
    <aside className="sidebar">
      <div className="sidebar-top">
        <div className="brand">
          <img className="brand-logo" src={logo} alt="" />
          Bitakora
          <span className={`dot ${online ? 'on' : ''}`} title={online ? 'Motor local activo' : 'Iniciando motor local…'} />
        </div>
        <button className="icon" title="Buscar notas" onClick={onSearch}><Icon name="search" /></button>
      </div>

      <nav className="side-nav">
        {NAV.map((n) => (
          <button key={n.view} className={`nav-item ${view === n.view ? 'active' : ''}`} onClick={() => onNavigate(n.view)}>
            <Icon name={n.icon} /> {n.label}
          </button>
        ))}
      </nav>

      {recording && (
        <button className="nav-item recording-item" onClick={onOpenRecording} title="Volver a la reunión que se está grabando">
          <span className="rec-dot" /> <span className="side-title">{recording.title}</span>
        </button>
      )}

      <div className="side-spacer" />
      <div className="side-footer">
        <button className="nav-item" onClick={onSettings}><Icon name="settings" /> Ajustes</button>
        {vaultName && <div className="workspace" title="Vault de Obsidian">◆ {vaultName}</div>}
      </div>
    </aside>
  );
}
