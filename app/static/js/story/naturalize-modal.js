/* Story Studio module: the naturalize modal and its voice settings.
   Split out of story.js; the entry module wires the page together. */

import { NZ_STATUS, dialogueDraft, loadDialogue, saveSpeechSettings } from './dialogue.js';
import { persistBeforeGeneration } from './editing.js';
import { deleteLine, focusCharacterVoice, lineTakeFor, patchLine, testLine, voiceLineWith } from './line-studio.js';
import { runJob } from './media-actions.js';
import { assetsOf, loadMedia, loadSavedVoices, loadVoices, statusBadge, voiceProfileFor } from './scene-panels.js';
import { studio } from './state.js';
import { renderStory } from './story-panel.js';

/* --------------------------------------------------- naturalize modal */

export function openNaturalizeModal(scene, options = {}) {
  if (!scene) return;
  const modal = $('nz-modal');
  if (!modal) return;
  studio.nzSceneId = scene.id;
  studio.nzLineIndex = Number.isInteger(options.lineIndex) ? options.lineIndex : -1;
  fillNaturalizeModal(scene);
  modal.hidden = false;
  const backdrop = $('nz-backdrop');
  if (backdrop) backdrop.hidden = false;
  document.body.classList.add('modal-open');
  const close = $('nz-close');
  if (close) setTimeout(() => close.focus({ preventScroll: true }), 30);
}

export function closeNaturalizeModal() {
  const modal = $('nz-modal');
  if (!modal || modal.hidden) return;
  modal.hidden = true;
  const backdrop = $('nz-backdrop');
  if (backdrop) backdrop.hidden = true;
  studio.nzSceneId = '';
  studio.nzLineIndex = -1;
  const dt = $('drawthings-panel');
  const lightbox = $('image-lightbox');
  if ((!dt || dt.hidden) && (!lightbox || lightbox.hidden)) {
    document.body.classList.remove('modal-open');
  }
}

export function refreshNaturalizeModal() {
  if (!studio.nzSceneId || !studio.doc) return;
  const scene = (studio.doc.scenes || []).find((item) => item.id === studio.nzSceneId);
  if (!scene) {
    closeNaturalizeModal();
    return;
  }
  fillNaturalizeModal(scene);
}

function fillNaturalizeModal(scene) {
  const body = $('nz-body');
  if (!body) return;
  const index = (studio.doc.scenes || []).findIndex((item) => item.id === scene.id);
  $('nz-title').textContent = `Dialogue — scene ${index + 1}`;
  $('nz-subtitle').textContent = scene.title || scene.id;
  body.replaceChildren(...naturalizeModalBody(scene));
  const focusIndex = Number.isInteger(studio.nzLineIndex) ? studio.nzLineIndex : -1;
  if (focusIndex >= 0) {
    const row = body.querySelectorAll('.nz-row')[focusIndex];
    if (row) {
      row.classList.add('is-focused');
      row.scrollIntoView({ block: 'nearest' });
      const area = row.querySelector('.nz-text');
      if (area) setTimeout(() => area.focus({ preventScroll: true }), 40);
    }
  }
}

function naturalizeModalBody(scene) {
  const lines = scene.dialogue || [];
  const locked = isLocked('narration', scene.id) || isLocked('script') || isLocked('story');
  const models = studio.dialogue.models;
  const available = Boolean(models && models.available && models.models && models.models.length);
  if (!lines.length) {
    return [el('p', { class: 'muted small', text: 'This scene has no dialogue lines yet.' })];
  }
  const modelSelect = el('select', { class: 'mini-select', title: 'Local text model that writes the spoken variant' });
  for (const name of (models && models.models) || []) {
    modelSelect.appendChild(el('option', { value: name, text: name }));
  }
  if (models && models.default_model) modelSelect.value = models.default_model;
  modelSelect.disabled = locked || !available;

  const accepting = lines.filter((_, index) => {
    const draft = dialogueDraft(scene.id, index);
    return draft && draft.status === 'proposed' && draft.naturalized;
  }).length;

  const note = !models
    ? 'Naturalizer models are unavailable; write the spoken line by hand.'
    : !models.available
      ? `Ollama is not reachable: ${models.detail || 'start it to naturalize.'} You can still write and accept a spoken line by hand.`
      : 'A local model proposes the spoken variant. Nothing is accepted until you accept it.';

  return [
    el('p', { class: 'muted small', text: note }),
    el('div', { class: 'card-actions' }, [
      modelSelect,
      el('button', {
        class: 'btn',
        type: 'button',
        text: 'Naturalize scene',
        disabled: locked || !available ? 'disabled' : null,
        title: 'Proposes a spoken version for every line — nothing is approved automatically',
        onclick: () => naturalizeLines(scene.id, [], modelSelect.value),
      }),
      el('button', {
        class: 'btn',
        type: 'button',
        text: `Accept ${accepting} proposed`,
        disabled: locked || !accepting ? 'disabled' : null,
        title: 'Accepts only proposals you have already looked at',
        onclick: () => acceptAllProposed(scene),
      }),
    ]),
    ...lines.map((line, index) => naturalizeModalRow(scene, line, index, locked, modelSelect)),
  ];
}

/* Voice, emotion and pace for the line being improved — changing any of them
   retakes this line without leaving the modal. */
function naturalizeVoiceSettings(scene, line, index, character, profile, locked) {
  if (!character) return null;
  const take = lineTakeFor(scene.id, index);
  const settings = (take && take.settings) || {};
  const caps = (studio.voices.provider && studio.voices.provider.capabilities) || {};
  const emotionSupported = caps.emotion !== false;
  const speedSupported = caps.speed !== false;
  const available = sortTrainedVoices(
    (studio.voices.available_voices || []).filter((voice) => voice.id),
  );
  const characterLocked = isLocked('character', character.id);

  const voice = el('select', {
    class: 'mini-select',
    title: 'Persona voice used for every line this character speaks',
  });
  if (!profile) {
    voice.appendChild(el('option', { value: '', text: 'Auto-design from the character' }));
  } else if (!available.some((item) => item.id === profile.voice_id)) {
    voice.appendChild(
      el('option', { value: profile.voice_id, text: profile.voice_name || profile.voice_id }),
    );
  }
  for (const item of available) {
    voice.appendChild(
      el('option', {
        value: item.id,
        text: `${item.name || item.id}${item.kind === 'clone' ? ' · cloned' : ''}${item.language ? ` (${item.language})` : ''}`,
      }),
    );
  }
  voice.value = profile ? profile.voice_id : '';
  voice.disabled = locked || characterLocked || !available.length;

  const emotions = studio.voices.emotions || [];
  const emotion = el('select', { class: 'mini-select', title: 'Emotion for this take' });
  for (const preset of emotions) {
    emotion.appendChild(el('option', { value: preset.id, text: preset.name }));
  }
  const currentEmotion =
    settings.emotion || line.emotion || (profile && profile.emotion) || 'neutral';
  if (!emotions.some((preset) => preset.id === currentEmotion)) {
    emotion.appendChild(el('option', { value: currentEmotion, text: currentEmotion }));
  }
  emotion.value = currentEmotion;
  emotion.disabled = locked || !emotionSupported || !emotions.length;
  if (!emotionSupported) emotion.title = 'This engine does not support emotion presets';

  const speed = el('input', {
    class: 'line-number',
    type: 'number',
    min: '0.5',
    max: '2',
    step: '0.05',
    title: 'Speaking pace for this take',
  });
  speed.value = Number(settings.speed || (profile && profile.speed) || 1).toFixed(2);
  speed.disabled = locked || !speedSupported;
  if (!speedSupported) speed.title = 'This engine does not support pace control';

  const lockNote = el('span', {
    class: 'muted small is-bad',
    text: 'Persona voice is locked — unlock the character to change it.',
  });
  lockNote.hidden = !characterLocked;
  const unlock = el('button', {
    class: 'btn btn-ghost',
    type: 'button',
    text: 'Unlock character',
    disabled: characterLocked ? null : 'disabled',
    title: 'Releases the character lock so its persona voice can change',
    onclick: async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        await setLock('character', character.id, false);
        voice.disabled = locked || !available.length;
        lockNote.hidden = true;
        button.hidden = true;
        toast(`${character.name || character.id} unlocked — the persona voice can change.`);
      } catch (error) {
        button.disabled = false;
        toast(`Could not unlock the character: ${error.message}`, 'error');
      }
    },
  });
  unlock.hidden = !characterLocked;

  const voiceTest = el('button', {
    class: 'btn btn-primary',
    type: 'button',
    text: 'Voice & test',
    disabled: locked ? 'disabled' : null,
    title:
      'Applies this persona voice, takes the line with these settings, and plays it — accept a new spoken version first',
    onclick: (event) =>
      voiceLineWith(
        scene,
        index,
        {
          voiceId: voice.value,
          voiceName:
            voice.options[voice.selectedIndex] && voice.options[voice.selectedIndex].text,
          emotion: emotionSupported ? emotion.value : '',
          speed: speedSupported ? Number(speed.value) || 1 : null,
        },
        event.currentTarget,
      ),
  });

  return el('div', { class: 'nz-voice' }, [
    el('span', {
      class: `muted small${profile ? '' : ' is-bad'}`,
      text: profile
        ? `Persona voice: ${profile.voice_name || profile.voice_id}`
        : 'No persona voice yet — it auto-designs on the first take.',
    }),
    el('div', { class: 'card-actions' }, [lockNote, unlock]),
    el('div', { class: 'nz-voice-settings' }, [
      el('label', { class: 'inline-field' }, [
        el('span', { text: 'Persona voice' }),
        voice,
      ]),
      emotions.length && emotionSupported
        ? el('label', { class: 'inline-field' }, [
            el('span', { text: 'Emotion' }),
            emotion,
          ])
        : null,
      speedSupported
        ? el('label', { class: 'inline-field' }, [
            el('span', { text: 'Speed' }),
            speed,
          ])
        : null,
      voiceTest,
      el('button', {
        class: 'btn btn-ghost',
        type: 'button',
        text: 'Manage voices',
        disabled: locked ? 'disabled' : null,
        title: 'Opens this character in the Characters step to design or clone a voice',
        onclick: () => {
          closeNaturalizeModal();
          if (typeof applyFlowStep === 'function') applyFlowStep('characters');
          setTimeout(() => focusCharacterVoice(character.id), 150);
        },
      }),
    ]),
  ]);
}

function naturalizeModalRow(scene, line, index, locked, modelSelect) {
  const draft = dialogueDraft(scene.id, index);
  const status = (draft && draft.status) || 'pending';
  const character = (studio.doc.characters || []).find((item) => item.id === line.character_id);
  const profile = character ? voiceProfileFor(character.id) : null;
  const text = el('textarea', {
    class: 'voice-desc nz-text',
    rows: '2',
    placeholder: 'Naturalize to see a spoken version, or write the line as it should be spoken.',
  });
  text.value = (draft && draft.naturalized) || '';
  text.disabled = locked;

  const accept = el('button', {
    class: 'btn btn-primary',
    type: 'button',
    text: status === 'accepted' ? 'Update accepted' : 'Accept spoken',
    disabled: locked || !text.value.trim() ? 'disabled' : null,
    title: 'Uses this text for voice-over and subtitles; the screenplay is unchanged',
    onclick: () => acceptNaturalized(scene.id, index, text.value),
  });
  text.addEventListener('input', () => {
    accept.disabled = locked || !text.value.trim();
  });

  return el('div', { class: 'nz-row' }, [
    el('div', { class: 'voice-line-head' }, [
      el('strong', { text: (character && character.name) || (draft && draft.speaker) || 'Speaker' }),
      el('span', { class: `nz-status ${status}`, text: NZ_STATUS[status] || status }),
    ]),
    el('div', { class: 'nz-original', text: `Script: ${line.text || '(empty)'}` }),
    naturalizeVoiceSettings(scene, line, index, character, profile, locked),
    text,
    (draft && draft.flags || []).length
      ? el(
          'div',
          { class: 'nz-flags' },
          draft.flags.map((flag) =>
            el('span', { class: 'nz-flag', text: flag.message || flag.code, title: flag.code }),
          ),
        )
      : null,
    draft && draft.error ? el('div', { class: 'nz-error', text: draft.error }) : null,
    el('div', { class: 'card-actions' }, [
      el('button', {
        class: 'btn',
        type: 'button',
        text: '▶ Test voice',
        title:
          'Generates a take with the persona voice if needed, then plays it; accept the spoken text first',
        onclick: (event) => testLine(scene, index, event.currentTarget),
      }),
      el('button', {
        class: 'btn',
        type: 'button',
        text: 'Naturalize line',
        disabled: locked ? 'disabled' : null,
        onclick: () => naturalizeLines(scene.id, [index], modelSelect.value),
      }),
      accept,
      el('button', {
        class: 'btn',
        type: 'button',
        text: 'Keep script text',
        disabled: locked || !draft ? 'disabled' : null,
        title: 'Drops the proposal; the script line stays what gets spoken',
        onclick: () => rejectNaturalized(scene.id, index),
      }),
    ]),
  ]);
}

export function naturalizeActionRow(scene, locked) {
  const lines = scene.dialogue || [];
  if (!lines.length) return null;
  const accepted = lines.filter((_, index) => {
    const draft = dialogueDraft(scene.id, index);
    return draft && draft.status === 'accepted' && draft.naturalized;
  }).length;
  const proposed = lines.filter((_, index) => {
    const draft = dialogueDraft(scene.id, index);
    return draft && draft.status === 'proposed' && draft.naturalized;
  }).length;
  const bits = [];
  if (accepted) bits.push(`${accepted}/${lines.length} spoken line(s) accepted`);
  if (proposed) bits.push(`${proposed} proposal(s) to review`);
  return el('div', { class: 'card-actions scene-script-only' }, [
    el('button', {
      class: 'btn',
      type: 'button',
      text: 'Naturalize / correct dialogue…',
      disabled: locked ? 'disabled' : null,
      title: locked
        ? 'The script is locked'
        : 'Open the dialogue modal to naturalize, correct and accept spoken lines',
      onclick: () => openNaturalizeModal(scene),
    }),
    bits.length ? el('span', { class: 'muted small', text: bits.join(' · ') }) : null,
  ]);
}

export async function naturalizeLines(sceneId, indexes, model) {
  if (!model) {
    toast('Install a local model in Ollama first.', 'error');
    return;
  }
  $('job-bar').hidden = false;
  $('job-message').textContent = 'Naturalizing dialogue…';
  $('job-detail').textContent = `Scene ${sceneId} · ${model}`;
  try {
    const response = await api(`/api/projects/${studio.project.id}/dialogue/naturalize`, {
      method: 'POST',
      body: JSON.stringify({ scene_id: sceneId, indexes, model }),
    });
    runJob(response.job_id, async () => {
      await loadDialogue();
      renderStory();
      toast('Spoken versions ready for review. Nothing was approved automatically.');
    });
  } catch (error) {
    $('job-bar').hidden = true;
    toast(error.message, 'error');
  }
}

export async function acceptNaturalized(sceneId, index, text) {
  try {
    const data = await api(`/api/projects/${studio.project.id}/dialogue/accept`, {
      method: 'POST',
      body: JSON.stringify({ scene_id: sceneId, line_index: index, text }),
    });
    studio.dialogue.byKey[`${sceneId}:${index}`] = data.line;
    await loadDialogue();
    renderStory();
    toast('Accepted. Regenerate the line to voice this text; the screenplay is unchanged.');
  } catch (error) {
    toast(`Could not accept the line: ${error.message}`, 'error');
  }
}

export async function rejectNaturalized(sceneId, index) {
  try {
    const data = await api(`/api/projects/${studio.project.id}/dialogue/reject`, {
      method: 'POST',
      body: JSON.stringify({ scene_id: sceneId, line_index: index }),
    });
    studio.dialogue.byKey[`${sceneId}:${index}`] = data.line;
    await loadDialogue();
    renderStory();
    toast('Kept the original line.');
  } catch (error) {
    toast(`Could not reject the line: ${error.message}`, 'error');
  }
}

export async function acceptAllProposed(scene) {
  const lines = scene.dialogue || [];
  let accepted = 0;
  for (let index = 0; index < lines.length; index += 1) {
    const draft = dialogueDraft(scene.id, index);
    if (!draft || draft.status !== 'proposed' || !draft.naturalized) continue;
    try {
      const data = await api(`/api/projects/${studio.project.id}/dialogue/accept`, {
        method: 'POST',
        body: JSON.stringify({
          scene_id: scene.id,
          line_index: index,
          text: draft.naturalized,
        }),
      });
      studio.dialogue.byKey[`${scene.id}:${index}`] = data.line;
      accepted += 1;
    } catch (error) {
      toast(`Line ${index + 1}: ${error.message}`, 'error');
    }
  }
  await loadDialogue();
  renderStory();
  toast(`Accepted ${accepted} reviewed line(s); the screenplay is unchanged.`);
}

export function sceneAudioSlot(scene) {
  const assets = assetsOf(scene.id, 'scene_audio');
  const shown = assets.find((asset) => asset.status === 'approved') || assets[0];
  const locked = isLocked('narration', scene.id);
  const speech = (studio.dialogue && studio.dialogue.settings) || {};
  const normalize = el('input', { type: 'checkbox' });
  normalize.checked = Boolean(Number(speech.normalize_scene_audio || 0));
  normalize.disabled = locked;
  normalize.addEventListener('change', () => {
    saveSpeechSettings({ normalize_scene_audio: normalize.checked ? 1 : 0 });
  });
  return el('div', { class: 'voice-panel' }, [
    el('div', { class: 'media-head' }, [
      el('strong', { text: 'Scene audio' }),
      el('span', {
        class: 'muted small',
        text: 'Approved line takes on the pause-aware timeline',
      }),
    ]),
    shown
      ? el('audio', {
          class: 'audio-thumb',
          controls: 'controls',
          preload: 'metadata',
          src: shown.url,
        })
      : el('div', {
          class: 'muted small',
          text: 'Assemble the approved lines into one scene track.',
        }),
    shown
      ? el('div', {
          class: 'muted small',
          text: `${Number(shown.duration_sec || 0).toFixed(2)}s · ${(shown.settings.line_count || 0)} line(s) · ${(shown.settings.pause_ms || 0)} ms between lines${shown.settings.normalize ? ' · loudness normalized' : ''}`,
        })
      : null,
    el('div', { class: 'card-actions' }, [
      el('label', { class: 'inline-field nz-normalize' }, [
        normalize,
        el('span', { text: 'Normalize loudness (−16 LUFS)' }),
      ]),
      el('button', {
        class: 'btn btn-primary',
        type: 'button',
        text: shown ? 'Re-assemble scene audio' : 'Assemble scene audio',
        disabled: locked ? 'disabled' : null,
        title: 'Concatenates the approved line takes with the project pause profile',
        onclick: () => assembleSceneAudio(scene),
      }),
    ]),
  ]);
}

async function assembleSceneAudio(scene) {
  $('job-bar').hidden = false;
  $('job-message').textContent = 'Assembling scene audio…';
  $('job-detail').textContent = `Scene ${scene.id} · FFmpeg`;
  try {
    const response = await api(
      `/api/projects/${studio.project.id}/scenes/${scene.id}/audio/assemble`,
      { method: 'POST' },
    );
    runJob(response.job_id, async () => {
      await loadMedia();
      renderStory();
      toast('Scene audio assembled from the approved takes.');
    });
  } catch (error) {
    $('job-bar').hidden = true;
    toast(error.message, 'error');
  }
}

export function sortTrainedVoices(voices) {
  // Cloned voices (a trained persona) first: they are the ones people look for.
  return [...voices].sort(
    (a, b) =>
      (a.kind === 'clone' ? 0 : 1) - (b.kind === 'clone' ? 0 : 1) ||
      String(a.name || a.id).localeCompare(String(b.name || b.id)),
  );
}

export function personaVoiceRow(scene, lines, locked) {
  const speakerIds = [];
  for (const line of lines) {
    if (line.character_id && !speakerIds.includes(line.character_id)) {
      speakerIds.push(line.character_id);
    }
  }
  if (!speakerIds.length) return null;

  const persona = el('select', { class: 'mini-select', title: 'Which persona speaks with this voice' });
  for (const id of speakerIds) {
    const character = (studio.doc.characters || []).find((item) => item.id === id);
    const profile = voiceProfileFor(id);
    persona.appendChild(
      el('option', {
        value: id,
        text: `${character ? character.name || id : id}${profile ? ` — ${profile.voice_name || profile.voice_id}` : ' — no voice yet'}`,
      }),
    );
  }

  const saved = sortTrainedVoices(studio.savedVoices || []);
  const voice = el('select', { class: 'mini-select', title: 'Voices saved in VoiceStudio, cloned voices included' });
  voice.appendChild(el('option', { value: '', text: 'Choose a trained voice…' }));
  for (const item of saved) {
    voice.appendChild(
      el('option', {
        value: item.id,
        text: `${item.name || item.id}${item.kind === 'clone' ? ' · cloned' : ''}`,
      }),
    );
  }
  voice.disabled = locked || !saved.length;

  const actions = saved.length
    ? [
        voice,
        el('button', {
          class: 'btn',
          type: 'button',
          text: 'Use & voice lines',
          disabled: locked ? 'disabled' : null,
          title: 'Gives this persona the chosen voice, then takes new audio for its lines in this scene',
          onclick: () => applyPersonaVoice(scene, persona.value, voice.value, lines),
        }),
      ]
    : [
        el('button', {
          class: 'btn',
          type: 'button',
          text: 'Load trained voices',
          disabled: locked ? 'disabled' : null,
          title: 'Lists the voices saved in VoiceStudio, including cloned ones',
          onclick: () => loadSavedVoices(),
        }),
      ];

  return el('div', { class: 'card-actions persona-voice' }, [
    el('span', { class: 'muted small', text: 'Persona voice' }),
    persona,
    ...actions,
  ]);
}

async function applyPersonaVoice(scene, characterId, voiceId, lines) {
  if (!voiceId) {
    toast('Choose a trained voice first.', 'error');
    return;
  }
  const character = (studio.doc.characters || []).find((item) => item.id === characterId);
  const name = character ? character.name || character.id : characterId;
  const voice = (studio.savedVoices || []).find((item) => item.id === voiceId);
  try {
    await api(`/api/projects/${studio.project.id}/characters/${characterId}/voice`, {
      method: 'POST',
      body: JSON.stringify({
        mode: 'select',
        voice_id: voiceId,
        voice_name: (voice && voice.name) || voiceId,
      }),
    });
    await loadVoices();
    const indexes = lines
      .map((line, index) => (line.character_id === characterId ? index : -1))
      .filter((index) => index >= 0);
    toast(`${name} now uses ${(voice && voice.name) || voiceId}; voicing ${indexes.length} line(s).`);
    await generateLines(scene.id, indexes);
  } catch (error) {
    toast(`Could not set the voice: ${error.message}`, 'error');
  }
}

export function voiceLineRow(scene, line, index, asset, locked, sceneDuration) {
  const character = (studio.doc.characters || []).find((item) => item.id === line.character_id);
  const speaker = character ? character.name || character.id : 'Narrator';
  const profile = character ? voiceProfileFor(character.id) : studio.voices.narrator;
  const settings = (asset && asset.settings) || {};
  const spoken = dialogueDraft(scene.id, index);
  const acceptedText = spoken && spoken.status === 'accepted' ? spoken.naturalized : '';
  const offset = Number(settings.offset || 0);
  const trimStart = Number(settings.trim_start || 0);
  const trimEnd = Number(settings.trim_end || (asset && asset.duration_sec) || 0);
  const duration = Math.max(0, trimEnd - trimStart);

  const emotions = studio.voices.emotions || [];
  const emotion = el('select', { class: 'mini-select', title: 'Emotion' });
  for (const preset of emotions) {
    emotion.appendChild(el('option', { value: preset.id, text: preset.name }));
  }
  const storyEmotion = emotions.some((preset) => preset.id === line.emotion)
    ? line.emotion
    : '';
  emotion.value = settings.emotion || storyEmotion || (profile && profile.emotion) || 'neutral';
  const caps = (studio.voices.provider && studio.voices.provider.capabilities) || {};
  emotion.disabled = locked || !asset || !caps.emotion;
  if (!caps.emotion) emotion.title = 'This engine does not support emotion presets';
  emotion.addEventListener('change', () =>
    patchLine(scene.id, index, { emotion: emotion.value }, true));

  const number = (field, value, step, min, onChange, enabled = true) => {
    const input = el('input', { class: 'line-number', type: 'number', step, min });
    input.value = value.toFixed(2);
    input.disabled = locked || !asset || !enabled;
    if (!enabled) input.title = 'This engine does not support this control';
    input.addEventListener('change', () => onChange(Number(input.value)));
    return input;
  };

  const bar = el('div', { class: 'line-bar', title: 'Offset and length inside the scene' });
  const fill = el('span', { class: 'line-bar-fill' });
  if (asset) {
    fill.style.left = `${Math.min(100, (offset / sceneDuration) * 100)}%`;
    fill.style.width = `${Math.min(100, (duration / sceneDuration) * 100)}%`;
  }
  bar.appendChild(fill);

  return el('div', { class: 'voice-line' }, [
    el('div', { class: 'voice-line-head' }, [
      el('strong', { text: `${index + 1}. ${speaker}` }),
      el('span', { class: 'muted small', text: profile ? profile.voice_name || profile.voice_id : 'voice auto-designs on first line' }),
      asset ? statusBadge(asset) : el('span', { class: 'badge', text: 'no take' }),
    ]),
    el('div', { class: 'voice-line-text', text: line.text }),
    acceptedText
      ? el('div', { class: 'muted small nz-accepted', text: `Voiced as: ${acceptedText}` })
      : null,
    bar,
    asset
      ? el('audio', { class: 'audio-thumb', src: asset.url, controls: 'controls', preload: 'metadata' })
      : null,
    el('div', { class: 'voice-line-controls' }, [
      el('label', { class: 'inline-field' }, [el('span', { text: 'Emotion' }), emotion]),
      el('label', { class: 'inline-field' }, [
        el('span', { text: 'Speed' }),
        number(
          'speed',
          Number(settings.speed || 1),
          '0.05',
          '0.5',
          (value) => patchLine(scene.id, index, { speed: value }, true),
          Boolean(caps.speed),
        ),
      ]),
      el('label', { class: 'inline-field' }, [
        el('span', { text: 'Starts (s)' }),
        number('offset', offset, '0.05', '0', (value) =>
          patchLine(scene.id, index, { offset: value })),
      ]),
      el('label', { class: 'inline-field' }, [
        el('span', { text: 'Trim in' }),
        number('trim_start', trimStart, '0.05', '0', (value) =>
          patchLine(scene.id, index, { trim_start: value })),
      ]),
      el('label', { class: 'inline-field' }, [
        el('span', { text: 'Trim out' }),
        number('trim_end', trimEnd, '0.05', '0', (value) =>
          patchLine(scene.id, index, { trim_end: value })),
      ]),
    ]),
    el('div', { class: 'card-actions' }, [
      el('button', {
        class: 'btn',
        type: 'button',
        text: asset ? 'Regenerate line' : 'Voice line',
        disabled: locked ? 'disabled' : null,
        onclick: () => generateLines(scene.id, [index]),
      }),
      asset
        ? el('button', {
            class: 'btn btn-danger',
            type: 'button',
            text: 'Remove take',
            disabled: locked ? 'disabled' : null,
            onclick: () => deleteLine(scene.id, index),
          })
        : null,
      el('span', {
        class: 'muted small',
        text: asset ? `${duration.toFixed(2)}s at ${offset.toFixed(2)}s` : 'not voiced yet',
      }),
    ]),
  ]);
}

export async function generateLines(sceneId, indexes, chunkIndexes = [], overrides = null) {
  if (!(await persistBeforeGeneration('voicing the line'))) return;
  $('job-bar').hidden = false;
  $('job-message').textContent = 'Voicing dialogue…';
  $('job-detail').textContent = `Scene ${sceneId} · VoiceStudio`;
  const body = { indexes, chunk_indexes: chunkIndexes };
  if (overrides && overrides.emotion) body.emotion = overrides.emotion;
  if (overrides && overrides.speed) body.speed = overrides.speed;
  try {
    const response = await api(`/api/projects/${studio.project.id}/scenes/${sceneId}/lines`, {
      method: 'POST',
      body: JSON.stringify(body),
    });
    return runJob(response.job_id, async () => {
      await loadMedia();
      await loadVoices();
      await loadDialogue();
      renderStory();
      toast('Dialogue lines generated and placed on the timeline.');
    });
  } catch (error) {
    $('job-bar').hidden = true;
    toast(error.message, 'error');
  }
}
