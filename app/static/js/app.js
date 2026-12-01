/* AI Drama Studio — dashboard logic (vanilla JS, no build step). */

const STAGE_LABELS = {
  DRAFT: 'Draft',
  STORY_READY: 'Story ready',
  CHARACTERS_READY: 'Characters ready',
  SCENES_READY: 'Scenes ready',
  IMAGES_READY: 'Images ready',
  VIDEO_CLIPS_READY: 'Clips ready',
  AUDIO_READY: 'Audio ready',
  RENDERING: 'Rendering',
  COMPLETED: 'Completed',
};

const LANGUAGE_LABELS = { ne: 'Nepali', en: 'English', hi: 'Hindi' };

const state = { projects: [], showArchived: false };

const $ = (id) => document.getElementById(id);

function el(tag, props = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key === 'dataset') Object.assign(node.dataset, value);
    else if (key.startsWith('on') && typeof value === 'function') {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (value !== null && value !== undefined) {
      node.setAttribute(key, value);
    }
  }
  for (const child of [].concat(children)) {
    if (child === null || child === undefined) continue;
    node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
  }
  return node;
}

function toast(message, kind = 'info') {
  const node = el('div', { class: `toast ${kind === 'error' ? 'error' : ''}`, text: message });
  $('toasts').appendChild(node);
  setTimeout(() => node.remove(), 5000);
}

function formatDetail(detail) {
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail.map((item) => item.msg || JSON.stringify(item)).join('; ');
  }
  return 'Request failed';
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (response.status === 204) return null;
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(formatDetail(data && data.detail ? data.detail : `HTTP ${response.status}`));
  }
  return data;
}

function pill(text, kind, title) {
  return el('span', { class: `pill pill-${kind}`, title: title || '', text });
}

async function loadStatus() {
  const container = $('status-pills');
  try {
    const health = await api('/api/health');
    const ollama = health.providers.ollama;
    const ffmpeg = health.providers.ffmpeg;
    container.replaceChildren(
      pill(
        `Ollama ${ollama.available ? '● online' : '● offline'}`,
        ollama.available ? 'ok' : 'bad',
        ollama.available
          ? `${ollama.version || ''} · ${ollama.models.length} model(s) at ${ollama.base_url}`
          : ollama.detail,
      ),
      pill(
        `FFmpeg ${ffmpeg.available ? '● ready' : '● missing'}`,
        ffmpeg.available ? 'ok' : 'bad',
        ffmpeg.available ? ffmpeg.version : ffmpeg.detail,
      ),
      pill(`Database ${health.database === 'ok' ? '● ok' : '● missing'}`,
        health.database === 'ok' ? 'ok' : 'bad'),
    );
    $('data-dir').textContent = `Data folder: ${health.data_dir}`;
    $('app-version').textContent = `v${health.version}`;
  } catch (error) {
    container.replaceChildren(pill('● Status unavailable', 'bad', error.message));
  }
}

function projectCard(project) {
  const meta = `${project.aspect_ratio} · ${project.target_duration_sec}s · ${LANGUAGE_LABELS[project.language] || project.language}`;
  const updated = new Date(project.updated_at).toLocaleString();

  const badge = el('span', {
    class: `badge stage-${project.stage}`,
    text: STAGE_LABELS[project.stage] || project.stage,
  });

  const actions = el('div', { class: 'card-actions' }, [
    el('button', { class: 'btn btn-primary', type: 'button', text: 'Open', onclick: () => openProject(project) }),
    el('button', { class: 'btn', type: 'button', text: 'Rename', onclick: () => renameProject(project) }),
    el('button', {
      class: 'btn',
      type: 'button',
      text: 'Duplicate',
      title: 'Copy the story, images, audio, voices and dialogue notes into a new project',
      onclick: () => duplicateProject(project),
    }),
    el('button', {
      class: 'btn',
      type: 'button',
      text: 'Backup',
      title: 'Download this project (records and files) as one ZIP',
      onclick: () => backupProject(project),
    }),
    el('button', {
      class: 'btn',
      type: 'button',
      text: project.archived ? 'Restore' : 'Archive',
      onclick: () => toggleArchive(project),
    }),
    el('button', { class: 'btn btn-danger', type: 'button', text: 'Delete', onclick: () => deleteProject(project) }),
  ]);

  return el('article', { class: 'card' }, [
    el('div', { class: 'card-top' }, [badge, el('span', { class: 'card-meta', text: meta })]),
    el('h3', { text: project.title }),
    el('p', { class: 'idea', text: project.idea || 'No story idea yet.' }),
    actions,
    el('span', { class: 'card-meta', text: `Updated ${updated}` }),
  ]);
}

function renderProjects() {
  const grid = $('project-grid');
  const empty = $('empty-state');
  grid.replaceChildren(...state.projects.map(projectCard));
  loadTrash();
  if (state.projects.length === 0) {
    empty.hidden = false;
    empty.textContent = state.showArchived
      ? 'No projects yet. Create one to start your first drama.'
      : 'No active projects. Create one, or tick “Show archived”.';
  } else {
    empty.hidden = true;
  }
}

function formatBytes(bytes) {
  const value = Number(bytes) || 0;
  if (value < 1024) return `${value} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let size = value / 1024;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${size >= 100 ? size.toFixed(0) : size.toFixed(1)} ${units[unit]}`;
}

function storageSummary(report) {
  const parts = [
    `Projects use ${formatBytes(report.projects_bytes)}`,
    `Trash holds ${formatBytes(report.trash_bytes)} in ${report.trash.projects.length} project(s)`,
    `Database ${formatBytes(report.database_bytes)}`,
    `${formatBytes(report.free_bytes)} free of ${formatBytes(report.disk_bytes)}`,
  ];
  return el('p', { class: 'muted small', text: `${parts.join(' · ')} — ${report.data_dir}` });
}

function storageRow(entry) {
  const bits = [`${formatBytes(entry.bytes)} in ${entry.files} file(s)`];
  for (const [label, key] of [
    ['video', 'video_bytes'],
    ['audio', 'audio_bytes'],
    ['images', 'image_bytes'],
    ['other', 'other_bytes'],
  ]) {
    if (entry[key]) bits.push(`${label} ${formatBytes(entry[key])}`);
  }
  if (entry.missing) bits.push('folder missing');
  if (entry.archived) bits.push('archived');
  return el('div', { class: 'export-row' }, [
    el('div', { class: 'export-meta' }, [
      el('strong', { text: entry.title }),
      el('span', { class: 'muted small', text: bits.join(' · ') }),
    ]),
  ]);
}

async function loadStorage() {
  const panel = $('storage-panel');
  if (!panel) return;
  try {
    const report = await api('/api/storage');
    const rows = [...report.projects].sort((a, b) => b.bytes - a.bytes);
    panel.replaceChildren(
      storageSummary(report),
      ...(rows.length
        ? rows.map(storageRow)
        : [el('p', { class: 'muted small', text: 'No projects on disk yet.' })]),
    );
  } catch (error) {
    panel.replaceChildren(
      el('p', { class: 'muted small', text: `Could not measure storage: ${error.message}` }),
    );
  }
}

async function duplicateProject(project) {
  try {
    const copy = await api(`/api/projects/${project.id}/duplicate`, {
      method: 'POST',
      body: JSON.stringify({}),
    });
    toast(`Copied to “${copy.title}”.`);
    await loadProjects();
  } catch (error) {
    toast(`Duplicate failed: ${error.message}`, 'error');
  }
}

function backupProject(project) {
  const link = document.createElement('a');
  link.href = `/api/projects/${project.id}/backup`;
  link.download = '';
  document.body.appendChild(link);
  link.click();
  link.remove();
  toast('Building the backup ZIP — the download starts when it is ready.');
}

async function importBackup(file) {
  if (!file) return;
  toast(`Importing “${file.name}”…`);
  try {
    const response = await fetch('/api/projects/import', {
      method: 'POST',
      headers: { 'Content-Type': 'application/zip' },
      body: file,
    });
    const data = await response.json().catch(() => null);
    if (!response.ok) {
      throw new Error(formatDetail(data && data.detail ? data.detail : `HTTP ${response.status}`));
    }
    toast(`Imported “${data.title}” as a new project.`);
    await loadProjects();
  } catch (error) {
    toast(`Import failed: ${error.message}`, 'error');
  }
}

async function loadTrash() {
  const section = $('trash-section');
  const list = $('trash-list');
  if (!section || !list) return;
  try {
    const rows = await api('/api/projects/trash');
    if (!rows.length) {
      section.hidden = true;
      list.replaceChildren();
      return;
    }
    section.hidden = false;
    list.replaceChildren(
      ...rows.map((row) =>
        el('div', { class: 'panel trash-row' }, [
          el('div', { class: 'export-row' }, [
            el('div', { class: 'export-meta' }, [
              el('strong', { text: row.title }),
              el('span', {
                class: 'muted small',
                text: `deleted ${(row.deleted_at || '').replace('T', ' ').slice(0, 19)} · files waiting in Trash`,
              }),
            ]),
            el('div', { class: 'card-actions' }, [
              el('button', {
                class: 'btn btn-primary',
                type: 'button',
                text: 'Restore',
                onclick: async () => {
                  try {
                    await api(`/api/projects/${row.id}/restore`, { method: 'POST' });
                    toast(`Restored “${row.title}”.`);
                    await loadProjects();
                  } catch (error) {
                    toast(`Restore failed: ${error.message}`, 'error');
                  }
                },
              }),
              el('button', {
                class: 'btn btn-danger',
                type: 'button',
                text: 'Delete forever',
                onclick: async () => {
                  if (!window.confirm(`Delete “${row.title}” permanently? Its files cannot be recovered.`)) return;
                  try {
                    await api(`/api/projects/${row.id}/permanent`, { method: 'DELETE' });
                    toast(`“${row.title}” deleted for good.`);
                    await loadProjects();
                  } catch (error) {
                    toast(`Delete failed: ${error.message}`, 'error');
                  }
                },
              }),
            ]),
          ]),
        ]),
      ),
    );
  } catch (error) {
    section.hidden = true;
  }
}

async function loadProjects() {
  try {
    const projects = await api(`/api/projects?include_archived=${state.showArchived ? 'true' : 'false'}`);
    state.projects = projects;
    renderProjects();
  } catch (error) {
    toast(`Could not load projects: ${error.message}`, 'error');
  }
}

function showView(name) {
  $('dashboard').hidden = name !== 'dashboard';
  $('new-project').hidden = name !== 'new-project';
  if ($('story-studio')) $('story-studio').hidden = name !== 'story-studio';
  if (name === 'new-project') {
    $('title').focus();
  }
}

function openProject(project) {
  // Story Studio lives in story.js.
  openStoryStudio(project);
}

async function renameProject(project) {
  const title = window.prompt('New project title:', project.title);
  if (title === null) return;
  const trimmed = title.trim();
  if (!trimmed) {
    toast('Title cannot be empty.', 'error');
    return;
  }
  try {
    await api(`/api/projects/${project.id}`, {
      method: 'PATCH',
      body: JSON.stringify({ title: trimmed }),
    });
    toast('Project renamed.');
    await loadProjects();
  } catch (error) {
    toast(`Rename failed: ${error.message}`, 'error');
  }
}

async function toggleArchive(project) {
  try {
    await api(`/api/projects/${project.id}`, {
      method: 'PATCH',
      body: JSON.stringify({ archived: !project.archived }),
    });
    toast(project.archived ? 'Project restored.' : 'Project archived.');
    await loadProjects();
  } catch (error) {
    toast(`Update failed: ${error.message}`, 'error');
  }
}

async function deleteProject(project) {
  const first = window.confirm(
    `Move “${project.title}” to Trash?\n\nIts story, images, audio and exports stay on disk and can be restored from “Recently deleted”.`,
  );
  if (!first) return;
  try {
    await api(`/api/projects/${project.id}`, { method: 'DELETE' });
    toast(`“${project.title}” moved to Trash.`);
    await loadProjects();
  } catch (error) {
    toast(`Delete failed: ${error.message}`, 'error');
  }
}

async function createProject(event) {
  event.preventDefault();
  const form = $('project-form');
  const errorBox = $('form-error');
  const button = $('create-btn');
  errorBox.textContent = '';

  const payload = {
    title: $('title').value.trim(),
    idea: $('idea').value.trim(),
    language: $('language').value,
    aspect_ratio: $('aspect_ratio').value,
    target_duration_sec: Number($('target_duration_sec').value),
    style: $('style').value,
    audience: $('audience').value.trim(),
  };

  if (!payload.title) {
    errorBox.textContent = 'Please give the project a title.';
    return;
  }

  button.disabled = true;
  try {
    const project = await api('/api/projects', { method: 'POST', body: JSON.stringify(payload) });
    form.reset();
    showView('dashboard');
    toast(`Project “${project.title}” created.`);
    await loadProjects();
  } catch (error) {
    errorBox.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

/* ------------------------------------------------------- job control */

/* One job is active at a time; the bar and the console both show it. */
const JOB = { job: null, startedAt: 0, timer: null, hideTimer: null };

const JOB_LABELS = {
  story_generate: 'Story generation',
  story_rewrite: 'Story rewrite',
  scene_image: 'Scene image',
  character_image: 'Character reference',
  scene_clip: 'Scene clip',
  scene_voice: 'Narration',
  project_music: 'Music bed',
  scene_sfx: 'Sound effect',
  lipsync: 'Lip sync',
  scene_preview: 'Scene preview',
  render: 'Export',
  image_prompt: 'Image prompt',
  character_prompt: 'Character prompt',
};

function jobLabel(kind) {
  return JOB_LABELS[kind] || (kind ? String(kind).replace(/_/g, ' ') : 'Job');
}

function jobTitle(job) {
  // "Queued"/"Running" only repeat the status; any other message names the work.
  // Jobs stored before the rename carried a "Queued: " prefix; drop it here too.
  const message = (job.message || '').replace(/^queued:\s*/i, '').trim();
  return message && !/^(queued|running)$/i.test(message) ? message : jobLabel(job.kind);
}

function formatDuration(ms) {
  const total = Math.max(0, Number(ms) || 0) / 1000;
  if (total < 60) return `${total.toFixed(1)}s`;
  const minutes = Math.floor(total / 60);
  return `${minutes}m ${String(Math.round(total % 60)).padStart(2, '0')}s`;
}

function jobIsActive(job) {
  return job && ['queued', 'running', 'paused'].includes(job.status);
}

function elapsedText() {
  if (!JOB.startedAt) return '';
  const seconds = Math.max(0, Math.floor((Date.now() - JOB.startedAt) / 1000));
  const minutes = String(Math.floor(seconds / 60)).padStart(2, '0');
  return `${minutes}:${String(seconds % 60).padStart(2, '0')}`;
}

function jobElapsedText(job) {
  if (!job) return '';
  if (jobIsActive(job)) return elapsedText();
  return job.duration_ms ? formatDuration(job.duration_ms) : '';
}

function jobDetailText(job) {
  const parts = [jobLabel(job.kind), job.status];
  if (job.status === 'queued') {
    parts.push(`waiting ${formatDuration(job.queue_ms || job.elapsed_ms || 0)}`);
  } else if (job.status === 'paused') {
    parts.push('holds at the next step until resumed');
  } else if (job.status === 'running') {
    parts.push(`started ${new Date(JOB.startedAt).toLocaleTimeString()}`);
  } else if (job.duration_ms) {
    parts.push(`finished in ${formatDuration(job.duration_ms)}`);
  }
  if (Number(job.queue_ms) > 1000 && job.status !== 'queued') {
    parts.push(`queued ${formatDuration(job.queue_ms)}`);
  }
  return parts.join(' · ');
}

function renderJob() {
  if (!JOB.job) return;
  const job = JOB.job;
  const active = jobIsActive(job);
  const paused = job.status === 'paused';
  const elapsed = jobElapsedText(job);
  const badge = $('job-elapsed');
  if (badge) {
    badge.textContent = paused
      ? `paused ${elapsed}`
      : job.status === 'queued'
        ? `queued ${elapsed}`
        : elapsed;
    badge.hidden = !badge.textContent;
  }

  const pauseButton = $('job-pause');
  if (pauseButton) {
    pauseButton.textContent = paused ? 'Resume' : 'Pause';
    pauseButton.title = paused
      ? 'Continue this job where it stopped'
      : 'Hold this job at its next step; a call already running finishes first';
    pauseButton.disabled = !active;
  }

  const container = $('ai-console-run');
  if (container) {
    container.classList.add('is-active');
    container.classList.toggle('is-paused', paused);
  }
  const run = $('ai-console-active');
  if (run) run.textContent = jobTitle(job);
  const elapsedEl = $('ai-console-elapsed');
  if (elapsedEl) elapsedEl.textContent = elapsed;

  const detail = $('ai-console-detail');
  if (detail) {
    detail.textContent = jobDetailText(job);
    detail.hidden = false;
  }

  const done = Number(job.progress_done) || 0;
  const total = Number(job.progress_total) || 0;
  const note = (job.progress_note || '').trim();
  const progress = $('job-progress');
  const fill = $('job-progress-fill');
  const box = $('job-bar');
  if (progress && fill) {
    progress.hidden = false;
    progress.classList.toggle('is-indeterminate', active && total <= 0);
    if (job.status === 'completed' || job.status === 'failed' || job.status === 'cancelled') {
      fill.style.width = '100%';
      progress.setAttribute('aria-valuenow', '100');
    } else if (total > 0) {
      const percent = Math.round((done / total) * 100);
      fill.style.width = `${percent}%`;
      progress.setAttribute('aria-valuenow', String(percent));
    } else {
      fill.style.width = '';
      progress.removeAttribute('aria-valuenow');
    }
  }
  if (box) {
    box.classList.toggle('is-done', job.status === 'completed');
    box.classList.toggle('is-failed', job.status === 'failed' || job.status === 'cancelled');
  }
  const spinner = $('job-spinner');
  if (spinner) spinner.hidden = !active || paused;
  const mark = $('job-mark');
  if (mark) {
    mark.hidden = active;
    mark.textContent =
      job.status === 'completed' ? '✓' : job.status === 'failed' ? '!' : job.status === 'cancelled' ? '×' : '';
    mark.className = `job-mark ${job.status}`;
  }

  const aiProgress = $('ai-console-progress');
  const aiFill = $('ai-console-progress-fill');
  if (aiProgress && aiFill) {
    // Only a running job animates; terminal jobs leave the pod quiet.
    aiProgress.hidden = !active;
    aiProgress.classList.toggle('is-indeterminate', active && total <= 0);
    if (total > 0) aiFill.style.width = `${Math.round((done / total) * 100)}%`;
    else aiFill.style.width = '';
  }
  const noteEl = $('ai-console-note');
  if (noteEl) {
    noteEl.textContent = total > 0 ? `${done}/${total}${note ? ` · ${note}` : ''}` : note;
    noteEl.hidden = !noteEl.textContent;
  }
}

/* Paint the running job: exact message, step, start time, elapsed timer. */
function showJob(job) {
  if (!job || !job.id) return;
  if (JOB.hideTimer) {
    clearTimeout(JOB.hideTimer);
    JOB.hideTimer = null;
  }
  const statusChanged = !JOB.job || JOB.job.id !== job.id || JOB.job.status !== job.status;
  if (statusChanged) {
    JOB.startedAt = Date.parse(job.started_at || job.created_at || '') || Date.now();
  }
  JOB.job = job;
  if (JOB.timer) clearInterval(JOB.timer);
  JOB.timer = setInterval(renderJob, 1000);
  const bar = $('job-bar');
  if (bar) bar.hidden = false;
  for (const id of ['job-pause', 'job-cancel', 'job-reset']) {
    const button = $(id);
    if (!button) continue;
    button.hidden = false;
    button.disabled = false;
  }
  const title = $('job-message');
  if (title) title.textContent = jobTitle(job);
  const detail = $('job-detail');
  if (detail) detail.textContent = jobDetailText(job);
  renderJob();
}

/* Keep the measured result on screen briefly after the job settles. */
function finishJob(job) {
  if (!job || !job.id) return;
  if (JOB.job && JOB.job.id !== job.id) return;
  showJob(job);
  for (const id of ['job-pause', 'job-cancel', 'job-reset']) {
    const button = $(id);
    if (button) button.hidden = true;
  }
  if (JOB.timer) {
    clearInterval(JOB.timer);
    JOB.timer = null;
  }
  if (JOB.hideTimer) clearTimeout(JOB.hideTimer);
  JOB.hideTimer = setTimeout(() => clearJob(job.id), 5000);
}

function clearJob(jobId) {
  // A finishing job must not clear the bar of a newer one.
  if (jobId && JOB.job && JOB.job.id !== jobId) return;
  JOB.job = null;
  JOB.startedAt = 0;
  if (JOB.timer) {
    clearInterval(JOB.timer);
    JOB.timer = null;
  }
  if (JOB.hideTimer) {
    clearTimeout(JOB.hideTimer);
    JOB.hideTimer = null;
  }
  const bar = $('job-bar');
  if (bar) {
    bar.hidden = true;
    bar.classList.remove('is-done', 'is-failed');
  }
  for (const id of ['job-pause', 'job-cancel', 'job-reset']) {
    const button = $(id);
    if (button) button.hidden = true;
  }
  const badge = $('job-elapsed');
  if (badge) {
    badge.textContent = '';
    badge.hidden = true;
  }
  const progress = $('job-progress');
  if (progress) progress.hidden = true;
  const fill = $('job-progress-fill');
  if (fill) {
    fill.style.width = '';
    if (fill.parentElement) fill.parentElement.classList.remove('is-indeterminate');
  }
  const spinner = $('job-spinner');
  if (spinner) spinner.hidden = false;
  const mark = $('job-mark');
  if (mark) {
    mark.hidden = true;
    mark.textContent = '';
  }
  const container = $('ai-console-run');
  if (container) container.classList.remove('is-active');
  const run = $('ai-console-active');
  if (run) run.textContent = 'No active run.';
  for (const id of ['ai-console-detail', 'ai-console-note', 'ai-console-progress']) {
    const node = $(id);
    if (node) node.hidden = true;
  }
  const aiFill = $('ai-console-progress-fill');
  if (aiFill) {
    aiFill.style.width = '';
    if (aiFill.parentElement) aiFill.parentElement.classList.remove('is-indeterminate');
  }
  const elapsedEl = $('ai-console-elapsed');
  if (elapsedEl) elapsedEl.textContent = '';
}

/* Poll one job while painting it in the bar; settles when it stops. */
function watchJob(jobId, interval = 1000) {
  return new Promise((resolve, reject) => {
    const tick = async () => {
      try {
        const job = await api(`/api/jobs/${jobId}`);
        if (['queued', 'running', 'paused'].includes(job.status)) {
          showJob(job);
          setTimeout(tick, interval);
          return;
        }
        finishJob(job);
        if (job.status === 'completed') {
          resolve(job);
          return;
        }
        const cancelled = job.status === 'cancelled';
        const error = new Error(
          cancelled ? 'Cancelled by user.' : job.error || 'That job failed.',
        );
        error.job = job;
        error.cancelled = cancelled;
        reject(error);
      } catch (error) {
        clearJob(jobId);
        reject(error);
      }
    };
    tick();
  });
}

async function stopJob(force) {
  const current = JOB.job;
  if (!current) {
    toast('There is no job to stop right now.', 'error');
    return;
  }
  for (const id of ['job-pause', 'job-cancel', 'job-reset']) {
    const button = $(id);
    if (button) button.disabled = true;
  }
  // Stop a running pipeline from starting the next scene's job.
  if (typeof PIPELINE !== 'undefined') PIPELINE.stop = true;
  try {
    const job = await api(`/api/jobs/${current.id}/${force ? 'reset' : 'cancel'}`, {
      method: 'POST',
    });
    if (!job || (job.status !== 'queued' && job.status !== 'running')) {
      clearJob(current.id);
      toast(force ? 'Reset — the next job can start.' : 'Job cancelled.');
      return;
    }
    showJob(job);
    const detail = $('job-detail');
    if (detail) {
      detail.textContent = force
        ? 'Reset requested — a late result is discarded and the next job can start.'
        : 'The engine is being stopped. Use Reset if nothing happens.';
    }
  } catch (error) {
    toast(`Could not stop the job: ${error.message}`, 'error');
    showJob(current);
  }
}

/* Pause holds the job at its next checkpoint; Resume continues from there. */
async function togglePause(job) {
  const target = job || JOB.job;
  if (!target) {
    toast('There is no job to pause right now.', 'error');
    return;
  }
  const resuming = target.status === 'paused';
  const button = $('job-pause');
  if (button && (!job || (JOB.job && JOB.job.id === job.id))) button.disabled = true;
  try {
    const updated = await api(
      `/api/jobs/${target.id}/${resuming ? 'resume' : 'pause'}`,
      { method: 'POST' },
    );
    if (JOB.job && JOB.job.id === updated.id) showJob(updated);
    if (typeof aiConsoleFetch === 'function') aiConsoleFetch();
    toast(resuming ? 'Job resumed.' : 'Job paused — it holds at the next step.');
  } catch (error) {
    toast(`Could not ${resuming ? 'resume' : 'pause'} the job: ${error.message}`, 'error');
    if (JOB.job) renderJob();
  } finally {
    if (button) button.disabled = false;
  }
}

async function restoreActiveJob() {
  try {
    const jobs = (await api('/api/jobs/active')).jobs || [];
    const job = jobs.find((item) => item.status === 'running') || jobs[0];
    if (!job) return;
    showJob(job);
    // A restored job has no panel callback of its own: sync the open studio
    // when it settles so generated assets appear without a reload.
    watchJob(job.id)
      .then(async () => {
        if (typeof syncStudioAfterJob === 'function') await syncStudioAfterJob(job);
      })
      .catch(async () => {
        if (typeof syncStudioAfterJob === 'function') await syncStudioAfterJob(job);
      });
  } catch (error) {
    /* nothing to restore */
  }
}

/* Every panel folds from its header, and the choice survives a reload. */
const COLLAPSED_PANELS_KEY = 'ai-drama-studio:collapsed-panels';

function initCollapsiblePanels() {
  let saved = {};
  try {
    saved = JSON.parse(localStorage.getItem(COLLAPSED_PANELS_KEY) || '{}') || {};
  } catch (error) {
    saved = {};
  }
  for (const panel of document.querySelectorAll('main .panel')) {
    if (panel.getAttribute('role') === 'dialog') continue;
    const head = [...panel.children].find(
      (child) => child.classList && child.classList.contains('panel-head'),
    );
    if (!head || head.querySelector('.panel-collapse')) continue;
    const title = head.querySelector('h3');
    const key = panel.id || `panel:${(title && title.textContent) || 'untitled'}`;
    const button = el('button', {
      class: 'btn btn-ghost panel-collapse',
      type: 'button',
      text: '▾',
    });
    const apply = (closed) => {
      panel.classList.toggle('is-collapsed', closed);
      button.textContent = closed ? '▸' : '▾';
      button.title = closed ? 'Expand this section' : 'Collapse this section';
      button.setAttribute('aria-expanded', closed ? 'false' : 'true');
    };
    button.addEventListener('click', () => {
      const closed = !panel.classList.contains('is-collapsed');
      apply(closed);
      saved[key] = closed;
      try {
        localStorage.setItem(COLLAPSED_PANELS_KEY, JSON.stringify(saved));
      } catch (error) {
        /* private mode: the choice just does not persist */
      }
    });
    head.appendChild(button);
    apply(Boolean(saved[key]));
  }
}

function wireEvents() {
  $('new-project-btn').addEventListener('click', () => showView('new-project'));
  const cancelButton = $('job-cancel');
  if (cancelButton) cancelButton.addEventListener('click', () => stopJob(false));
  const resetButton = $('job-reset');
  if (resetButton) resetButton.addEventListener('click', () => stopJob(true));
  const pauseButton = $('job-pause');
  if (pauseButton) pauseButton.addEventListener('click', () => togglePause());
  $('cancel-project-btn').addEventListener('click', () => {
    $('project-form').reset();
    $('form-error').textContent = '';
    showView('dashboard');
  });
  $('project-form').addEventListener('submit', createProject);
  $('show-archived').addEventListener('change', (event) => {
    state.showArchived = event.target.checked;
    loadProjects();
  });
  const importButton = $('import-backup-btn');
  const importFile = $('import-backup-file');
  if (importButton && importFile) {
    importButton.addEventListener('click', () => importFile.click());
    importFile.addEventListener('change', async (event) => {
      const file = event.target.files && event.target.files[0];
      event.target.value = '';
      await importBackup(file);
      loadStorage();
    });
  }
  $('refresh-btn').addEventListener('click', () => {
    loadStatus();
    loadProjects();
    loadStorage();
  });
}

wireEvents();
initCollapsiblePanels();
loadStatus();
loadProjects();
loadStorage();
restoreActiveJob();
