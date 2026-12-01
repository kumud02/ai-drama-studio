/* Guided flow: step navigation, asset locks, engine inventory and lip-sync.
   Loaded after story.js; uses its global `studio` and helpers from app.js. */

const FLOW_STEP_IDS = [
  'story',
  'script',
  'characters',
  'images',
  'sound',
  'preview',
  'render',
];

Object.assign(studio, {
  flow: null,
  flowStep: 'story',
  locks: new Set(),
  capabilities: null,
  lipsyncProviders: [],
});

function lockKey(kind, target = '') {
  return `${kind}:${target}`;
}

function isLocked(kind, target = '') {
  return studio.locks.has(lockKey(kind, target));
}

function disableFields(root) {
  if (!root) return;
  for (const node of root.querySelectorAll('input, textarea, select')) {
    if (node.closest('.btn-lock')) continue;
    node.disabled = true;
  }
  for (const node of root.querySelectorAll('button')) {
    if (node.classList.contains('btn-lock')) continue;
    if (node.closest('.card-actions') || node.closest('.save-bar')) node.disabled = true;
  }
  root.classList.add('is-readonly');
}

function readOnlyNote(text) {
  return el('p', { class: 'muted small readonly-note', text });
}

function lockButton(kind, target = '', label = '') {
  const locked = isLocked(kind, target);
  return el('button', {
    class: `btn btn-lock${locked ? ' is-locked' : ''}`,
    type: 'button',
    title: locked
      ? 'Unlock this asset so it can be regenerated or replaced'
      : 'Lock this asset: it cannot be replaced or deleted until unlocked',
    text: label
      ? locked
        ? `🔒 ${label} locked`
        : `🔓 Lock ${label.toLowerCase()}`
      : locked
        ? '🔒 Locked'
        : '🔓 Lock',
    onclick: async (event) => {
      event.stopPropagation();
      await setLock(kind, target, !locked);
    },
  });
}

async function setLock(kind, target, locked) {
  try {
    await api(`/api/projects/${studio.project.id}/locks`, {
      method: 'PUT',
      body: JSON.stringify({ kind, target_id: target, locked }),
    });
    toast(locked ? 'Locked. It will not be replaced.' : 'Unlocked.');
    await loadFlow();
    if (studio.doc) renderStory();
  } catch (error) {
    toast(error.message, 'error');
  }
}

/* ------------------------------------------------------------------ flow */

async function loadFlow() {
  if (!studio.project) return;
  try {
    const data = await api(`/api/projects/${studio.project.id}/flow`);
    studio.flow = data;
    studio.locks = new Set((data.locks || []).map((lock) => lockKey(lock.kind, lock.target_id)));
    const fromHash = (window.location.hash || '').replace('#step-', '');
    const wanted = FLOW_STEP_IDS.includes(fromHash)
      ? fromHash
      : FLOW_STEP_IDS.includes(studio.flowStep)
        ? studio.flowStep
        : data.current;
    applyFlowStep(wanted, { scroll: FLOW_STEP_IDS.includes(fromHash) });
  } catch (error) {
    toast(`Could not load the guided flow: ${error.message}`, 'error');
  }
}

function renderFlowNav() {
  const nav = $('flow-steps');
  if (!nav || !studio.flow) return;
  nav.replaceChildren(
    ...studio.flow.steps.map((step, index) => {
      const classes = ['flow-step'];
      if (step.id === studio.flowStep) classes.push('active');
      if (step.done) classes.push('done');
      // Done but not ready means production has an open review or a stale asset:
      // show it as amber instead of a green check.
      if (step.done && !step.ready) classes.push('review');
      if (step.stale) classes.push('stale');
      if (step.locked) classes.push('locked');
      if (step.blocked) classes.push('blocked');
      if (step.optional) classes.push('optional');
      const note = step.note ? ` · ${step.note}` : '';
      const reason = step.blocked_reason ? `\n${step.blocked_reason}` : '';
      return el(
        'button',
        {
          class: classes.join(' '),
          type: 'button',
          title: `${step.optional ? 'Optional · ' : ''}${step.description}\n${step.stats}${note}${reason}`,
          onclick: () => applyFlowStep(step.id),
        },
        [
          el('span', {
            class: 'flow-step-index',
            text: step.blocked
              ? '!'
              : step.done && !step.ready
                ? '!'
                : step.locked
                  ? '🔒'
                  : step.done
                    ? '✓'
                    : step.optional
                      ? '○'
                      : String(index + 1),
          }),
          el('span', { class: 'flow-step-title', text: step.title }),
          el('span', { class: 'flow-step-stats', text: `${step.stats}${note}` }),
        ],
      );
    }),
  );

  const next = $('flow-next');
  if (next) {
    const checks = (studio.flow.preflight && studio.flow.preflight.checks) || [];
    const open = checks.filter((check) => !check.ok);
    const ready = checks.length - open.length;
    const pending = studio.flow.steps.filter((step) => !step.optional && !step.ready);
    if (open.length) {
      next.textContent = `Preflight ${ready}/${checks.length} · ${open[0].title}: ${open[0].detail}` +
        (open.length > 1 ? ` · +${open.length - 1} more` : '');
    } else if (pending.length) {
      next.textContent = `Preflight ${checks.length}/${checks.length} ready · ${pending[0].title}: ${pending[0].note || pending[0].stats}`;
    } else {
      next.textContent = 'All steps ready — every required asset is current.';
    }
    next.title = open.length
      ? open.map((check) => `${check.title}: ${check.detail}`).join('\n')
      : pending.map((step) => `${step.title}: ${step.note || step.stats}`).join('\n');
    next.classList.toggle('is-warn', Boolean(open.length || pending.length));
  }

  const action = studio.flow.next_action;
  const button = $('flow-next-btn');
  if (button) {
    button.textContent = action ? `${action.label} →` : 'All steps ready';
    button.disabled = !action;
    button.title = action
      ? action.detail || 'Do the next action production recommends'
      : 'Every step is ready';
  }
  renderDialogueReview();
  if (typeof refreshBatchButtons === 'function') refreshBatchButtons();
}

function applyFlowStep(id, options = {}) {
  if (typeof closeDtModal === 'function') closeDtModal();
  studio.flowStep = FLOW_STEP_IDS.includes(id) ? id : 'story';
  document.body.dataset.flowStep = studio.flowStep;
  for (const node of document.querySelectorAll('[data-steps]')) {
    node.hidden = !node.dataset.steps.split(',').includes(studio.flowStep);
  }
  renderEngineStrip();
  renderFlowNav();
  const active = document.querySelector('.flow-step.active');
  if (active && active.scrollIntoView) {
    active.scrollIntoView({ block: 'nearest', inline: 'center', behavior: 'smooth' });
  }
  // Jump to the exact place in the page, and keep it in the URL.
  if (options.scroll !== false) {
    const firstPanel = [...document.querySelectorAll('[data-steps]')].find((node) => !node.hidden);
    const anchor = firstPanel || $('story-studio');
    if (anchor && anchor.scrollIntoView) {
      anchor.scrollIntoView({ behavior: 'auto', block: 'start' });
    }
  }
  try {
    history.replaceState(null, '', `#step-${studio.flowStep}`);
  } catch (error) {
    /* hash update is cosmetic */
  }
}

/* The backend decides the next action. For a lock the button can do it; for
   the rest it opens the exact step that owns the work, never a blind tab. */
async function runFlowNext() {
  const action = studio.flow && studio.flow.next_action;
  if (!action) return;
  const button = $('flow-next-btn');
  if (action.kind === 'lock_script') {
    if (button) button.disabled = true;
    try {
      await setLock('script', '', true);
    } finally {
      if (button && button.isConnected) button.disabled = false;
    }
    return;
  }
  applyFlowStep(action.step || studio.flow.current);
  if (action.kind === 'generate_story') {
    const idea = $('story-idea');
    if (idea) idea.focus({ preventScroll: true });
    return;
  }
  if (action.kind === 'review_dialogue') {
    openDialogueReview();
    return;
  }
}

/* A project-wide review list: every line whose take is missing, made from an
   older screenplay line, or made from a different accepted spoken version. */
function dialogueReviewItems() {
  const checks = (studio.flow && studio.flow.preflight && studio.flow.preflight.checks) || [];
  const dialogue = checks.find((check) => check.id === 'dialogue');
  return (dialogue && dialogue.items) || [];
}

function renderDialogueReview() {
  const button = $('dialogue-review-btn');
  const fold = $('dialogue-review-fold');
  const list = $('dialogue-review-list');
  const note = $('dialogue-review-note');
  if (!button || !fold || !list) return;
  const items = dialogueReviewItems();
  button.hidden = !items.length;
  fold.hidden = !items.length;
  if (!items.length) {
    list.replaceChildren();
    if (note) note.textContent = '';
    return;
  }
  button.textContent = `Review ${items.length} untested line${items.length === 1 ? '' : 's'}`;
  button.title = 'Open every dialogue line that still needs a fresh take';
  if (note) note.textContent = `${items.length} line${items.length === 1 ? '' : 's'} need a take`;
  list.replaceChildren(
    ...items.map((item) =>
      el('div', { class: 'dialogue-review-row' }, [
        el('div', { class: 'dialogue-review-copy' }, [
          el('strong', {
            text: `Scene ${item.scene_order} · ${item.scene_title}`,
          }),
          el('span', {
            class: 'muted small',
            text: `${item.character_name || 'Narrator'} · line ${item.line_index + 1} · ${item.reason}`,
          }),
          el('p', { text: `“${item.text || '(empty line)'}”` }),
        ]),
        el('button', {
          class: 'btn',
          type: 'button',
          text: 'Open line',
          onclick: () => goToDialogueLine(item.scene_id, item.line_index),
        }),
      ]),
    ),
  );
}

function openDialogueReview() {
  const fold = $('dialogue-review-fold');
  if (!fold) return;
  fold.hidden = false;
  fold.open = true;
  renderDialogueReview();
  if (fold.scrollIntoView) fold.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

function goToDialogueLine(sceneId, index) {
  applyFlowStep('script', { scroll: false });
  studio.scriptSceneId = sceneId;
  const select = $('script-scene-select');
  if (select && [...select.options].some((option) => option.value === sceneId)) {
    select.value = sceneId;
  }
  if (typeof focusScriptScene === 'function') focusScriptScene();
  const card = [...document.querySelectorAll('#story-scenes [data-scene-id]')].find(
    (node) => node.dataset.sceneId === sceneId,
  );
  const row = card && card.querySelector(`.dialogue-row[data-line-index="${index}"]`);
  const target = row || card;
  if (!target) return;
  if (target.scrollIntoView) target.scrollIntoView({ behavior: 'smooth', block: 'center' });
  target.classList.add('is-flash');
  setTimeout(() => target.classList.remove('is-flash'), 2000);
}

function gotoPreviousStep() {
  const index = FLOW_STEP_IDS.indexOf(studio.flowStep);
  if (index > 0) applyFlowStep(FLOW_STEP_IDS[index - 1]);
}

/* ------------------------------------------------------------ engines */

function engineChip(label, engines) {
  const list = engines || [];
  const usable = list.filter((engine) => engine.available !== false);
  // Real engines first; mock providers are fallbacks, not the headline.
  const priority = (engine) =>
    engine.id === 'voicestudio' ? 0 : engine.id === 'mock' ? 2 : 1;
  const ranked = [...usable].sort((a, b) => priority(a) - priority(b));
  const names = ranked.map((engine) => engine.name).slice(0, 2).join(' + ');
  const hint = list.map((engine) => `${engine.name}: ${engine.detail || ''}`).join('\n');
  return el('span', {
    class: `engine-chip${usable.length ? '' : ' off'}`,
    title: hint,
    text: `${label}: ${names || 'none'}`,
  });
}

/* Which engines belong to each guided step. Only these are shown, so the strip
   answers "what can this page run?" instead of listing the whole machine. */
const STEP_ENGINES = {
  story: [['Story', 'text']],
  script: [],
  characters: [['Images', 'images']],
  images: [
    ['Images', 'images'],
    ['Video', 'video'],
  ],
  sound: [
    ['Voice', 'voice'],
    ['Lip sync', 'lipsync'],
  ],
  render: [['Render', 'assembly']],
};

function renderEngineStrip() {
  const box = $('flow-engines');
  if (!box) return;
  if (!studio.capabilities) {
    box.replaceChildren(el('span', { class: 'engine-chip off', text: 'Reading engines…' }));
    return;
  }
  const defs = STEP_ENGINES[studio.flowStep] || [];
  if (!defs.length) {
    // Script and preview generate nothing: they review what already exists.
    const notes = {
      script: 'No engine — review the screenplay, then lock it.',
      preview: 'No engine — plays the scene from its own takes.',
    };
    box.replaceChildren(
      el('span', {
        class: 'engine-chip is-note',
        text: notes[studio.flowStep] || 'No engine on this step.',
      }),
    );
    return;
  }
  box.replaceChildren(
    ...defs.map(([label, key]) =>
      engineChip(label, key === 'assembly' ? [studio.capabilities.assembly] : studio.capabilities[key]),
    ),
  );
}

async function loadCapabilities() {
  if (!studio.project) return;
  try {
    const caps = await api(`/api/projects/${studio.project.id}/capabilities`);
    studio.capabilities = caps;
    studio.lipsyncProviders = caps.lipsync || [];
    renderEngineStrip();
  } catch (error) {
    // Engine inventory is informative only; the flow still works without it.
  }
}

/* ------------------------------------------------------------ lip sync */

/* Jump from a checklist or Sound-step row to the scene's lip-sync box. The scene
   cards are visible on the `sound` step, so switch there, then highlight the
   slot. The box itself (and its import/approve flow) stays where it was. */
function goToSceneLipsync(sceneId) {
  if (!sceneId) return;
  applyFlowStep('sound', { scroll: false });
  const card = [...document.querySelectorAll('#story-scenes [data-scene-id]')].find(
    (node) => node.dataset.sceneId === sceneId,
  );
  if (!card) {
    toast(`Could not find ${sceneId} on screen — reload the project.`, 'error');
    return;
  }
  const target = card.querySelector('.scene-lipsync') || card;
  if (target.scrollIntoView) target.scrollIntoView({ behavior: 'smooth', block: 'center' });
  target.classList.add('is-flash');
  setTimeout(() => target.classList.remove('is-flash'), 2000);
}

function lipsyncAssets(sceneId) {
  return (studio.mediaByScene[sceneId] || []).filter(
    (asset) => asset.asset_type === 'scene_lipsync',
  );
}

function lipsyncSlot(scene) {
  const assets = lipsyncAssets(scene.id);
  const approved = assets.find((asset) => asset.status === 'approved');
  const shown = approved || assets[0];
  const providers = (studio.lipsyncProviders || []).filter((provider) => provider.available);
  const select = el('select', { class: 'mini-select', title: 'Lip-sync engine' });
  for (const provider of providers.length ? providers : [{ id: 'manual', name: 'Manual handoff' }]) {
    select.appendChild(el('option', { value: provider.id, text: provider.name }));
  }
  const picker = el('input', { type: 'file', accept: 'video/mp4,video/quicktime,video/webm' });
  picker.addEventListener('change', (event) => importLipsync(scene, event.target.files[0]));
  const locked = isLocked('clip', scene.id);

  return el('div', { class: 'media-slot scene-audio scene-lipsync' }, [
    el('div', { class: 'media-head' }, [
      el('strong', { text: 'Lip sync' }),
      statusBadge(shown),
      lockButton('clip', scene.id),
    ]),
    shown
      ? el('video', {
          class: 'media-thumb',
          src: shown.url,
          controls: 'controls',
          preload: 'metadata',
        })
      : el('div', {
          class: 'media-thumb empty-thumb',
          text: 'No lip-synced clip yet',
        }),
    el('p', {
      class: 'muted small',
      text: 'Done outside the app today: sync the approved clip with its narration, then import the MP4. It replaces the clip in the final render.',
    }),
    select,
    el('div', { class: 'card-actions' }, [
      el('button', {
        class: 'btn',
        type: 'button',
        text: 'Prepare lip sync',
        disabled: locked ? 'disabled' : null,
        onclick: () => prepareLipsync(scene, select.value),
      }),
      el('label', { class: 'btn file-btn' }, [
        el('span', { text: 'Import synced clip' }),
        picker,
      ]),
      shown && shown.status !== 'approved'
        ? el('button', {
            class: 'btn btn-primary',
            type: 'button',
            text: 'Approve',
            onclick: () => approveAsset(shown),
          })
        : null,
      shown
        ? el('button', {
            class: 'btn btn-danger',
            type: 'button',
            text: 'Delete',
            disabled: locked ? 'disabled' : null,
            onclick: () => deleteAsset(shown),
          })
        : null,
    ]),
  ]);
}

async function generateAllLipsync() {
  const available = (studio.lipsyncProviders || []).filter((provider) => provider.available);
  const provider = available.length ? available[0].id : 'manual';
  const regenerate = typeof batchAllDone === 'function' && batchAllDone('lipsync');
  $('job-bar').hidden = false;
  $('job-message').textContent = regenerate
    ? 'Re-syncing every scene from the first scene…'
    : 'Syncing every scene that still needs lip sync…';
  $('job-detail').textContent = available.length ? available[0].name : 'manual handoff';
  try {
    const response = await api(`/api/projects/${studio.project.id}/lipsync/batch`, {
      method: 'POST',
      body: JSON.stringify({ provider, only_missing: !regenerate }),
    });
    if (!response.job_id) {
      // Manual handoff: nothing can be generated here, so say so plainly.
      $('job-bar').hidden = true;
      toast(
        response.detail ||
          `Sync ${response.scene_ids.length} clip(s) outside the app, then import each MP4.`,
      );
      return;
    }
    toast(`${response.scene_ids.length} scene(s) queued for lip sync.`);
    watchJob(response.job_id, 1500)
      .then(async () => {
        await loadMedia();
        await loadFlow();
        renderStory();
        if (typeof refreshProduction === 'function') await refreshProduction();
        toast('Lip-synced clips ready — review them, then approve.');
      })
      .catch(async (error) => {
        $('job-bar').hidden = true;
        toast(
          error.job ? error.message : `Lost track of the batch: ${error.message}`,
          'error',
        );
        await loadMedia();
        renderStory();
      });
  } catch (error) {
    $('job-bar').hidden = true;
    toast(`Could not start the batch: ${error.message}`, 'error');
  }
}

async function prepareLipsync(scene, provider) {
  try {
    const created = await api(`/api/projects/${studio.project.id}/lipsync/jobs`, {
      method: 'POST',
      body: JSON.stringify({ scene_id: scene.id, provider }),
    });
    const warnings = (created.job.result.warnings || []).join(' ');
    toast(
      `Lip-sync job ready for ${scene.id}.${warnings ? ` ${warnings}` : ''} Generate the synced clip, then import it.`,
      warnings ? 'error' : 'info',
    );
  } catch (error) {
    toast(error.message, 'error');
  }
}

async function importLipsync(scene, file) {
  if (!file) return;
  const query = new URLSearchParams({ scene_id: scene.id, filename: file.name });
  try {
    const response = await fetch(
      `/api/projects/${studio.project.id}/lipsync/import?${query.toString()}`,
      {
        method: 'POST',
        body: file,
        headers: { 'Content-Type': file.type || 'application/octet-stream' },
      },
    );
    if (!response.ok) {
      const data = await response.json().catch(() => null);
      throw new Error(data && data.detail ? formatDetail(data.detail) : `HTTP ${response.status}`);
    }
    toast('Lip-synced clip imported. Approve it to use it in the render.');
    await loadMedia();
    await loadFlow();
    renderStory();
  } catch (error) {
    toast(`Import failed: ${error.message}`, 'error');
  }
}


async function deleteAllAssets() {
  const ok = window.confirm(
    'Delete every generated asset in this project?\n\nLocked assets and exported videos are kept.',
  );
  if (!ok) return;
  try {
    const result = await api(`/api/projects/${studio.project.id}/media`, { method: 'DELETE' });
    const kept = result.skipped_locked.length
      ? ` ${result.skipped_locked.length} locked asset(s) kept.`
      : '';
    toast(`Deleted ${result.deleted} asset(s).${kept} Exports were kept.`);
    await loadMedia();
    await loadFlow();
    if (studio.doc) renderStory();
  } catch (error) {
    toast(`Delete failed: ${error.message}`, 'error');
  }
}

function wireFlow() {
  $('flow-back').addEventListener('click', gotoPreviousStep);
  $('flow-next-btn').addEventListener('click', runFlowNext);
  $('flow-delete').addEventListener('click', deleteAllAssets);
  const allLipsync = $('all-lipsync-btn');
  if (allLipsync) allLipsync.addEventListener('click', generateAllLipsync);
  const dialogueReview = $('dialogue-review-btn');
  if (dialogueReview) dialogueReview.addEventListener('click', openDialogueReview);
  $('flow-reload').addEventListener('click', async () => {
    await loadFlow();
    await loadCapabilities();
    if (studio.doc) renderStory();
  });
}

/* story.js finishes wiring before this file is parsed, so bind here. */
if (document.getElementById('flow-back')) {
  wireFlow();
}
