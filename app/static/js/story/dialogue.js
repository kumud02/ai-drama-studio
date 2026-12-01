/* Story Studio module: dialogue review: drafts, lines and pronunciation.
   Split out of story.js; the entry module wires the page together. */

import { acceptAllProposed, acceptNaturalized, generateLines, naturalizeLines, rejectNaturalized } from './naturalize-modal.js';
import { studio } from './state.js';
import { renderStory } from './story-panel.js';

/* --------------------------------------------------- Nepali naturalizer */

export const NZ_STATUS = {
  pending: 'Not naturalized',
  proposed: 'Needs review',
  accepted: 'Accepted',
  rejected: 'Kept original',
  stale: 'Line changed',
};

export async function loadDialogue() {
  if (!studio.project) return;
  try {
    const data = await api(`/api/projects/${studio.project.id}/dialogue`);
    studio.dialogue = {
      models: data.models || null,
      settings: data.settings || {},
      byKey: {},
    };
    for (const line of data.lines || []) {
      studio.dialogue.byKey[`${line.scene_id}:${line.line_index}`] = line;
    }
  } catch (error) {
    // The naturalizer is optional: a failure must never hide the voice panel.
    studio.dialogue = { models: null, byKey: {} };
  }
}

export function dialogueDraft(sceneId, index) {
  return (studio.dialogue.byKey || {})[`${sceneId}:${index}`] || null;
}

export function naturalizerPanel(scene) {
  const lines = scene.dialogue || [];
  if (!lines.length) return null;
  const models = studio.dialogue.models;
  const locked = isLocked('narration', scene.id);
  const accepting = lines.filter((_, index) => {
    const draft = dialogueDraft(scene.id, index);
    return draft && draft.status === 'proposed' && draft.naturalized;
  }).length;

  const modelSelect = el('select', {
    class: 'mini-select',
    title: 'Local text model that writes the spoken variant',
  });
  for (const name of (models && models.models) || []) {
    modelSelect.appendChild(el('option', { value: name, text: name }));
  }
  if (models && models.default_model) modelSelect.value = models.default_model;
  modelSelect.disabled = locked || !(models && models.models && models.models.length);

  const note = !models
    ? 'Naturalizer unavailable — the story did not load.'
    : !models.available
      ? `Ollama is not reachable: ${models.detail || 'start it to naturalize.'}`
      : models.models.length
        ? `Local model · ${models.source === 'story' ? 'this project last wrote with it' : 'best installed for dialogue'}`
        : 'No local completion model is installed in Ollama.';

  const speech = (studio.dialogue && studio.dialogue.settings) || {};
  const pauseField = (label, key, min, max) => {
    const input = el('input', { class: 'line-number', type: 'number', min, max, step: '10' });
    input.value = Number(speech[key] || 0);
    input.title = label;
    input.addEventListener('change', () => {
      const value = Math.max(min, Math.min(max, Number(input.value) || 0));
      input.value = value;
      saveSpeechSettings({ [key]: value });
    });
    return el('label', { class: 'inline-field' }, [el('span', { text: label }), input]);
  };

  return el('div', { class: 'voice-panel nz-panel' }, [
    el('div', { class: 'media-head' }, [
      el('strong', { text: 'Nepali naturalizer' }),
      el('span', { class: 'muted small', text: note }),
    ]),
    el('div', { class: 'card-actions nz-settings' }, [
      pauseField('Silence inside a line (ms)', 'pause_chunk_ms', 0, 2000),
      pauseField('Silence between lines (ms)', 'pause_line_ms', 0, 2000),
      pauseField('Max chunk characters', 'chunk_chars', 60, 400),
    ]),
    el('p', {
      class: 'muted small',
      text:
        'Proposes everyday spoken Nepali for review. The screenplay is never rewritten, and current takes stay as they are until the speech stage uses an accepted line.',
    }),
    el('div', { class: 'card-actions' }, [
      modelSelect,
      el('button', {
        class: 'btn',
        type: 'button',
        text: 'Naturalize scene',
        disabled: locked || !(models && models.available && models.models.length) ? 'disabled' : null,
        title: 'Proposes a spoken version for every line in this scene — nothing is approved automatically',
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
    ...lines.map((line, index) => naturalizerRow(scene, line, index, locked, modelSelect)),
  ]);
}

function naturalizerRow(scene, line, index, locked, modelSelect) {
  const draft = dialogueDraft(scene.id, index);
  const status = (draft && draft.status) || 'pending';
  const text = el('textarea', {
    class: 'voice-desc nz-text',
    rows: '2',
    placeholder: 'Naturalize to see a spoken version, or write one here.',
  });
  text.value = (draft && draft.naturalized) || '';
  text.disabled = locked;

  const acceptButton = el('button', {
    class: 'btn btn-primary',
    type: 'button',
    text: status === 'accepted' ? 'Update accepted' : 'Accept',
    disabled: locked || !text.value.trim() ? 'disabled' : null,
    title: 'Saves this as the spoken text for the line; the screenplay is unchanged',
    onclick: () => acceptNaturalized(scene.id, index, text.value),
  });
  // A line with no proposal can still be written by hand and accepted.
  text.addEventListener('input', () => {
    acceptButton.disabled = locked || !text.value.trim();
  });

  const flags = el(
    'div',
    { class: 'nz-flags' },
    ((draft && draft.flags) || []).map((flag) =>
      el('span', { class: 'nz-flag', text: flag.message || flag.code, title: flag.code }),
    ),
  );

  const preview = el('div', { class: 'nz-preview' });

  return el('div', { class: 'nz-row' }, [
    el('div', { class: 'voice-line-head' }, [
      el('strong', { text: (draft && draft.speaker) || 'Speaker' }),
      el('span', { class: `nz-status ${status}`, text: NZ_STATUS[status] || status }),
      draft && draft.model ? el('span', { class: 'muted small', text: draft.model }) : null,
    ]),
    el('div', { class: 'nz-original', text: `Original: ${line.text || '(empty)'}` }),
    status === 'stale'
      ? el('div', {
          class: 'muted small',
          text: 'The screenplay line changed, so the old proposal was cleared. Naturalize again to review a fresh one.',
        })
      : null,
    text,
    flags,
    draft && draft.error ? el('div', { class: 'nz-error', text: draft.error }) : null,
    preview,
    el('div', { class: 'card-actions' }, [
      el('button', {
        class: 'btn',
        type: 'button',
        text: 'Prepare',
        title: 'Normalizes the accepted text, suggests number/English spoken forms and previews TTS chunks',
        onclick: async () => {
          const data = await prepareLine(scene, index, text.value);
          if (data) preview.replaceChildren(...renderPreparation(data, scene, index, text));
        },
      }),
      el('button', {
        class: 'btn',
        type: 'button',
        text: draft && draft.naturalized ? 'Naturalize again' : 'Naturalize',
        disabled: locked ? 'disabled' : null,
        onclick: () => naturalizeLines(scene.id, [index], modelSelect.value),
      }),
      acceptButton,
      el('button', {
        class: 'btn',
        type: 'button',
        text: 'Keep original',
        disabled: locked || !draft || status === 'rejected' ? 'disabled' : null,
        title: 'Rejects the proposal; the original line stays the approved dialogue',
        onclick: () => rejectNaturalized(scene.id, index),
      }),
    ]),
  ]);
}

export async function saveSpeechSettings(update) {
  try {
    const data = await api(`/api/projects/${studio.project.id}/dialogue/settings`, {
      method: 'PUT',
      body: JSON.stringify(update),
    });
    studio.dialogue.settings = data;
    toast('Speech settings saved; new takes and scene assembly use them.');
  } catch (error) {
    toast(`Could not save the speech settings: ${error.message}`, 'error');
  }
}

async function prepareLine(scene, index, text) {
  try {
    return await api(`/api/projects/${studio.project.id}/dialogue/prepare`, {
      method: 'POST',
      body: JSON.stringify({ scene_id: scene.id, line_index: index, text }),
    });
  } catch (error) {
    toast(`Could not prepare the line: ${error.message}`, 'error');
    return null;
  }
}

async function saveChunkText(scene, lineIndex, chunkIndex, baseText, text) {
  try {
    return await api(
      `/api/projects/${studio.project.id}/dialogue/${scene.id}/lines/${lineIndex}/chunks/${chunkIndex}`,
      { method: 'PUT', body: JSON.stringify({ text, base_text: baseText }) },
    );
  } catch (error) {
    toast(`Could not save the chunk text: ${error.message}`, 'error');
    return null;
  }
}

async function resetChunkText(scene, lineIndex, chunkIndex) {
  try {
    await api(
      `/api/projects/${studio.project.id}/dialogue/${scene.id}/lines/${lineIndex}/chunks/${chunkIndex}`,
      { method: 'DELETE' },
    );
    return true;
  } catch (error) {
    toast(`Could not reset the chunk text: ${error.message}`, 'error');
    return false;
  }
}

async function savePronunciation(word, spoken) {
  try {
    const current = await api(`/api/projects/${studio.project.id}/dialogue/pronunciation`);
    const mapping = { ...(current.mapping || {}), [word]: spoken };
    await api(`/api/projects/${studio.project.id}/dialogue/pronunciation`, {
      method: 'PUT',
      body: JSON.stringify({ mapping }),
    });
    toast(`Pronunciation saved: ${word} → ${spoken}`);
  } catch (error) {
    toast(`Could not save the pronunciation: ${error.message}`, 'error');
  }
}

function chunkAudioUrl(sceneId, lineIndex, chunkIndex) {
  return (
    `/api/projects/${studio.project.id}/dialogue/${sceneId}/lines/` +
    `${lineIndex}/chunks/${chunkIndex}/audio`
  );
}

function renderPreparation(data, scene, index, textarea) {
  const nodes = [
    el('div', { class: 'muted small', text: `Prepared: ${data.prepared}` }),
  ];
  if (data.replacements && data.replacements.length) {
    const list = el('div', { class: 'stack nz-replace' });
    for (const item of data.replacements) {
      const input = el('input', { class: 'mini-select', type: 'text' });
      input.value = item.suggestion || '';
      list.appendChild(
        el('div', { class: 'card-actions' }, [
          el('span', { class: 'muted small', text: `${item.kind}: ${item.text}` }),
          input,
          el('button', {
            class: 'btn',
            type: 'button',
            text: 'Use in text',
            onclick: () => {
              if (!textarea.value.includes(item.text)) {
                toast('That text is no longer in the line.', 'error');
                return;
              }
              textarea.value = textarea.value.replace(item.text, input.value);
              toast('Applied in the spoken text. Accept the line to keep it.');
            },
          }),
          item.kind === 'english'
            ? el('button', {
                class: 'btn',
                type: 'button',
                text: 'Save pronunciation',
                onclick: () => savePronunciation(item.text, input.value),
              })
            : null,
        ]),
      );
    }
    nodes.push(
      el('div', {
        class: 'muted small',
        text: 'Numbers and English tokens are suggestions only; nothing is applied automatically.',
      }),
      list,
    );
  }

  const draft = dialogueDraft(scene.id, index);
  const take = (draft && draft.chunks) || [];
  const locked = textarea.disabled;
  const chunks = el('div', { class: 'stack nz-chunks' });
  data.chunks.forEach((chunk, chunkIndex) => {
    const meta = el('span', {
      class: 'muted small',
      text: `${chunk.id} · ${chunk.chars} chars · pause: ${chunk.pause}${chunk.edited ? ' · edited' : ''}`,
    });
    const textBlock = el('div', { class: 'voice-line-text', text: chunk.text });
    const row = el('div', { class: 'nz-chunk' }, [meta, textBlock]);
    if (!locked) {
      const area = el('textarea', { class: 'chunk-edit', rows: '2' });
      const editor = el('div', { class: 'nz-chunk-edit', hidden: 'hidden' }, [
        area,
        el('div', { class: 'card-actions' }, [
          el('button', {
            class: 'btn btn-primary',
            type: 'button',
            text: 'Save chunk text',
            onclick: async () => {
              const saved = await saveChunkText(
                scene,
                index,
                chunkIndex,
                chunk.base_text || chunk.text,
                area.value,
              );
              if (!saved) return;
              chunk.text = saved.chunk.text;
              chunk.base_text = saved.chunk.base_text;
              chunk.edited = true;
              textBlock.textContent = chunk.text;
              meta.textContent = `${chunk.id} · ${chunk.chars} chars · pause: ${chunk.pause} · edited`;
              editor.hidden = true;
              editButton.textContent = 'Edit text again';
              resetButton.hidden = false;
              toast('Chunk text saved. Re-take the chunk to hear it; the approved line is unchanged.');
            },
          }),
          el('button', {
            class: 'btn',
            type: 'button',
            text: 'Cancel',
            onclick: () => {
              editor.hidden = true;
            },
          }),
        ]),
      ]);
      const editButton = el('button', {
        class: 'btn',
        type: 'button',
        text: chunk.edited ? 'Edit text again' : 'Edit text',
        title: 'Changes only the audio for this chunk; the approved line and subtitles stay the same',
        onclick: () => {
          area.value = chunk.text;
          editor.hidden = false;
          area.focus();
        },
      });
      const resetButton = el('button', {
        class: 'btn',
        type: 'button',
        text: 'Reset text',
        hidden: chunk.edited ? null : 'hidden',
        title: 'Removes the audio-only edit and restores the prepared chunk text',
        onclick: async () => {
          if (!(await resetChunkText(scene, index, chunkIndex))) return;
          chunk.text = chunk.base_text;
          chunk.edited = false;
          textBlock.textContent = chunk.text;
          meta.textContent = `${chunk.id} · ${chunk.chars} chars · pause: ${chunk.pause}`;
          resetButton.hidden = true;
          editButton.textContent = 'Edit text';
          editor.hidden = true;
          toast('Chunk text reset to the prepared text. Re-take the chunk to hear it.');
        },
      });
      row.appendChild(el('div', { class: 'card-actions' }, [editButton, resetButton]));
      row.appendChild(editor);
    }
    if (take.length === data.chunks.length) {
      row.appendChild(
        el('audio', {
          class: 'audio-thumb',
          controls: 'controls',
          preload: 'metadata',
          src: chunkAudioUrl(scene.id, index, chunkIndex),
        }),
      );
      row.appendChild(
        el('button', {
          class: 'btn',
          type: 'button',
          text: 'Re-take chunk',
          title: 'Speaks only this chunk, then rebuilds the line from cached chunks',
          onclick: async () => {
            await generateLines(scene.id, [index], [chunkIndex]);
            await loadDialogue();
            renderStory();
          },
        }),
      );
    }
    chunks.appendChild(row);
  });
  nodes.push(
    el('div', {
      class: 'muted small',
      text: 'Chunk edits change only what that chunk speaks; the approved line and subtitles stay the same.',
    }),
    chunks,
  );
  nodes.push(
    el('button', {
      class: 'btn btn-primary',
      type: 'button',
      text: 'Voice this line',
      onclick: async () => {
        await generateLines(scene.id, [index]);
        await loadDialogue();
        renderStory();
      },
    }),
  );
  return nodes;
}
