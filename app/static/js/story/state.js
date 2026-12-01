/* Story Studio module: shared Studio state.
   Split out of story.js; the entry module wires the page together. */

/* Story Studio: generate a Nepali story with a local Ollama model, then edit
   and save versions. Relies on helpers ($, el, api, toast) from app.js. */

export const studio = {
  project: null,
  doc: null,
  version: null,
  jobId: null,
  media: [],
  mediaByScene: {},
  voices: { characters: [], emotions: [], provider: null, available_voices: [] },
  savedVoices: [],
  // Naturalizer: installed local models plus each line's spoken draft.
  dialogue: { models: null, byKey: {} },
  storyProviders: [],
  imageProviders: [],
  videoProviders: [],
  ttsProviders: [],
  musicProviders: [],
  sfxProviders: [],
  sfxKinds: [],
  music: [],
  approvedMusic: null,
  dt: { info: null, provider: null, job: null, target: 'scene', sceneId: '', characterId: '' },
  exports: [],
  // The brief is only open while generating or after "Regenerate story"; the
  // story itself is read-only until "Edit story".
  storyEditing: false,
  briefOpen: false,
  // Generation engines: project defaults can be overridden per scene.
  generationSettings: { defaults: {}, scenes: {} },
  recommendations: { scene_image: null, video_clip: null },
  // Autosaved editor state that is newer than the saved story version.
  draftRestored: false,
  draftTimer: null,
  // Script step: one scene is shown at a time; the dialogue modal edits its spoken lines.
  scriptSceneId: '',
  nzSceneId: '',
};

export const MODEL_KEY = 'ai-drama-studio:story-model';
