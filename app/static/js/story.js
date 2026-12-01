/* Story Studio entry: imports the feature modules and exposes the small
   surface the other page scripts (and the tests) read from the globals. */
import { closeDtModal } from './story/drawthings.js';
import { focusScriptScene } from './story/editing.js';
import { approveAsset, deleteAsset, syncStudioAfterJob } from './story/media-actions.js';
import { batchAllDone, generationChoice, loadMedia, refreshBatchButtons, statusBadge } from './story/scene-panels.js';
import { studio } from './story/state.js';
import { renderStory } from './story/story-panel.js';
import { openStoryStudio, wireStudio } from './story/style-nav.js';

Object.assign(globalThis, {
  approveAsset,
  batchAllDone,
  closeDtModal,
  deleteAsset,
  focusScriptScene,
  generationChoice,
  loadMedia,
  openStoryStudio,
  refreshBatchButtons,
  renderStory,
  statusBadge,
  studio,
  syncStudioAfterJob,
});

wireStudio();
