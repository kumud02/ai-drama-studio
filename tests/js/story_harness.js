/* Entry for the VM tests: bundles the story modules the tests drive and puts
   their internals on the global object the test context provides. The page
   entry (app/static/js/story.js) is not imported, so no DOM wiring runs. */

import {
  markStoryDirty,
  persistBeforeGeneration,
  persistDraft,
  refreshStorySaveState,
} from "../../app/static/js/story/editing.js";
import { batchOnlyMissing, refreshBatchButtons } from "../../app/static/js/story/scene-panels.js";
import { studio } from "../../app/static/js/story/state.js";

Object.assign(globalThis, {
  studio,
  markStoryDirty,
  persistBeforeGeneration,
  persistDraft,
  refreshStorySaveState,
  batchOnlyMissing,
  refreshBatchButtons,
});
