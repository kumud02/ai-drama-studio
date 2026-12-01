/* Story Studio module: lightbox, batch generation, asset actions and jobs.
   Split out of story.js; the entry module wires the page together. */

import { saveDtSettings } from './drawthings.js';
import { persistBeforeGeneration } from './editing.js';
import { batchAllDone, batchScope, chosenProvider, generationChoice, loadMedia, preferredProvider, renderEngineDefaults, resolvedImageChoice, resolvedProviderId, updateProviderNote } from './scene-panels.js';
import { studio } from './state.js';
import { renderStory, updateStudioMeta } from './story-panel.js';

/* ------------------------------ image lightbox --------------------------- */

export function openImageLightbox(img) {
  const box = $('image-lightbox');
  const full = $('image-lightbox-img');
  if (!box || !full || !img) return;
  full.src = img.currentSrc || img.src;
  full.alt = img.alt || 'Generated image';
  const caption = $('image-lightbox-caption');
  if (caption) caption.textContent = `${img.alt || 'Generated image'} · click anywhere or press Esc to close`;
  box.hidden = false;
  document.body.classList.add('modal-open');
}

export function closeImageLightbox() {
  const box = $('image-lightbox');
  if (!box || box.hidden) return;
  box.hidden = true;
  const full = $('image-lightbox-img');
  if (full) full.removeAttribute('src');
  const panel = $('drawthings-panel');
  if (!panel || panel.hidden) document.body.classList.remove('modal-open');
}

export async function generateDtImage() {
  if (!studio.doc) return;
  if (!(await persistBeforeGeneration('drawing the image'))) return;
  const provider =
    studio.imageProviders.find(
      (item) => item.id === 'draw-things' && item.available && item.mode !== 'manual-handoff',
    ) || preferredProvider(studio.imageProviders);
  if (!provider) {
    toast('No automatic image engine is available. Use Draw Things and Import image, or start ComfyUI.', 'error');
    return;
  }
  const modelSelect = $('dt-model');
  const model = modelSelect && !modelSelect.disabled ? modelSelect.value : '';
  const kind = $('dt-target').value;
  const prompt = $('dt-prompt').value;
  const entityId =
    (kind === 'character' ? studio.dt.characterId : studio.dt.sceneId) ||
    $('dt-entity').value;
  let url = '';
  if (kind === 'character' && entityId) {
    url = `/api/projects/${studio.project.id}/characters/${entityId}/image`;
  } else if (kind === 'scene' && entityId) {
    url = `/api/projects/${studio.project.id}/scenes/${entityId}/image`;
  } else {
    toast('Pick a character or a scene first.', 'error');
    return;
  }
  saveDtSettings();
  $('job-bar').hidden = false;
  $('job-message').textContent = `Image · ${kind} ${entityId}`;
  $('job-detail').textContent = `Image engine: ${provider.name}${model ? ' · ' + model : ''}`;
  try {
    const response = await api(url, {
      method: 'POST',
      body: JSON.stringify({ provider: provider.id, model, prompt }),
    });
    await runJob(response.job_id, async () => {
      await loadMedia();
      await refreshProject();
      renderStory();
      toast('Image generated — review it, then approve.');
    });
  } catch (error) {
    $('job-bar').hidden = true;
    toast(error.message, 'error');
  }
}

function pollMediaJob(jobId) {
  watchJob(jobId, 700)
    .then(async () => {
      toast('Generated — review it, then approve.');
      await loadMedia();
      await refreshProject();
      renderStory();
    })
    .catch(async (error) => {
      if (error.cancelled) {
        toast('Cancelled.');
        await loadMedia();
        renderStory();
        return;
      }
      toast(
        error.job ? error.message : `Lost track of the job: ${error.message}`,
        'error',
      );
    });
}

export async function generateAllImages() {
  if (!(await persistBeforeGeneration('drawing the images'))) return;
  const defaultImage = resolvedImageChoice('');
  const provider = defaultImage.provider;
  const model = defaultImage.model;
  const perScene = batchScope() === 'scenes';
  const choices = perScene
    ? Object.fromEntries(
        (studio.doc?.scenes || []).map((scene) => {
          return [scene.id, resolvedImageChoice(scene.id)];
        }),
      )
    : undefined;
  const regenerate = batchAllDone('image');
  $('job-bar').hidden = false;
  $('job-message').textContent = regenerate
    ? 'Redrawing every scene image from the first scene…'
    : 'Drawing every scene image…';
  $('job-detail').textContent = perScene
    ? 'Each scene uses its own engine and model.'
    : `Project defaults${model ? ` · ${provider} · ${model}` : ` · ${provider}`}`;
  try {
    const response = await api(`/api/projects/${studio.project.id}/images`, {
      method: 'POST',
      body: JSON.stringify({ provider, model, only_missing: !regenerate, choices }),
    });
    toast(`${response.scene_ids.length} image${response.scene_ids.length === 1 ? '' : 's'} queued in one job.`);
    watchJob(response.job_id, 1500)
      .then(async () => {
        await loadMedia();
        await refreshProject();
        renderStory();
        toast('Images ready — review them, then approve.');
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

export async function generateAllClips() {
  if (!(await persistBeforeGeneration('animating the clips'))) return;
  const defaults = generationChoice('');
  const preferredVideo = chosenProvider(studio.videoProviders, defaults.video_provider);
  const provider = preferredVideo ? preferredVideo.id : '';
  const perScene = batchScope() === 'scenes';
  const regenerate = batchAllDone('clip');
  const choices = perScene
    ? Object.fromEntries(
        (studio.doc?.scenes || []).map((scene) => [
          scene.id,
          {
            provider: resolvedProviderId(
              studio.videoProviders,
              generationChoice(scene.id).video_provider,
            ),
          },
        ]),
      )
    : undefined;
  $('job-bar').hidden = false;
  $('job-message').textContent = regenerate
    ? 'Re-animating every scene from the first scene…'
    : 'Animating every scene that has no clip yet…';
  $('job-detail').textContent = perScene
    ? 'Each scene uses its own clip engine.'
    : `Project default · ${provider}`;
  try {
    // The server decides what is missing: a scene with a clip is skipped, and
    // so is one whose image is not approved yet.
    const response = await api(`/api/projects/${studio.project.id}/videos`, {
      method: 'POST',
      body: JSON.stringify({ provider, only_missing: !regenerate, choices }),
    });
    const count = response.scene_ids.length;
    const skipped = (response.skipped || []).length;
    toast(
      `${count} clip${count === 1 ? '' : 's'} queued in one job.` +
        (skipped ? ` ${skipped} scene(s) skipped.` : ''),
    );
    watchJob(response.job_id, 1500)
      .then(async () => {
        await loadMedia();
        await loadFlow();
        await refreshProject();
        renderStory();
        toast('Clips ready — review them, then approve.');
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

export async function generateAllVoice() {
  if (!(await persistBeforeGeneration('voicing the scenes'))) return;
  const defaults = generationChoice('');
  const provider = defaults.voice_provider || '';
  const perScene = batchScope() === 'scenes';
  const regenerate = batchAllDone('voice');
  const choices = perScene
    ? Object.fromEntries(
        (studio.doc?.scenes || []).map((scene) => [
          scene.id,
          {
            provider: resolvedProviderId(
              studio.ttsProviders,
              generationChoice(scene.id).voice_provider,
              true,
            ),
          },
        ]),
      )
    : undefined;
  $('job-bar').hidden = false;
  $('job-message').textContent = regenerate
    ? 'Re-voicing every speaking scene from the first scene…'
    : 'Voicing every scene that has no narration yet…';
  $('job-detail').textContent = perScene
    ? 'Each scene uses its own voice engine.'
    : `Project default · ${provider || 'best available engine'}`;
  try {
    // The server decides what is missing: voiced scenes and silent ones are skipped.
    const response = await api(`/api/projects/${studio.project.id}/voices`, {
      method: 'POST',
      body: JSON.stringify({ provider, only_missing: !regenerate, choices }),
    });
    const count = response.scene_ids.length;
    const skipped = (response.skipped || []).length;
    toast(
      `${count} scene voice${count === 1 ? '' : 's'} queued in one job.` +
        (skipped ? ` ${skipped} scene(s) skipped.` : ''),
    );
    watchJob(response.job_id, 1500)
      .then(async () => {
        await loadMedia();
        await loadFlow();
        await refreshProject();
        renderStory();
        toast('Voices ready — review them, then approve.');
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

export async function generateMissingLines() {
  const regenerate = batchAllDone('lines');
  if (!(await persistBeforeGeneration(
    regenerate ? 'regenerating every dialogue line' : 'voicing the missing lines',
  ))) return;
  $('job-bar').hidden = false;
  $('job-message').textContent = regenerate
    ? 'Re-voicing every dialogue line from the first line…'
    : 'Voicing every dialogue line that has no current take…';
  $('job-detail').textContent = regenerate
    ? 'Every line is read again, in scene and line order.'
    : 'Existing takes are kept; only missing or stale lines are read.';
  try {
    const response = await api(`/api/projects/${studio.project.id}/dialogue-lines/voice`, {
      method: 'POST',
      body: JSON.stringify({ only_missing: !regenerate }),
    });
    const lines = response.line_count || 0;
    const scenes = (response.scene_ids || []).length;
    toast(`${lines} line${lines === 1 ? '' : 's'} across ${scenes} scene(s) queued in one job.`);
    watchJob(response.job_id, 1200)
      .then(async () => {
        await loadMedia();
        await loadFlow();
        renderStory();
        toast('Dialogue lines voiced — review the takes in each scene.');
      })
      .catch(async (error) => {
        $('job-bar').hidden = true;
        toast(
          error.job ? error.message : `Lost track of the line batch: ${error.message}`,
          'error',
        );
        await loadMedia();
        renderStory();
      });
  } catch (error) {
    $('job-bar').hidden = true;
    toast(`Could not start the line batch: ${error.message}`, 'error');
  }
}

export async function generateAllSubtitles() {
  const regenerate = batchAllDone('subtitle');
  if (!(await persistBeforeGeneration(
    regenerate ? 'regenerating the subtitles' : 'writing the subtitles',
  ))) return;
  $('job-bar').hidden = true;
  try {
    // Subtitles are text only, so the server returns when they are all written.
    const response = await api(`/api/projects/${studio.project.id}/subtitles`, {
      method: 'POST',
      body: JSON.stringify({ only_missing: !regenerate }),
    });
    const count = response.count || 0;
    const skipped = (response.skipped || []).length;
    await loadMedia();
    await loadFlow();
    renderStory();
    toast(
      `Subtitles written for ${count} scene${count === 1 ? '' : 's'}.` +
        (skipped ? ` ${skipped} scene(s) skipped.` : ''),
    );
  } catch (error) {
    toast(`Could not write subtitles: ${error.message}`, 'error');
  }
}

export const REFINE_STRENGTHS = [
  ['0.2', 'Refine 0.20 · polish'],
  ['0.4', 'Refine 0.40 · materials'],
  ['0.55', 'Refine 0.55 · restyle'],
  ['0.7', 'Refine 0.70 · repaint'],
];

export async function refineImage(scene, provider = 'draw-things', strength = 0.4) {
  if (isLocked('image', scene.id)) return;
  if (!(await persistBeforeGeneration('refining the image'))) return;
  $('job-bar').hidden = false;
  $('job-message').textContent = `Refining ${scene.id}…`;
  $('job-detail').textContent = `${provider} · img2img ${strength}`;
  try {
    const result = await api(`/api/projects/${studio.project.id}/scenes/${scene.id}/image/refine`, {
      method: 'POST',
      body: JSON.stringify({ provider, strength }),
    });
    pollMediaJob(result.job_id);
  } catch (error) {
    $('job-bar').hidden = true;
    toast(`Could not start the refinement: ${error.message}`, 'error');
  }
}

export async function generateImage(scene, provider = 'mock', model = '') {
  if (isLocked('image', scene.id)) return;
  if (!(await persistBeforeGeneration('drawing the image'))) return;
  $('job-bar').hidden = false;
  $('job-message').textContent = `Image for ${scene.id}…`;
  $('job-detail').textContent = model ? `${provider} · ${model}` : provider;
  try {
    const result = await api(`/api/projects/${studio.project.id}/scenes/${scene.id}/image`, {
      method: 'POST',
      body: JSON.stringify({ provider, model }),
    });
    pollMediaJob(result.job_id);
  } catch (error) {
    $('job-bar').hidden = true;
    toast(`Could not start the image: ${error.message}`, 'error');
  }
}

export function clipPromptArea(scene) {
  studio.clipPrompts = studio.clipPrompts || {};
  const area = el('textarea', {
    class: 'clip-prompt',
    rows: '3',
    placeholder: 'Motion prompt sent to the video engine…',
    title: 'English: the scene action plus the approved image prompt. Edit it to steer the motion.',
  });
  const saved = studio.clipPrompts[scene.id];
  area.value = saved || '';
  // "auto" means the text came from the scene: it is shown to the user but
  // sent as no override, so the server still notices when the scene changes.
  area.dataset.auto = saved === undefined ? '1' : '0';
  area.addEventListener('input', () => {
    if (area.value.trim()) {
      studio.clipPrompts[scene.id] = area.value;
      area.dataset.auto = '0';
      return;
    }
    // A cleared box means "derive it from the scene again", so the next render
    // refills it instead of leaving the panel permanently empty.
    delete studio.clipPrompts[scene.id];
    area.dataset.auto = '1';
  });
  if (saved === undefined) {
    // Fill the editable default once, without overwriting anything typed.
    api(`/api/projects/${studio.project.id}/scenes/${scene.id}/clip-prompt`)
      .then((data) => {
        if (studio.clipPrompts[scene.id] === undefined && area.isConnected) {
          area.value = data.prompt || '';
          area.dataset.auto = '1';
        }
      })
      .catch(() => {});
  }
  return area;
}

export async function generateClip(scene, provider, prompt = '', auto = false) {
  if (isLocked('clip', scene.id)) return;
  if (!(await persistBeforeGeneration('animating the clip'))) return;
  if (!provider) {
    const select = document.querySelector('#story-scenes .scene-media select.video-select');
    provider = select ? select.value : '';
  }
  $('job-bar').hidden = false;
  $('job-message').textContent = `Clip for ${scene.id} (${provider})…`;
  $('job-detail').textContent = '';
  try {
    // An auto-filled prompt is not an override: only text the user edited is
    // sent, so the clip stays tied to the scene action and direction.
    const body = prompt.trim() && !auto ? { provider, prompt } : { provider };
    const result = await api(`/api/projects/${studio.project.id}/scenes/${scene.id}/video`, {
      method: 'POST',
      body: JSON.stringify(body),
    });
    pollMediaJob(result.job_id);
  } catch (error) {
    $('job-bar').hidden = true;
    toast(`Could not start the clip: ${error.message}`, 'error');
  }
}

export async function approveAsset(asset) {
  try {
    const updated = await api(
      `/api/projects/${studio.project.id}/media/${asset.id}/approve`,
      { method: 'POST' },
    );
    await loadMedia();
    await refreshProject();
    renderStory();
    toast(updated.stage ? `Approved · project stage: ${STAGE_LABELS[updated.stage] || updated.stage}` : 'Approved.');
  } catch (error) {
    toast(`Approve failed: ${error.message}`, 'error');
  }
}

export async function deleteAsset(asset) {
  if (!window.confirm('Delete this file from the project folder?')) return;
  try {
    await api(`/api/projects/${studio.project.id}/media/${asset.id}`, { method: 'DELETE' });
    await loadMedia();
    renderStory();
  } catch (error) {
    toast(`Delete failed: ${error.message}`, 'error');
  }
}

export async function refreshProject() {
  try {
    studio.project = await api(`/api/projects/${studio.project.id}`);
    updateStudioMeta();
  } catch (error) {
    /* stage refresh is cosmetic; ignore */
  }
}

export async function generateCharacterImage(character, providerId = '', modelId = '') {
  if (!(await persistBeforeGeneration('drawing the character reference'))) return;
  const provider = providerId
    ? studio.imageProviders.find((item) => item.id === providerId)
    : preferredProvider(studio.imageProviders);
  if (!provider) {
    toast('No image engine is available. Install draw-things-cli, start ComfyUI, or upload a reference.', 'error');
    return;
  }
  const prompts = (studio.media || [])
    .filter(
      (asset) => asset.asset_type === 'character_prompt' && asset.character_id === character.id,
    )
    .sort((a, b) => String(a.created_at || '').localeCompare(String(b.created_at || '')));
  const prompt = prompts.length ? prompts[prompts.length - 1].prompt || '' : '';
  $('job-bar').hidden = false;
  $('job-message').textContent = `Reference for ${character.name || character.id}…`;
  $('job-detail').textContent = `Image engine: ${provider.name}`;
  try {
    const response = await api(
      `/api/projects/${studio.project.id}/characters/${character.id}/image`,
      { method: 'POST', body: JSON.stringify({ provider: provider.id, model: modelId, prompt }) },
    );
    await runJob(response.job_id, async () => {
      await loadMedia();
      renderStory();
      toast('Reference image generated and approved.');
    });
  } catch (error) {
    $('job-bar').hidden = true;
    toast(error.message, 'error');
  }
}

export async function generateAllReferences() {
  const regenerate = batchAllDone('references');
  if (!(await persistBeforeGeneration(
    regenerate ? 'regenerating the character references' : 'drawing the character references',
  ))) return;
  const choice = resolvedImageChoice('');
  if (!choice.provider) {
    toast('No image engine is available. Install one or upload references.', 'error');
    return;
  }
  $('job-bar').hidden = false;
  $('job-message').textContent = regenerate
    ? 'Redrawing every character reference from the first character…'
    : 'Drawing missing character references…';
  $('job-detail').textContent = `Image engine: ${choice.provider}${choice.model ? ` · ${choice.model}` : ''}`;
  try {
    const response = await api(`/api/projects/${studio.project.id}/characters/images`, {
      method: 'POST',
      body: JSON.stringify({
        provider: choice.provider,
        model: choice.model,
        only_missing: !regenerate,
      }),
    });
    const count = (response.character_ids || []).length;
    const skipped = (response.skipped || []).length;
    toast(
      `${count} reference${count === 1 ? '' : 's'} queued in one job.` +
        (skipped ? ` ${skipped} skipped.` : ''),
    );
    watchJob(response.job_id, 1200)
      .then(async () => {
        await loadMedia();
        await loadFlow();
        renderStory();
        toast('Character references ready and approved.');
      })
      .catch(async (error) => {
        $('job-bar').hidden = true;
        toast(
          error.job ? error.message : `Lost track of the reference batch: ${error.message}`,
          'error',
        );
        await loadMedia();
        renderStory();
      });
  } catch (error) {
    $('job-bar').hidden = true;
    toast(`Could not start the reference batch: ${error.message}`, 'error');
  }
}

export async function uploadReference(characterId, file) {
  if (!file) return;
  try {
    const response = await fetch(
      `/api/projects/${studio.project.id}/characters/${characterId}/reference?filename=${encodeURIComponent(file.name)}`,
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
    toast('Reference image saved.');
    await loadMedia();
    renderStory();
  } catch (error) {
    toast(`Upload failed: ${error.message}`, 'error');
  }
}

export async function loadProviders() {
  try {
    const data = await api('/api/providers');
    studio.ttsProviders = data.tts_providers || [];
    studio.musicProviders = data.music_providers || [];
    studio.sfxProviders = data.sfx_providers || [];
    studio.sfxKinds = data.sfx_kinds || [];
  } catch (error) {
    studio.ttsProviders = [];
  }
  updateProviderNote();
  renderEngineDefaults();
}

/* One refresh path for jobs finished outside a panel callback (restored after
   a reload, or a production stage that made assets). */
export async function syncStudioAfterJob(job) {
  if (!studio.project) return;
  if (job && job.project_id && job.project_id !== studio.project.id) return;
  await loadMedia();
  await refreshProject();
  renderStory();
  if (typeof refreshProduction === 'function') refreshProduction();
}

export async function runJob(jobId, onSuccess, onStop) {
  try {
    await onSuccess(await watchJob(jobId, 800));
  } catch (error) {
    if (error.cancelled) {
      toast('Cancelled.');
    } else {
      toast(
        error.job ? error.message : `Lost track of the job: ${error.message}`,
        'error',
      );
    }
    if (onStop) onStop(error.job);
  }
}

export async function generateNarration(sceneId, provider) {
  if (!(await persistBeforeGeneration('generating narration'))) return;
  $('job-bar').hidden = false;
  $('job-message').textContent = 'Generating narration…';
  $('job-detail').textContent = `Scene ${sceneId} · voice engine: ${provider}`;
  try {
    const response = await api(`/api/projects/${studio.project.id}/scenes/${sceneId}/voice`, {
      method: 'POST',
      body: JSON.stringify({ provider }),
    });
    runJob(response.job_id, async () => {
      await loadMedia();
      await refreshProject();
      renderStory();
      toast('Narration generated — review it, then approve.');
    });
  } catch (error) {
    $('job-bar').hidden = true;
    toast(error.message, 'error');
  }
}

export async function uploadVoice(sceneId, file) {
  if (!file) return;
  try {
    const response = await fetch(
      `/api/projects/${studio.project.id}/scenes/${sceneId}/voice/upload?filename=${encodeURIComponent(file.name)}`,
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
    toast('Recording imported and approved.');
    await loadMedia();
    await refreshProject();
    renderStory();
  } catch (error) {
    toast(`Upload failed: ${error.message}`, 'error');
  }
}

export async function generateSubtitles(sceneId) {
  try {
    await api(`/api/projects/${studio.project.id}/scenes/${sceneId}/subtitles`, {
      method: 'POST',
    });
    await loadMedia();
    await refreshProject();
    renderStory();
    toast('Subtitles generated.');
  } catch (error) {
    toast(error.message, 'error');
  }
}

export async function saveSubtitles(sceneId, text) {
  try {
    await api(`/api/projects/${studio.project.id}/scenes/${sceneId}/subtitles`, {
      method: 'PUT',
      body: JSON.stringify({ text }),
    });
    await loadMedia();
    renderStory();
    toast('Subtitles saved.');
  } catch (error) {
    toast(`Save failed: ${error.message}`, 'error');
  }
}
