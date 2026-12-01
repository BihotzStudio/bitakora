import React, { useEffect, useState } from 'react';
import { api, connectEvents } from '../api.js';

function upkeepLabel(u) {
  if (u.error) return `⚠ ${u.error}`;
  if (u.running) return 'Ordenando…';
  if (!u.last_run) return 'Aún no se ha ordenado';
  const r = u.report || {};
  const when = new Date(u.last_run * 1000).toLocaleString('es-ES', { day: 'numeric', month: 'numeric', hour: '2-digit', minute: '2-digit' });
  const parts = [r.moved ? `${r.moved} movidas` : null, r.merged?.length ? `${r.merged.length} duplicados unidos` : null,
    r.removed?.length ? `${r.removed.length} vacías quitadas` : null].filter(Boolean);
  return `Última vez: ${when}${parts.length ? ` · ${parts.join(' · ')}` : ' · todo en orden'}`;
}

function Field({ label, hint, children }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {hint && <span className="field-hint">{hint}</span>}
    </label>
  );
}

/** A model from the catalog, marked as downloaded or not; a model typed by hand stays selectable. */
function ModelSelect({ value, onChange, items, kind, status }) {
  const installed = (id) => (kind === 'ollama' ? status?.ollama?.includes(id) : status?.whisper?.[id]);
  const recommended = status?.recommended && Object.values(status.recommended);
  const list = [...(items || [])];
  if (value && !list.some((m) => m.id === value)) list.push({ id: value, label: value, note: 'personalizado' });
  return (
    <select value={value} onChange={onChange}>
      {list.map((m) => (
        <option key={m.id} value={m.id}>
          {m.label} · {m.note}{m.size_gb ? ` · ${m.size_gb} GB` : ''}
          {installed(m.id) ? ' · descargado' : ' · se descargará'}{recommended?.includes(m.id) ? ' ★' : ''}
        </option>
      ))}
    </select>
  );
}

const slug = (s) => (s || 'plantilla').toLowerCase().normalize('NFD').replace(/[^a-z0-9]+/g, '_').slice(0, 20);

/** Editable list of {name, prompt}-like items (custom templates, chat recipes). */
function ListEditor({ label, hint, items, fields, onChange, addLabel }) {
  const update = (i, k, v) => onChange(items.map((x, j) => (j === i ? { ...x, [k]: v } : x)));
  return (
    <div className="field">
      <span className="field-label">{label}</span>
      {items.map((it, i) => (
        <div key={it.id || i} className="list-item">
          {fields.map((f) => (f.area ? (
            <textarea key={f.key} rows={2} value={it[f.key] || ''} placeholder={f.placeholder} onChange={(e) => update(i, f.key, e.target.value)} />
          ) : (
            <input key={f.key} value={it[f.key] || ''} placeholder={f.placeholder} onChange={(e) => update(i, f.key, e.target.value)} />
          )))}
          <button className="icon" title="Quitar" onClick={() => onChange(items.filter((_, j) => j !== i))}>✕</button>
        </div>
      ))}
      <button className="btn ghost" onClick={() => onChange([...items, {}])}>{addLabel}</button>
      {hint && <span className="field-hint">{hint}</span>}
    </div>
  );
}

const lines = (v) => (Array.isArray(v) ? v : String(v || '').split('\n')).map((x) => x.trim()).filter(Boolean);

export default function Settings({ onClose, onSaved }) {
  const [s, setS] = useState(null);
  const [devices, setDevices] = useState({ mics: [], loopbacks: [] });
  const [cal, setCal] = useState(null);
  const [models, setModels] = useState(null);
  const [catalog, setCatalog] = useState(null); // GET /models: catalog, what is downloaded, recommended
  const [reindex, setReindex] = useState(null);
  const [upkeep, setUpkeep] = useState(null); // vault clean-up: {running, last_run, report} or {error}
  const [accuracy, setAccuracy] = useState(null);
  const [correctionsText, setCorrectionsText] = useState('');
  const [templates, setTemplates] = useState(null);
  const [calBusy, setCalBusy] = useState(false);
  const [section, setSection] = useState(null); // null = the main menu

  useEffect(() => {
    api.get('/settings').then((x) => {
      setS(x);
      setCorrectionsText(Object.entries(x.corrections || {}).map(([w, r]) => `${w} → ${r}`).join('\n'));
    });
    api.get('/transcription/accuracy').then(setAccuracy).catch(() => {});
    api.get('/templates').then((t) => setTemplates(t.templates.filter((x) => !x.custom))).catch(() => {});
    api.get('/devices').then(setDevices).catch(() => {});
    api.get('/calendar/status').then(setCal);
    api.get('/health').then((h) => setModels(h.ollama));
    api.get('/models').then(setCatalog).catch(() => {});
    api.get('/vault/maintenance').then(setUpkeep).catch(() => {});
    return connectEvents((type, data) => {
      if (type === 'reindex') setReindex(data);
      if (type === 'vault_maintenance') {
        if (data.state === 'running') setUpkeep((u) => ({ ...(u || {}), running: true }));
        else if (data.state === 'error') setUpkeep({ error: data.message });
        else api.get('/vault/maintenance').then(setUpkeep).catch(() => {});
      }
      if (type === 'calendar') { setCalBusy(false); api.get('/calendar/status').then(setCal); }
    }, () => {});
  }, []);

  if (!s) return null;
  const set = (k) => (e) => {
    const v = e.target.type === 'checkbox' ? e.target.checked : e.target.value;
    setS({ ...s, [k]: v });
  };
  // Devices are stored by name: Windows renumbers them when something is plugged in or out.
  const setDevice = (k) => (e) => setS({ ...s, [k]: e.target.value === '' ? null : e.target.value });
  const deviceName = (list, v) => (typeof v === 'number' ? list.find((d) => d.index === v)?.name ?? '' : v ?? '');

  const save = async () => {
    const saved = await api.put('/settings', {
      ...s,
      llm_ctx: Number(s.llm_ctx),
      recall_threshold: Number(s.recall_threshold),
      recall_interval_s: Number(s.recall_interval_s),
      keep_audio_days: Number(s.keep_audio_days),
      extra_index_paths: lines(s.extra_index_paths),
      ignored_topics: lines(s.ignored_topics),
      ignored_people: lines(s.ignored_people),
      glossary: lines(s.glossary),
      custom_templates: (s.custom_templates || []).filter((t) => t.name?.trim() && t.prompt?.trim()),
      recipes: (s.recipes || []).filter((r) => r.name?.trim() && r.prompt?.trim()),
      corrections: Object.fromEntries(lines(correctionsText)
        .map((l) => l.split(/\s*(?:→|->)\s*/))
        .filter((p) => p.length === 2 && p[0] && p[1])
        .map(([wrong, right]) => [wrong.toLowerCase(), right])),
    });
    onSaved(saved);
    onClose();
  };


  const recallLabel = s.recall_enabled ? 'Avisos de temas ya tratados activados' : 'Sin avisos de temas ya tratados';
  // The main screen: one entry per section with what is set now, so most things are seen without opening them.
  const SECTIONS = [
    { id: 'general', icon: '⚙', title: 'General', summary: `${s.user_name || 'Sin nombre'} · ${s.auto_enhance ? 'notas al terminar' : 'notas a mano'}` },
    { id: 'calendar', icon: '📅', title: 'Calendario', summary: cal?.account ? `Outlook: ${cal.account}${s.ics_url ? ' · ICS' : ''}` : s.ics_url ? 'Calendario ICS' : 'Sin conectar' },
    { id: 'calls', icon: '📞', title: 'Llamadas y Teams', summary: `${!s.auto_detect ? 'Sin detección' : s.auto_start ? 'Transcribe sola al detectar' : 'Detección automática'} ·${s.auto_stop ? 'para al colgar' : 'parada manual'}` },
    { id: 'audio', icon: '🎙', title: 'Audio y transcripción', summary: `${s.mic_device || 'Micrófono predeterminado'} · Whisper ${s.whisper_model}` },
    { id: 'notes', icon: '📝', title: 'Notas', summary: `Plantilla: ${[...(templates || []), ...(s.custom_templates || [])].find((t) => t.id === s.default_template)?.name || s.default_template}` },
    { id: 'models', icon: '✦', title: 'Modelos de IA', summary: `${s.llm_model} · ${s.fast_llm_model}` },
    { id: 'knowledge', icon: '📚', title: 'Obsidian y conocimiento', summary: `${(s.vault_path || '').split(/[\\/]/).filter(Boolean).pop() || 'Sin vault'} · ${recallLabel}` },
    { id: 'chat', icon: '💬', title: 'Chat', summary: (s.recipes || []).length === 1 ? '1 receta' : `${(s.recipes || []).length} recetas` },
  ];
  const current = SECTIONS.find((x) => x.id === section);

  return (
    <div className="modal-back" onClick={onClose}>
      <div className="modal settings" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          {current ? (
            <button className="settings-back" onClick={() => setSection(null)} title="Volver a Ajustes">‹ <h2>{current.title}</h2></button>
          ) : <h2>Ajustes</h2>}
          <button className="icon" onClick={onClose}>✕</button>
        </div>
        <div className="modal-body">
          {!current && (
            <nav className="settings-menu">
              {SECTIONS.map((x) => (
                <button key={x.id} className="settings-item" onClick={() => setSection(x.id)}>
                  <span className="settings-icon">{x.icon}</span>
                  <span className="settings-text"><b>{x.title}</b><small>{x.summary}</small></span>
                  <span className="settings-chev">›</span>
                </button>
              ))}
            </nav>
          )}

          {section === 'general' && (
            <>
              <Field label="Tu nombre (como aparece en la transcripción)">
                <input value={s.user_name} onChange={set('user_name')} />
              </Field>
              <label className="check"><input type="checkbox" checked={s.auto_enhance} onChange={set('auto_enhance')} /> Escribir las notas al terminar</label>
              <label className="check"><input type="checkbox" checked={s.auto_update !== false} onChange={set('auto_update')} /> Descargar las nuevas versiones automáticamente (se instalan al cerrar la app)</label>
            </>
          )}

          {section === 'calendar' && (
            <>
              <span className="field-label">Outlook / Microsoft 365</span>
              <div className="row">
                {cal?.account ? (
                  <>
                    <span className="muted">Conectado como {cal.account}</span>
                    <button className="btn" onClick={() => api.post('/calendar/logout').then(setCal)}>Desconectar</button>
                  </>
                ) : (
                  <>
                    <button className="btn primary" disabled={!(cal?.can_sign_in || s.ms_client_id)}
                      onClick={async () => { await api.put('/settings', { ms_client_id: s.ms_client_id, ms_tenant: s.ms_tenant }); setCalBusy(true); api.post('/calendar/login'); }}>
                      {calBusy ? 'Inicia sesión en el navegador…' : 'Conectar Outlook'}
                    </button>
                    {cal?.provider === 'ics' && <span className="muted">Usando la URL ICS</span>}
                  </>
                )}
              </div>
              <p className="field-hint">
                {cal?.can_sign_in || s.ms_client_id
                  ? 'Se abre el navegador para iniciar sesión con tu cuenta de Microsoft (trabajo, escuela o personal). Bitakora solo pide leer tu calendario, y los datos no salen de tu ordenador. Si tu empresa no lo permite, un administrador debe aprobarlo una vez, o usa la dirección ICS de abajo.'
                  : 'Esta versión no trae la conexión con Microsoft: usa la dirección ICS de abajo.'}
              </p>
              <Field label="Google Calendar (o cualquier calendario ICS)"
                hint="Google Calendar → Configuración → tu calendario → Integrar el calendario → «Dirección secreta en formato iCal». Cópiala aquí: no hay que iniciar sesión y los enlaces de Meet se leen igual. En Outlook web: Configuración → Calendario → Calendarios compartidos → Publicar un calendario → enlace ICS. Trátala como una contraseña: quien la tenga ve tu calendario.">
                <input value={s.ics_url} onChange={set('ics_url')} placeholder="https://calendar.google.com/calendar/ical/…/private-…/basic.ics" />
              </Field>
              <details className="advanced" open={!cal?.can_sign_in && !s.ms_client_id}>
                <summary>Opciones avanzadas</summary>
                <Field label="Client ID propio (Microsoft Entra)" hint="Solo si tu organización prefiere su propio registro de app: cliente público, redirect http://localhost, permiso delegado Calendars.Read.">
                  <input value={s.ms_client_id} onChange={set('ms_client_id')} placeholder="Vacío = la app de Bitakora" />
                </Field>
                {s.ms_client_id && (
                  <Field label="Tenant">
                    <input value={s.ms_tenant} onChange={set('ms_tenant')} />
                  </Field>
                )}
              </details>
            </>
          )}

          {section === 'calls' && (
            <>
              <label className="check"><input type="checkbox" checked={s.auto_detect} onChange={set('auto_detect')} /> Detectar reuniones automáticamente (Teams, Meet…)</label>
              <label className="check"><input type="checkbox" checked={!!s.auto_start && s.auto_detect} disabled={!s.auto_detect} onChange={set('auto_start')} /> Empezar a transcribir sola al detectar una reunión de Teams, Zoom o Meet (sin preguntar)</label>
              <label className="check"><input type="checkbox" checked={s.floating_button !== false} onChange={set('floating_button')} /> Botón flotante para empezar o parar durante una llamada</label>
              <label className="check"><input type="checkbox" checked={s.auto_stop} onChange={set('auto_stop')} /> Terminar al colgar (en Teams) o cuando nadie hable (otras reuniones)</label>
              <Field label="Minutos de silencio para dar por terminada una reunión que no es de Teams">
                <input type="number" min="1" value={Math.round((s.auto_stop_silence_s || 180) / 60)}
                  onChange={(e) => setS({ ...s, auto_stop_silence_s: Math.max(1, Number(e.target.value)) * 60 })} />
              </Field>
              <label className="check"><input type="checkbox" checked={s.stop_on_sleep} onChange={set('stop_on_sleep')} /> Dejar de transcribir si el ordenador se suspende</label>
              <h3>Teams</h3>
              <label className="check"><input type="checkbox" checked={s.live_speaker_names} onChange={set('live_speaker_names')} /> Poner nombre a las voces con quien Teams muestra hablando</label>
              <label className="check"><input type="checkbox" checked={s.consent_message} onChange={set('consent_message')} /> Avisar en el chat de la reunión de que estoy transcribiendo</label>
              {s.consent_message && (
                <Field label="Mensaje de aviso">
                  <textarea rows={2} value={s.consent_text} onChange={set('consent_text')} />
                </Field>
              )}
            </>
          )}

          {section === 'audio' && (
            <>
              <Field label="Micrófono">
                <select value={deviceName(devices.mics, s.mic_device)} onChange={setDevice('mic_device')}>
                  <option value="">Predeterminado del sistema</option>
                  {devices.mics.map((d) => <option key={d.index} value={d.name}>{d.name}</option>)}
                </select>
              </Field>
              <Field label="Audio del sistema (lo que dicen los demás)">
                <select value={deviceName(devices.loopbacks, s.loopback_device)} onChange={setDevice('loopback_device')}>
                  <option value="">Predeterminado del sistema</option>
                  {devices.loopbacks.map((d) => <option key={d.index} value={d.name}>{d.name}</option>)}
                </select>
              </Field>
              <div className="grid2">
                <Field label="Idioma principal"><select value={s.language} onChange={set('language')}>
                  <option value="es">Español</option><option value="en">Inglés</option><option value="ca">Catalán</option>
                  <option value="eu">Euskera</option><option value="auto">Automático</option>
                </select></Field>
                <Field label="Transcripción en directo">
                  <ModelSelect value={s.whisper_model} onChange={set('whisper_model')} items={catalog?.catalog.whisper} kind="whisper" status={catalog} />
                </Field>
              </div>
              <label className="check"><input type="checkbox" checked={s.final_pass} onChange={set('final_pass')} /> Al terminar, volver a transcribir todo el audio con más precisión</label>
              <div className="grid2">
                {s.final_pass && (
                  <Field label="Transcripción final">
                    <ModelSelect value={s.final_model} onChange={set('final_model')} items={catalog?.catalog.whisper} kind="whisper" status={catalog} />
                  </Field>
                )}
                <Field label="Guardar el audio (días)" hint="0 = no borrarlo nunca">
                  <input type="number" min="0" value={s.keep_audio_days} onChange={set('keep_audio_days')} />
                </Field>
              </div>
              <h3>Vocabulario</h3>
              <Field label="Glosario: términos y nombres (uno por línea)"
                hint="Pistas para Whisper: tecnologías, productos, proyectos, nombres de compañeros. Pon solo términos reales: un término mal escrito hace que el error se repita.">
                <textarea rows={5} value={Array.isArray(s.glossary) ? s.glossary.join('\n') : s.glossary} onChange={set('glossary')} />
              </Field>
              <Field label="Correcciones aprendidas (mal oído → correcto)"
                hint="Se aprenden al corregir una frase de la transcripción (doble clic) y se aplican solas a las próximas reuniones. Puedes editarlas o borrarlas.">
                <textarea rows={4} value={correctionsText} onChange={(e) => setCorrectionsText(e.target.value)}
                  placeholder="merceamos → mergeamos" />
              </Field>
              {accuracy?.samples > 0 && (
                <p className="field-hint">
                  Medido en {accuracy.samples} frases que has corregido ({accuracy.words} palabras):
                  {' '}{Math.round((1 - accuracy.wer) * 1000) / 10}% de palabras acertadas antes de tu corrección.
                </p>
              )}
            </>
          )}

          {section === 'notes' && (
            <>
              <Field label="Sobre ti" hint="Tu puesto, tus proyectos y qué te interesa de las reuniones. Orienta las notas, los resúmenes previos, los correos y el chat.">
                <textarea rows={3} value={s.profile} onChange={set('profile')}
                  placeholder="Tech lead de frontend. Llevo los proyectos de… Me interesa sobre todo…" />
              </Field>
              <Field label="Plantilla por defecto" hint="Cada reunión puede usar otra desde su página.">
                <select value={s.default_template} onChange={set('default_template')}>
                  {[...(templates || []), ...(s.custom_templates || []).filter((t) => t.name && t.prompt)]
                    .map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                </select>
              </Field>
              <ListEditor
                label="Mis plantillas"
                hint="Cómo organizar las notas: secciones y qué poner en cada una. Las reglas generales (términos, nombres, próximos pasos, discreción) se aplican siempre."
                items={s.custom_templates || []}
                fields={[{ key: 'name', placeholder: 'Nombre (p. ej. Retro)' }, { key: 'prompt', placeholder: '- Secciones `###`: «Qué fue bien», «Qué mejorar», «Acciones».', area: true }]}
                onChange={(v) => setS({ ...s, custom_templates: v.map((t) => ({ ...t, id: t.id || `custom_${slug(t.name)}_${Math.random().toString(36).slice(2, 6)}` })) })}
                addLabel="+ Añadir plantilla"
              />
              <label className="check"><input type="checkbox" checked={s.note_sources} onChange={set('note_sources')} /> Enlazar cada punto de las notas al momento de la transcripción del que sale</label>
              <label className="check"><input type="checkbox" checked={s.followup_email} onChange={set('followup_email')} /> Redactar un correo de seguimiento al terminar</label>
              <label className="check"><input type="checkbox" checked={s.briefs} onChange={set('briefs')} /> Resumen antes de cada reunión con lo que se habló la última vez</label>
            </>
          )}

          {section === 'models' && (
            <>
              <Field label="Notas y chat">
                <ModelSelect value={s.llm_model} onChange={set('llm_model')} items={catalog?.catalog.llm} kind="ollama" status={catalog} />
              </Field>
              <Field label="Avisos y resúmenes">
                <ModelSelect value={s.fast_llm_model} onChange={set('fast_llm_model')} items={catalog?.catalog.fast_llm} kind="ollama" status={catalog} />
              </Field>
              <div className="grid2">
                <Field label="Búsqueda (embeddings)"><input value={s.embed_model} onChange={set('embed_model')} /></Field>
                <Field label="Contexto (tokens)"><input type="number" value={s.llm_ctx} onChange={set('llm_ctx')} /></Field>
              </div>
              <p className="field-hint">
                Al guardar, el modelo elegido se descarga solo si no lo tienes (verás el progreso abajo a la derecha); mientras tanto,
                lo que lo necesite espera. {catalog?.recommended?.mac
                  ? `Tu Mac tiene ${catalog.recommended.ram_gb} GB de memoria, que comparte con los modelos.`
                  : catalog?.recommended?.vram_gb > 0 ? `Tu tarjeta NVIDIA tiene ${catalog.recommended.vram_gb} GB.` : 'Sin tarjeta NVIDIA: mejor los modelos ligeros.'}
              </p>
              {models === null && <p className="error-line">No se puede conectar con Ollama. ¿Está abierto?</p>}
            </>
          )}

          {section === 'knowledge' && (
            <>
              <Field label="Vault donde escribir" hint="Se crea si no existe. En Obsidian: «Abrir carpeta como vault».">
                <input value={s.vault_path} onChange={set('vault_path')} />
              </Field>
              <Field label="Otras carpetas a consultar (una por línea)" hint="Se indexan en solo lectura para avisarte de temas ya tratados.">
                <textarea rows={3} value={Array.isArray(s.extra_index_paths) ? s.extra_index_paths.join('\n') : s.extra_index_paths}
                  onChange={set('extra_index_paths')} />
              </Field>
              <div className="row">
                <button className="btn" onClick={() => { setReindex({ done: 0, total: 0 }); api.post('/knowledge/reindex'); }}>Reindexar conocimiento</button>
                {reindex && <span className="muted">{reindex.state === 'done' ? `${reindex.files} notas indexadas` : reindex.state === 'error' ? reindex.message : `Indexando ${reindex.done}/${reindex.total || '…'}`}</span>}
              </div>
              <h3>Orden del vault</h3>
              <label className="check"><input type="checkbox" checked={s.vault_maintenance !== false} onChange={set('vault_maintenance')} /> Ordenar Obsidian cada día</label>
              <p className="field-hint">
                Archiva reuniones y transcripciones en año/mes/día y el diario en año/mes, une personas y temas
                duplicados (los nombres unidos quedan como alias) y actualiza las páginas de reuniones recurrentes.
                Una vez por semana la IA local agrupa también temas que son lo mismo con otro nombre.
                Lo que se quita va a la papelera de Obsidian (.trash). Para unir dos notas a mano, añade el nombre de una a
                los «aliases» de la otra en Obsidian.
              </p>
              <div className="grid2">
                <Field label="Temas que no quieres en el vault (uno por línea)" hint="Nunca tendrán nota y se quitan de las reuniones.">
                  <textarea rows={3} value={Array.isArray(s.ignored_topics) ? s.ignored_topics.join('\n') : s.ignored_topics || ''}
                    onChange={set('ignored_topics')} />
                </Field>
                <Field label="Nombres que no son personas (uno por línea)" hint="Salas, equipos o palabras mal oídas.">
                  <textarea rows={3} value={Array.isArray(s.ignored_people) ? s.ignored_people.join('\n') : s.ignored_people || ''}
                    onChange={set('ignored_people')} />
                </Field>
              </div>
              <div className="row">
                <button className="btn" disabled={upkeep?.running} onClick={() => {
                  setUpkeep({ ...(upkeep || {}), running: true });
                  api.post('/vault/maintenance', { llm: true }).catch((e) => setUpkeep({ error: e.message }));
                }}>Ordenar ahora</button>
                {upkeep && <span className="muted">{upkeepLabel(upkeep)}</span>}
              </div>
              <h3>Avisos en directo</h3>
              <label className="check"><input type="checkbox" checked={s.recall_enabled} onChange={set('recall_enabled')} /> Avisarme si se habla de algo ya tratado</label>
              <label className="check"><input type="checkbox" checked={s.suggestions_enabled !== false} onChange={set('suggestions_enabled')} /> Sugerirme algo cuando la reunión se atasque en una duda o un debate (pocas veces: solo si importa y no se resuelve sola)</label>
              <div className="grid2">
                <Field label="Cada cuántos segundos comprobar"><input type="number" value={s.recall_interval_s} onChange={set('recall_interval_s')} /></Field>
                <Field label="Umbral de similitud (0-1)"><input type="number" step="0.02" value={s.recall_threshold} onChange={set('recall_threshold')} /></Field>
              </div>
            </>
          )}

          {section === 'chat' && (
            <ListEditor
              label="Recetas"
              hint="Preguntas guardadas. Escribe «/» en el chat para usarlas."
              items={s.recipes || []}
              fields={[{ key: 'name', placeholder: 'Nombre' }, { key: 'prompt', placeholder: 'Pregunta o instrucción', area: true }]}
              onChange={(v) => setS({ ...s, recipes: v })}
              addLabel="+ Añadir receta"
            />
          )}
        </div>
        <div className="modal-foot">
          <button className="btn" onClick={onClose}>Cancelar</button>
          <button className="btn primary" onClick={save}>Guardar</button>
        </div>
      </div>
    </div>
  );
}
