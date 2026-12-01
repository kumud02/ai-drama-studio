/* Story Studio module: characters, scenes, draft autosave and saving.
   Split out of story.js; the entry module wires the page together. */

import { focusDrawThings, imageEngineSelects, openLineImprove, promptDetails, subtitleField, testLine } from './line-studio.js';
import { approveAsset, deleteAsset, generateCharacterImage, uploadReference } from './media-actions.js';
import { naturalizeActionRow } from './naturalize-modal.js';
import { characterVoiceRow, loadMedia, mediaSection, referenceFor } from './scene-panels.js';
import { studio } from './state.js';
import { loadStory, renderStory, storyLockedNow, updateStudioMeta } from './story-panel.js';

/* --------------------------------------------------------------- editing */

function boundField(labelText, object, key, options = {}) {
  const id = `f-${Math.random().toString(36).slice(2, 9)}`;
  const input = options.multiline
    ? el('textarea', { id, rows: options.rows || 3 })
    : el('input', { id, type: 'text' });
  input.value = object[key] || '';
  input.addEventListener('input', () => {
    object[key] = input.value;
  });
  return el('div', { class: 'field' }, [el('label', { for: id, text: labelText }), input]);
}

export function renderCharacters() {
  const container = $('story-characters');
  const characters = studio.doc.characters || [];
  container.replaceChildren(...characters.map(characterCard));
  $('character-count').textContent = characters.length ? `(${characters.length})` : '';
}

function characterCard(character, index) {
  const locked = isLocked('character', character.id) || isLocked('story');
  const card = el(
    'div',
    { class: `subcard${locked ? ' is-readonly' : ''}`, dataset: { characterId: character.id } },
    [
    el('div', { class: 'subcard-head' }, [
      el('strong', { text: `Character ${index + 1}` }),
      el('span', { class: 'muted', text: character.id }),
      lockButton('character', character.id),
    ]),
    el('div', { class: 'field-row' }, [
      boundField('Name', character, 'name'),
      boundField('Role', character, 'role'),
    ]),
    el('details', { class: 'character-profile', open: '' }, [
      el('summary', {}, [
        el('strong', { text: 'Profile' }),
        el('span', {
          class: 'muted small',
          text: 'Canon used by script rewrites and dialogue prompts',
        }),
      ]),
      el('p', {
        class: 'muted small',
        text: 'Saved with the story. Story rewrites and dialogue prompts use this as canon.',
      }),
      el('div', { class: 'field-row' }, [
        boundField('Age', character, 'age'),
        boundField('Gender', character, 'gender'),
      ]),
      boundField('Background', character, 'background', { multiline: true, rows: 2 }),
      el('div', { class: 'field-row' }, [
        boundField('Goal / motivation', character, 'motivation', { multiline: true, rows: 2 }),
        boundField('Relationships', character, 'relationships', { multiline: true, rows: 2 }),
      ]),
      boundField('Speech style', character, 'speech_style', {
        multiline: true,
        rows: 2,
      }),
    ]),
    boundField('Appearance', character, 'appearance', { multiline: true, rows: 2 }),
    el('div', { class: 'field-row' }, [
      boundField('Clothing', character, 'clothing', { multiline: true, rows: 2 }),
      boundField('Personality', character, 'personality', { multiline: true, rows: 2 }),
    ]),
    boundField('Voice notes', character, 'voice_notes'),
    characterVoiceRow(character),
    referenceRow(character),
    characterPromptRows(character),
    locked ? readOnlyNote('Locked: fields and the reference image are read-only. Unlock to change them.') : null,
  ]);
  if (locked) disableFields(card);
  return card;
}

function characterPromptRows(character) {
  const locked = isLocked('character', character.id) || isLocked('story');
  const prompts = (studio.media || []).filter(
    (asset) => asset.asset_type === 'character_prompt' && asset.character_id === character.id,
  );
  return el('div', { class: 'prompt-assets' }, [
    el('div', { class: 'ai-call-label', text: 'Reference prompts (saved assets)' }),
    ...prompts.map((asset) =>
      el('div', { class: 'export-row' }, [
        el('div', { class: 'export-meta' }, [
          el('strong', {
            text: `${(asset.prompt || '').slice(0, 110)}${(asset.prompt || '').length > 110 ? '…' : ''}`,
          }),
          el('span', { class: 'muted small', text: asset.file_path }),
        ]),
        el('div', { class: 'card-actions' }, [
          el('a', { class: 'btn btn-ghost', href: asset.url, target: '_blank', rel: 'noopener', text: 'Open' }),
          el('button', {
            class: 'btn',
            type: 'button',
            text: 'Regenerate prompt',
            title: 'Build a new prompt file; it does not draw an image',
            disabled: locked ? 'disabled' : null,
            onclick: () => regenerateCharacterPrompt(character),
          }),
          el('button', {
            class: 'btn btn-danger',
            type: 'button',
            text: 'Delete',
            disabled: locked ? 'disabled' : null,
            onclick: () => deleteAsset(asset),
          }),
        ]),
      ]),
    ),
    el('button', {
      class: 'btn',
      type: 'button',
      text: prompts.length ? 'New prompt version' : 'Generate prompt',
      disabled: locked ? 'disabled' : null,
      onclick: () => regenerateCharacterPrompt(character),
    }),
  ]);
}

async function regenerateCharacterPrompt(character) {
  if (!(await persistBeforeGeneration('saving the character prompt'))) return;
  try {
    await api(`/api/projects/${studio.project.id}/characters/${character.id}/prompt`, {
      method: 'POST',
    });
    await loadMedia();
    renderStory();
    toast(`Saved a prompt for ${character.name}.`);
  } catch (error) {
    toast(`Could not save the prompt: ${error.message}`, 'error');
  }
}

function referenceRow(character) {
  const reference = referenceFor(character.id);
  const engine = imageEngineSelects();
  const picker = el('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp' });
  picker.addEventListener('change', (event) => {
    const file = event.target.files[0];
    uploadReference(character.id, file);
  });

  return el('div', { class: 'reference-row' }, [
    reference
      ? el('img', {
          class: 'reference-thumb',
          src: reference.url,
          alt: `${character.name || character.id} reference`,
          title: 'Click to expand',
        })
      : el('div', { class: 'reference-thumb empty-thumb', text: 'No reference' }),
    el('div', { class: 'reference-meta' }, [
      el('span', {
        class: 'muted small',
        text: reference
          ? reference.status === 'approved'
            ? 'Reference image approved — reuse it when checking consistency.'
            : 'Newest reference — approve it to use it as the steady reference.'
          : 'Upload a face/clothing reference to steer consistency.',
      }),
      reference && reference.status !== 'approved'
        ? el('button', {
            class: 'btn btn-primary',
            type: 'button',
            text: 'Approve',
            onclick: () => approveAsset(reference),
          })
        : null,
      el('label', { class: 'btn file-btn' }, [
        el('span', { text: reference ? 'Replace image' : 'Upload image' }),
        picker,
      ]),
      engine.node,
      promptDetails(reference),
      el('button', {
        class: 'btn btn-primary',
        type: 'button',
        text: reference ? 'Regenerate image' : 'Generate image',
        title: 'Draw a reference sheet with the chosen engine and model',
        disabled: isLocked('character', character.id) || isLocked('story') ? 'disabled' : null,
        onclick: () =>
          generateCharacterImage(character, engine.provider.value, engine.model.value),
      }),
      el('button', {
        class: 'btn',
        type: 'button',
        text: 'Draw Things…',
        title: 'Build a character reference prompt for Draw Things',
        onclick: () => focusDrawThings(character, 'character'),
      }),
      reference
        ? el('button', {
            class: 'btn btn-danger',
            type: 'button',
            text: 'Delete',
            onclick: () => deleteAsset(reference),
          })
        : null,
    ]),
  ]);
}

export function renderScenes() {
  const container = $('story-scenes');
  const scenes = studio.doc.scenes || [];
  container.replaceChildren(...scenes.map(sceneCard));
  $('scene-count').textContent = scenes.length ? `(${scenes.length})` : '';
  syncScriptScenePicker(scenes);
}

/* The selector and card highlight decide which scene the Script step shows. */
function syncScriptScenePicker(scenes) {
  const select = $('script-scene-select');
  if (!scenes.some((scene) => scene.id === studio.scriptSceneId)) {
    studio.scriptSceneId = scenes.length ? scenes[0].id : '';
  }
  if (select) {
    select.replaceChildren(
      ...scenes.map((scene, index) =>
        el('option', {
          value: scene.id,
          text: `Scene ${index + 1} · ${scene.title || scene.id}`,
        }),
      ),
    );
    select.value = studio.scriptSceneId;
  }
  focusScriptScene();
}

export function focusScriptScene() {
  for (const card of document.querySelectorAll('#story-scenes .subcard')) {
    card.classList.toggle('is-current', card.dataset.sceneId === studio.scriptSceneId);
  }
}

function sceneCard(scene, index) {
  const characters = studio.doc.characters || [];

  const checks = el('div', { class: 'checks' });
  for (const character of characters) {
    const box = el('input', { type: 'checkbox' });
    box.checked = (scene.characters || []).includes(character.id);
    box.addEventListener('change', () => {
      scene.characters = scene.characters || [];
      if (box.checked) {
        if (!scene.characters.includes(character.id)) scene.characters.push(character.id);
      } else {
        scene.characters = scene.characters.filter((id) => id !== character.id);
      }
    });
    checks.appendChild(
      el('label', { class: 'check' }, [box, el('span', { text: character.name || character.id })]),
    );
  }

  const dialogueBox = el('div', { class: 'stack' });
  (scene.dialogue || []).forEach((line, lineIndex) => {
    dialogueBox.appendChild(dialogueRow(scene, line, lineIndex));
  });
  dialogueBox.appendChild(
    el('button', {
      class: 'btn',
      type: 'button',
      text: '+ Add dialogue line',
      onclick: () => {
        scene.dialogue = scene.dialogue || [];
        scene.dialogue.push({ character_id: characters[0] ? characters[0].id : '', text: '' });
        markStoryDirty();
        renderScenes();
      },
    }),
  );

  const locked = isLocked('script') || isLocked('story');

  const card = el('div', { class: `subcard${locked ? ' is-readonly' : ''}`, dataset: { sceneId: scene.id } }, [
    el('div', { class: 'subcard-head' }, [
      el('strong', { text: `Scene ${index + 1}` }),
      el('span', { class: 'muted', text: scene.id }),
    ]),
    el('div', { class: `scene-text${locked ? ' is-locked' : ''}` }, [
      boundField('Scene title', scene, 'title'),
      boundField('Action', scene, 'action', { multiline: true, rows: 2 }),
      boundField('Narration', scene, 'narration', { multiline: true, rows: 2 }),
      el('div', { class: 'field' }, [el('label', { text: 'Dialogue' }), dialogueBox]),
      naturalizeActionRow(scene, locked),
      // The screenplay is what the script step is for; production metadata
      // folds away so the page reads like a script first.
      el('details', { class: 'scene-details' }, [
        el('summary', { text: 'Scene details — location, camera, continuity, image prompt' }),
        el('div', { class: 'field-row' }, [
          boundField('Location', scene, 'location'),
          boundField('Time of day', scene, 'time'),
          boundField('Emotion', scene, 'emotion'),
        ]),
        el('div', { class: 'field-row' }, [
          boundField('Shot', scene, 'shot'),
          boundField('Camera', scene, 'camera'),
          boundField('Lighting', scene, 'lighting'),
        ]),
        el('div', { class: 'field-row' }, [
          boundField('Continuity', scene, 'continuity'),
          speaksOnScreenField(scene),
        ]),
        el('div', { class: 'field' }, [el('label', { text: 'Characters in scene' }), checks]),
        boundField('Image prompt (English)', scene, 'visual_prompt', { multiline: true, rows: 3 }),
      ]),
    ]),
    subtitleField(scene),
    mediaSection(scene),
    locked ? readOnlyNote('Script locked: unlock the script to edit these scenes.') : null,
  ]);
  if (locked) disableFields(card.querySelector('.scene-text'));
  return card;
}

function speaksOnScreenField(scene) {
  const id = `f-${Math.random().toString(36).slice(2, 9)}`;
  const select = el('select', { id });
  for (const [value, label] of [
    ['', 'Auto (infer from dialogue)'],
    ['yes', 'Yes — face on camera'],
    ['no', 'No — voice-over only'],
  ]) {
    select.appendChild(el('option', { value, text: label }));
  }
  select.value = scene.speaks_on_screen === true
    ? 'yes'
    : scene.speaks_on_screen === false
      ? 'no'
      : '';
  select.addEventListener('change', () => {
    scene.speaks_on_screen = select.value === '' ? null : select.value === 'yes';
  });
  return el('div', { class: 'field' }, [
    el('label', { for: id, text: 'Speaks on screen (lip-sync)' }),
    select,
  ]);
}

function dialogueRow(scene, line, index) {
  const select = el('select');
  for (const character of studio.doc.characters || []) {
    const option = el('option', { value: character.id, text: character.name || character.id });
    if (character.id === line.character_id) option.selected = true;
    select.appendChild(option);
  }
  select.appendChild(el('option', { value: '', text: '(unassigned)' }));
  if (!line.character_id) select.value = '';
  select.addEventListener('change', () => {
    line.character_id = select.value;
  });

  const input = el('input', { type: 'text' });
  input.value = line.text || '';
  input.addEventListener('input', () => {
    line.text = input.value;
  });

  const scriptLocked = isLocked('script') || isLocked('story');
  const play = el('button', {
    class: 'btn btn-ghost dialogue-line-btn',
    type: 'button',
    text: '▶',
    title: 'Test this line: generates a take with the persona voice if needed, then plays it',
    onclick: (event) => testLine(scene, index, event.currentTarget),
  });
  const improve = el('button', {
    class: 'btn btn-ghost dialogue-line-btn',
    type: 'button',
    text: '✎',
    title: scriptLocked
      ? 'The script is locked — unlock it to improve dialogue'
      : 'Improve this line: naturalize, edit, change the persona voice and test it',
    disabled: scriptLocked ? 'disabled' : null,
    onclick: () => openLineImprove(scene, index),
  });

  const remove = el('button', {
    class: 'btn btn-danger',
    type: 'button',
    text: '✕',
    title: 'Remove this line',
    onclick: () => {
      scene.dialogue.splice(index, 1);
      markStoryDirty();
      renderScenes();
    },
  });

  return el(
    'div',
    { class: 'dialogue-row', dataset: { lineIndex: String(index) } },
    [select, input, play, improve, remove],
  );
}

export function addCharacter() {
  if (!studio.doc) return;
  const used = new Set((studio.doc.characters || []).map((character) => character.id));
  let number = (studio.doc.characters || []).length + 1;
  while (used.has(`character-${number}`)) number += 1;
  studio.doc.characters = studio.doc.characters || [];
  studio.doc.characters.push({
    id: `character-${number}`,
    name: '',
    role: '',
    age: '',
    gender: '',
    appearance: '',
    clothing: '',
    personality: '',
    background: '',
    motivation: '',
    relationships: '',
    speech_style: '',
    voice_notes: '',
  });
  markStoryDirty();
  renderStory();
}

export function addScene() {
  if (!studio.doc) return;
  if (isLocked('script') || isLocked('story')) {
    toast('The script is locked — unlock it to add a scene.', 'error');
    return;
  }
  const scenes = (studio.doc.scenes = studio.doc.scenes || []);
  const used = new Set(scenes.map((scene) => scene.id));
  let number = scenes.length + 1;
  while (used.has(`scene-${String(number).padStart(3, '0')}`)) number += 1;
  const newSceneId = `scene-${String(number).padStart(3, '0')}`;
  scenes.push({
    id: newSceneId,
    title: '',
    location: '',
    time: '',
    characters: [],
    action: '',
    emotion: '',
    dialogue: [],
    narration: '',
    visual_prompt: '',
    shot: '',
    camera: '',
    lighting: '',
    continuity: '',
    speaks_on_screen: null,
  });
  studio.scriptSceneId = newSceneId;
  markStoryDirty();
  renderScenes();
  updateStudioMeta();
  toast('Scene added at the end. Fill it in, then save the story.');
}

export function storyHasUnsavedEdits() {
  if (!studio.doc || !studio.savedSignature) return Boolean(studio.doc);
  return JSON.stringify(studio.doc) !== studio.savedSignature;
}

/* Keep the save action visible whenever a story exists. It is enabled only
   when the in-memory document differs from the last saved version, so every
   edit path (bound fields, dialogue, cast, add/remove) gets the same action. */
export function refreshStorySaveState() {
  const hasStory = Boolean(studio.doc);
  const dirty = hasStory && storyHasUnsavedEdits();
  const locked = storyLockedNow();
  const saveBar = document.querySelector('.save-bar');
  if (saveBar) {
    saveBar.hidden = !hasStory;
    saveBar.classList.toggle('is-dirty', dirty);
  }
  const saveBtn = $('save-story-btn');
  if (saveBtn) {
    saveBtn.disabled = !hasStory || locked || !dirty;
    saveBtn.title = !hasStory
      ? ''
      : locked
        ? 'The script is locked — unlock it to save changes'
        : dirty
          ? 'Save these edits as a new story version'
          : 'No unsaved changes';
  }
  const discard = $('discard-draft-btn');
  if (discard) discard.hidden = !hasStory || !studio.draftRestored;
  const status = $('save-status');
  if (!status) return;
  if (!hasStory) {
    status.textContent = '';
  } else if (dirty) {
    status.textContent = locked
      ? 'Unsaved changes — unlock the script to save them.'
      : studio.draftRestored
        ? 'Draft restored — save as a new version to keep it.'
        : 'Unsaved changes — generation uses the last saved version.';
  } else if (
    status.textContent.startsWith('Unsaved changes') ||
    status.textContent.startsWith('Draft ')
  ) {
    status.textContent = '';
  }
}

export function markStoryDirty() {
  if (!studio.doc) return;
  refreshStorySaveState();
  scheduleStoryDraftSave();
}

function scheduleStoryDraftSave() {
  if (!studio.doc || !storyHasUnsavedEdits()) return;
  clearTimeout(studio.draftTimer);
  studio.draftTimer = setTimeout(() => {
    studio.draftTimer = null;
    saveStoryDraft();
  }, 600);
}

async function saveStoryDraft() {
  if (!studio.doc || !storyHasUnsavedEdits()) return;
  const signature = JSON.stringify(studio.doc);
  try {
    await api(`/api/projects/${studio.project.id}/story/draft`, {
      method: 'PUT',
      body: JSON.stringify({ document: studio.doc }),
    });
    // Edits made while the request was in flight need another save.
    if (JSON.stringify(studio.doc) !== signature) {
      scheduleStoryDraftSave();
      return;
    }
    if (!storyHasUnsavedEdits()) {
      // A version save won the race; it already supersedes this draft.
      await api(`/api/projects/${studio.project.id}/story/draft`, { method: 'DELETE' }).catch(
        () => {},
      );
      return;
    }
    const status = $('save-status');
    if (status && storyHasUnsavedEdits()) {
      status.textContent = 'Draft autosaved — save as a new version to keep it.';
    }
  } catch (error) {
    const status = $('save-status');
    if (status) status.textContent = 'Draft autosave failed — save a version to keep these edits.';
  }
}

export async function discardStoryDraft() {
  if (!studio.doc) return;
  if (!window.confirm('Discard the autosaved draft and reload the saved version?')) return;
  try {
    await api(`/api/projects/${studio.project.id}/story/draft`, { method: 'DELETE' });
    studio.draftRestored = false;
    await loadStory();
    toast('Draft discarded.');
  } catch (error) {
    toast(`Could not discard the draft: ${error.message}`, 'error');
  }
}

export function confirmLeaveStory() {
  if (!studio.doc || !storyHasUnsavedEdits()) return true;
  return window.confirm(
    'You have unsaved story changes. They are autosaved as a draft, but not saved as a version. Leave anyway?',
  );
}

export async function persistBeforeGeneration(label) {
  if (!studio.doc || !storyHasUnsavedEdits()) return true;
  if (storyLockedNow()) {
    toast(`Save the script before ${label}; it is locked.`, 'error');
    return false;
  }
  try {
    await persistDraft();
    return true;
  } catch (error) {
    toast(`Could not save the script before ${label}: ${error.message}`, 'error');
    return false;
  }
}

export async function persistDraft() {
  // Generation jobs read the saved version, so unsaved edits must be written
  // before a prompt is built. A clean document is not rewritten: that would
  // create a new version on every action without a change.
  if (!studio.doc || !storyHasUnsavedEdits()) return null;
  const data = await api(`/api/projects/${studio.project.id}/story`, {
    method: 'PUT',
    body: JSON.stringify({ document: studio.doc }),
  });
  studio.doc = data.document;
  studio.version = data.version;
  studio.savedSignature = JSON.stringify(studio.doc);
  studio.draftRestored = false;
  clearTimeout(studio.draftTimer);
  studio.draftTimer = null;
  refreshStorySaveState();
  return data;
}

export async function saveStory() {
  if (!studio.doc) return;
  const button = $('save-story-btn');
  button.disabled = true;
  $('save-status').textContent = 'Saving…';
  try {
    const data = await api(`/api/projects/${studio.project.id}/story`, {
      method: 'PUT',
      body: JSON.stringify({ document: studio.doc }),
    });
    studio.doc = data.document;
    studio.version = data.version;
    studio.savedSignature = JSON.stringify(studio.doc);
    studio.draftRestored = false;
    clearTimeout(studio.draftTimer);
    studio.draftTimer = null;
    // Saving finalizes the story again: refresh derived statuses and fold the brief.
    studio.storyEditing = false;
    studio.briefOpen = false;
    await loadMedia();
    renderStory();
    if (typeof loadFlow === 'function') loadFlow();
    $('save-status').textContent = `Saved as v${data.version.version}.`;
    toast(`Saved as version ${data.version.version} — earlier versions are kept.`);
    loadProjects();
  } catch (error) {
    $('save-status').textContent = '';
    toast(`Save failed: ${error.message}`, 'error');
  } finally {
    refreshStorySaveState();
  }
}
