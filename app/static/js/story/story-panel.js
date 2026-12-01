/* Story Studio module: story models, generation and the story step.
   Split out of story.js; the entry module wires the page together. */

import { loadDialogue } from './dialogue.js';
import { closeDtModal } from './drawthings.js';
import { persistDraft, refreshStorySaveState, renderCharacters, renderScenes } from './editing.js';
import { refreshProject, runJob } from './media-actions.js';
import { refreshNaturalizeModal } from './naturalize-modal.js';
import { loadMedia, refreshBatchButtons } from './scene-panels.js';
import { MODEL_KEY, studio } from './state.js';
import { syncStyleSelect } from './style-nav.js';

/* ---------------------------------------------------------------- models */

export const PROVIDER_KEY = 'ai-drama-studio:story-provider';

export async function loadModels() {
  const providerSelect = $('story-provider');
  try {
    const data = await api('/api/story/providers');
    studio.storyProviders = data.providers || [];
    providerSelect.replaceChildren();
    const available = new Set();
    for (const provider of studio.storyProviders) {
      if (provider.available) available.add(provider.id);
      const attrs = {
        value: provider.id,
        text: provider.available ? provider.name : `${provider.name} — unavailable`,
      };
      // Only set the attribute when true: setAttribute('disabled', false) disables too.
      if (!provider.available) attrs.disabled = 'disabled';
      providerSelect.appendChild(el('option', attrs));
    }
    const saved = localStorage.getItem(PROVIDER_KEY);
    const fallback = available.has('ollama') ? 'ollama' : available.has('mock') ? 'mock' : '';
    providerSelect.value = saved && available.has(saved) ? saved : fallback;
    fillStoryModels();
  } catch (error) {
    toast(`Could not list story providers: ${error.message}`, 'error');
  }
}

function currentProvider() {
  const select = $('story-provider');
  if (!select) return null;
  return studio.storyProviders.find((item) => item.id === select.value) || null;
}

export function fillStoryModels() {
  const select = $('story-model');
  const note = $('story-provider-note');
  const provider = currentProvider();
  select.replaceChildren();
  if (!provider) {
    if (note) note.textContent = '';
    return;
  }
  const models = provider.models && provider.models.length
    ? provider.models
    : [provider.default_model].filter(Boolean);
  for (const name of models) select.appendChild(el('option', { value: name, text: name }));
  const savedKey = `${MODEL_KEY}:${provider.id}`;
  const saved = localStorage.getItem(savedKey);
  select.value =
    saved && [...select.options].some((option) => option.value === saved)
      ? saved
      : provider.default_model || models[0] || '';
  if (note) {
    const parts = [provider.pricing];
    if (provider.key_env) {
      parts.push(provider.key_present ? `key detected (${provider.key_env})` : `set ${provider.key_env} in .env`);
    }
    parts.push(provider.detail);
    note.textContent = parts.join(' · ');
  }
}

export async function testModel() {
  const provider = $('story-provider').value;
  const model = $('story-model').value;
  const button = $('test-model-btn');
  button.disabled = true;
  try {
    const result = await api('/api/story/providers/test', {
      method: 'POST',
      body: JSON.stringify({ provider, model, project_id: studio.project ? studio.project.id : null }),
    });
    toast(
      result.ok ? result.detail || 'Provider responds.' : result.detail,
      result.ok ? 'info' : 'error',
    );
  } catch (error) {
    toast(error.message, 'error');
  } finally {
    button.disabled = false;
  }
}

/* ------------------------------------------------------------ generation */

export async function rewriteUnlockedScenes() {
  if (!studio.project || !studio.doc) return;
  const provider = $('story-provider').value;
  const model = $('story-model').value;
  if (!model) {
    toast('Pick a model first.', 'error');
    return;
  }
  try {
    await persistDraft();
  } catch (error) {
    toast(`Could not save the character profiles: ${error.message}`, 'error');
    return;
  }
  const instruction = ($('rewrite-instruction').value || '').trim();
  const button = $('rewrite-scenes-btn');
  button.disabled = true;
  $('job-bar').hidden = false;
  $('job-message').textContent = 'Rewriting unlocked scenes…';
  $('job-detail').textContent = 'Locked scenes are kept exactly as they are.';
  try {
    const response = await api(`/api/projects/${studio.project.id}/story/rewrite`, {
      method: 'POST',
      body: JSON.stringify({ provider, model, temperature: 0.8, instruction }),
    });
    await runJob(response.job_id, async (job) => {
      await loadStory();
      await refreshProject();
      await loadFlow();
      const ids = (job && job.result && job.result.scene_ids) || response.scene_ids || [];
      toast(`Rewrote ${ids.length} scene${ids.length === 1 ? '' : 's'} — the rest is unchanged.`);
      $('rewrite-instruction').value = '';
    });
  } catch (error) {
    $('job-bar').hidden = true;
    toast(error.message, 'error');
  } finally {
    button.disabled = isLocked('story');
  }
}

export async function generateStory() {
  if (!studio.project) return;
  const provider = $('story-provider').value;
  const model = $('story-model').value;
  if (!model) {
    toast('Pick a model first.', 'error');
    return;
  }
  const info = currentProvider();
  localStorage.setItem(PROVIDER_KEY, provider);
  localStorage.setItem(`${MODEL_KEY}:${provider}`, model);

  const ideaField = $('story-idea');
  const idea = ideaField ? ideaField.value.trim() : '';
  if (ideaField && idea !== (studio.project.idea || '').trim()) {
    try {
      studio.project = await api(`/api/projects/${studio.project.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ idea }),
      });
    } catch (error) {
      toast(`Could not save the story idea: ${error.message}`, 'error');
      return;
    }
  }

  const length = $('story-length').value;
  const body = { provider, model, temperature: 0.8 };
  if (length) body.scene_count = Number(length);

  try {
    await persistDraft();
  } catch (error) {
    toast(`Could not save the character profiles: ${error.message}`, 'error');
    return;
  }

  $('generate-story-btn').disabled = true;
  $('job-bar').hidden = false;
  $('job-message').textContent = 'Starting story…';
  $('job-detail').textContent =
    provider === 'mock'
      ? 'Mock provider — no model is loaded.'
      : info && info.mode === 'cloud'
        ? `${info.name} is generating remotely. This can take a minute.`
        : `Loading ${model} in Ollama. The first run can take a few minutes on this Mac.`;

  try {
    const response = await api(`/api/projects/${studio.project.id}/story/generate`, {
      method: 'POST',
      body: JSON.stringify(body),
    });
    studio.jobId = response.job_id;
    pollJob(response.job_id);
  } catch (error) {
    $('job-message').textContent = 'Could not start generation';
    $('job-detail').textContent = error.message;
    $('generate-story-btn').disabled = false;
  }
}

function pollJob(jobId) {
  watchJob(jobId, 1200)
    .then(async (job) => {
      $('generate-story-btn').disabled = false;
      const result = job.result || {};
      toast(
        `Story v${result.version} ready — ${result.scene_count} scenes, ` +
          `${result.character_count} characters (${result.model}).`,
      );
      await loadStory();
      await loadMedia();
      loadProjects();
    })
    .catch((error) => {
      $('generate-story-btn').disabled = false;
      if (error.cancelled) {
        toast('Story generation cancelled.');
        return;
      }
      const message = error.job
        ? error.message
        : /Not Found|404/.test(error.message)
          ? 'That generation job is gone (the server restarted). Generate again.'
          : `Lost track of the job: ${error.message}`;
      toast(message, 'error');
      if (!studio.doc) {
        $('story-empty').hidden = false;
        $('story-empty').textContent = `Generation failed: ${message}`;
      }
    });
}

/* ------------------------------------------------------------ story load */

export async function loadStory() {
  try {
    const data = await api(`/api/projects/${studio.project.id}/story`);
    if (!data.version) {
      studio.doc = null;
      studio.version = null;
      studio.storyEditing = false;
      studio.draftRestored = false;
      clearTimeout(studio.draftTimer);
      studio.draftTimer = null;
      studio.briefOpen = true;
      $('story-brief-panel').classList.remove('is-stowed');
      $('story-editor').hidden = true;
      $('story-empty').hidden = false;
      $('story-empty').textContent =
        'No story yet. Describe it in the brief above and press “Generate story”.';
      // The brief owns the style picker now, so it must be filled before a story exists.
      syncStyleSelect();
      return;
    }
    studio.doc = data.document;
    studio.version = data.version;
    studio.savedSignature = JSON.stringify(studio.doc);
    studio.draftRestored = false;
    // Autosaved edits are newer than the version; restore them instead of
    // silently throwing away typing from a closed tab or a crash.
    const draft = await api(`/api/projects/${studio.project.id}/story/draft`).catch(() => null);
    if (draft && draft.document && JSON.stringify(draft.document) !== studio.savedSignature) {
      studio.doc = draft.document;
      studio.draftRestored = true;
    }
    studio.storyEditing = false;
    studio.briefOpen = false;
    $('story-empty').hidden = true;
    $('story-editor').hidden = false;
    $('save-status').textContent = '';
    // Drafts are keyed by scene and line index, so reload them with the story.
    await loadDialogue();
    renderStory();
  } catch (error) {
    toast(`Could not load the story: ${error.message}`, 'error');
  }
}

/* The brief folds away once a story exists, and the story is display-only
   until the user asks to edit it. */
function setStoryBriefOpen(open) {
  studio.briefOpen = Boolean(open);
  const panel = $('story-brief-panel');
  if (panel) panel.classList.toggle('is-stowed', !studio.briefOpen);
  const regen = $('regenerate-story-btn');
  if (regen) regen.setAttribute('aria-expanded', String(studio.briefOpen));
}

export function storyLockedNow() {
  return isLocked('story') || isLocked('script');
}

export function setStoryEditing(editing) {
  if (!studio.doc) return;
  if (editing && storyLockedNow()) {
    toast('Unlock the script before editing the story.', 'error');
    return;
  }
  studio.storyEditing = Boolean(editing);
  if (studio.storyEditing) $('save-status').textContent = '';
  renderStory();
  if (studio.storyEditing) $('story-title').focus();
}

export function reopenStoryBrief() {
  if (!studio.doc) return;
  if (storyLockedNow()) {
    toast('Unlock the script before regenerating the story.', 'error');
    return;
  }
  studio.storyEditing = false;
  studio.briefOpen = true;
  renderStory();
  const panel = $('story-brief-panel');
  if (panel && panel.scrollIntoView) {
    panel.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
  const idea = $('story-idea');
  if (idea) setTimeout(() => idea.focus({ preventScroll: true }), 250);
}

export async function deleteStory() {
  if (!studio.doc || !studio.project) return;
  if (storyLockedNow()) {
    toast('Unlock the script before deleting the story.', 'error');
    return;
  }
  const ok = window.confirm(
    'Delete this story and everything generated from it — images, clips, voices, ' +
      'subtitles, character references and drafts? The project, its brief, style and ' +
      'past exports stay. This cannot be undone.',
  );
  if (!ok) return;
  try {
    await api(`/api/projects/${studio.project.id}/story`, { method: 'DELETE' });
    studio.doc = null;
    studio.version = null;
    studio.storyEditing = false;
    studio.briefOpen = true;
    studio.media = [];
    studio.mediaByScene = {};
    await loadStory();
    await loadMedia();
    if (typeof loadFlow === 'function') loadFlow();
    loadProjects();
    toast('Story deleted — the brief is open for a new one.');
  } catch (error) {
    toast(`Delete failed: ${error.message}`, 'error');
  }
}

export function renderStory() {
  closeDtModal();
  const doc = studio.doc;
  const hasStory = Boolean(doc);
  $('story-title').value = (doc && doc.title) || '';
  $('story-logline').value = (doc && doc.logline) || '';
  $('story-synopsis').value = (doc && doc.synopsis) || '';
  const version = studio.version || {};
  $('story-version-label').textContent = version.version
    ? `v${version.version} · ${version.provider}/${version.model} · ${version.status} · ` +
      `${new Date(version.created_at).toLocaleString()}`
    : '';
  const lockSlot = $('story-lock-slot');
  if (lockSlot) lockSlot.replaceChildren(lockButton('script', '', 'Script'));
  const scriptLockSlot = $('script-lock-slot');
  if (scriptLockSlot) scriptLockSlot.replaceChildren(lockButton('script', '', 'Script'));
  const storyLocked = storyLockedNow();
  const readOnly = hasStory && !studio.storyEditing;
  const storyPanel = $('story-title').closest('.panel');
  for (const node of storyPanel.querySelectorAll('input, textarea')) {
    node.disabled = storyLocked;
    node.readOnly = !storyLocked && readOnly;
  }
  storyPanel.classList.toggle('is-readonly', readOnly);
  const styleValue = $('story-style-value');
  if (styleValue && studio.project) {
    styleValue.textContent = studio.project.style || '—';
  }
  // The save bar is driven by real unsaved edits, not by whether the story
  // title happens to be in edit mode. Scene and character fields are editable
  // even when the header is read-only; hiding Save there lost their changes.
  refreshStorySaveState();
  const editBtn = $('edit-story-btn');
  if (editBtn) {
    editBtn.hidden = !hasStory || !readOnly;
    editBtn.disabled = storyLocked;
    editBtn.title = storyLocked
      ? 'The script is locked — unlock it to edit the story'
      : 'Make the title, logline and synopsis editable';
  }
  const regenerate = $('regenerate-story-btn');
  if (regenerate) {
    regenerate.hidden = !hasStory;
    regenerate.disabled = storyLocked;
    regenerate.title = storyLocked
      ? 'The script is locked — unlock it to regenerate the story'
      : 'Open the brief to change the idea, style or length and generate again';
  }
  const deleteBtn = $('delete-story-btn');
  if (deleteBtn) {
    deleteBtn.hidden = !hasStory;
    deleteBtn.disabled = storyLocked;
    deleteBtn.title = storyLocked
      ? 'The script is locked — unlock it to delete the story'
      : 'Delete this story and everything generated from its scenes';
  }
  const modeNote = $('story-mode-note');
  if (modeNote) {
    modeNote.textContent = !hasStory
      ? ''
      : readOnly
        ? 'Read only — use Edit story to change the text.'
        : 'Editing — save to update the script.';
  }
  setStoryBriefOpen(!hasStory || Boolean(studio.briefOpen));
  const ideaField = $('story-idea');
  if (ideaField && studio.project) {
    if (document.activeElement !== ideaField) ideaField.value = studio.project.idea || '';
    ideaField.disabled = storyLocked;
  }
  for (const id of [
    'story-length',
    'story-provider',
    'story-model',
    'test-model-btn',
    'generate-story-btn',
    'rewrite-scenes-btn',
    'rewrite-instruction',
  ]) {
    const node = $(id);
    if (!node) continue;
    node.disabled = storyLocked;
    node.title = storyLocked ? 'The story is locked — unlock it to regenerate' : node.title || '';
  }
  syncStyleSelect();
  if (hasStory) {
    renderCharacters();
    renderScenes();
  }
  refreshBatchButtons();
  refreshNaturalizeModal();
  updateStudioMeta();
}

export function updateStudioMeta() {
  if (!studio.project) return;
  const project = studio.project;
  const stage = STAGE_LABELS[project.stage] || project.stage;
  const language = LANGUAGE_LABELS[project.language] || project.language;
  const scenes = studio.doc ? studio.doc.scenes.length : 0;
  $('story-project-meta').textContent =
    `${stage} · ${project.aspect_ratio} · ${project.target_duration_sec}s · ${language}` +
    (scenes ? ` · ${scenes} scenes` : '');
}
