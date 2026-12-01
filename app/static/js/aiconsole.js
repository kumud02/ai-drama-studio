/* AI console: inspect the prompt and raw answer of every model call. */
const AI_CONSOLE = { open: false, timer: null, expanded: new Set(), signature: '' };
const AI_CONSOLE_KEY = 'ai-drama-studio:console-open';

function aiConsoleRoot() {
  return document.getElementById('ai-console');
}

function aiConsoleBody() {
  return document.getElementById('ai-console-body');
}

async function aiConsoleFetch() {
  const body = aiConsoleBody();
  if (!body) return;
  // Active calls are global: the queue is shared by every project, so they are
  // listed even on the dashboard with no project open.
  const pending = [api('/api/jobs/active').catch(() => ({ jobs: [] }))];
  if (studio.project) {
    pending.push(api(`/api/projects/${studio.project.id}/story/ai-calls?limit=50`));
    pending.push(
      api(`/api/jobs?project_id=${encodeURIComponent(studio.project.id)}&limit=25`).catch(
        () => ({ jobs: [] }),
      ),
    );
  }
  try {
    const [activeData, callsData, jobsData] = await Promise.all(pending);
    aiConsoleRender(
      (callsData && callsData.calls) || [],
      (jobsData && jobsData.jobs) || [],
      (activeData && activeData.jobs) || [],
    );
  } catch (error) {
    body.dataset.rendered = '0';
    AI_CONSOLE.signature = '';
    body.replaceChildren(
      el('p', { class: 'muted small', text: `Could not load calls: ${error.message}` }),
    );
  }
}

function jobHistoryRow(job) {
  const active = jobIsActive(job);
  const duration = active
    ? 'running'
    : job.duration_ms
      ? formatDuration(job.duration_ms)
      : 'not timed';
  const when = (job.created_at || '').replace('T', ' ').slice(0, 19);
  const queue = Number(job.queue_ms) > 1000 ? `queued ${formatDuration(job.queue_ms)}` : '';
  return el(
    'div',
    {
      class: 'job-history-row',
      title: [job.message, job.error, queue].filter(Boolean).join(' · '),
    },
    [
      el('span', { class: 'job-history-kind', text: jobLabel(job.kind) }),
      el('span', { class: `job-history-status status-${job.status}`, text: job.status }),
      el('span', { class: 'job-history-duration', text: duration }),
      el('span', { class: 'job-history-time', text: when }),
    ],
  );
}

function activeJobRow(job) {
  const paused = job.status === 'paused';
  const elapsed =
    job.status === 'queued'
      ? `waiting ${formatDuration(job.queue_ms || job.elapsed_ms || 0)}`
      : formatDuration(job.elapsed_ms || 0);
  const actions = el('div', { class: 'ai-active-actions' }, [
    el('button', {
      class: 'btn btn-ghost',
      type: 'button',
      text: paused ? 'Resume' : 'Pause',
      title: paused
        ? 'Continue where it stopped'
        : 'Hold at the next step; a call already running finishes first',
      onclick: () => aiConsoleJobAction(job, paused ? 'resume' : 'pause'),
    }),
    el('button', {
      class: 'btn btn-danger',
      type: 'button',
      text: 'Cancel',
      title: 'Ask the engine to stop this call',
      onclick: () => aiConsoleJobAction(job, 'cancel'),
    }),
  ]);
  return el('div', { class: 'ai-active-row' }, [
    el('div', { class: 'ai-active-head' }, [
      el('span', { class: `job-history-status status-${job.status}`, text: job.status }),
      el('span', { class: 'ai-active-meta', text: `${jobLabel(job.kind)} · ${elapsed}` }),
    ]),
    el('div', { class: 'ai-active-title', text: jobTitle(job) }),
    actions,
  ]);
}

async function aiConsoleJobAction(job, action) {
  try {
    const updated = await api(`/api/jobs/${job.id}/${action}`, { method: 'POST' });
    // Keep the bottom drawer in step when it is showing this same call.
    if (typeof JOB !== 'undefined' && JOB.job && JOB.job.id === updated.id) showJob(updated);
    toast(
      action === 'cancel'
        ? 'Cancel requested.'
        : action === 'pause'
          ? 'Call paused — it holds at the next step.'
          : 'Call resumed.',
    );
    await aiConsoleFetch();
  } catch (error) {
    toast(`Could not ${action} this call: ${error.message}`, 'error');
  }
}

function aiConsoleRender(calls, jobs = [], active = []) {
  const body = aiConsoleBody();
  const counter = document.getElementById('ai-console-count');
  if (counter) {
    counter.textContent = `${calls.length} call${calls.length === 1 ? '' : 's'} · ${active.length} active`;
  }
  if (!body) return;
  // The console refreshes every few seconds; repaint only when the list
  // actually changed, so an opened call stays open (and scroll stays put).
  const signature =
    active
      .map((job) => `${job.id}:${job.status}:${Math.floor((job.elapsed_ms || 0) / 1000)}`)
      .join('|') +
    '::' +
    jobs.map((job) => `${job.id}:${job.status}:${job.duration_ms}`).join('|') +
    '::' +
    calls.map((call) => `${call.id}:${call.error ? 'e' : 'ok'}`).join('|');
  if (signature === AI_CONSOLE.signature && body.dataset.rendered === '1') return;
  AI_CONSOLE.signature = signature;
  body.dataset.rendered = '1';
  const nodes = [
    el('div', { class: 'ai-section-title', text: 'Active calls' }),
    active.length
      ? el('div', { class: 'ai-active' }, active.map(activeJobRow))
      : el('p', { class: 'muted small', text: 'No call is queued, running or paused.' }),
  ];
  if (!studio.project) {
    nodes.push(
      el('p', { class: 'muted small', text: 'Open a project to see its AI calls here.' }),
    );
    body.replaceChildren(...nodes);
    return;
  }
  nodes.push(
    el('div', { class: 'ai-section-title', text: 'Recent jobs' }),
    jobs.length
      ? el('div', { class: 'job-history' }, jobs.map(jobHistoryRow))
      : el('p', { class: 'muted small', text: 'No jobs recorded yet.' }),
    el('div', { class: 'ai-section-title', text: 'AI calls' }),
  );
  if (!calls.length) {
    nodes.push(
      el('p', {
        class: 'muted small',
        text: 'No AI calls yet. Generate a story or test a provider and it will appear here.',
      }),
    );
    body.replaceChildren(...nodes);
    return;
  }
  body.replaceChildren(
    ...nodes,
    ...calls.map((call) => {
      const when = (call.created_at || '').replace('T', ' ').slice(0, 19);
      const summary = el('summary', {}, [
        el('span', { class: 'ai-kind', text: call.kind || 'call' }),
        el('span', { text: `${call.provider || '?'} · ${call.model || 'default'}` }),
        call.error
          ? el('span', { class: 'ai-error', text: 'failed' })
          : el('span', { class: 'ai-dur', text: `${(call.duration_ms / 1000).toFixed(1)}s` }),
        el('span', { class: 'ai-time', text: when }),
      ]);
      const details = el(
        'details',
        { class: 'ai-call', open: AI_CONSOLE.expanded.has(call.id) ? '' : null },
        [summary],
      );
      details.addEventListener('toggle', () => {
        if (details.open) AI_CONSOLE.expanded.add(call.id);
        else AI_CONSOLE.expanded.delete(call.id);
      });
      const inner = [el('div', { class: 'ai-call-label', text: 'Request' }), el('pre', { text: call.request || '—' })];
      if (call.error) {
        inner.push(el('div', { class: 'ai-call-label', text: 'Error' }), el('pre', { class: 'ai-error', text: call.error }));
      } else {
        inner.push(el('div', { class: 'ai-call-label', text: 'Response' }), el('pre', { text: call.response || '—' }));
      }
      const copy = el('button', {
        class: 'btn btn-ghost',
        type: 'button',
        text: 'Copy response',
        onclick: async () => {
          try {
            await navigator.clipboard.writeText(call.error || call.response || '');
            toast('Copied the AI response.');
          } catch (error) {
            toast(`Copy failed: ${error.message}`, 'error');
          }
        },
      });
      details.appendChild(
        el('div', { class: 'ai-call-body' }, [...inner, el('div', { class: 'card-actions' }, [copy])]),
      );
      return details;
    }),
  );
}

function aiConsoleOpen(force) {
  const root = aiConsoleRoot();
  if (!root) return;
  const shouldOpen = force === undefined ? root.hidden : force;
  root.hidden = !shouldOpen;
  AI_CONSOLE.open = shouldOpen;
  // Docked on the right: open state shifts the page instead of covering it.
  document.body.classList.toggle('console-open', shouldOpen);
  // Only one right-hand drawer at a time: the two rails share the edge.
  if (shouldOpen && typeof productionOpen === 'function') {
    const drawer = document.getElementById('production-drawer');
    if (drawer && !drawer.hidden) productionOpen(false);
  }
  if (shouldOpen && typeof toolsDrawerOpen === 'function') {
    const tools = document.getElementById('tools-drawer');
    if (tools && !tools.hidden) toolsDrawerOpen(false);
  }
  const rail = document.getElementById('ai-console-rail');
  if (rail) rail.setAttribute('aria-expanded', shouldOpen ? 'true' : 'false');
  try {
    localStorage.setItem(AI_CONSOLE_KEY, shouldOpen ? '1' : '0');
  } catch (error) {
    /* private mode: the choice just does not persist */
  }
  if (shouldOpen) {
    aiConsoleFetch();
    if (!AI_CONSOLE.timer) AI_CONSOLE.timer = setInterval(aiConsoleFetch, 4000);
  } else if (AI_CONSOLE.timer) {
    clearInterval(AI_CONSOLE.timer);
    AI_CONSOLE.timer = null;
  }
}

function aiConsoleWire() {
  const close = document.getElementById('ai-console-close');
  if (close) close.addEventListener('click', () => aiConsoleOpen(false));
  const refresh = document.getElementById('ai-console-refresh');
  if (refresh) refresh.addEventListener('click', aiConsoleFetch);
  const rail = document.getElementById('ai-console-rail');
  if (rail) rail.addEventListener('click', () => aiConsoleOpen(true));
  const clear = document.getElementById('ai-console-clear');
  if (clear) {
    clear.addEventListener('click', async () => {
      if (!studio.project) return;
      if (!window.confirm('Delete the stored AI calls for this project?')) return;
      try {
        await api(`/api/projects/${studio.project.id}/story/ai-calls`, { method: 'DELETE' });
        aiConsoleFetch();
      } catch (error) {
        toast(`Could not clear calls: ${error.message}`, 'error');
      }
    });
  }
}

function aiConsoleOnProjectChange() {
  if (AI_CONSOLE.open) aiConsoleFetch();
}

window.addEventListener('DOMContentLoaded', () => {
  aiConsoleWire();
  try {
    if (localStorage.getItem(AI_CONSOLE_KEY) === '1') aiConsoleOpen(true);
  } catch (error) {
    /* private mode: start closed */
  }
});
