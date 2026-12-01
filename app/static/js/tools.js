/* Tools drawer — every local engine, system load, and safe start/stop controls. */

const TOOLS = { data: null, loading: false, busy: false, timer: null };

const TOOL_STATE_LABELS = {
  ready: 'ready',
  running: 'running',
  stopped: 'stopped',
  'not-installed': 'not installed',
  configured: 'key ready',
  'no-key': 'no key',
};

function emptyStartMessage(counts) {
  const missing = Number(counts.not_installed) || 0;
  const stopped = Number(counts.stopped) || 0;
  if (missing && stopped) {
    return `Nothing to start — ${missing} not installed and ${stopped} stopped without a start command. See the hints below.`;
  }
  if (missing) {
    return `Nothing to start — ${missing} tool${missing === 1 ? '' : 's'} not installed. See the setup hints below.`;
  }
  if (stopped) {
    return 'Nothing to start — the stopped tools have no safe start command.';
  }
  return 'Nothing to start — every tool with a start command is already running.';
}

function toolsDrawerOpen(force) {
  const drawer = $('tools-drawer');
  if (!drawer) return;
  const shouldOpen = force === undefined ? drawer.hidden : force;
  drawer.hidden = !shouldOpen;
  document.body.classList.toggle('tools-open', shouldOpen);
  const button = $('tools-open');
  if (button) button.setAttribute('aria-expanded', shouldOpen ? 'true' : 'false');
  if (!shouldOpen) {
    if (TOOLS.timer) clearInterval(TOOLS.timer);
    TOOLS.timer = null;
    return;
  }
  if (typeof aiConsoleOpen === 'function') aiConsoleOpen(false);
  if (typeof productionOpen === 'function') productionOpen(false);
  if (typeof modelDrawerOpen === 'function') modelDrawerOpen(false);
  loadTools();
  if (!TOOLS.timer) TOOLS.timer = setInterval(loadTools, 15000);
}

function toolMeter(percent, state) {
  return el('div', { class: `tools-meter is-${state}`, 'aria-hidden': 'true' }, [
    el('span', { style: `width:${Math.max(0, Math.min(100, Number(percent) || 0))}%` }),
  ]);
}

function toolStat(label, value, note, percent, state) {
  return el('div', {}, [
    el('span', { class: 'tools-stat-label', text: label }),
    el('strong', { class: 'tools-stat-value', text: value }),
    el('span', { class: 'tools-stat-note', text: note }),
    toolMeter(percent, state),
  ]);
}

function renderToolsStats(system) {
  const container = $('tools-stats');
  if (!container) return;
  if (!system) {
    container.replaceChildren(el('p', { class: 'muted small', text: 'System stats are unavailable.' }));
    return;
  }
  const cpu = system.cpu || {};
  const memory = system.memory || {};
  const process = system.process || {};
  const state = system.state || 'low';
  const memoryLabel = memory.total_bytes
    ? `${formatBytes(memory.used_bytes)} / ${formatBytes(memory.total_bytes)}`
    : '—';
  container.replaceChildren(
    el('div', { class: 'tools-stat-grid' }, [
      toolStat(
        'CPU load',
        `${Number(cpu.percent || 0).toFixed(1)}%`,
        `${cpu.load_1 ?? 0} load · ${cpu.cores ?? '?'} cores`,
        cpu.percent,
        state,
      ),
      toolStat(
        'Memory',
        memoryLabel,
        `${Number(memory.percent || 0).toFixed(1)}% used`,
        memory.percent,
        state,
      ),
      toolStat(
        'This app',
        `${Number(process.cpu_percent || 0).toFixed(1)}%`,
        `${formatBytes(process.memory_bytes)} memory`,
        process.cpu_percent,
        state,
      ),
    ]),
  );
  const load = $('tools-load');
  if (load) {
    const labels = { low: 'Low load', medium: 'Medium load', high: 'High load' };
    load.textContent = labels[state] || '—';
    load.className = `tools-load is-${state}`;
    load.title = `Sampled ${new Date((system.sampled_at || 0) * 1000).toLocaleTimeString()}`;
  }
}

function toolRow(tool) {
  const side = el('div', { class: 'tool-side' }, [
    el('span', {
      class: `tool-state is-${tool.state}`,
      text: TOOL_STATE_LABELS[tool.state] || tool.state,
    }),
  ]);
  if (tool.actions && tool.actions.stop) {
    const stop = el('button', {
      class: 'btn btn-ghost btn-danger',
      type: 'button',
      text: 'Shut down',
      title: `Stop ${tool.name}`,
    });
    stop.addEventListener('click', () => runToolAction(tool, 'stop', stop));
    side.appendChild(stop);
  } else if (tool.actions && tool.actions.start) {
    const start = el('button', {
      class: 'btn btn-ghost',
      type: 'button',
      text: 'Start',
      title: `Start ${tool.name}`,
    });
    start.addEventListener('click', () => runToolAction(tool, 'start', start));
    side.appendChild(start);
  }

  return el('div', { class: 'tool-row' }, [
    el('span', { class: `tool-dot is-${tool.state}`, 'aria-hidden': 'true' }),
    el('div', { class: 'tool-main' }, [
      el('div', { class: 'tool-name' }, [
        el('strong', { text: tool.name }),
        tool.version ? el('span', { class: 'tool-version', text: tool.version }) : null,
      ]),
      el('p', { class: 'tool-detail', text: tool.detail || '' }),
      tool.hint ? el('p', { class: 'tool-hint', text: tool.hint }) : null,
    ]),
    side,
  ]);
}

function renderTools(data) {
  TOOLS.data = data;
  const list = $('tools-list');
  const summary = $('tools-summary');
  const note = $('tools-note');
  const startMissing = $('tools-start-missing');
  if (!list) return;
  renderToolsStats(data.system);
  const tools = data.tools || [];
  const counts = data.counts || {};
  if (summary) summary.textContent = `${counts.ready || 0} of ${counts.total || 0} ready`;
  if (note) {
    note.classList.remove('tools-note-warn');
    if (counts.startable) {
      note.textContent = `${counts.startable} stopped tool${counts.startable === 1 ? '' : 's'} can start.`;
    } else {
      note.textContent = emptyStartMessage(counts);
      if (counts.not_installed || counts.stopped) note.classList.add('tools-note-warn');
    }
  }
  if (startMissing) {
    startMissing.disabled = false;
    startMissing.textContent = 'Start missing';
    startMissing.title = counts.startable
      ? 'Start every stopped tool that has a safe start command'
      : 'Nothing to start — click for details';
  }

  const groups = new Map();
  for (const tool of tools) {
    if (!groups.has(tool.group)) groups.set(tool.group, []);
    groups.get(tool.group).push(tool);
  }
  const sections = [];
  for (const [group, entries] of groups) {
    sections.push(
      el('section', { class: 'tools-group' }, [
        el('h3', { class: 'tools-group-title', text: group }),
        ...entries.map(toolRow),
      ]),
    );
  }
  if (!sections.length) {
    sections.push(el('p', { class: 'muted small', text: 'No local tools were found.' }));
  }
  list.replaceChildren(...sections);
}

async function loadTools(force = false) {
  if (TOOLS.loading || TOOLS.busy) return;
  TOOLS.loading = true;
  try {
    const data = await api(`/api/tools${force ? '?refresh=1' : ''}`);
    renderTools(data);
  } catch (error) {
    const list = $('tools-list');
    if (list) {
      list.replaceChildren(el('p', { class: 'muted small', text: `Could not read tools: ${error.message}` }));
    }
  } finally {
    TOOLS.loading = false;
  }
}

async function runToolAction(tool, action, button) {
  if (action === 'stop' && !window.confirm(`Shut down ${tool.name}?`)) return;
  const original = button.textContent;
  TOOLS.busy = true;
  button.disabled = true;
  button.textContent = action === 'stop' ? 'Shutting down…' : 'Starting…';
  try {
    const data = await api(`/api/tools/${encodeURIComponent(tool.id)}/${action}`, { method: 'POST' });
    renderTools(data);
    toast(
      action === 'stop' ? `${tool.name} shut down.` : `${tool.name} started.`,
      'info',
    );
  } catch (error) {
    toast(`Could not ${action} ${tool.name}: ${error.message}`, 'error');
    button.disabled = false;
    button.textContent = original;
  } finally {
    TOOLS.busy = false;
  }
}

function explainNothingToStart(data = TOOLS.data) {
  const counts = (data && data.counts) || {};
  const message = emptyStartMessage(counts);
  const note = $('tools-note');
  if (note) {
    note.textContent = message;
    note.classList.add('tools-note-warn');
  }
  toast(message, 'info');
}

async function startMissingTools() {
  const button = $('tools-start-missing');
  if (!button) return;
  if (!TOOLS.data) {
    explainNothingToStart();
    return;
  }
  const original = button.textContent;
  TOOLS.busy = true;
  button.disabled = true;
  button.textContent = 'Starting…';
  try {
    const data = await api('/api/tools/start-missing', { method: 'POST' });
    renderTools(data);
    const started = (data.results && data.results.started) || [];
    const errors = (data.results && data.results.errors) || [];
    if (errors.length) {
      toast(
        `Started ${started.length} tool${started.length === 1 ? '' : 's'}; ${errors.length} could not start.`,
        'error',
      );
    } else if (started.length) {
      toast(`Started ${started.map((item) => item.name).join(', ')}.`, 'info');
    } else {
      explainNothingToStart(data);
    }
  } catch (error) {
    toast(`Could not start missing tools: ${error.message}`, 'error');
    button.disabled = false;
    button.textContent = original;
  } finally {
    TOOLS.busy = false;
  }
}

function toolsWire() {
  const open = $('tools-open');
  if (open) open.addEventListener('click', () => toolsDrawerOpen());
  const close = $('tools-close');
  if (close) close.addEventListener('click', () => toolsDrawerOpen(false));
  const refresh = $('tools-refresh');
  if (refresh) refresh.addEventListener('click', () => loadTools(true));
  const startMissing = $('tools-start-missing');
  if (startMissing) startMissing.addEventListener('click', startMissingTools);
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && !$('tools-drawer').hidden) toolsDrawerOpen(false);
  });
}

toolsWire();
