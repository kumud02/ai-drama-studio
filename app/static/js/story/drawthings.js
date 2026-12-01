/* Story Studio module: Draw Things connection settings.
   Split out of story.js; the entry module wires the page together. */

import { studio } from './state.js';

/* ------------------------- Draw Things modal + settings ------------------- */

const DT_SETTINGS_KEY = 'ai-drama-studio:drawthings';

function dtSettingsStore() {
  try {
    return JSON.parse(localStorage.getItem(DT_SETTINGS_KEY) || '{}') || {};
  } catch (error) {
    return {};
  }
}

function dtSettingsKey() {
  const project = studio.project ? studio.project.id : 'none';
  const target = $('dt-target') ? $('dt-target').value : 'scene';
  return `${project}:${target}`;
}

function dtSettingFields() {
  return [
    ['dt-size', 'size'],
    ['dt-count', 'count'],
    ['dt-steps', 'steps'],
    ['dt-guidance', 'guidance'],
    ['dt-seed', 'seed'],
    ['dt-sampler', 'sampler'],
  ];
}

export function saveDtSettings() {
  if (!studio.project || !$('dt-target')) return;
  const store = dtSettingsStore();
  const settings = {};
  for (const [id, key] of dtSettingFields()) {
    const node = $(id);
    if (node) settings[key] = node.value;
  }
  store[dtSettingsKey()] = settings;
  try {
    localStorage.setItem(DT_SETTINGS_KEY, JSON.stringify(store));
  } catch (error) {
    /* private mode: settings just do not persist */
  }
}

// A stage with no saved settings starts from these, never from the last stage.
const DT_DEFAULTS = { count: '1', steps: '8', guidance: '1', seed: '-1', sampler: '' };

export function applyDtSettings() {
  const saved = dtSettingsStore()[dtSettingsKey()] || null;
  for (const [id, key] of dtSettingFields()) {
    const node = $(id);
    if (!node) continue;
    if (saved && saved[key] !== undefined && saved[key] !== '') node.value = saved[key];
    else if (key in DT_DEFAULTS) node.value = DT_DEFAULTS[key];
  }
  return saved;
}

export function openDtModal() {
  const panel = $('drawthings-panel');
  const backdrop = $('drawthings-backdrop');
  if (!panel) return;
  panel.hidden = false;
  panel.classList.add('drawthings-modal');
  if (backdrop) backdrop.hidden = false;
  document.body.classList.add('modal-open');
  const prompt = $('dt-prompt');
  if (prompt) setTimeout(() => prompt.focus({ preventScroll: true }), 30);
}

export function closeDtModal() {
  const panel = $('drawthings-panel');
  const backdrop = $('drawthings-backdrop');
  if (!panel || panel.hidden) return;
  saveDtSettings();
  panel.hidden = true;
  panel.classList.remove('drawthings-modal');
  if (backdrop) backdrop.hidden = true;
  const lightbox = $('image-lightbox');
  if (!lightbox || lightbox.hidden) document.body.classList.remove('modal-open');
}
