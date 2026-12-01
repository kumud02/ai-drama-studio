/* Story Studio module: project style and the Story Studio entry points.
   Split out of story.js; the entry module wires the page together. */

import { closeDtModal } from './drawthings.js';
import { addCharacter, addScene, confirmLeaveStory, discardStoryDraft, focusScriptScene, markStoryDirty, saveStory, storyHasUnsavedEdits } from './editing.js';
import { generateMusic, loadExports, loadMusic, renderProject, uploadMusic } from './exports-music.js';
import { copyDt, importDt, loadDrawThings, prepareDt, refreshDtPrompt } from './line-studio.js';
import { closeImageLightbox, generateAllClips, generateAllImages, generateAllReferences, generateAllSubtitles, generateAllVoice, generateDtImage, generateMissingLines, loadProviders, openImageLightbox } from './media-actions.js';
import { closeNaturalizeModal } from './naturalize-modal.js';
import { loadGenerationRecommendations, loadGenerationSettings, loadMedia, updateProviderNote } from './scene-panels.js';
import { MODEL_KEY, studio } from './state.js';
import { PROVIDER_KEY, deleteStory, fillStoryModels, generateStory, loadModels, loadStory, renderStory, reopenStoryBrief, rewriteUnlockedScenes, setStoryEditing, testModel, updateStudioMeta } from './story-panel.js';

/* ----------------------------------------------------------------- style */

export function syncStyleSelect() {
  const select = $('project-style');
  if (!select || !studio.project) return;
  const source = $('style');
  // The project form is the one list of styles; clone it instead of keeping a
  // second copy here that could drift from the server's render hints.
  if (source && !select.options.length) {
    select.replaceChildren(
      ...[...source.options].map((option) =>
        el('option', { value: option.value, text: option.textContent }),
      ),
    );
  }
  const style = studio.project.style || '';
  if (style && ![...select.options].some((option) => option.value === style)) {
    select.appendChild(el('option', { value: style, text: style }));
  }
  select.value = style;
}

async function changeProjectStyle(value) {
  if (!studio.project || !value || value === studio.project.style) return;
  const grown = (studio.media || []).some(
    (asset) =>
      ['scene_image', 'scene_clip', 'scene_lipsync'].includes(asset.asset_type) &&
      ['approved', 'ready'].includes(asset.status),
  );
  if (
    grown &&
    !window.confirm(
      'Change the visual style? Existing images and clips are marked stale (not deleted) so you can redraw them in the new look.',
    )
  ) {
    syncStyleSelect();
    return;
  }
  try {
    // The server stales only the drawn work; the story, voice and subtitles stay.
    studio.project = await api(`/api/projects/${studio.project.id}`, {
      method: 'PATCH',
      body: JSON.stringify({ style: value }),
    });
    await loadMedia();
    if (studio.doc) renderStory();
    syncStyleSelect();
    toast(`Visual style: ${studio.project.style}`);
  } catch (error) {
    toast(`Could not change the style: ${error.message}`, 'error');
    syncStyleSelect();
  }
}

/* ------------------------------------------------------------ navigation */

export async function openStoryStudio(project) {
  studio.project = project;
  studio.doc = null;
  studio.version = null;
  studio.jobId = null;
  studio.media = [];
  studio.mediaByScene = {};
  studio.storyEditing = false;
  studio.briefOpen = false;
  studio.generationSettings = { defaults: {}, scenes: {} };
  studio.recommendations = { scene_image: null, video_clip: null };
  studio.draftRestored = false;
  clearTimeout(studio.draftTimer);
  studio.draftTimer = null;
  studio.scriptSceneId = '';
  closeNaturalizeModal();
  $('story-brief-panel').classList.remove('is-stowed');

  $('job-bar').hidden = true;
  $('story-editor').hidden = true;
  $('story-empty').hidden = false;
  $('story-empty').textContent = 'Loading story…';
  $('generate-story-btn').disabled = false;
  const ideaField = $('story-idea');
  if (ideaField) {
    ideaField.value = project.idea || '';
    ideaField.disabled = false;
  }
  $('story-project-title').textContent = project.title;
  showView('story-studio');
  updateStudioMeta();

  if (typeof aiConsoleOnProjectChange === 'function') aiConsoleOnProjectChange();
  // Warm VoiceStudio while the rest of the studio loads. It is best effort:
  // a missing app must never block opening a project.
  api(`/api/projects/${project.id}/voices/preload`, { method: 'POST' }).catch(() => {});

  // Defaults and the recommended engine must be present before the scenes
  // build their engine pickers.
  await Promise.all([loadGenerationSettings(), loadGenerationRecommendations()]);
  await Promise.all([
    loadModels(),
    loadStory(),
    loadMedia(),
    loadProviders(),
    loadExports(),
    loadMusic(),
    loadDrawThings(),
  ]);
  // loadStory may run before loadMedia finishes; render once more with assets.
  if (studio.doc) renderStory();
  // Flow state is fast (local DB); the engine inventory probes services, so it
  // must never hold up the studio.
  await loadFlow();
  loadCapabilities();
}

export function wireStudio() {
  $('story-back-btn').addEventListener('click', () => {
    if (!confirmLeaveStory()) return;
    showView('dashboard');
    loadProjects();
  });
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('beforeunload', (event) => {
      if (!studio.doc || !storyHasUnsavedEdits()) return;
      event.preventDefault();
      event.returnValue = '';
    });
  }
  $('generate-story-btn').addEventListener('click', generateStory);
  $('script-scene-select').addEventListener('change', (event) => {
    studio.scriptSceneId = event.target.value;
    focusScriptScene();
  });
  $('nz-close').addEventListener('click', closeNaturalizeModal);
  $('nz-backdrop').addEventListener('click', closeNaturalizeModal);
  $('edit-story-btn').addEventListener('click', () => setStoryEditing(true));
  $('regenerate-story-btn').addEventListener('click', reopenStoryBrief);
  $('delete-story-btn').addEventListener('click', deleteStory);
  $('rewrite-scenes-btn').addEventListener('click', rewriteUnlockedScenes);
  $('test-model-btn').addEventListener('click', testModel);
  $('save-story-btn').addEventListener('click', saveStory);
  const discardDraft = $('discard-draft-btn');
  if (discardDraft) discardDraft.addEventListener('click', discardStoryDraft);
  const batchScopeField = $('batch-scope');
  if (batchScopeField) batchScopeField.addEventListener('change', updateProviderNote);
  $('add-character-btn').addEventListener('click', addCharacter);
  const allReferences = $('all-references-btn');
  if (allReferences) allReferences.addEventListener('click', generateAllReferences);
  $('add-scene-btn').addEventListener('click', addScene);
  $('project-style').addEventListener('change', (event) => changeProjectStyle(event.target.value));
  $('render-btn').addEventListener('click', renderProject);
  const allImages = $('all-images-btn');
  if (allImages) allImages.addEventListener('click', generateAllImages);
  const allClips = $('all-clips-btn');
  if (allClips) allClips.addEventListener('click', generateAllClips);
  const allVoice = $('all-voice-btn');
  if (allVoice) allVoice.addEventListener('click', generateAllVoice);
  const allLines = $('all-lines-btn');
  if (allLines) allLines.addEventListener('click', generateMissingLines);
  const allSubtitles = $('all-subtitles-btn');
  if (allSubtitles) allSubtitles.addEventListener('click', generateAllSubtitles);
  $('dt-suggest').addEventListener('click', refreshDtPrompt);
  $('dt-prepare').addEventListener('click', prepareDt);
  $('dt-copy').addEventListener('click', copyDt);
  $('dt-import').addEventListener('change', (event) => importDt(event.target.files[0]));
  $('dt-generate').addEventListener('click', generateDtImage);
  const dtBackdrop = $('drawthings-backdrop');
  if (dtBackdrop) dtBackdrop.addEventListener('click', closeDtModal);
  document.addEventListener('click', (event) => {
    const img = event.target.closest ? event.target.closest('img.media-thumb, img.reference-thumb') : null;
    if (img) openImageLightbox(img);
  });
  const lightbox = $('image-lightbox');
  if (lightbox) {
    lightbox.addEventListener('click', (event) => {
      if (event.target === $('image-lightbox-img')) return;
      closeImageLightbox();
    });
  }
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    const box = $('image-lightbox');
    if (box && !box.hidden) {
      closeImageLightbox();
      return;
    }
    const panel = $('drawthings-panel');
    if (panel && !panel.hidden) {
      closeDtModal();
      return;
    }
    const nz = $('nz-modal');
    if (nz && !nz.hidden) closeNaturalizeModal();
  });
  $('music-generate-btn').addEventListener('click', generateMusic);
  $('music-upload').addEventListener('change', (event) => uploadMusic(event.target.files[0]));
  $('story-provider').addEventListener('change', (event) => {
    localStorage.setItem(PROVIDER_KEY, event.target.value);
    fillStoryModels();
  });
  $('story-model').addEventListener('change', (event) => {
    localStorage.setItem(MODEL_KEY, event.target.value);
    localStorage.setItem(`${MODEL_KEY}:${$('story-provider').value}`, event.target.value);
  });

  for (const [id, key] of [
    ['story-title', 'title'],
    ['story-logline', 'logline'],
    ['story-synopsis', 'synopsis'],
  ]) {
    $(id).addEventListener('input', (event) => {
      if (studio.doc) studio.doc[key] = event.target.value;
    });
  }
  // Every scene/character field is rebuilt often, so one delegated listener
  // covers them all and reveals Save as soon as the document differs.
  const storyEditor = $('story-editor');
  if (storyEditor) {
    storyEditor.addEventListener('input', markStoryDirty);
    storyEditor.addEventListener('change', markStoryDirty);
  }
}
