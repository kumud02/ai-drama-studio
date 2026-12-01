/* Story Studio module: exports, music bed and sound effects.
   Split out of story.js; the entry module wires the page together. */

import { approveAsset, deleteAsset, refreshProject, runJob } from './media-actions.js';
import { assetsOf, loadMedia, statusBadge } from './scene-panels.js';
import { studio } from './state.js';
import { renderStory } from './story-panel.js';

export async function loadExports() {
  try {
    const data = await api(`/api/projects/${studio.project.id}/exports`);
    studio.exports = data.exports || [];
  } catch (error) {
    studio.exports = [];
  }
  renderExports();
}

async function deleteExport(asset) {
  const name = asset.file_path.split('/').pop();
  if (
    !window.confirm(
      `Delete the rendered video “${name}”?\n\nThe MP4 and its subtitle sidecar are removed from this project. This cannot be undone.`,
    )
  ) {
    return;
  }
  try {
    await api(`/api/projects/${studio.project.id}/media/${asset.id}`, { method: 'DELETE' });
    await loadExports();
    await refreshProject();
    await loadFlow();
    toast(`Deleted “${name}”.`);
  } catch (error) {
    toast(`Delete failed: ${error.message}`, 'error');
  }
}

export function renderExports() {
  const list = $('exports-list');
  const note = $('export-note');
  if (note) {
    const clips = Object.values(studio.mediaByScene)
      .flat()
      .filter((asset) => asset.asset_type === 'scene_clip' && asset.status === 'approved').length;
    const scenes = studio.doc ? studio.doc.scenes.length : 0;
    const music = studio.approvedMusic
      ? ` · music: ${trackLabel(studio.approvedMusic)}`
      : ' · automatic music bed at render';
    note.textContent = `${clips}/${scenes} scenes have an approved clip${music}`;
  }
  if (!list) return;
  if (!studio.exports.length) {
    list.replaceChildren(el('p', { class: 'help', text: 'No exports yet.' }));
    return;
  }
  list.replaceChildren(
    ...studio.exports.map((asset) =>
      el('div', { class: 'export-row' }, [
        el('video', { class: 'export-video', src: asset.url, controls: 'controls', preload: 'metadata' }),
        el('div', { class: 'export-meta' }, [
          el('strong', { text: asset.file_path.split('/').pop() }),
          el('span', {
            class: 'muted small',
            text: `${(asset.duration_sec || 0).toFixed(1)}s · ${asset.width}x${asset.height} · ${(((asset.settings || {}).file_size || 0) / 1048576).toFixed(1)} MB`,
          }),
          el('div', { class: 'card-actions' }, [
            el('a', { class: 'btn', href: asset.url, download: '', text: 'Download MP4' }),
            el('button', {
              class: 'btn btn-danger',
              type: 'button',
              text: 'Delete',
              title: 'Delete this rendered video and its subtitle sidecar',
              onclick: () => deleteExport(asset),
            }),
          ]),
        ]),
      ]),
    ),
  );
}

export async function renderProject() {
  const button = $('render-btn');
  button.disabled = true;
  $('job-bar').hidden = false;
  $('job-message').textContent = 'Starting export…';
  $('job-detail').textContent =
    'Joining approved clips, VoiceStudio dialogue, the music bed and subtitles with FFmpeg.';
  try {
    const transition = ($('transition-select') || {}).value || 'cut';
    const response = await api(`/api/projects/${studio.project.id}/render`, {
      method: 'POST',
      body: JSON.stringify({ transition }),
    });
    runJob(response.job_id, async (job) => {
      button.disabled = false;
      const result = job.result || {};
      toast(`Export ready: ${result.file_path || 'MP4'} (${(result.duration_sec || 0).toFixed(1)}s).`);
      await loadExports();
      await refreshProject();
    }, () => {
      button.disabled = false;
    });
  } catch (error) {
    button.disabled = false;
    $('job-bar').hidden = true;
    toast(error.message, 'error');
  }
}

function trackLabel(track) {
  return (track.settings && track.settings.style) || track.prompt || 'default bed';
}

export async function loadMusic() {
  try {
    const data = await api(`/api/projects/${studio.project.id}/music`);
    studio.music = data.tracks || [];
    studio.approvedMusic = data.approved || null;
    if (data.music_providers) studio.musicProviders = data.music_providers;
    if (data.sfx_kinds && data.sfx_kinds.length) studio.sfxKinds = data.sfx_kinds;
  } catch (error) {
    studio.music = [];
    studio.approvedMusic = null;
  }
  renderMusic();
  renderExports();
}

function renderMusic() {
  const list = $('music-list');
  const note = $('music-note');
  if (note) {
    note.textContent = studio.approvedMusic
      ? `bed: ${trackLabel(studio.approvedMusic)}`
      : 'no bed approved — the export will add an automatic one';
  }
  if (!list) return;
  if (!studio.music.length) {
    list.replaceChildren(el('p', { class: 'help', text: 'No music yet.' }));
    return;
  }
  list.replaceChildren(
    ...studio.music.map((track) =>
      el('div', { class: 'export-row' }, [
        el('audio', { class: 'audio-thumb', src: track.url, controls: 'controls', preload: 'metadata' }),
        el('div', { class: 'export-meta' }, [
          el('strong', { text: trackLabel(track) }),
          el('span', {
            class: 'muted small',
            text: `${(track.duration_sec || 0).toFixed(1)}s · ${track.provider}${
              track.settings && track.settings.root_hz
                ? ` · root ${Math.round(track.settings.root_hz)} Hz`
                : ''
            }`,
          }),
          el('div', { class: 'card-actions' }, [
            track.status === 'approved'
              ? el('span', { class: 'muted small', text: 'In use' })
              : el('button', {
                  class: 'btn btn-primary',
                  type: 'button',
                  text: 'Use as music bed',
                  onclick: () => approveAsset(track),
                }),
            el('button', {
              class: 'btn',
              type: 'button',
              text: 'Delete',
              onclick: () => deleteAsset(track),
            }),
          ]),
        ]),
      ]),
    ),
  );
}

export async function generateMusic() {
  const input = $('music-style');
  const button = $('music-generate-btn');
  button.disabled = true;
  $('job-bar').hidden = false;
  $('job-message').textContent = 'Synthesising the music bed…';
  $('job-detail').textContent = input.value.trim() || 'default bed';
  try {
    const response = await api(`/api/projects/${studio.project.id}/music`, {
      method: 'POST',
      body: JSON.stringify({
        provider: (studio.musicProviders[0] || {}).id || '',
        style: input.value.trim(),
      }),
    });
    runJob(
      response.job_id,
      async () => {
        button.disabled = false;
        await loadMusic();
        toast('Music bed ready — approve it to use it in the export.');
      },
      () => {
        button.disabled = false;
      },
    );
  } catch (error) {
    button.disabled = false;
    $('job-bar').hidden = true;
    toast(error.message, 'error');
  }
}

export async function uploadMusic(file) {
  if (!file) return;
  try {
    const response = await fetch(
      `/api/projects/${studio.project.id}/music/upload?filename=${encodeURIComponent(file.name)}`,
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
    toast('Music imported and set as the bed.');
    await loadMusic();
  } catch (error) {
    toast(`Upload failed: ${error.message}`, 'error');
  }
}

export function sfxField(scene) {
  const assets = assetsOf(scene.id, 'sfx');
  const approved = assets.find((asset) => asset.status === 'approved');
  const shown = approved || assets[0];

  const select = el('select', { class: 'mini-select', title: 'Effect type' });
  for (const kind of studio.sfxKinds) {
    select.appendChild(el('option', { value: kind.id, text: kind.name }));
  }
  if (!select.options.length) {
    select.appendChild(el('option', { value: 'ambience', text: 'Ambience' }));
  }
  if (shown && shown.settings && shown.settings.kind) {
    select.value = shown.settings.kind;
  }

  const picker = el('input', { type: 'file', accept: 'audio/*' });
  picker.addEventListener('change', (event) => uploadSfx(scene.id, event.target.files[0]));

  return el('div', { class: 'media-slot scene-audio' }, [
    el('div', { class: 'media-head' }, [el('strong', { text: 'Sound effect' }), statusBadge(shown)]),
    shown
      ? el('audio', { class: 'audio-thumb', src: shown.url, controls: 'controls', preload: 'metadata' })
      : el('div', { class: 'media-thumb empty-thumb', text: 'No effect yet' }),
    select,
    el('div', { class: 'card-actions' }, [
      el('button', {
        class: 'btn',
        type: 'button',
        text: shown ? 'Regenerate' : 'Generate effect',
        onclick: () => generateSfx(scene.id, select.value),
      }),
      el('label', { class: 'btn file-btn' }, [el('span', { text: 'Upload effect' }), picker]),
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

async function generateSfx(sceneId, kind) {
  $('job-bar').hidden = false;
  $('job-message').textContent = 'Synthesising the sound effect…';
  $('job-detail').textContent = `${sceneId} · ${kind}`;
  try {
    const response = await api(`/api/projects/${studio.project.id}/scenes/${sceneId}/sfx`, {
      method: 'POST',
      body: JSON.stringify({ provider: (studio.sfxProviders[0] || {}).id || '', kind }),
    });
    runJob(response.job_id, async () => {
      await loadMedia();
      renderStory();
      toast('Sound effect generated — approve it to hear it in the export.');
    });
  } catch (error) {
    $('job-bar').hidden = true;
    toast(error.message, 'error');
  }
}

async function uploadSfx(sceneId, file) {
  if (!file) return;
  try {
    const response = await fetch(
      `/api/projects/${studio.project.id}/scenes/${sceneId}/sfx/upload?filename=${encodeURIComponent(file.name)}`,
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
    toast('Sound effect imported and approved.');
    await loadMedia();
    renderStory();
  } catch (error) {
    toast(`Upload failed: ${error.message}`, 'error');
  }
}
