/* Full production: start/resume/cancel, run log, validation and the per-scene
   checklist. It lives in a right-hand drawer (opened from the rail icon, like
   the AI console) so the guided steps keep their full width. Data comes from
   GET /production; nothing is tracked in browser state that the server already
   knows. */

const PRODUCTION_STAGE_FOR = {
  image: 'images',
  clip: 'clips',
  voice: 'voice',
  subtitle: 'subtitles',
};

const PRODUCTION_STATUS_LABEL = {
  approved: 'approved',
  review: 'review',
  stale: 'stale',
  missing: 'missing',
  not_applicable: 'n/a',
};

Object.assign(studio, { production: null });

const PRODUCTION = {
  open: false,
  timer: null,
  signature: '',
  projectId: '',
  loading: false,
  lastRunStatus: '',
  mediaSignature: '',
};
const PRODUCTION_RING = 94.25; // 2πr for the rail ring's r = 15
const PRODUCTION_ASSETS = [
  ['image', 'Images'],
  ['clip', 'Clips'],
  ['voice', 'Voice'],
  ['subtitle', 'Subtitles'],
];
const PRODUCTION_RUN_LABEL = {
  queued: 'Queued',
  running: 'Running',
  paused: 'Paused',
  cancelled: 'Cancelled',
  failed: 'Failed',
  completed: 'Done',
};

function productionRows() {
  return (studio.production && studio.production.checklist) || [];
}

/* One overall number: every asset a scene needs, across every scene. */
function productionProgress() {
  let done = 0;
  let total = 0;
  for (const row of productionRows()) {
    for (const [kind] of PRODUCTION_ASSETS) {
      const status = row[kind] && row[kind].status;
      if (!status || status === 'not_applicable') continue;
      total += 1;
      if (status === 'approved') done += 1;
    }
  }
  return { done, total, percent: total ? Math.round((done / total) * 100) : 0 };
}

/* The rail icon states what the drawer holds: a ring, the percentage and a
   pulse while a run is going. */
function renderProductionRail() {
  const rail = $('production-rail');
  const ring = $('production-ring');
  const label = $('production-rail-label');
  if (!rail || !ring || !label) return;
  const cells = productionProgress();
  ring.setAttribute('stroke-dashoffset', String(PRODUCTION_RING * (1 - cells.percent / 100)));
  const run = studio.production && studio.production.run;
  const running = Boolean(run && ['queued', 'running'].includes(run.status));
  rail.classList.toggle('is-running', running);
  rail.classList.toggle('is-failed', Boolean(run && run.status === 'failed'));
  if (PRODUCTION.loading && !studio.production) {
    // No stale "0/0" while the first read is still in flight. A refresh keeps
    // showing the last known numbers instead of blinking.
    label.textContent = '…';
    rail.title = 'Full production · reading status…';
    return;
  }
  label.textContent = running
    ? `${cells.percent}%`
    : run && run.status === 'paused'
      ? 'Paused'
      : cells.total
        ? `${cells.percent}%`
        : 'Run';
  rail.title = `Full production · ${cells.done}/${cells.total} assets ready${run ? ` · ${PRODUCTION_RUN_LABEL[run.status] || run.status}` : ''}`;
}

function productionOpen(force) {
  const drawer = $('production-drawer');
  if (!drawer) return;
  const shouldOpen = force === undefined ? drawer.hidden : Boolean(force);
  drawer.hidden = !shouldOpen;
  PRODUCTION.open = shouldOpen;
  document.body.classList.toggle('production-open', shouldOpen);
  const rail = $('production-rail');
  if (rail) rail.setAttribute('aria-expanded', shouldOpen ? 'true' : 'false');
  if (shouldOpen) {
    // The right-hand drawers share the edge; never show two at once.
    if (typeof AI_CONSOLE !== 'undefined' && AI_CONSOLE.open && typeof aiConsoleOpen === 'function') {
      aiConsoleOpen(false);
    }
    if (typeof toolsDrawerOpen === 'function') {
      const tools = document.getElementById('tools-drawer');
      if (tools && !tools.hidden) toolsDrawerOpen(false);
    }
    PRODUCTION.signature = '';
    refreshProduction();
  }
  productionPoll();
}

function productionPoll() {
  if (PRODUCTION.timer) {
    clearInterval(PRODUCTION.timer);
    PRODUCTION.timer = null;
  }
  const run = studio.production && studio.production.run;
  const active = Boolean(run && ['queued', 'running', 'paused'].includes(run.status));
  const studioEl = $('story-studio');
  const visible = !studioEl || !studioEl.hidden;
  // An open drawer refreshes itself; a live run also keeps the rail ring honest.
  if (visible && (PRODUCTION.open || active)) {
    PRODUCTION.timer = setInterval(refreshProduction, 5000);
  }
}

function productionAutoApprove() {
  const box = $('production-auto-approve');
  return box ? box.checked : true;
}

function productionProviders() {
  // Let the server resolve scene override → project default → recommendation
  // for every scene. Sending the first scene's select value here would apply
  // one engine to the whole project and skip the per-scene choices.
  return { image_provider: '', video_provider: '' };
}

/* A fresh Start needs a story and a locked script; fixing those first is the
   whole point of the pre-flight. Resuming a run is not re-gated. */
const PRODUCTION_GATES = { story: 'add a story first', script: 'lock the script' };

function productionGateBlockers() {
  const preflight = studio.production && studio.production.preflight;
  return ((preflight && preflight.checks) || []).filter(
    (check) => Object.prototype.hasOwnProperty.call(PRODUCTION_GATES, check.id) && !check.ok,
  );
}

async function productionEnsurePreflight() {
  // Always fetch on Start. The drawer's copy can be seconds old, and using it
  // would let an unlock (or a newly missing story) slip through the gate.
  // Read directly instead of sharing refreshProduction's state: a poll already
  // in flight could otherwise resolve after this check and undo the decision.
  try {
    const fresh = await api(`/api/projects/${studio.project.id}/production`);
    studio.production = fresh;
    PRODUCTION.loading = false;
    PRODUCTION.lastRunStatus = fresh.run ? fresh.run.status : '';
    PRODUCTION.signature = '';
    renderProduction();
    return productionGateBlockers();
  } catch {
    return null;
  }
}

function productionGateHint(blockers) {
  return blockers.map((check) => PRODUCTION_GATES[check.id]).join(' · ');
}

async function productionStart({ resume = false, stages = null } = {}) {
  if (!studio.project) return toast('Open a project first.', 'error');
  if (!resume) {
    const blockers = await productionEnsurePreflight();
    if (!blockers) {
      toast('Could not check the pre-flight — try Start again.', 'error');
      productionOpen(true);
      return;
    }
    if (blockers.length) {
      toast(`Start blocked — ${productionGateHint(blockers)}.`, 'error');
      productionOpen(true);
      return;
    }
  }
  const body = { ...productionProviders(), resume, auto_approve: productionAutoApprove() };
  if (stages) body.stages = stages;
  try {
    const started = await api(`/api/projects/${studio.project.id}/production`, {
      method: 'POST',
      body: JSON.stringify(body),
    });
    toast(resume ? 'Production resumed.' : 'Production started.');
    productionOpen(true);
    $('job-bar').hidden = false;
    if (started.job_id) await watchJob(started.job_id, 1500);
    await loadMedia();
    renderStory();
    await loadFlow();
  } catch (error) {
    toast(`Production: ${error.message}`, 'error');
  } finally {
    $('job-bar').hidden = true;
    PRODUCTION.signature = '';
    await refreshProduction();
  }
}

async function productionPause() {
  const run = studio.production && studio.production.run;
  if (!studio.project || !run || !run.job_id) {
    return toast('There is no active run to pause.', 'error');
  }
  try {
    await api(`/api/jobs/${run.job_id}/pause`, { method: 'POST' });
    toast('Production paused — it holds at its next step.');
  } catch (error) {
    toast(`Could not pause: ${error.message}`, 'error');
  }
  await refreshProduction();
}

async function productionCancel() {
  const run = studio.production && studio.production.run;
  if (!studio.project || !run) return;
  try {
    await api(`/api/projects/${studio.project.id}/production/${run.id}/cancel`, {
      method: 'POST',
    });
    toast('Production cancelled; finished assets were kept.');
  } catch (error) {
    toast(`Could not cancel: ${error.message}`, 'error');
  }
  await refreshProduction();
}

async function refreshProduction() {
  if (!studio.project) {
    studio.production = null;
    renderProductionRail();
    renderLipsyncPanel();
    productionPoll();
    return;
  }
  PRODUCTION.loading = true;
  renderProductionRail();
  try {
    studio.production = await api(`/api/projects/${studio.project.id}/production`);
  } catch (error) {
    // the drawer is optional; a missing endpoint must not break the studio
    studio.production = null;
    PRODUCTION.loading = false;
    renderLipsyncPanel();
    renderProductionRail();
    productionPoll();
    return;
  }
  PRODUCTION.loading = false;
  if (typeof refreshBatchButtons === 'function') refreshBatchButtons();
  // A production run makes assets in the background. When a scene's assets
  // change, refresh the cards and step states too, so the studio is live
  // without a page reload. Skip while the user is typing so no edit is lost.
  const previousStatus = PRODUCTION.lastRunStatus;
  const run = studio.production && studio.production.run;
  const runStatus = run ? run.status : '';
  PRODUCTION.lastRunStatus = runStatus;
  const assetSignature = productionAssetSignature();
  const assetsChanged =
    Boolean(PRODUCTION.mediaSignature) && assetSignature !== PRODUCTION.mediaSignature;
  const runWasActive = ['running', 'queued'].includes(previousStatus);
  const runIsActive = ['running', 'queued'].includes(runStatus);
  if (assetsChanged && (runIsActive || runWasActive) && !studioIsEditing()) {
    refreshStudioCards();
  }
  if (!studioIsEditing()) PRODUCTION.mediaSignature = assetSignature;
  // Rebuild only when the server's picture actually changed, so a poll never
  // steals a click from the checklist.
  const signature = JSON.stringify(studio.production);
  const projectChanged = PRODUCTION.projectId !== studio.project.id;
  PRODUCTION.projectId = studio.project.id;
  if (projectChanged || signature !== PRODUCTION.signature) {
    PRODUCTION.signature = signature;
    renderProduction();
  }
  renderProductionRail();
  productionPoll();
  renderReviewQueue();
}

/* Lip sync lives in the scene cards; this panel only says which scenes still
   need it and takes the user there. */
function lipsyncOpenCell(row) {
  const item = row.lipsync;
  if (!item || !row.scene_id || item.status === 'approved' || item.status === 'not_applicable') {
    return null;
  }
  return el('button', {
    class: 'btn btn-ghost prod-retry',
    type: 'button',
    text: 'Go to scene',
    title: 'Open this scene at its Lip sync box',
    onclick: () => goToSceneLipsync(row.scene_id),
  });
}

function lipsyncRow(row) {
  return el('div', { class: 'lipsync-row' }, [
    el('span', { class: 'lipsync-name', text: `${row.order}. ${row.title}` }),
    productionChip('Lip sync', row.lipsync),
    lipsyncOpenCell(row),
  ]);
}

function renderLipsyncPanel() {
  const list = $('lipsync-list');
  if (!list) return;
  const note = $('lipsync-note');
  const rows = ((studio.production && studio.production.checklist) || []).filter(
    (row) => row.lipsync && !['approved', 'not_applicable'].includes(row.lipsync.status),
  );
  if (note) {
    note.textContent = rows.length
      ? `${rows.length} scene${rows.length === 1 ? '' : 's'} with lip-sync work open`
      : '';
  }
  if (!studio.production) {
    list.replaceChildren(
      el('p', { class: 'muted small', text: 'Open a project to see which scenes need lip sync.' }),
    );
    return;
  }
  if (!rows.length) {
    list.replaceChildren(
      el('p', { class: 'production-check is-good', text: 'Every scene that needs lip sync is done.' }),
    );
    return;
  }
  list.replaceChildren(...rows.map(lipsyncRow));
}

function productionChip(label, item) {
  const status = (item && item.status) || 'missing';
  return el('span', {
    class: `prod-chip is-${status}`,
    title: `${label}: ${PRODUCTION_STATUS_LABEL[status] || status}`,
    text: `${label} ${status === 'approved' ? '✓' : PRODUCTION_STATUS_LABEL[status] || status}`,
  });
}

function renderProductionLog(run) {
  const box = $('production-log');
  const note = $('production-log-note');
  if (!box) return;
  const entries = ((run && run.log) || []).slice(-30).reverse();
  if (note) {
    const latest = entries[0];
    note.textContent = latest
      ? `${latest.stage} · ${latest.message}`.slice(0, 46)
      : 'Empty';
    if (latest) note.title = `${latest.stage} · ${latest.action} · ${latest.message}`;
  }
  if (!entries.length) {
    box.replaceChildren(el('p', { class: 'muted small', text: 'No run yet.' }));
    return;
  }
  box.replaceChildren(
    ...entries.map((entry) =>
      el('p', {
        class: `production-entry${entry.ok === false ? ' is-bad' : ''}`,
        title: `${entry.stage} · ${entry.action}`,
        text: entry.message,
      }),
    ),
  );
}

/* Validation emits one check per scene, which buries the shape of the problem.
   Group by code so the drawer says "3 scenes need a clip", not three lines. */
function groupedChecks(validation) {
  const errors = (validation && validation.errors) || [];
  const warnings = (validation && validation.warnings) || [];
  const groups = new Map();
  for (const check of [...errors, ...warnings]) {
    const code = check.code || check.message;
    let group = groups.get(code);
    if (!group) {
      group = {
        code,
        bad: false,
        action: check.action || '',
        scenes: [],
        message: (check.message || '')
          .replace(/\s*Missing:\s*scene-\d+\.?/gi, '')
          .replace(/^scene-\d+:\s*/i, '')
          .replace(/^scene-\d+\s+/i, 'Scene ')
          .trim(),
        count: 0,
      };
      groups.set(code, group);
    }
    group.count += 1;
    if (check.severity === 'error') group.bad = true;
    if (!group.action && check.action) group.action = check.action;
    if (check.scene_id && !group.scenes.includes(check.scene_id)) {
      group.scenes.push(check.scene_id);
    }
  }
  return [...groups.values()];
}

function renderProductionChecks(validation) {
  const box = $('production-checks');
  const note = $('production-checks-note');
  if (!box || !validation) return;
  const errors = validation.errors || [];
  const warnings = validation.warnings || [];
  const total = errors.length + warnings.length;
  const groups = groupedChecks(validation);
  if (note) {
    note.textContent = total
      ? `${total} open${errors.length ? ` · ${errors.length} blocking` : ''}`
      : 'Clean';
    note.classList.toggle('is-bad', errors.length > 0);
  }
  const lines = [];
  for (const group of groups.slice(0, 5)) {
    const shown = group.scenes.slice(0, 3).join(', ');
    const rest = group.scenes.length > 3 ? ` +${group.scenes.length - 3}` : '';
    const where = group.scenes.length ? ` — ${shown}${rest}` : '';
    lines.push(
      el('p', {
        class: `production-check${group.bad ? ' is-bad' : ''}`,
        title: `${group.count} check(s) · ${group.code}`,
        text: `${group.message || group.code}${where}${group.action ? ` → ${group.action}` : ''}`,
      }),
    );
  }
  if (groups.length > 5) {
    lines.push(el('p', { class: 'muted small', text: `+${groups.length - 5} more kinds of check` }));
  }
  if (!lines.length) {
    lines.push(el('p', { class: 'production-check is-good', text: 'Checklist is clean.' }));
  }
  box.replaceChildren(...lines);
}

function renderProductionChecklist(rows) {
  const box = $('scene-checklist');
  const note = $('production-scene-note');
  if (!box) return;
  if (!rows || !rows.length) {
    if (note) note.textContent = '';
    box.replaceChildren();
    return;
  }
  if (note) {
    const needing = rows.filter((row) =>
      PRODUCTION_ASSETS.some(
        ([kind]) =>
          row[kind] && ['missing', 'stale', 'review'].includes(row[kind].status),
      ),
    ).length;
    note.textContent = needing ? `${needing}/${rows.length} need work` : 'All ready';
  }
  const head = el('div', { class: 'scene-row scene-row-head' }, [
    el('span', { text: 'Scene' }),
    el('span', { text: 'Image' }),
    el('span', { text: 'Clip' }),
    el('span', { text: 'Voice' }),
    el('span', { text: 'Lip-sync' }),
    el('span', { text: 'Subtitles' }),
    el('span', { text: 'Fix' }),
  ]);
  const body = rows.map((row) => {
    const fixes = [];
    for (const name of ['image', 'clip', 'voice']) {
      const item = row[name];
      if (item && (item.status === 'missing' || item.status === 'stale')) {
        fixes.push(
          el('button', {
            class: 'btn btn-ghost prod-retry',
            type: 'button',
            text: `Retry ${name}`,
            onclick: () => productionStart({ resume: true, stages: [PRODUCTION_STAGE_FOR[name]] }),
          }),
        );
      }
    }
    return el('div', { class: `scene-row${row.blockers.length ? ' is-blocked' : ''}` }, [
      el('span', { class: 'scene-row-name', text: `${row.order}. ${row.title}` }),
      productionChip('Image', row.image),
      productionChip('Clip', row.clip),
      productionChip('Voice', row.voice),
      el('span', { class: 'scene-row-lipsync' }, [
        productionChip('Lip-sync', row.lipsync),
        lipsyncOpenCell(row),
      ]),
      productionChip('Subtitles', row.subtitle),
      el('span', { class: 'scene-row-fixes' }, fixes),
    ]);
  });
  box.replaceChildren(head, ...body);
}

/* Assets that are generated but not approved yet. Approving here uses the same
   endpoint as the scene cards, so a character sheet still invalidates only the
   scenes that character is in. */
const REVIEW_ASSET_LABEL = {
  scene_image: 'Image',
  scene_clip: 'Clip',
  scene_lipsync: 'Lip sync',
  character_reference: 'Reference',
  narration: 'Narration',
  voice_line: 'Dialogue line',
  subtitle: 'Subtitles',
};

const REVIEW_ASSET_STEP = {
  scene_image: 'images',
  scene_clip: 'images',
  scene_lipsync: 'images',
  character_reference: 'characters',
  narration: 'sound',
  voice_line: 'sound',
  subtitle: 'sound',
};

function reviewAssets() {
  return (studio.media || [])
    .filter((asset) => asset.status === 'ready' && REVIEW_ASSET_LABEL[asset.asset_type])
    .sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')));
}

function reviewAssetName(asset) {
  const row = productionRows().find((item) => item.scene_id === asset.scene_id);
  if (row) return `${row.order}. ${row.title}`;
  if (asset.character_id) {
    const character = (studio.doc && studio.doc.characters || []).find(
      (item) => item.id === asset.character_id,
    );
    return character ? character.name || character.id : asset.character_id;
  }
  return asset.scene_id || 'Project';
}

function reviewPreview(asset) {
  if (asset.asset_type === 'scene_image' || asset.asset_type === 'character_reference') {
    return el('img', {
      class: 'prod-review-thumb media-thumb',
      src: asset.url,
      alt: `${REVIEW_ASSET_LABEL[asset.asset_type]} for ${reviewAssetName(asset)}`,
      loading: 'lazy',
    });
  }
  if (asset.asset_type === 'scene_clip' || asset.asset_type === 'scene_lipsync') {
    return el('video', {
      class: 'prod-review-thumb',
      src: asset.url,
      controls: 'controls',
      preload: 'metadata',
    });
  }
  if (asset.asset_type === 'narration' || asset.asset_type === 'voice_line') {
    return el('audio', { class: 'prod-review-audio', src: asset.url, controls: 'controls', preload: 'metadata' });
  }
  return el('span', { class: 'muted small', text: asset.prompt || 'Subtitle file' });
}

async function reviewRefresh() {
  await loadMedia();
  renderStory();
  await refreshProduction();
}

async function reviewApprove(asset) {
  try {
    await api(`/api/projects/${studio.project.id}/media/${asset.id}/approve`, {
      method: 'POST',
    });
    toast(`${REVIEW_ASSET_LABEL[asset.asset_type]} approved.`);
    await reviewRefresh();
  } catch (error) {
    toast(`Could not approve: ${error.message}`, 'error');
  }
}

async function reviewReject(asset) {
  if (!window.confirm(`Reject this ${REVIEW_ASSET_LABEL[asset.asset_type].toLowerCase()}?`)) return;
  try {
    await api(`/api/projects/${studio.project.id}/media/${asset.id}/reject`, {
      method: 'POST',
    });
    toast(`${REVIEW_ASSET_LABEL[asset.asset_type]} rejected.`);
    await reviewRefresh();
  } catch (error) {
    toast(`Could not reject: ${error.message}`, 'error');
  }
}

function reviewJump(asset) {
  const step = REVIEW_ASSET_STEP[asset.asset_type] || 'images';
  if (typeof applyFlowStep === 'function') applyFlowStep(step, { scroll: false });
  const selector = asset.character_id
    ? `#story-characters [data-character-id="${asset.character_id}"]`
    : `#story-scenes [data-scene-id="${asset.scene_id}"]`;
  const card = document.querySelector(selector);
  if (!card) return;
  const target = card.querySelector('.dialogue-row') || card;
  if (target.scrollIntoView) target.scrollIntoView({ behavior: 'smooth', block: 'center' });
  target.classList.add('is-flash');
  setTimeout(() => target.classList.remove('is-flash'), 2000);
}

function reviewRow(asset) {
  return el('div', { class: 'prod-review-row' }, [
    reviewPreview(asset),
    el('div', { class: 'prod-review-copy' }, [
      el('strong', { text: `${REVIEW_ASSET_LABEL[asset.asset_type]} · ${reviewAssetName(asset)}` }),
      el('span', { class: 'muted small', text: asset.provider || '' }),
    ]),
    el('div', { class: 'prod-review-actions' }, [
      el('button', {
        class: 'btn btn-primary',
        type: 'button',
        text: 'Approve',
        onclick: () => reviewApprove(asset),
      }),
      el('button', {
        class: 'btn btn-ghost',
        type: 'button',
        text: 'Reject',
        onclick: () => reviewReject(asset),
      }),
      asset.scene_id || asset.character_id
        ? el('button', {
            class: 'btn btn-ghost',
            type: 'button',
            text: 'Go to scene',
            onclick: () => reviewJump(asset),
          })
        : null,
    ]),
  ]);
}

function renderReviewQueue() {
  const box = $('production-review');
  if (!box) return;
  const note = $('production-review-note');
  const allAssets = reviewAssets();
  const assets = allAssets.slice(0, 24);
  if (note) {
    note.textContent = allAssets.length
      ? `${allAssets.length} waiting${allAssets.length > assets.length ? ` · showing ${assets.length}` : ''}`
      : 'Clear';
  }
  if (!assets.length) {
    box.replaceChildren(
      el('p', { class: 'production-check is-good', text: 'No generated asset is waiting for review.' }),
    );
    return;
  }
  box.replaceChildren(...assets.map(reviewRow));
}

async function approveAllReview() {
  const assets = reviewAssets();
  if (!assets.length) return toast('Nothing is waiting for review.');
  if (!window.confirm(`Approve all ${assets.length} asset${assets.length === 1 ? '' : 's'}?`)) return;
  let approved = 0;
  for (const asset of assets) {
    try {
      await api(`/api/projects/${studio.project.id}/media/${asset.id}/approve`, {
        method: 'POST',
      });
      approved += 1;
    } catch (error) {
      toast(`Could not approve ${asset.id.slice(0, 8)}: ${error.message}`, 'error');
    }
  }
  toast(`Approved ${approved} asset${approved === 1 ? '' : 's'}.`);
  await reviewRefresh();
}

async function productionBulkLock(step, locked) {
  const labels = { characters: 'characters', images: 'images and clips', sound: 'sound', all: 'asset' };
  if (locked && !window.confirm(`Lock every approved ${labels[step] || step}?`)) return;
  try {
    const result = await api(`/api/projects/${studio.project.id}/locks/bulk`, {
      method: 'PUT',
      body: JSON.stringify({ step, locked }),
    });
    toast(
      result.count
        ? `${locked ? 'Locked' : 'Unlocked'} ${result.count} item${result.count === 1 ? '' : 's'}.`
        : `No ${locked ? 'approved work' : 'locks'} to ${locked ? 'lock' : 'unlock'}.`,
    );
    await loadFlow();
    if (studio.doc) renderStory();
    await refreshProduction();
  } catch (error) {
    toast(`Could not update locks: ${error.message}`, 'error');
  }
}

/* Status + asset fingerprint: enough to notice a generated or replaced asset. */
function productionAssetSignature() {
  return productionRows()
    .map((row) =>
      PRODUCTION_ASSETS.map(
        ([kind]) => {
          const cell = row[kind] || {};
          return `${kind}:${cell.status || ''}:${String(cell.asset_id || '').slice(0, 8)}`;
        },
      ).join(','),
    )
    .join('|');
}

function studioIsEditing() {
  // Re-rendering the story closes modals and drops typed text, so leave the
  // page alone while the user is working in it.
  if (document.body.classList.contains('modal-open')) return true;
  const active = document.activeElement;
  if (!active || !active.closest) return false;
  return Boolean(
    active.closest(
      '#story-scenes input, #story-scenes textarea, #story-scenes select, #story-editor input, #story-editor textarea',
    ),
  );
}

async function refreshStudioCards() {
  if (typeof loadMedia !== 'function') return;
  await loadMedia();
  if (typeof renderStory === 'function') renderStory();
}

function productionTodo() {
  const todo = {};
  for (const [kind] of PRODUCTION_ASSETS) todo[kind] = 0;
  for (const row of productionRows()) {
    for (const [kind] of PRODUCTION_ASSETS) {
      const status = row[kind] && row[kind].status;
      if (['missing', 'stale', 'review'].includes(status)) todo[kind] += 1;
    }
  }
  return todo;
}

/* One line that answers "what happens if I press Start now?". */
function renderProductionNext(run) {
  const box = $('production-next');
  if (!box) return;
  if (run && ['queued', 'running'].includes(run.status)) {
    const latest = (run.log || [])[(run.log || []).length - 1];
    const stage = run.stage ? String(run.stage).replace(/_/g, ' ') : '';
    // While a scene renders, the latest log line says exactly what is working.
    if (latest && latest.stage === run.stage && latest.message) {
      box.textContent = `${stage.charAt(0).toUpperCase() + stage.slice(1)} · ${latest.message}`;
      return;
    }
    box.textContent = stage
      ? `Working on ${stage} — later stages follow automatically.`
      : 'Working…';
    return;
  }
  if (!productionRows().length) {
    box.textContent = 'Load a script to plan the run.';
    return;
  }
  const todo = productionTodo();
  const names = { image: 'image', clip: 'clip', voice: 'voice', subtitle: 'subtitle' };
  const parts = PRODUCTION_ASSETS.filter(([kind]) => todo[kind] > 0).map(
    ([kind]) => `${todo[kind]} ${names[kind]}${todo[kind] === 1 ? '' : 's'}`,
  );
  box.textContent = parts.length
    ? `Next run: ${parts.join(' · ')}`
    : 'Everything current — Start will re-export the film.';
}

function renderProductionDetails(run) {
  const box = $('production-details');
  const note = $('production-details-note');
  if (!box) return;
  if (!run) {
    box.replaceChildren(el('p', { class: 'muted small', text: 'No run yet.' }));
    if (note) note.textContent = '';
    return;
  }
  const when = (value) => {
    if (!value) return '—';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
  };
  const rows = [
    ['Run', run.id ? run.id.slice(0, 8) : '—'],
    ['Status', PRODUCTION_RUN_LABEL[run.status] || run.status || '—'],
    ['Stage', run.stage || '—'],
    ['Started', when(run.created_at)],
    ['Finished', when(run.finished_at)],
  ];
  if (run.job_id) rows.push(['Job', run.job_id.slice(0, 8)]);
  if (run.error) rows.push(['Error', run.error]);
  if (note) note.textContent = run.stage ? `Stage · ${run.stage}` : '';
  box.replaceChildren(
    ...rows.flatMap(([key, value]) => [
      el('dt', { text: key }),
      el('dd', { text: value }),
    ]),
  );
}

const PRODUCTION_STAGE_LABEL = {
  references: 'References',
  images: 'Images',
  clips: 'Clips',
  voice: 'Voice',
  subtitles: 'Subtitles',
  music: 'Music',
  validate: 'Validation',
  export: 'Export',
};

/* What the last run actually changed. This is the post-run answer, so it only
   appears once a run has stopped; live progress stays in the overview. */
function renderProductionDelta(run) {
  const fold = $('production-delta-fold');
  const box = $('production-delta');
  const note = $('production-delta-note');
  if (!fold || !box) return;
  const summary = studio.production && studio.production.summary;
  const active = Boolean(run && ['queued', 'running'].includes(run.status));
  if (!summary || active) {
    fold.hidden = true;
    box.replaceChildren();
    if (note) note.textContent = '';
    return;
  }
  fold.hidden = false;
  const seconds = Number(summary.duration_sec);
  const took = Number.isFinite(seconds) ? ` · ${formatDuration(seconds * 1000)}` : '';
  if (note) {
    note.textContent = `${PRODUCTION_RUN_LABEL[summary.status] || summary.status}${took}`;
  }
  const counts = [
    ['generated', 'new', 'is-good'],
    ['reused', 'reused', ''],
    ['skipped', 'skipped', ''],
    ['failed', 'failed', 'is-bad'],
  ].filter(([key]) => Number(summary[key]) > 0);
  const parts = [];
  if (counts.length) {
    parts.push(
      el(
        'div',
        { class: 'prod-delta-counts' },
        counts.map(([key, label, kind]) =>
          el('span', {
            class: `prod-delta-count ${kind}`.trim(),
            text: `${summary[key]} ${label}`,
          }),
        ),
      ),
    );
  }
  const stageRows = (summary.stages || [])
    .filter((stage) => ['generated', 'reused', 'skipped', 'failed'].some((key) => stage[key]))
    .map((stage) => {
      const label = PRODUCTION_STAGE_LABEL[stage.stage] || stage.stage;
      const bits = [];
      if (stage.generated) bits.push(`${stage.generated} new`);
      if (stage.reused) bits.push(`${stage.reused} reused`);
      if (stage.skipped) bits.push(`${stage.skipped} skipped`);
      if (stage.failed) bits.push(`${stage.failed} failed`);
      return el('p', {
        class: `prod-delta-stage${stage.failed ? ' is-bad' : ''}`,
        text: `${label} · ${bits.join(' · ')}`,
      });
    });
  if (stageRows.length) parts.push(...stageRows);
  if (summary.export && summary.export.url) {
    parts.push(
      el('div', { class: 'prod-delta-finish' }, [
        el('a', {
          class: 'btn btn-primary',
          href: summary.export.url,
          target: '_blank',
          rel: 'noopener',
          text: 'Open finished film',
          title: summary.export.file_path || 'Open the exported MP4',
        }),
        el('span', {
          class: 'muted small',
          text: summary.export.verified ? 'Export verified' : 'Export written — verification has issues',
        }),
      ]),
    );
  } else {
    parts.push(
      el('p', {
        class: 'muted small',
        text:
          summary.status === 'completed'
            ? 'This run finished without a new export.'
            : 'The run stopped before a finished film was written.',
      }),
    );
  }
  box.replaceChildren(...parts);
}

/* The short review before a run: story, script lock, persona voices, tested
   dialogue. Every open row offers the place that fixes it. */
function renderProductionPreflight() {
  const box = $('production-preflight');
  const note = $('production-preflight-note');
  if (!box) return;
  const preflight = studio.production && studio.production.preflight;
  if (!preflight) {
    if (note) note.textContent = '';
    box.replaceChildren(el('p', { class: 'muted small', text: 'Reading the pre-flight…' }));
    return;
  }
  const checks = preflight.checks || [];
  if (note) {
    const ready = checks.filter((check) => check.ok).length;
    note.textContent = `${ready}/${checks.length} ready`;
    note.classList.toggle('is-bad', !preflight.ready);
  }
  box.replaceChildren(
    ...checks.map((check) =>
      el('div', { class: `prod-preflight-row${check.ok ? ' is-good' : ' is-bad'}` }, [
        el('span', { class: 'prod-preflight-state', text: check.ok ? '✓' : '!' }),
        el('span', {
          class: 'prod-preflight-text',
          text: `${check.title} · ${check.detail}`,
        }),
        preflightAction(check),
      ]),
    ),
  );
}

function preflightOpen(step) {
  productionOpen(false);
  if (typeof applyFlowStep === 'function' && step) applyFlowStep(step);
}

async function preflightLockScript() {
  if (typeof setLock !== 'function') return;
  await setLock('script', '', true);
  await refreshProduction();
}

function preflightAction(check) {
  if (check.ok) return null;
  if (check.id === 'script') {
    return el('button', {
      class: 'btn',
      type: 'button',
      text: 'Lock script',
      title: 'Lock the screenplay so casting, images and clips are built from fixed text',
      onclick: preflightLockScript,
    });
  }
  const labels = { story: 'Open story', voices: 'Open characters', dialogue: 'Open script' };
  return el('button', {
    class: 'btn',
    type: 'button',
    text: labels[check.id] || 'Open',
    onclick: () => preflightOpen(check.action),
  });
}

function renderProduction() {
  const data = studio.production;
  renderLipsyncPanel();
  renderProductionRail();
  renderReviewQueue();
  const summary = $('production-summary');
  if (!data || !summary) return;
  const run = data.run;
  const validation = data.validation || {};
  const cells = productionProgress();

  const pill = $('production-status-pill');
  if (pill) {
    const key = run ? run.status : 'idle';
    pill.textContent = run ? PRODUCTION_RUN_LABEL[run.status] || run.status : 'Idle';
    pill.className = `prod-status is-${key}`;
  }
  const bar = $('production-progress');
  const fill = $('production-progress-fill');
  if (fill) fill.style.width = `${cells.percent}%`;
  if (bar) bar.setAttribute('aria-valuenow', String(cells.percent));
  const percent = $('production-percent');
  if (percent) {
    percent.textContent = `${cells.percent}%`;
    percent.title = `${cells.done}/${cells.total} assets ready`;
  }

  const counts = $('production-counts');
  if (counts) {
    const rows = productionRows();
    counts.replaceChildren(
      ...PRODUCTION_ASSETS.map(([kind, label]) => {
        const applicable = rows.filter(
          (row) => row[kind] && row[kind].status && row[kind].status !== 'not_applicable',
        );
        const approved = applicable.filter((row) => row[kind].status === 'approved').length;
        return el('span', {
          class: 'prod-count',
          title: `${label} approved`,
          text: `${label} ${approved}/${applicable.length}`,
        });
      }),
      el('span', { class: 'prod-count is-total', text: `${cells.done}/${cells.total} ready` }),
    );
  }

  const stage = run && run.stage ? run.stage.charAt(0).toUpperCase() + run.stage.slice(1) : '';
  summary.textContent = run
    ? `${PRODUCTION_RUN_LABEL[run.status] || run.status}${stage ? ` · ${stage}` : ''}`
    : 'No run yet. Start production to run only the missing or stale work.';
  const error = $('production-error');
  if (error) {
    error.hidden = !(run && run.error);
    error.textContent = (run && run.error) || '';
  }
  renderProductionNext(run);
  renderProductionDelta(run);
  renderProductionDetails(run);
  renderProductionPreflight();
  const toggle = $('production-toggle');
  const cancel = $('production-cancel');
  const running = Boolean(run && (run.status === 'running' || run.status === 'queued'));
  const resumable = Boolean(
    run && ['paused', 'failed', 'cancelled'].includes(run.status),
  );
  const blockers = productionGateBlockers();
  const gateNote = $('production-gate');
  if (gateNote) {
    gateNote.hidden = !(blockers.length && !running && !resumable);
    gateNote.textContent = blockers.length
      ? `Start is blocked — ${productionGateHint(blockers)}.`
      : '';
  }
  const flowStart = $('flow-pipeline');
  if (flowStart) {
    flowStart.disabled = false;
    flowStart.title = 'Open full production — the one place that starts a run';
  }
  // One button does the whole lifecycle: Start, then Pause while it runs, and
  // Resume the same run when it is held or stopped. Only a fresh Start is gated.
  if (toggle) {
    toggle.disabled = !running && !resumable && blockers.length > 0;
    toggle.textContent = running ? 'Pause' : resumable ? 'Resume' : 'Start production';
    toggle.classList.toggle('btn-primary', !running);
    toggle.dataset.action = running ? 'pause' : resumable ? 'resume' : 'start';
    toggle.title = running
      ? 'Hold the run at its next step; a clip already rendering finishes first'
      : resumable
        ? 'Continue the last run from where it stopped'
        : blockers.length
          ? `Start blocked — ${productionGateHint(blockers)}`
          : 'Run every missing or stale stage, then export';
  }
  if (cancel) cancel.disabled = !running;
  renderProductionChecks(validation);
  renderProductionLog(run);
  renderProductionChecklist(data.checklist);
}

function pipelineWire() {
  const start = $('flow-pipeline');
  if (start && !start.dataset.wired) {
    start.dataset.wired = '1';
    start.addEventListener('click', () => productionOpen(true));
  }
  const toggle = $('production-toggle');
  if (toggle && !toggle.dataset.wired) {
    toggle.dataset.wired = '1';
    toggle.addEventListener('click', () => {
      const action = toggle.dataset.action || 'start';
      if (action === 'pause') return productionPause();
      return productionStart({ resume: action === 'resume' });
    });
  }
  const buttons = [
    ['production-cancel', productionCancel],
    ['production-refresh', refreshProduction],
    ['production-approve-all', approveAllReview],
  ];
  for (const [id, handler] of buttons) {
    const button = $(id);
    if (button && !button.dataset.wired) {
      button.dataset.wired = '1';
      button.addEventListener('click', handler);
    }
  }
  for (const button of document.querySelectorAll('[data-lock-step]')) {
    if (button.dataset.wired) continue;
    button.dataset.wired = '1';
    button.addEventListener('click', () => productionBulkLock(button.dataset.lockStep, true));
  }
  const unlockAll = document.querySelector('[data-unlock-all]');
  if (unlockAll && !unlockAll.dataset.wired) {
    unlockAll.dataset.wired = '1';
    unlockAll.addEventListener('click', () => productionBulkLock('all', false));
  }
  const open = $('production-rail');
  if (open && !open.dataset.wired) {
    open.dataset.wired = '1';
    open.addEventListener('click', () => productionOpen(true));
  }
  const close = $('production-close');
  if (close && !close.dataset.wired) {
    close.dataset.wired = '1';
    close.addEventListener('click', () => productionOpen(false));
  }
  if (!pipelineWire.escapeWired) {
    pipelineWire.escapeWired = true;
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && PRODUCTION.open) productionOpen(false);
    });
  }
  // A drawer belongs to the studio: leaving it closes the drawer.
  if (typeof showView === 'function' && !showView.productionWrapped) {
    const original = showView;
    const wrapped = (name) => {
      if (name === 'dashboard' && PRODUCTION.open) productionOpen(false);
      return original(name);
    };
    wrapped.productionWrapped = true;
    window.showView = wrapped;
  }
  // Reading production as soon as a project opens keeps the rail ring right even
  // if the flow reload finishes first.
  if (typeof openStoryStudio === 'function' && !openStoryStudio.productionWrapped) {
    const openOriginal = openStoryStudio;
    const openWrapped = async (...args) => {
      // The studio is visible before the first read finishes: say so on the rail.
      PRODUCTION.loading = true;
      PRODUCTION.signature = '';
      renderProductionRail();
      const result = await openOriginal(...args);
      await refreshProduction();
      return result;
    };
    openWrapped.productionWrapped = true;
    window.openStoryStudio = openWrapped;
  }
  // The studio reloads flow state on every project open; keep the panel in sync.
  if (typeof loadFlow === 'function' && !loadFlow.productionWrapped) {
    const original = loadFlow;
    const wrapped = async (...args) => {
      const result = await original(...args);
      refreshProduction();
      return result;
    };
    wrapped.productionWrapped = true;
    loadFlow = wrapped;
  }
}

window.addEventListener('DOMContentLoaded', () => {
  pipelineWire();
  refreshProduction();
});
