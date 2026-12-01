/* Story Studio module: line player, narration and Draw Things panels.
   Split out of story.js; the entry module wires the page together. */

import { dialogueDraft, loadDialogue } from './dialogue.js';
import { applyDtSettings, closeDtModal, openDtModal } from './drawthings.js';
import { persistBeforeGeneration, persistDraft, storyHasUnsavedEdits } from './editing.js';
import { approveAsset, generateNarration, generateSubtitles, saveSubtitles, uploadVoice } from './media-actions.js';
import { generateLines, openNaturalizeModal } from './naturalize-modal.js';
import { assetsOf, capabilityText, chosenProvider, generationChoice, loadMedia, loadVoices, saveGenerationChoice, statusBadge, voiceProfileFor, voiceProviderSelect } from './scene-panels.js';
import { studio } from './state.js';
import { renderStory } from './story-panel.js';

/* --------------------------------------------------- dialogue test player */

let LINE_AUDIO = null;
let LINE_AUDIO_BUTTON = null;

function linePlayLabel(button) {
  if (!button) return '';
  if (!button.dataset.playLabel) {
    button.dataset.playLabel = (button.textContent || '▶').trim();
  }
  return button.dataset.playLabel;
}

function setLinePlayState(button, playing) {
  if (!button || !button.isConnected) return;
  const label = linePlayLabel(button);
  button.textContent = playing ? (label === '▶' ? '■' : '■ Stop') : label;
  button.classList.toggle('is-playing', playing);
}

function stopLineAudio() {
  const audio = LINE_AUDIO;
  LINE_AUDIO = null;
  if (audio) {
    audio.pause();
    audio.currentTime = 0;
  }
  const button = LINE_AUDIO_BUTTON;
  LINE_AUDIO_BUTTON = null;
  if (button) setLinePlayState(button, false);
}

function playLineAudio(url, button) {
  stopLineAudio();
  const audio = new Audio(url);
  LINE_AUDIO = audio;
  LINE_AUDIO_BUTTON = button || null;
  if (button) setLinePlayState(button, true);
  const done = () => {
    if (LINE_AUDIO === audio) {
      LINE_AUDIO = null;
      LINE_AUDIO_BUTTON = null;
    }
    if (button) setLinePlayState(button, false);
  };
  audio.addEventListener('ended', done);
  audio.addEventListener('pause', done);
  audio.addEventListener('error', () => {
    done();
    toast('That take could not be played.', 'error');
  });
  return audio.play().catch(() => {
    done();
    toast('The line is voiced — press ▶ to hear it.');
  });
}

export function lineTakeFor(sceneId, index) {
  return (
    assetsOf(sceneId, 'voice_line').find(
      (asset) => Number((asset.settings || {}).line_index) === index,
    ) || null
  );
}

function lineTakeIsCurrent(asset, line, accepted) {
  if (!asset) return false;
  const settings = asset.settings || {};
  const takeAccepted = typeof settings.accepted_text === 'string'
    ? settings.accepted_text
    : settings.naturalized
      ? null
      : '';
  return (
    (settings.source_text || '') === (line.text || '') &&
    takeAccepted === (accepted || '')
  );
}

/* One click on ▶ in the script: reuse a current take, otherwise voice the line
   with the persona and play the new take. */
export async function testLine(scene, index, button) {
  if (button && LINE_AUDIO && LINE_AUDIO_BUTTON === button) {
    stopLineAudio();
    return;
  }
  const line = (scene.dialogue || [])[index];
  if (!line) return;
  const draft = dialogueDraft(scene.id, index);
  const accepted = draft && draft.status === 'accepted' ? draft.naturalized || '' : '';
  const existing = lineTakeFor(scene.id, index);
  if (lineTakeIsCurrent(existing, line, accepted)) {
    playLineAudio(existing.url, button);
    return;
  }
  const label = linePlayLabel(button);
  if (button) {
    button.disabled = true;
    button.textContent = '…';
  }
  try {
    if (storyHasUnsavedEdits() && !isLocked('script') && !isLocked('story')) {
      // Voice generation reads the saved story, so save what is on screen first.
      try {
        await persistDraft();
      } catch (error) {
        toast(`Could not save the script: ${error.message}`, 'error');
        return;
      }
    }
    await generateLines(scene.id, [index]);
    const take = lineTakeFor(scene.id, index);
    if (take) playLineAudio(take.url, null);
    else toast('The line was voiced, but no take appeared.', 'error');
  } finally {
    if (button && button.isConnected) {
      button.disabled = false;
      button.textContent = label;
    }
  }
}

/* Applies the persona voice and settings chosen in the Improve modal, retakes
   the line, and plays the new take without closing the modal. */
export async function voiceLineWith(scene, index, settings, button) {
  const line = (scene.dialogue || [])[index];
  if (!line) return;
  const character = (studio.doc.characters || []).find(
    (item) => item.id === line.character_id,
  );
  const label = button && button.textContent;
  if (button) {
    button.disabled = true;
    button.textContent = 'Voicing…';
  }
  try {
    // Voice generation speaks the accepted text (or the script), never the
    // textarea. Do not silently voice something older than what is on screen.
    const row = button && button.closest('.nz-row');
    const textarea = row && row.querySelector('.nz-text');
    const draft = dialogueDraft(scene.id, index);
    const acceptedNow = draft && draft.status === 'accepted' ? draft.naturalized || '' : '';
    if (textarea && textarea.value.trim() && textarea.value.trim() !== acceptedNow.trim()) {
      toast('Accept this spoken text first, then voice it.', 'error');
      return;
    }
    if (storyHasUnsavedEdits() && !isLocked('script') && !isLocked('story')) {
      try {
        await persistDraft();
      } catch (error) {
        toast(`Could not save the script: ${error.message}`, 'error');
        return;
      }
    }
    let profile = character ? voiceProfileFor(character.id) : null;
    if (character && settings.voiceId && (!profile || profile.voice_id !== settings.voiceId)) {
      // The option label carries a short id suffix; the profile shows the name.
      const voiceName = (settings.voiceName || '')
        .replace(/\s*·\s*[0-9a-f]{6}.*$/i, '')
        .replace(/\s*\([^)]*\)$/, '')
        .trim();
      await api(`/api/projects/${studio.project.id}/characters/${character.id}/voice`, {
        method: 'POST',
        body: JSON.stringify({ mode: 'select', voice_id: settings.voiceId, voice_name: voiceName }),
      });
      await loadVoices();
      profile = voiceProfileFor(character.id);
      renderStory();
      const note = row && row.querySelector('.nz-voice > span');
      if (note) {
        note.textContent = `Persona voice: ${profile ? profile.voice_name || profile.voice_id : settings.voiceId}`;
        note.classList.toggle('is-bad', !profile);
      }
    }
    const before = lineTakeFor(scene.id, index);
    const overrides = {};
    if (settings.emotion) overrides.emotion = settings.emotion;
    if (settings.speed) overrides.speed = settings.speed;
    await generateLines(scene.id, [index], [], overrides);
    const take = lineTakeFor(scene.id, index);
    if (!take || (before && take.id === before.id)) {
      toast('The line was not voiced — check the job bar for the engine error.', 'error');
      return;
    }
    if (settings.emotion || settings.speed) {
      // The take already used these values; recording them makes them stick
      // when the line is retaken later.
      try {
        await api(`/api/projects/${studio.project.id}/scenes/${scene.id}/lines/${index}`, {
          method: 'PATCH',
          body: JSON.stringify({
            emotion: settings.emotion || undefined,
            speed: settings.speed || undefined,
          }),
        });
        await loadMedia();
        renderStory();
      } catch (error) {
        toast(`Take made, but its settings were not saved: ${error.message}`, 'error');
      }
    }
    const fresh = lineTakeFor(scene.id, index);
    if (fresh) playLineAudio(fresh.url, null);
    const bits = [
      settings.voiceName || (profile && profile.voice_name) || 'persona voice',
    ];
    if (settings.emotion) bits.push(settings.emotion);
    if (settings.speed) bits.push(`${settings.speed}×`);
    toast(`Voiced · ${bits.join(' · ')}`);
  } catch (error) {
    toast(`Could not voice the line: ${error.message}`, 'error');
  } finally {
    if (button && button.isConnected) {
      button.disabled = false;
      button.textContent = label || 'Voice & test';
    }
  }
}

export async function openLineImprove(scene, index) {
  if (isLocked('script') || isLocked('story')) {
    toast('The script is locked — unlock it to improve dialogue.', 'error');
    return;
  }
  try {
    // Naturalizer drafts and voice takes are reconciled against the saved text.
    if (storyHasUnsavedEdits()) await persistDraft();
    await loadDialogue();
    // Profiles and saved voices may still be loading right after a project opens.
    await loadVoices();
  } catch (error) {
    toast(`Could not save the script: ${error.message}`, 'error');
    return;
  }
  const current = (studio.doc.scenes || []).find((item) => item.id === scene.id) || scene;
  openNaturalizeModal(current, { lineIndex: index });
}

export function focusCharacterVoice(characterId) {
  const card = [...document.querySelectorAll('#story-characters [data-character-id]')].find(
    (node) => node.dataset.characterId === characterId,
  );
  if (!card) return;
  card.scrollIntoView({ behavior: 'smooth', block: 'start' });
  card.classList.add('is-flash');
  setTimeout(() => card.classList.remove('is-flash'), 1700);
}

export async function patchLine(sceneId, index, patch, regenerate = false) {
  try {
    await api(`/api/projects/${studio.project.id}/scenes/${sceneId}/lines/${index}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    });
    if (regenerate) {
      // Emotion and speed change how the line sounds, so take a new one.
      generateLines(sceneId, [index]);
      return;
    }
    await loadMedia();
    renderStory();
  } catch (error) {
    toast(`Could not update the line: ${error.message}`, 'error');
  }
}

export async function deleteLine(sceneId, index) {
  try {
    await api(`/api/projects/${studio.project.id}/scenes/${sceneId}/lines/${index}`, {
      method: 'DELETE',
    });
    await loadMedia();
    renderStory();
  } catch (error) {
    toast(error.message, 'error');
  }
}

export function narrationSlot(scene) {
  const narrations = assetsOf(scene.id, 'narration');
  const approved = narrations.find((asset) => asset.status === 'approved');
  const shown = approved || narrations[0];
  const select = voiceProviderSelect(scene.id);
  const available = studio.ttsProviders.filter((provider) => provider.available);
  const nepaliWarn = available.find((p) => p.id === 'macos-say' && p.nepali_supported === false);

  const locked = isLocked('narration', scene.id);
  const capsNote = el('div', {
    class: 'muted small',
    text: capabilityText(
      studio.ttsProviders.find((provider) => provider.id === select.value),
    ),
  });
  select.addEventListener('change', () => {
    capsNote.textContent = capabilityText(
      studio.ttsProviders.find((provider) => provider.id === select.value),
    );
  });
  const picker = el('input', { type: 'file', accept: 'audio/*' });
  picker.disabled = locked;
  picker.addEventListener('change', (event) => uploadVoice(scene.id, event.target.files[0]));

  return el('div', { class: 'media-slot scene-audio' }, [
    el('div', { class: 'media-head' }, [
      el('strong', { text: 'Narration' }),
      statusBadge(shown),
      lockButton('narration', scene.id),
    ]),
    shown
      ? el('audio', { class: 'audio-thumb', src: shown.url, controls: 'controls', preload: 'metadata' })
      : el('div', { class: 'media-thumb empty-thumb', text: 'No narration yet' }),
    select,
    capsNote,
    el('div', { class: 'card-actions' }, [
      el('button', {
        class: 'btn',
        type: 'button',
        text: shown ? 'Regenerate' : 'Generate narration',
        disabled: locked ? 'disabled' : null,
        title: locked ? 'Narration is locked' : nepaliWarn ? nepaliWarn.detail : '',
        onclick: () => generateNarration(scene.id, select.value),
      }),
      el('label', { class: 'btn file-btn' }, [el('span', { text: 'Upload audio' }), picker]),
      shown && shown.status !== 'approved'
        ? el('button', {
            class: 'btn btn-primary',
            type: 'button',
            text: 'Approve',
            onclick: () => approveAsset(shown),
          })
        : null,
    ]),
  ]);
}

export function subtitleField(scene) {
  const assets = assetsOf(scene.id, 'subtitle');
  const approved = assets.find((asset) => asset.status === 'approved');
  const shown = approved || assets[0];

  const area = el('textarea', { class: 'subtitle-text', rows: '5' });
  area.hidden = true;
  const save = el('button', { class: 'btn btn-primary', type: 'button', text: 'Save subtitles' });
  save.hidden = true;

  const open = el('button', {
    class: 'btn',
    type: 'button',
    text: shown ? 'Edit subtitles' : 'Generate subtitles',
    onclick: async () => {
      if (!shown) {
        await generateSubtitles(scene.id);
        return;
      }
      try {
        const data = await api(`/api/projects/${studio.project.id}/scenes/${scene.id}/subtitles`);
        area.value = data.text || '';
        area.hidden = false;
        save.hidden = false;
        area.focus();
      } catch (error) {
        toast(`Could not load subtitles: ${error.message}`, 'error');
      }
    },
  });

  save.addEventListener('click', () => saveSubtitles(scene.id, area.value));

  return el('div', { class: 'field subtitle-block' }, [
    el('div', { class: 'media-head' }, [
      el('label', { text: 'Subtitles' }),
      el('span', { class: 'subtitle-status' }, [
        el('span', {
          class: 'muted small',
          text: shown ? `${shown.settings.cues || 0} cues · ${shown.provider}` : 'none yet',
        }),
        statusBadge(shown),
      ]),
    ]),
    el('div', { class: 'card-actions' }, [
      open,
      shown
        ? el('button', {
            class: 'btn',
            type: 'button',
            text: 'Regenerate',
            onclick: () => generateSubtitles(scene.id),
          })
        : null,
    ]),
    area,
    save,
  ]);
}

export function imageEngineSelects(sceneId = '') {
  const available = studio.imageProviders.filter(
    (provider) => provider.available && provider.mode !== 'manual-handoff',
  );
  const choice = generationChoice(sceneId);
  const providerSelect = el('select', { class: 'mini-select image-provider', title: 'Image engine' });
  const modelSelect = el('select', { class: 'mini-select image-model', title: 'Image model' });

  const fillModels = (desiredModel = '') => {
    const provider = available.find((item) => item.id === providerSelect.value);
    modelSelect.replaceChildren();
    const models = (provider && provider.models) || [];
    for (const model of models) {
      modelSelect.appendChild(
        el('option', { value: model.id, text: model.name, title: model.id }),
      );
    }
    if (!models.length) {
      modelSelect.appendChild(el('option', { value: '', text: 'provider default' }));
    }
    modelSelect.disabled = !models.length;
    const wanted = desiredModel || choice.image_model;
    if (wanted && models.some((model) => model.id === wanted)) {
      modelSelect.value = wanted;
    }
  };

  for (const provider of available) {
    providerSelect.appendChild(
      el('option', { value: provider.id, text: provider.name, title: provider.detail || '' }),
    );
  }
  if (!available.length) {
    providerSelect.appendChild(el('option', { value: 'mock', text: 'Mock placeholder' }));
  } else {
    // Real engines are listed first by the API (Draw Things, then ComfyUI).
    const preferred = chosenProvider(available, choice.image_provider);
    providerSelect.value = preferred.id;
  }
  providerSelect.addEventListener('change', () => {
    fillModels('');
    saveGenerationChoice(sceneId, {
      image_provider: providerSelect.value,
      image_model: modelSelect.value,
    });
  });
  modelSelect.addEventListener('change', () =>
    saveGenerationChoice(sceneId, { image_model: modelSelect.value }),
  );
  fillModels(choice.image_model);

  return {
    node: el('div', { class: 'engine-picker' }, [providerSelect, modelSelect]),
    provider: providerSelect,
    model: modelSelect,
  };
}

export function promptDetails(asset) {
  if (!asset || !asset.prompt) return null;
  const meta = [asset.provider, asset.model].filter(Boolean).join(' · ');
  return el('details', { class: 'asset-prompt' }, [
    el('summary', { text: 'Saved prompt' }),
    meta ? el('p', { class: 'muted small', text: meta }) : null,
    el('p', { class: 'small prompt-text', text: asset.prompt }),
  ]);
}

export function drawThingsPanel(scene) {
  return el('button', {
    class: 'btn',
    type: 'button',
    text: 'Draw Things…',
    title: 'Open the Draw Things panel for this scene',
    onclick: () => focusDrawThings(scene, 'scene'),
  });
}

export async function loadDrawThings() {
  try {
    const data = await api(`/api/projects/${studio.project.id}/image/providers`);
    studio.dt.info = data;
    studio.dt.provider = data.providers[0];
    const mode = $('dt-mode');
    if (mode) {
      mode.textContent = `${data.providers[0].mode} · Draw Things ${data.providers[0].version || ''}`.trim();
    }
    const detail = $('dt-detail');
    if (detail) detail.textContent = data.providers[0].detail;
    const models = $('dt-models');
    if (models) {
      models.textContent = data.providers[0].models.length
        ? `Model files on disk: ${data.providers[0].models.map((m) => m.name).join(', ')}`
        : data.providers[0].models_note;
    }
    const modelSelect = $('dt-model');
    if (modelSelect) {
      modelSelect.replaceChildren();
      const models = data.providers[0].models || [];
      for (const model of models) {
        modelSelect.appendChild(el('option', { value: model.id, text: model.name, title: model.id }));
      }
      if (!models.length) {
        modelSelect.appendChild(el('option', { value: '', text: 'pick inside Draw Things' }));
        modelSelect.disabled = true;
      } else if (data.providers[0].default_model) {
        modelSelect.value = data.providers[0].default_model;
      }
    }
    const target = $('dt-target');
    if (target && !target.options.length) {
      for (const item of data.targets) {
        target.appendChild(el('option', { value: item.id, text: item.name }));
      }
      target.value = 'scene';
      target.addEventListener('change', fillDtEntities);
    }
    fillDtEntities();
    renderDtGallery();
  } catch (error) {
    const detail = $('dt-detail');
    if (detail) detail.textContent = `Could not read Draw Things status: ${error.message}`;
  }
}

function fillDtEntities() {
  const target = $('dt-target');
  const entity = $('dt-entity');
  if (!target || !entity || !studio.doc) return;
  const kind = target.value;
  studio.dt.target = kind;
  const previous = entity.value;
  entity.replaceChildren();
  if (kind === 'character') {
    for (const character of studio.doc.characters) {
      entity.appendChild(el('option', { value: character.id, text: character.name || character.id }));
    }
    entity.hidden = false;
  } else if (kind === 'scene' || kind === 'location' || kind === 'prop') {
    for (const scene of studio.doc.scenes) {
      entity.appendChild(el('option', { value: scene.id, text: `${scene.id} · ${scene.title}` }));
    }
    entity.hidden = false;
  } else {
    entity.appendChild(el('option', { value: '', text: 'whole project' }));
    entity.hidden = true;
  }
  if ([...entity.options].some((option) => option.value === previous)) {
    entity.value = previous;
  }
  if (!entity.dataset.bound) {
    entity.dataset.bound = '1';
    entity.addEventListener('change', refreshDtPrompt);
  }
  refreshDtPrompt();
}

export async function refreshDtPrompt() {
  if (!studio.doc) return;
  const kind = $('dt-target').value;
  const value = $('dt-entity').value;
  const query = new URLSearchParams({ target: kind });
  if (kind === 'character') query.set('character_id', value);
  else if (value) query.set('scene_id', value);
  try {
    const data = await api(`/api/projects/${studio.project.id}/image/prompt?${query}`);
    $('dt-prompt').value = data.prompt;
    $('dt-negative').value = data.negative_prompt;
    // Rebuilding or reopening a prompt keeps the settings last used for this
    // stage; the suggested canvas only fills in when this stage has none.
    const saved = applyDtSettings();
    if ((!saved || !saved.size) && data.suggested_size) {
      $('dt-size').value = `${data.suggested_size.width}x${data.suggested_size.height}`;
    }
    studio.dt.sceneId = kind === 'character' ? '' : value || '';
    studio.dt.characterId = kind === 'character' ? value : '';
  } catch (error) {
    toast(`Could not build a prompt: ${error.message}`, 'error');
  }
}

function renderDtSheet(settings) {
  const sheet = $('dt-sheet');
  if (!sheet) return;
  if (!settings || !settings.length) {
    sheet.replaceChildren();
    return;
  }
  sheet.replaceChildren(
    el('div', { class: 'drawthings-sheet-title', text: 'Settings to mirror in Draw Things' }),
    ...settings.map((item) =>
      el('div', { class: 'drawthings-sheet-row' }, [
        el('span', { class: 'muted small', text: item.label }),
        el('strong', { text: item.value }),
      ]),
    ),
  );
}

export async function prepareDt() {
  if (!(await persistBeforeGeneration('preparing the image prompt'))) return;
  const [width, height] = $('dt-size').value.split('x').map(Number);
  const seedRaw = $('dt-seed').value.trim();
  const body = {
    provider: 'draw-things',
    target: $('dt-target').value,
    scene_id: studio.dt.sceneId,
    character_id: studio.dt.characterId,
    prompt: $('dt-prompt').value,
    negative_prompt: $('dt-negative').value,
    width,
    height,
    count: Number($('dt-count').value),
    steps: Number($('dt-steps').value) || 8,
    guidance: Number($('dt-guidance').value),
    seed: seedRaw === '' ? -1 : Number(seedRaw),
    sampler: $('dt-sampler').value,
  };
  const button = $('dt-prepare');
  button.disabled = true;
  try {
    const created = await api(`/api/projects/${studio.project.id}/image/jobs`, {
      method: 'POST',
      body: JSON.stringify(body),
    });
    studio.dt.job = created.job;
    const badge = $('dt-status');
    badge.textContent = 'Needs manual import';
    badge.className = 'badge status-ready';
    $('dt-copy').disabled = false;
    $('dt-job-note').textContent = `${created.job.result.target} · ${created.job.result.width}×${created.job.result.height} · job ${created.job.id.slice(0, 8)}`;
    renderDtSheet(created.job.result.settings);
    toast('Prompt and settings prepared — generate it in Draw Things, then import the file.');
  } catch (error) {
    toast(error.message, 'error');
  } finally {
    button.disabled = false;
  }
}

export async function copyDt() {
  const job = studio.dt.job;
  if (!job) return;
  try {
    await navigator.clipboard.writeText(job.result.clipboard);
    toast('Prompt and settings copied.');
  } catch (error) {
    toast('Clipboard was blocked; select the prompt text and copy it.', 'error');
  }
}

export async function importDt(file) {
  if (!file) return;
  const job = studio.dt.job;
  const query = new URLSearchParams({
    filename: file.name,
    target: $('dt-target').value,
  });
  if (studio.dt.sceneId) query.set('scene_id', studio.dt.sceneId);
  if (studio.dt.characterId) query.set('character_id', studio.dt.characterId);
  if (job) query.set('job_id', job.id);
  try {
    const response = await fetch(
      `/api/projects/${studio.project.id}/image/import?${query.toString()}`,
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
    const badge = $('dt-status');
    badge.textContent = 'Completed';
    badge.className = 'badge status-approved';
    toast('Image imported — it is attached to the project.');
    await loadMedia();
    await loadDrawThings();
    renderStory();
  } catch (error) {
    toast(`Import failed: ${error.message}`, 'error');
  }
}

export function renderDtGallery() {
  const gallery = $('dt-gallery');
  if (!gallery || !studio.media) return;
  const concepts = studio.media.filter((asset) => asset.asset_type === 'concept_image');
  if (!concepts.length) {
    gallery.replaceChildren(el('p', { class: 'help', text: 'No imported concept art yet.' }));
    return;
  }
  gallery.replaceChildren(
    ...concepts.map((asset) =>
      el('div', { class: 'drawthings-card' }, [
        el('img', { src: asset.url, alt: asset.prompt || 'Concept art' }),
        el('div', { class: 'drawthings-card-meta' }, [
          el('span', { class: 'badge status-' + asset.status, text: asset.status }),
          el('span', { class: 'muted small', text: `${asset.width}×${asset.height}` }),
          asset.status !== 'approved'
            ? el('button', {
                class: 'btn btn-primary',
                type: 'button',
                text: 'Approve',
                onclick: () => approveAsset(asset),
              })
            : el('span', { class: 'muted small', text: 'approved' }),
        ]),
      ]),
    ),
  );
}

function ensureDtClose() {
  const panel = $('drawthings-panel');
  if (!panel || panel.querySelector('.dt-close')) return;
  const head = panel.querySelector('.panel-head');
  if (!head) return;
  head.appendChild(
    el('button', {
      class: 'btn btn-ghost dt-close',
      type: 'button',
      text: 'Close',
      title: 'Close the Draw Things builder',
      onclick: () => closeDtModal(),
    }),
  );
}

export function focusDrawThings(entity, target = 'scene') {
  const panel = $('drawthings-panel');
  if (!panel || !studio.doc) return;
  const targetSelect = $('dt-target');
  const entitySelect = $('dt-entity');
  if (targetSelect) targetSelect.value = target;
  if (entitySelect) {
    entitySelect.hidden = false;
    entitySelect.replaceChildren();
    const options = target === 'character' ? studio.doc.characters : studio.doc.scenes;
    for (const item of options) {
      entitySelect.appendChild(
        el('option', {
          value: item.id,
          text:
            target === 'character'
              ? item.name || item.id
              : `${item.id} · ${item.title}`,
        }),
      );
    }
    entitySelect.value = entity.id;
  }
  studio.dt.target = target;
  studio.dt.sceneId = target === 'character' ? '' : entity.id;
  studio.dt.characterId = target === 'character' ? entity.id : '';
  ensureDtClose();
  openDtModal();
  refreshDtPrompt();
}
