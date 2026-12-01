/* Story Studio module: media panel, engine choices, voices and batch buttons.
   Split out of story.js; the entry module wires the page together. */

import { naturalizerPanel } from './dialogue.js';
import { persistBeforeGeneration } from './editing.js';
import { loadMusic, renderExports, sfxField } from './exports-music.js';
import { drawThingsPanel, imageEngineSelects, narrationSlot, promptDetails, renderDtGallery } from './line-studio.js';
import { REFINE_STRENGTHS, approveAsset, clipPromptArea, deleteAsset, generateClip, generateImage, refineImage } from './media-actions.js';
import { generateLines, personaVoiceRow, sceneAudioSlot, sortTrainedVoices, voiceLineRow } from './naturalize-modal.js';
import { studio } from './state.js';
import { renderStory } from './story-panel.js';

/* ----------------------------------------------------------------- media */

export function assetsOf(sceneId, assetType) {
  return (studio.mediaByScene[sceneId] || []).filter((asset) => asset.asset_type === assetType);
}

export function referenceFor(characterId) {
  // Newest reference first, so a regenerated sheet replaces the old one on screen.
  return studio.media.find(
    (asset) =>
      asset.asset_type === 'character_reference' &&
      asset.character_id === characterId,
  );
}

export async function loadMedia() {
  try {
    const data = await api(`/api/projects/${studio.project.id}/media`);
    studio.media = data.assets || [];
    studio.imageProviders = data.image_providers || [];
    studio.videoProviders = data.video_providers || [];
    studio.mediaByScene = {};
    for (const asset of studio.media) {
      if (!asset.scene_id) continue;
      (studio.mediaByScene[asset.scene_id] = studio.mediaByScene[asset.scene_id] || []).push(asset);
    }
    await loadVoices();
    updateProviderNote();
    renderEngineDefaults();
    if (typeof renderReviewQueue === 'function') renderReviewQueue();
    renderExports();
    renderDtGallery();
    loadFlow();
    loadMusic();
  } catch (error) {
    toast(`Could not load media: ${error.message}`, 'error');
  }
}

export async function loadVoices() {
  if (!studio.project) return;
  try {
    studio.voices = await api(`/api/projects/${studio.project.id}/voices`);
  } catch (error) {
    studio.voices = { characters: [], emotions: [], provider: null, available_voices: [] };
  }
}

export async function loadSavedVoices() {
  if (!studio.project) return;
  toast('Loading the voices saved in VoiceStudio…');
  try {
    const data = await api(`/api/projects/${studio.project.id}/voices/saved`);
    studio.savedVoices = data.voices || [];
    renderStory();
    if (!studio.savedVoices.length) {
      toast('VoiceStudio has no saved voices yet. Clone one there, then load again.', 'error');
    }
  } catch (error) {
    toast(`Could not list VoiceStudio voices: ${error.message}`, 'error');
  }
}

export function voiceProfileFor(characterId) {
  const row = (studio.voices.characters || []).find((item) => item.id === characterId);
  return row ? row.profile : null;
}

export function preferredProvider(providers) {
  // A real engine wins; mock is only used when nothing real is running.
  const running = (providers || []).filter(
    (provider) => provider.available && provider.mode !== 'manual-handoff',
  );
  return running.find((provider) => provider.id !== 'mock') || running[0] || null;
}

function preferredTts(providers) {
  // VoiceStudio speaks every character voice and Nepali; mock is silent and
  // must never be the default while a real engine is installed.
  const usable = (providers || []).filter((provider) => provider.available);
  return (
    usable.find((provider) => provider.id === 'voicestudio') ||
    usable.find((provider) => provider.id !== 'mock') ||
    usable[0] ||
    null
  );
}

function generationState() {
  if (!studio.generationSettings || typeof studio.generationSettings !== 'object') {
    studio.generationSettings = { defaults: {}, scenes: {} };
  }
  if (!studio.generationSettings.defaults) studio.generationSettings.defaults = {};
  if (!studio.generationSettings.scenes) studio.generationSettings.scenes = {};
  return studio.generationSettings;
}

/**
 * The scene's choice: scene override, then project default, then the model the
 * server recommends for this Mac. The recommendation is never written to the
 * project; it only fills fields the user has not chosen.
 */
export function generationChoice(sceneId = '') {
  const state = generationState();
  const chosen = { ...(state.defaults || {}) };
  if (sceneId) {
    const scene = state.scenes[sceneId] || {};
    for (const [field, value] of Object.entries(scene)) {
      if (value) chosen[field] = value;
    }
    // A model belongs to a provider: a scene that only switches provider must
    // use that provider's default, not the project's model for another engine.
    if (
      scene.image_provider &&
      scene.image_provider !== (state.defaults.image_provider || '') &&
      !Object.prototype.hasOwnProperty.call(scene, 'image_model')
    ) {
      chosen.image_model = '';
    }
  }
  const recommended = studio.recommendations || {};
  if (!chosen.image_provider && recommended.scene_image) {
    chosen.image_provider = recommended.scene_image.provider;
    chosen.image_model = recommended.scene_image.runtime_model || '';
  }
  if (!chosen.video_provider && recommended.video_clip) {
    chosen.video_provider = recommended.video_clip.provider;
  }
  return chosen;
}

export async function loadGenerationRecommendations() {
  try {
    const [image, video] = await Promise.all([
      api('/api/models/recommended?task=scene_image').catch(() => null),
      api('/api/models/recommended?task=video_clip').catch(() => null),
    ]);
    studio.recommendations = {
      scene_image: (image && image.model) || null,
      video_clip: (video && video.model) || null,
    };
  } catch {
    studio.recommendations = { scene_image: null, video_clip: null };
  }
  updateProviderNote();
}

export async function loadGenerationSettings() {
  try {
    const data = await api(`/api/projects/${studio.project.id}/generation-settings`);
    studio.generationSettings = {
      defaults: (data && data.defaults) || {},
      scenes: (data && data.scenes) || {},
    };
  } catch (error) {
    studio.generationSettings = { defaults: {}, scenes: {} };
  }
  updateProviderNote();
}

let generationSaveSeq = 0;

function persistGenerationSettings() {
  const state = generationState();
  const seq = ++generationSaveSeq;
  const knownScenes = new Set((studio.doc?.scenes || []).map((scene) => scene.id));
  const body = {
    defaults: { ...state.defaults },
    scenes: Object.fromEntries(
      Object.entries(state.scenes)
        .filter(([sceneId]) => !knownScenes.size || knownScenes.has(sceneId))
        .map(([sceneId, choice]) => [sceneId, { ...choice }]),
    ),
  };
  return api(`/api/projects/${studio.project.id}/generation-settings`, {
    method: 'PUT',
    body: JSON.stringify(body),
  })
    .then((data) => {
      if (seq === generationSaveSeq && data) {
        studio.generationSettings = {
          defaults: data.defaults || {},
          scenes: data.scenes || {},
        };
        updateProviderNote();
      }
    })
    .catch((error) => toast(`Could not save engine defaults: ${error.message}`, 'error'));
}

export function saveGenerationChoice(sceneId, patch) {
  const state = generationState();
  if (sceneId) {
    state.scenes[sceneId] = { ...(state.scenes[sceneId] || {}), ...patch };
  } else {
    state.defaults = { ...state.defaults, ...patch };
  }
  updateProviderNote();
  persistGenerationSettings();
}

export function batchScope() {
  const field = $('batch-scope');
  return field && field.value === 'scenes' ? 'scenes' : 'defaults';
}

/* A batch is "done" when every item it covers is already current. In that
   state the same control becomes a regenerate: it starts again at the first
   scene/line instead of finding nothing to do and refusing the request. */
const BATCH_BUTTONS = {
  image: {
    id: 'all-images-btn',
    normal: 'Generate all images',
    regenerate: 'Regenerate all images',
    normalTitle: 'Draw every scene that has no approved image, in one job',
    regenerateTitle: 'Redraw every scene image, starting with the first scene',
  },
  clip: {
    id: 'all-clips-btn',
    normal: 'Generate all clips',
    regenerate: 'Regenerate all clips',
    normalTitle: 'Animate every scene that has an approved image and no clip yet',
    regenerateTitle: 'Re-animate every scene, starting with the first scene',
  },
  voice: {
    id: 'all-voice-btn',
    normal: 'Generate all voice',
    regenerate: 'Regenerate all voice',
    normalTitle: 'Voice every scene with dialogue or narration that has no voice yet',
    regenerateTitle: 'Re-voice every scene that speaks, starting with the first scene',
  },
  lines: {
    id: 'all-lines-btn',
    normal: 'Voice missing lines',
    regenerate: 'Regenerate all lines',
    normalTitle: 'Voice every dialogue line that has no current take, across all scenes',
    regenerateTitle: 'Re-voice every dialogue line, starting with the first line',
  },
  subtitle: {
    id: 'all-subtitles-btn',
    normal: 'Generate all subtitles',
    regenerate: 'Regenerate all subtitles',
    normalTitle: 'Write subtitles for every scene that has none yet',
    regenerateTitle: "Rewrite every scene's subtitles, starting with the first scene",
  },
  references: {
    id: 'all-references-btn',
    normal: 'Generate missing references',
    regenerate: 'Regenerate all references',
    normalTitle: 'Draw a reference for every character that has no approved sheet yet',
    regenerateTitle: 'Redraw every character reference, starting with the first character',
  },
  lipsync: {
    id: 'all-lipsync-btn',
    normal: 'Generate all lip sync',
    regenerate: 'Regenerate all lip sync',
    normalTitle: 'Sync every scene that needs lip sync and has no synced clip yet',
    regenerateTitle: 'Re-sync every scene that needs lip sync, starting with the first scene',
  },
};

export function batchAllDone(kind) {
  if (kind === 'references') {
    const step = ((studio.flow && studio.flow.steps) || []).find(
      (item) => item.id === 'characters',
    );
    return Boolean(step && step.done);
  }
  if (kind === 'lines') {
    const checks = (studio.flow && studio.flow.preflight && studio.flow.preflight.checks) || [];
    const dialogue = checks.find((check) => check.id === 'dialogue');
    return Boolean(dialogue && dialogue.total > 0 && Number(dialogue.remaining) === 0);
  }
  const rows = (studio.production && studio.production.checklist) || [];
  if (!rows.length) return false;
  const key = kind === 'subtitle' ? 'subtitle' : kind;
  const states = rows.map((row) => ((row[key] || {}).status) || '');
  return (
    states.some((status) => status !== 'not_applicable') &&
    states.every((status) =>
      ['approved', 'review', 'not_applicable'].includes(status),
    )
  );
}

export function batchOnlyMissing(kind) {
  return !batchAllDone(kind);
}

export function refreshBatchButtons() {
  for (const [kind, config] of Object.entries(BATCH_BUTTONS)) {
    const button = $(config.id);
    if (!button) continue;
    const regenerate = batchAllDone(kind);
    button.textContent = regenerate ? config.regenerate : config.normal;
    button.title = regenerate ? config.regenerateTitle : config.normalTitle;
  }
}

export function chosenProvider(providers, wanted, voice = false) {
  const usable = (providers || []).filter(
    (provider) => provider.available && provider.mode !== 'manual-handoff',
  );
  return (
    usable.find((provider) => provider.id === wanted) ||
    (voice ? preferredTts(usable) : preferredProvider(usable))
  );
}

export function resolvedProviderId(providers, wanted, voice = false) {
  const provider = chosenProvider(providers, wanted, voice);
  return provider ? provider.id : '';
}

export function resolvedImageChoice(sceneId = '') {
  const choice = generationChoice(sceneId);
  const provider = chosenProvider(studio.imageProviders, choice.image_provider);
  const models = (provider && provider.models) || [];
  return {
    provider: provider ? provider.id : '',
    model: models.some((model) => model.id === choice.image_model) ? choice.image_model : '',
  };
}

export function updateProviderNote() {
  const note = $('media-provider-note');
  if (!note) return;
  const defaults = generationChoice('');
  const image = chosenProvider(studio.imageProviders, defaults.image_provider);
  const video = chosenProvider(studio.videoProviders, defaults.video_provider);
  const voice = chosenProvider(studio.ttsProviders, defaults.voice_provider, true);
  const sceneCount = (studio.doc?.scenes || []).length;
  const offline = studio.imageProviders
    .filter((provider) => !provider.available)
    .map((provider) => provider.name)
    .join(', ');
  note.textContent =
    `Defaults — Image: ${image ? image.name : 'none available'} · ` +
    `Clip: ${video ? video.name : 'none available'} · ` +
    `Voice: ${voice ? voice.name : 'none available'} · ` +
    (sceneCount
      ? batchScope() === 'scenes'
        ? `batch uses each of ${sceneCount} scenes' choices`
        : `batch uses these defaults for all ${sceneCount} scenes`
      : 'no scenes yet') +
    (offline ? ` · not running: ${offline}` : '');
  note.title = [image?.detail, video?.detail, voice?.detail].filter(Boolean).join(' · ');
}

export function statusBadge(asset) {
  if (!asset) return el('span', { class: 'badge', text: 'none' });
  return el('span', { class: `badge status-${asset.status}`, text: asset.status });
}

function videoProviderSelect(sceneId = '') {
  const available = (studio.videoProviders || []).filter((provider) => provider.available);
  const choice = generationChoice(sceneId);
  const select = el('select', { class: 'mini-select video-select', title: 'Video engine' });
  for (const provider of available) {
    select.appendChild(
      el('option', { value: provider.id, text: provider.name, title: provider.detail || '' }),
    );
  }
  if (!select.options.length) {
    select.appendChild(el('option', { value: 'mock', text: 'Mock clip' }));
  }
  const preferred = chosenProvider(available, choice.video_provider);
  if (preferred) select.value = preferred.id;
  select.addEventListener('change', () =>
    saveGenerationChoice(sceneId, { video_provider: select.value }),
  );
  return select;
}

export function voiceProviderSelect(sceneId = '') {
  const available = (studio.ttsProviders || []).filter((provider) => provider.available);
  const choice = generationChoice(sceneId);
  const select = el('select', { class: 'mini-select voice-select', title: 'Voice engine' });
  for (const provider of available) {
    select.appendChild(el('option', { value: provider.id, text: provider.name }));
  }
  if (!select.options.length) {
    select.appendChild(el('option', { value: 'mock', text: 'Mock narration' }));
  }
  const preferred = chosenProvider(available, choice.voice_provider, true);
  if (preferred) select.value = preferred.id;
  select.addEventListener('change', () =>
    saveGenerationChoice(sceneId, { voice_provider: select.value }),
  );
  return select;
}

export function renderEngineDefaults() {
  const box = $('engine-defaults-fields');
  if (!box || !studio.project) return;
  const row = (label, node) =>
    el('label', { class: 'engine-default-row' }, [el('span', { text: label }), node]);
  box.replaceChildren(
    row('Image', imageEngineSelects('').node),
    row('Clip', videoProviderSelect('')),
    row('Voice', voiceProviderSelect('')),
  );
}

export function mediaSection(scene) {
  const images = assetsOf(scene.id, 'scene_image');
  const clips = assetsOf(scene.id, 'scene_clip');
  const approvedImage = images.find((asset) => asset.status === 'approved');
  const approvedClip = clips.find((asset) => asset.status === 'approved');
  // Show the newest render, not the approved one: after "Regenerate" the old
  // approved asset must not hide the fresh image (and its Approve button).
  const shownImage = images[0] || approvedImage;
  const shownClip = clips[0] || approvedClip;

  const imagePreview = shownImage
    ? el('img', {
        class: 'media-thumb',
        src: shownImage.url,
        alt: `Scene ${scene.id} image`,
        title: 'Click to expand',
      })
    : el('div', { class: 'media-thumb empty-thumb', text: 'No image yet' });

  const clipPreview = shownClip
    ? el('video', { class: 'media-thumb', src: shownClip.url, controls: 'controls', preload: 'metadata' })
    : el('div', { class: 'media-thumb empty-thumb', text: 'No clip yet' });

  const imageEngine = imageEngineSelects(scene.id);
  const videoEngine = videoProviderSelect(scene.id);
  const clipPrompt = clipPromptArea(scene);
  const imageLocked = isLocked('image', scene.id);
  const clipLocked = isLocked('clip', scene.id);

  return el('div', { class: 'media-grid' }, [
    el('div', { class: 'media-slot scene-media' }, [
      el('div', { class: 'media-head' }, [
        el('strong', { text: 'Image' }),
        statusBadge(shownImage),
        lockButton('image', scene.id),
      ]),
      imagePreview,
      imageEngine.node,
      promptDetails(shownImage),
      drawThingsPanel(scene),
      el('div', { class: 'card-actions' }, [
        el('button', {
          class: 'btn',
          type: 'button',
          text: shownImage ? 'Regenerate image' : 'Generate image',
          disabled: imageLocked ? 'disabled' : null,
          title: imageLocked ? 'The image is locked' : '',
          onclick: () => generateImage(scene, imageEngine.provider.value, imageEngine.model.value),
        }),
        el('select', {
          class: 'refine-strength',
          title: 'How far the refinement may travel from the approved frame',
          disabled: !approvedImage || imageLocked ? 'disabled' : null,
        }, REFINE_STRENGTHS.map(([value, label]) =>
          el('option', { value, text: label, selected: value === '0.4' ? 'selected' : null }),
        )),
        el('button', {
          class: 'btn',
          type: 'button',
          text: 'Refine',
          disabled: !approvedImage || imageLocked ? 'disabled' : null,
          title: !approvedImage
            ? 'Approve an image first'
            : 'img2img pass over the approved frame: keeps the composition, improves materials and light',
          onclick: (event) => {
            const select = event.target.parentElement.querySelector('.refine-strength');
            refineImage(scene, imageEngine.provider.value, select ? Number(select.value) : 0.4);
          },
        }),
        shownImage && shownImage.status !== 'approved'
          ? el('button', {
              class: 'btn btn-primary',
              type: 'button',
              text: 'Approve',
              disabled: imageLocked ? 'disabled' : null,
              onclick: () => approveAsset(shownImage),
            })
          : null,
        shownImage
          ? el('button', {
              class: 'btn btn-danger',
              type: 'button',
              text: 'Delete',
              disabled: imageLocked ? 'disabled' : null,
              onclick: () => deleteAsset(shownImage),
            })
          : null,
      ]),
    ]),
    el('div', { class: 'media-slot scene-media' }, [
      el('div', { class: 'media-head' }, [
        el('strong', { text: 'Clip' }),
        statusBadge(shownClip),
        lockButton('clip', scene.id),
      ]),
      clipPreview,
      videoEngine,
      el('label', {
        class: 'muted small',
        text: 'Clip prompt — what the video engine is asked to animate',
      }),
      clipPrompt,
      promptDetails(shownClip),
      el('div', { class: 'card-actions' }, [
        el('button', {
          class: 'btn',
          type: 'button',
          text: shownClip ? 'Regenerate clip' : 'Generate clip',
          disabled: approvedImage && !clipLocked ? null : 'disabled',
          title: !approvedImage
            ? 'Approve an image first'
            : clipLocked
              ? 'The clip is locked'
              : '',
          onclick: () =>
            generateClip(
              scene,
              videoEngine.value,
              clipPrompt.value,
              clipPrompt.dataset.auto === '1',
            ),
        }),
        shownClip && shownClip.status !== 'approved'
          ? el('button', {
              class: 'btn btn-primary',
              type: 'button',
              text: 'Approve',
              disabled: clipLocked ? 'disabled' : null,
              onclick: () => approveAsset(shownClip),
            })
          : null,
      ]),
    ]),
    voiceLinesPanel(scene),
    sceneAudioSlot(scene),
    naturalizerPanel(scene),
    narrationSlot(scene),
    lipsyncSlot(scene),
    sfxField(scene),
  ]);
}

export function characterVoiceRow(character) {
  const locked = isLocked('character', character.id) || isLocked('story');
  const profile = voiceProfileFor(character.id);
  const description = el('textarea', { class: 'voice-desc', rows: '2' });
  description.value = (profile && profile.description) || character.voice_notes || '';
  description.disabled = locked;

  const status = el('span', {
    class: 'muted small',
    text: profile
      ? `Voice: ${profile.voice_name} · ${profile.voice_id}${profile.has_reference ? ' · cloned' : ''}`
      : 'No voice yet — design one from the description, or clone a short clip.',
  });

  const picker = el('input', { type: 'file', accept: 'audio/*' });
  picker.disabled = locked;
  picker.addEventListener('change', (event) => {
    const file = event.target.files[0];
    if (file) cloneCharacterVoice(character, file);
  });

  const available = sortTrainedVoices(
    (studio.voices.available_voices || []).filter((voice) => voice.id),
  );
  const select = el('select', { class: 'mini-select', title: 'Saved VoiceStudio voices' });
  select.appendChild(el('option', { value: '', text: 'Use an existing voice…' }));
  for (const voice of available) {
    select.appendChild(
      el('option', {
        value: voice.id,
        text: `${voice.name || voice.id}${voice.kind === 'clone' ? ' · cloned' : ''}${voice.language ? ` (${voice.language})` : ''}`,
      }),
    );
  }
  select.disabled = locked || !available.length;

  return el('div', { class: 'voice-row' }, [
    el('div', { class: 'media-head' }, [
      el('strong', { text: 'Voice' }),
      status,
    ]),
    description,
    el('div', { class: 'card-actions' }, [
      el('button', {
        class: 'btn',
        type: 'button',
        text: profile ? 'Redesign voice' : 'Design voice',
        disabled: locked ? 'disabled' : null,
        title: 'Creates a saved VoiceStudio voice from this description',
        onclick: () => saveCharacterVoice(character, description.value),
      }),
      el('label', { class: 'btn file-btn' }, [
        el('span', { text: profile && profile.has_reference ? 'Replace clip' : 'Clone from clip' }),
        picker,
      ]),
      profile
        ? el('button', {
            class: 'btn btn-danger',
            type: 'button',
            text: 'Forget voice',
            disabled: locked ? 'disabled' : null,
            onclick: () => deleteCharacterVoice(character),
          })
        : null,
    ]),
    available.length
      ? el('div', { class: 'card-actions' }, [
          select,
          el('button', {
            class: 'btn',
            type: 'button',
            text: 'Use voice',
            disabled: locked ? 'disabled' : null,
            onclick: () => selectCharacterVoice(character, select.value),
          }),
        ])
      : null,
  ]);
}

async function saveCharacterVoice(character, description) {
  if (!(await persistBeforeGeneration('designing the voice'))) return;
  try {
    await api(`/api/projects/${studio.project.id}/characters/${character.id}/voice`, {
      method: 'POST',
      body: JSON.stringify({ mode: 'design', description: description || '' }),
    });
    toast(`Designed a voice for ${character.name || character.id}.`);
    await loadVoices();
    renderStory();
  } catch (error) {
    toast(`Could not design the voice: ${error.message}`, 'error');
  }
}

async function selectCharacterVoice(character, voiceId) {
  if (!voiceId) return;
  try {
    await api(`/api/projects/${studio.project.id}/characters/${character.id}/voice`, {
      method: 'POST',
      body: JSON.stringify({ mode: 'select', voice_id: voiceId }),
    });
    toast(`Using ${voiceId} for ${character.name || character.id}.`);
    await loadVoices();
    renderStory();
  } catch (error) {
    toast(`Could not set the voice: ${error.message}`, 'error');
  }
}

async function cloneCharacterVoice(character, file) {
  if (!(await persistBeforeGeneration('cloning the voice'))) return;
  try {
    const response = await fetch(
      `/api/projects/${studio.project.id}/characters/${character.id}/voice/clone?filename=${encodeURIComponent(file.name)}`,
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
    toast(`Cloned a voice for ${character.name || character.id}.`);
    await loadVoices();
    renderStory();
  } catch (error) {
    toast(`Clone failed: ${error.message}`, 'error');
  }
}

async function deleteCharacterVoice(character) {
  try {
    await api(`/api/projects/${studio.project.id}/characters/${character.id}/voice`, {
      method: 'DELETE',
    });
    await loadVoices();
    renderStory();
    toast('Voice forgotten. Existing line clips are unchanged.');
  } catch (error) {
    toast(error.message, 'error');
  }
}

function sceneDurationOf(scene) {
  const clips = assetsOf(scene.id, 'scene_clip');
  const approved = clips.find((asset) => asset.status === 'approved') || clips[0];
  return (approved && approved.duration_sec) || 5;
}

export function capabilityText(provider) {
  const caps = (provider && provider.capabilities) || {};
  if (!provider || !provider.available) {
    return 'No voice engine is available.';
  }
  const parts = [];
  if (caps.speed) parts.push('speed');
  if (caps.emotion) parts.push('emotion presets');
  if (caps.emotion_tags) parts.push('inline cues');
  if (caps.clone) parts.push('cloned voices');
  if (caps.style_prompt) parts.push('style prompts');
  if (caps.voice_design) parts.push('voice design');
  return parts.length
    ? `${provider.name} · ${parts.join(', ')}`
    : `${provider.name} · plain speech only`;
}

function voiceCapabilityNote() {
  return capabilityText(studio.voices.provider);
}

function voiceLinesPanel(scene) {
  const lines = scene.dialogue || [];
  if (!lines.length) return null;
  const locked = isLocked('narration', scene.id);
  const byIndex = {};
  for (const asset of assetsOf(scene.id, 'voice_line')) {
    const index = Number(asset.settings.line_index);
    if (Number.isInteger(index) && !(index in byIndex)) byIndex[index] = asset;
  }
  const sceneDuration = sceneDurationOf(scene);
  const allVoiced = lines.every((_, index) => Boolean(byIndex[index]));

  return el('div', { class: 'voice-panel' }, [
    el('div', { class: 'media-head' }, [
      el('strong', { text: 'Dialogue voice-over' }),
      el('span', {
        class: 'muted small',
        text: voiceCapabilityNote(),
      }),
    ]),
    personaVoiceRow(scene, lines, locked),
    ...lines.map((line, index) => voiceLineRow(scene, line, index, byIndex[index], locked, sceneDuration)),
    el('div', { class: 'card-actions' }, [
      el('button', {
        class: 'btn btn-primary',
        type: 'button',
        text: allVoiced ? 'Regenerate all' : 'Voice all lines',
        disabled: locked ? 'disabled' : null,
        title: locked
          ? 'Narration is locked'
          : allVoiced
            ? 'Takes a new clip for every line in this scene, starting with the first line'
            : 'Generates one clip per line and lays them on the timeline',
        onclick: () =>
          generateLines(
            scene.id,
            allVoiced ? lines.map((_, index) => index) : [],
          ),
      }),
    ]),
  ]);
}
