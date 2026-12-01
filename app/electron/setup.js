// First-run screen: name, notes folder and startup are prefilled, so "Instalar y empezar" is the only click needed.
const $ = (id) => document.getElementById(id);
let running = false;

// Download size: Python + packages (~3 GB with CUDA, ~1 GB without) + voice models + the chosen models,
// leaving out whatever this computer already has (Ollama models, Whisper models, Python).
let catalog = null;
let gpu = false;
let have = { ollama_models: [], whisper: {} };
const hasModel = (id) => have.ollama_models.includes(id) || !!have.whisper[id];
const gb = (n) => `${Math.round(n * 10) / 10} GB`;
const MODEL_KEYS = ['llm_model', 'fast_llm_model', 'whisper_model', 'final_model'];
const NO_FINAL = '';

function chosen() {
  const m = Object.fromEntries(MODEL_KEYS.map((k) => [k, $(k).value]));
  m.final_pass = m.final_model !== NO_FINAL;
  if (!m.final_pass) delete m.final_model;
  return m;
}

function updateTotal() {
  if (!catalog) return;
  const m = chosen();
  const size = (list, id) => (hasModel(id) ? 0 : list.find((x) => x.id === id)?.size_gb || 0);
  const llms = new Set([m.llm_model, m.fast_llm_model]);
  let total = (have.python ? 0 : (gpu ? 3 : 1)) + catalog.voices.size_gb + (hasModel(catalog.embed.id) ? 0 : catalog.embed.size_gb);
  llms.forEach((id) => { total += size([...catalog.llm, ...catalog.fast_llm], id); });
  new Set([m.whisper_model, m.final_model].filter(Boolean)).forEach((id) => { total += size(catalog.whisper, id); });
  $('total').textContent = gb(total);
}

function fill(id, items, value, extra) {
  const sel = $(id);
  sel.innerHTML = '';
  for (const it of items) {
    const o = document.createElement('option');
    o.value = it.id;
    o.textContent = `${it.label} · ${it.note} · ${hasModel(it.id) ? 'ya descargado' : gb(it.size_gb)}`;
    sel.appendChild(o);
  }
  if (extra) sel.appendChild(Object.assign(document.createElement('option'), { value: NO_FINAL, textContent: extra }));
  sel.value = value;
  sel.addEventListener('change', updateTotal);
}

// Until the computer has been checked (GPU, Ollama, models) the button waits: an early click would send
// empty model choices.
if (new URLSearchParams(location.search).get('mode') !== 'update') {
  $('go').disabled = true;
  $('go').textContent = 'Comprobando tu equipo…';
}

window.setup.defaults().then((d) => {
  if (!d) return;
  $('name').value = d.name || '';
  $('vault').value = d.vault_path || '';
  $('startup').checked = d.startup !== false;
  catalog = d.catalog;
  gpu = d.vram_gb >= 4;
  have = d.have || have;
  const found = have.ollama
    ? ` Ollama ya está instalado${have.ollama_models.length ? ': los modelos que ya tienes no se vuelven a descargar' : ''}.`
    : '';
  $('hw').textContent = (d.mac
    ? `Mac con ${d.ram_gb} GB de memoria: ya están elegidos los modelos recomendados para tu equipo.`
    : gpu
      ? `Tarjeta NVIDIA con ${d.vram_gb} GB: ya están elegidos los modelos recomendados para tu equipo.`
      : 'No hay tarjeta NVIDIA: se usará el procesador, con modelos ligeros.') + found;
  fill('llm_model', catalog.llm, d.models.llm_model);
  fill('fast_llm_model', catalog.fast_llm, d.models.fast_llm_model);
  fill('whisper_model', catalog.whisper, d.models.whisper_model);
  fill('final_model', catalog.whisper, d.models.final_model, 'No hacer una segunda transcripción');
  updateTotal();
  if (!running) { $('go').disabled = false; $('go').textContent = 'Instalar y empezar'; }
});

$('pick').addEventListener('click', async () => {
  const dir = await window.setup.pickFolder($('vault').value);
  if (dir) $('vault').value = dir;
});

window.setup.onPhase((n) => {
  document.querySelectorAll('.phases li').forEach((li, i) => {
    li.classList.toggle('done', i < n);
    li.classList.toggle('on', i === n);
  });
});

window.setup.onStep(({ label, pct }) => {
  $('status').textContent = label;
  const bar = $('bar');
  bar.classList.toggle('indeterminate', pct == null);
  bar.querySelector('i').style.width = pct == null ? '' : `${pct}%`;
});

// After an app update that needs new Python packages: no questions, just progress.
const params = new URLSearchParams(location.search);
if (params.get('mode') === 'update') {
  document.querySelector('h1').textContent = `Actualizando Bitakora ${params.get('version') || ''}`;
  document.querySelector('.lead').textContent = 'Instalando los componentes de la nueva versión. Solo tarda un momento.';
  $('form').hidden = true;
  $('progress').hidden = false;
  document.querySelector('.phases').hidden = true;
  $('note').textContent = '';
  $('go').hidden = true;
  const runUpdate = async () => {
    $('error').hidden = true;
    $('go').hidden = true;
    const res = await window.setup.update();
    if (res.ok) return;
    $('error').hidden = false;
    $('error').textContent = `${res.error}\n\nRegistro completo: ${res.log}`;
    $('go').hidden = false;
    $('go').textContent = 'Reintentar';
    $('skip').hidden = false;
  };
  $('go').onclick = runUpdate;
  // Without internet (e.g. at login before the Wi-Fi connects) the app still opens with what is installed.
  $('skip').onclick = () => window.setup.skipUpdate();
  runUpdate();
}

$('go').addEventListener('click', async () => {
  if (params.get('mode') === 'update') return;
  if (running) return;
  running = true;
  $('form').hidden = true;
  $('progress').hidden = false;
  $('error').hidden = true;
  $('go').disabled = true;
  $('go').textContent = 'Instalando…';
  $('note').textContent = 'Puedes dejar esta ventana abierta y seguir con lo tuyo. Bitakora se abrirá al terminar.';
  const res = await window.setup.start({
    name: $('name').value.trim(), vault_path: $('vault').value.trim(), startup: $('startup').checked, models: chosen(),
  });
  if (res.ok) return; // the main window replaces this one
  running = false;
  $('error').hidden = false;
  $('error').textContent = `${res.error}\n\nRegistro completo: ${res.log}`;
  $('go').disabled = false;
  $('go').textContent = 'Reintentar';
  $('note').textContent = 'Lo ya descargado no se vuelve a descargar.';
});
