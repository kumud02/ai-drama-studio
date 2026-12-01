/* Models & Performance — hardware-aware setup, compatibility and benchmarks. */

const MODELS = {
  open: false,
  loading: false,
  data: null,
  recommendation: null,
  benchmarks: [],
  task: 'video_clip',
  filter: 'all',
};

const MODEL_FILTERS = [
  ['all', 'All models'],
  ['installed', 'Installed'],
  ['compatible', 'Compatible'],
  ['video', 'Video'],
  ['image', 'Images'],
  ['audio', 'Audio'],
  ['text', 'Text'],
  ['updates', 'Updates'],
];

function modelStatusKind(status) {
  if (status === 'installed') return 'ok';
  if (status === 'setup_required' || status === 'download_required') return 'warn';
  if (['not_integrated', 'incompatible_ram', 'insufficient_storage', 'unsupported'].includes(status)) {
    return 'bad';
  }
  return 'muted';
}

function modelSize(bytes) {
  const value = Number(bytes) || 0;
  if (!value) return 'not reported';
  return formatBytes(value);
}

function modelDrawerOpen(force) {
  const drawer = $('models-drawer');
  if (!drawer) return;
  const shouldOpen = force === undefined ? drawer.hidden : force;
  drawer.hidden = !shouldOpen;
  MODELS.open = shouldOpen;
  document.body.classList.toggle('models-open', shouldOpen);
  const button = $('models-open');
  if (button) button.setAttribute('aria-expanded', shouldOpen ? 'true' : 'false');
  if (!shouldOpen) return;
  if (typeof toolsDrawerOpen === 'function') toolsDrawerOpen(false);
  if (typeof aiConsoleOpen === 'function') aiConsoleOpen(false);
  if (typeof productionOpen === 'function') productionOpen(false);
  loadModels();
}

function hardwareCard(hardware, summary) {
  const storage = hardware.storage || {};
  const metal = hardware.metal || {};
  const rows = [
    ['Mac', `${hardware.chip} · ${hardware.architecture}`],
    ['RAM', `${hardware.ram_gb} GB`],
    ['Available storage', `${formatBytes(storage.free_bytes || 0)} of ${formatBytes(storage.total_bytes || 0)}`],
    ['macOS', hardware.system_version || 'unknown'],
    [
      'Metal',
      metal.available === true ? metal.detail || 'available' : metal.available === false ? 'not available' : 'unknown',
    ],
    ['Profile', `${hardware.profile.name} · ${hardware.profile.note}`],
  ];
  return el('section', { class: 'panel model-panel' }, [
    el('div', { class: 'panel-head' }, [el('h3', { text: 'This Mac' })]),
    el(
      'div',
      { class: 'model-hw-grid' },
      rows.map(([label, value]) =>
        el('div', { class: 'model-hw-item' }, [
          el('span', { class: 'muted small', text: label }),
          el('strong', { text: value }),
        ]),
      ),
    ),
    el('p', {
      class: 'muted small',
      text: `AI models use ${formatBytes(summary.model_storage_bytes || 0)} on disk · ${summary.installed} installed · ${summary.compatible} compatible.`,
    }),
  ]);
}

const MODEL_TASK_FIELDS = {
  scene_image: { category: 'image', provider: 'image_provider', model: 'image_model' },
  character_reference: { category: 'image', provider: 'image_provider', model: 'image_model' },
  video_clip: { category: 'video', provider: 'video_provider', model: '' },
  voice_over: { category: 'audio', provider: 'voice_provider', model: '' },
};

async function useRecommendedInProject(model) {
  const rule = MODEL_TASK_FIELDS[MODELS.task];
  const projectId = globalThis.studio && globalThis.studio.project
    ? globalThis.studio.project.id
    : '';
  if (!rule) {
    toast('Choose a scene or clip task above to save a generation default.');
    return;
  }
  if (model.category !== rule.category) {
    toast(`This is an ${model.category} model; choose its task above first.`);
    return;
  }
  if (!projectId) {
    toast('Open a project first, then save this model as its default.');
    return;
  }
  const defaults = { [rule.provider]: model.provider };
  if (rule.model) defaults[rule.model] = model.runtime_model || '';
  try {
    const saved = await api(`/api/projects/${projectId}/generation-settings`, {
      method: 'PUT',
      body: JSON.stringify({ defaults }),
    });
    if (saved) {
      globalThis.studio.generationSettings = {
        defaults: saved.defaults || {},
        scenes: saved.scenes || {},
      };
      if (typeof globalThis.refreshBatchButtons === 'function') {
        globalThis.refreshBatchButtons();
      }
    }
    toast(`Project defaults now use “${model.name}”. Per-scene overrides are unchanged.`);
  } catch (error) {
    toast(`Could not save the project default: ${error.message}`, 'error');
  }
}

function recommendationActions(model) {
  if (!model) return [];
  if (model.status === 'installed') {
    return [
      el('button', {
        class: 'btn btn-primary',
        type: 'button',
        text: 'Use in project',
        title: 'Save this engine as the project default for the selected task',
        onclick: () => useRecommendedInProject(model),
      }),
    ];
  }
  if (model.status === 'setup_required') {
    return [
      el('button', {
        class: 'btn',
        type: 'button',
        text: 'Show setup steps',
        onclick: () => toast((model.setup || []).join(' → ') || 'Set it up in its own app first.'),
      }),
    ];
  }
  return [
    el('button', {
      class: 'btn',
      type: 'button',
      text: model.status === 'download_required' ? 'Install' : 'Not available',
      disabled: 'disabled',
      title: model.reasons && model.reasons[0] ? model.reasons[0] : 'This app cannot install this model automatically.',
    }),
  ];
}

function recommendationCard(recommendation) {
  const model = recommendation.model;
  if (!model) {
    return el('section', { class: 'panel model-panel' }, [
      el('div', { class: 'panel-head' }, [el('h3', { text: `Recommended for ${recommendation.label}` })]),
      el('p', { class: 'model-empty', text: recommendation.reason }),
      el('p', {
        class: 'muted small',
        text: 'Unsupported here means no verified integration exists; nothing is downloaded or faked.',
      }),
    ]);
  }
  const estimate = model.estimate_text || 'Unknown (no local benchmark yet)';
  return el('section', { class: 'panel model-panel model-recommend' }, [
    el('div', { class: 'panel-head' }, [
      el('h3', { text: 'Recommended for your Mac' }),
      pill(model.status_label, modelStatusKind(model.status)),
    ]),
    el('strong', { class: 'model-title', text: `${model.tier} · ${model.name}` }),
    el('p', { class: 'muted small', text: recommendation.reason }),
    el('div', { class: 'model-facts' }, [
      el('span', { text: `Download size: ${model.download_bytes ? modelSize(model.download_bytes) : model.installed ? `${modelSize(model.installed_bytes)} installed` : 'no app-managed download'}` }),
      el('span', { text: `Estimated time: ${estimate}` }),
      el('span', { text: `Quality: ${model.quality}` }),
      el('span', { text: `Dependencies: ${(model.dependencies || []).join(', ') || 'none reported'}` }),
    ]),
    el('div', { class: 'model-actions' }, recommendationActions(model)),
    (recommendation.presets || []).length
      ? el('div', { class: 'model-presets' }, [
          el('span', { class: 'muted small', text: 'Video presets' }),
          ...recommendation.presets.map((preset) =>
            el('span', {
              class: `model-preset ${preset.available ? '' : 'is-off'}`,
              title: preset.detail,
              text: `${preset.label}: ${preset.width}×${preset.height} · ${preset.frames} frames${preset.available ? '' : ' (unavailable here)'}`,
            }),
          ),
        ])
      : null,
  ]);
}

function modelCard(model) {
  const advanced = [
    ['Provider', model.provider],
    ['Runtime', model.runtime || 'unknown'],
    ['Version', model.version || 'unknown'],
    ['Memory', model.min_ram_gb ? `needs ${model.min_ram_gb} GB · recommends ${model.recommended_ram_gb} GB` : 'no extra RAM requirement'],
    ['Resolution', model.max_resolution || 'not specified'],
    ['Capabilities', (model.capabilities || []).join(', ') || 'none declared'],
    ['Source', model.source || 'no supported download source'],
    ['Notes', model.notes || '—'],
  ];
  const sizeLine = model.installed
    ? `Installed: ${modelSize(model.installed_bytes)}`
    : model.download_bytes
      ? `Download: ${modelSize(model.download_bytes)}${model.size_is_estimate ? ' (reference size)' : ''}`
      : 'Size: not reported';
  return el('article', { class: 'model-card' }, [
    el('div', { class: 'model-card-head' }, [
      el('strong', { text: model.name }),
      pill(model.status_label, modelStatusKind(model.status)),
    ]),
    el('span', { class: 'muted small', text: `${model.category} · ${model.tier} · ${sizeLine}` }),
    el('span', { class: 'muted small', text: `Estimated time: ${model.estimate_text}` }),
    (model.reasons || []).length
      ? el('p', { class: 'model-reasons', text: model.reasons.join(' ') })
      : null,
    el('details', { class: 'model-advanced' }, [
      el('summary', { text: 'Advanced details' }),
      ...advanced.map(([label, value]) =>
        el('div', { class: 'model-adv-row' }, [
          el('span', { class: 'muted small', text: label }),
          el('span', { text: String(value) }),
        ]),
      ),
    ]),
    el('div', { class: 'model-actions' }, recommendationActions(model)),
  ]);
}

function modelMatches(model) {
  const filter = MODELS.filter;
  if (filter === 'all') return true;
  if (filter === 'installed') return model.status === 'installed';
  if (filter === 'compatible') return model.compatible;
  if (filter === 'updates') return model.status === 'update_available';
  return model.category === filter;
}

function filterBar() {
  return el(
    'div',
    { class: 'model-filters', role: 'group', 'aria-label': 'Filter models' },
    MODEL_FILTERS.map(([id, label]) =>
      el('button', {
        class: `btn btn-ghost model-filter ${MODELS.filter === id ? 'is-active' : ''}`,
        type: 'button',
        text: label,
        onclick: () => {
          MODELS.filter = id;
          renderModels();
        },
      }),
    ),
  );
}

function benchmarkRows() {
  if (!MODELS.benchmarks.length) {
    return el('p', {
      class: 'muted small',
      text: 'No local benchmarks yet. Estimates stay Unknown until a generation completes.',
    });
  }
  return el('div', { class: 'model-table' }, [
    el('div', { class: 'model-table-row model-table-head' }, [
      el('span', { text: 'Model' }),
      el('span', { text: 'Task' }),
      el('span', { text: 'Settings' }),
      el('span', { text: 'Time' }),
    ]),
    ...MODELS.benchmarks.slice(0, 12).map((row) =>
      el('div', { class: 'model-table-row' }, [
        el('span', { text: row.variant || row.model_id }),
        el('span', { text: row.kind }),
        el('span', { text: `${row.width || '?'}×${row.height || '?'}${row.frames ? ` · ${row.frames}f` : ''}` }),
        el('span', { text: `${(row.duration_ms / 1000).toFixed(1)}s` }),
      ]),
    ),
  ]);
}

function taskSelector() {
  const tasks = (MODELS.data && MODELS.data.tasks) || [];
  const select = el('select', {
    id: 'models-task',
    'aria-label': 'Task to recommend a model for',
    onchange: async (event) => {
      MODELS.task = event.target.value;
      await loadRecommendation();
      renderModels();
    },
  });
  for (const task of tasks) {
    select.appendChild(el('option', { value: task.id, text: task.label, selected: task.id === MODELS.task ? 'selected' : null }));
  }
  return el('label', { class: 'model-task' }, [el('span', { class: 'muted small', text: 'What are you generating?' }), select]);
}

function renderModels() {
  const body = $('models-body');
  if (!body || !MODELS.data) return;
  const compatible = MODELS.data.models.filter((model) => modelMatches(model) && model.compatible);
  const incompatible = MODELS.data.models.filter((model) => modelMatches(model) && !model.compatible);
  body.replaceChildren(
    hardwareCard(MODELS.data.hardware, MODELS.data.summary),
    taskSelector(),
    recommendationCard(MODELS.recommendation || { label: 'your Mac', model: null, reason: 'Loading…' }),
    el('section', { class: 'model-panel' }, [
      el('div', { class: 'panel-head' }, [
        el('h3', { text: 'Model catalogue' }),
        el('span', { class: 'muted small', text: `${compatible.length} usable` }),
      ]),
      filterBar(),
      el('div', { class: 'model-list' }, compatible.map(modelCard)),
      incompatible.length
        ? el('details', { class: 'model-unavailable' }, [
            el('summary', { text: `Show ${incompatible.length} unavailable option${incompatible.length === 1 ? '' : 's'}` }),
            ...incompatible.map(modelCard),
          ])
        : null,
    ]),
    el('section', { class: 'model-panel' }, [
      el('div', { class: 'panel-head' }, [
        el('h3', { text: 'Benchmark history' }),
        el('span', { class: 'muted small', text: 'Measured locally, never uploaded' }),
      ]),
      benchmarkRows(),
    ]),
  );
}

async function loadRecommendation() {
  try {
    MODELS.recommendation = await api(`/api/models/recommended?task=${encodeURIComponent(MODELS.task)}`);
  } catch (error) {
    MODELS.recommendation = { label: 'your Mac', model: null, reason: error.message };
  }
}

async function loadModels() {
  if (MODELS.loading) return;
  MODELS.loading = true;
  const load = $('models-load');
  if (load) load.textContent = 'Reading hardware…';
  try {
    const [data, benchmarks] = await Promise.all([
      api('/api/models/registry'),
      api('/api/models/benchmarks?limit=25'),
    ]);
    MODELS.data = data;
    MODELS.benchmarks = benchmarks.benchmarks || [];
    await loadRecommendation();
    renderModels();
    if (load) load.textContent = 'Local only';
  } catch (error) {
    if (load) load.textContent = 'Unavailable';
    const body = $('models-body');
    if (body) body.replaceChildren(el('p', { class: 'model-empty', text: `Could not read models: ${error.message}` }));
  } finally {
    MODELS.loading = false;
  }
}

function wireModels() {
  const open = $('models-open');
  const close = $('models-close');
  const refresh = $('models-refresh');
  if (open) open.addEventListener('click', () => modelDrawerOpen());
  if (close) close.addEventListener('click', () => modelDrawerOpen(false));
  if (refresh) refresh.addEventListener('click', () => loadModels());
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && MODELS.open) modelDrawerOpen(false);
  });
}

wireModels();
