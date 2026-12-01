/* Scene preview: one scene finished — picture, speech, effect, subtitle cues
   and lip sync — so timing is fixed before the whole film is rendered. Every
   number comes from GET /scenes/{id}/preview; nothing is invented in the UI. */

const PREVIEW = { sceneId: '', data: null, url: '', wired: false };

function previewScenes() {
  return (studio.doc && studio.doc.scenes) || [];
}

function previewSelectedScene() {
  return previewScenes().find((scene) => scene.id === PREVIEW.sceneId) || null;
}

function previewSeconds(value) {
  return `${(Number(value) || 0).toFixed(2)}s`;
}

function previewRenderScenes() {
  const select = $('preview-scene');
  if (!select) return;
  const scenes = previewScenes();
  select.replaceChildren(
    ...scenes.map((scene, index) =>
      el('option', {
        value: scene.id,
        text: `${index + 1}. ${scene.title || scene.id}`,
      }),
    ),
  );
  if (scenes.some((scene) => scene.id === PREVIEW.sceneId)) {
    select.value = PREVIEW.sceneId;
  } else if (scenes.length) {
    PREVIEW.sceneId = scenes[0].id;
    select.value = PREVIEW.sceneId;
  }
}

async function previewLoad(sceneId) {
  if (!studio.project || !sceneId) return;
  try {
    PREVIEW.data = await api(
      `/api/projects/${studio.project.id}/scenes/${sceneId}/preview`,
    );
    PREVIEW.sceneId = sceneId;
    previewRender();
  } catch (error) {
    PREVIEW.data = null;
    const stage = $('preview-stage');
    if (stage) {
      stage.className = 'preview-stage is-empty';
      stage.replaceChildren(
        el('p', { class: 'muted small', text: error.message }),
      );
    }
    const note = $('preview-note');
    if (note) note.textContent = '';
  }
}

/* The stage is rebuilt only when the file changes, so dragging a slider or
   toggling an option never resets playback. */
function previewStage(data) {
  const stage = $('preview-stage');
  if (!stage) return;
  const url = (data.preview && data.preview.url) || (data.source && data.source.url) || '';
  if (!url) {
    PREVIEW.url = '';
    stage.className = 'preview-stage is-empty';
    stage.replaceChildren(
      el('p', { class: 'muted small', text: 'No clip for this scene yet.' }),
    );
    return;
  }
  if (PREVIEW.url === url && stage.querySelector('video')) return;
  PREVIEW.url = url;
  stage.className = 'preview-stage';
  const caption = el('div', { class: 'preview-caption', id: 'preview-caption' });
  caption.hidden = true;
  const video = el('video', {
    id: 'preview-video',
    src: url,
    controls: 'controls',
    playsinline: 'playsinline',
    preload: 'metadata',
  });
  video.addEventListener('timeupdate', previewCaption);
  video.addEventListener('seeked', previewCaption);
  stage.replaceChildren(video, caption);
}

function previewCaption() {
  const video = $('preview-video');
  const box = $('preview-caption');
  const subs = $('preview-subs');
  if (!video || !box) return;
  if (!subs || !subs.checked || !PREVIEW.data) {
    box.hidden = true;
    return;
  }
  const now = video.currentTime;
  const cue = (PREVIEW.data.cues || []).find(
    (item) => now >= item.start && now <= item.end,
  );
  box.textContent = cue ? cue.text : '';
  box.hidden = !cue;
}

function previewOptions(data) {
  const voice = $('preview-voice');
  const sfx = $('preview-sfx');
  const music = $('preview-music');
  const options = (data.preview && data.preview.options) || data.options || {};
  if (voice) voice.value = options.voice || 'dialogue';
  if (sfx) sfx.checked = options.sfx !== false;
  if (music) music.checked = Boolean(options.music);
}

function previewMeta(data) {
  const meta = $('preview-meta');
  if (!meta) return;
  const bits = [`scene ${data.scene.order}`, `${Number(data.scene.duration).toFixed(1)}s`];
  if (data.source) {
    bits.push(data.source.lip_synced ? 'lip-synced clip' : 'clip');
  } else {
    bits.push('no clip yet');
  }
  bits.push(`${data.lines.filter((line) => line.approved).length}/${data.lines.length} lines voiced`);
  bits.push(`${(data.cues || []).length} subtitle cues`);
  meta.textContent = bits.join(' · ');
}

function previewNote(data) {
  const note = $('preview-note');
  if (!note) return;
  let text = '';
  if (!data.source) {
    text = 'Approve a clip for this scene first — the preview starts from it.';
  } else if (!data.preview) {
    text = 'No preview built yet. Build one to hear the voice, effect and music together.';
  } else if (data.preview.stale) {
    text = 'Timings or takes changed since this preview — rebuild to see the current scene.';
  } else {
    const voice =
      data.preview.options.voice === 'dialogue'
        ? 'dialogue lines'
        : data.preview.options.voice === 'narration'
          ? 'whole-scene narration'
          : 'no voice';
    const extras = [];
    if (data.preview.options.sfx) extras.push('scene effect');
    if (data.preview.options.music) extras.push('music bed');
    text = `Preview: ${voice}${extras.length ? ` + ${extras.join(' + ')}` : ''}.`;
    if (data.preview.options.voice === 'dialogue' && !data.lines.length) {
      text += ' This scene has no dialogue lines, so it plays without speech.';
    }
    text += ' Subtitles are an in-player overlay, not burned into the file.';
  }
  note.textContent = text;
}

function previewRenderTimeline(data) {
  const box = $('preview-timeline');
  if (!box) return;
  if (!data.lines.length) {
    box.replaceChildren(
      el('p', {
        class: 'muted small',
        text: 'No dialogue lines: this scene is heard as whole-scene narration or silence.',
      }),
    );
    return;
  }
  const maxStart = Math.max(0, data.scene.duration - 0.05);
  box.replaceChildren(
    ...data.lines.map((line) => {
      const heading = el('div', { class: 'preview-line-head' }, [
        el('strong', { text: `${line.character} · line ${line.index + 1}` }),
        line.approved
          ? el('span', { class: 'muted small', text: ` · ${previewSeconds(line.length)}` })
          : el('span', { class: 'muted small', text: ' · not voiced yet' }),
      ]);
      const text = el('div', { class: 'preview-line-text', text: line.text || '(empty line)' });
      if (!line.approved) {
        return el('div', { class: 'preview-line' }, [
          heading,
          text,
          el('p', {
            class: 'preview-line-missing',
            text: 'Voice this line on the Sound step to place it here.',
          }),
        ]);
      }

      const startLabel = el('span', { class: 'preview-time', text: previewSeconds(line.offset) });
      const start = el('input', {
        class: 'preview-range',
        type: 'range',
        min: '0',
        max: String(Math.max(0, Math.min(maxStart, data.scene.duration - Math.max(0.05, line.length)))),
        step: '0.05',
        value: String(line.offset),
        title: 'When this line starts inside the scene',
      });
      start.addEventListener('input', () => {
        startLabel.textContent = previewSeconds(start.value);
      });
      start.addEventListener('change', () =>
        previewPatchLine(line.index, { offset: Number(start.value) }),
      );

      const trimIn = el('input', {
        type: 'number',
        class: 'preview-number',
        min: '0',
        step: '0.05',
        value: String(line.trim_start.toFixed(2)),
        title: 'Trim in (seconds of the take)',
      });
      const trimOut = el('input', {
        type: 'number',
        class: 'preview-number',
        min: '0',
        step: '0.05',
        value: String((line.trim_end || line.duration_sec).toFixed(2)),
        title: 'Trim out (seconds of the take)',
      });
      const applyTrim = () =>
        previewPatchLine(line.index, {
          trim_start: Math.max(0, Number(trimIn.value) || 0),
          trim_end: Math.max(0, Number(trimOut.value) || 0),
        });
      trimIn.addEventListener('change', applyTrim);
      trimOut.addEventListener('change', applyTrim);

      return el('div', { class: 'preview-line' }, [
        heading,
        text,
        el('div', { class: 'preview-line-controls' }, [
          el('span', { class: 'muted small', text: 'starts' }),
          start,
          startLabel,
          el('span', { class: 'muted small', text: 'trim' }),
          trimIn,
          el('span', { class: 'muted small', text: '→' }),
          trimOut,
        ]),
      ]);
    }),
  );
}

async function previewPatchLine(index, body) {
  if (!studio.project || !PREVIEW.sceneId) return;
  try {
    await api(
      `/api/projects/${studio.project.id}/scenes/${PREVIEW.sceneId}/lines/${index}`,
      { method: 'PATCH', body: JSON.stringify(body) },
    );
    await previewLoad(PREVIEW.sceneId);
    toast('Timeline updated — rebuild the preview to hear the change.');
  } catch (error) {
    toast(`Timeline: ${error.message}`, 'error');
    await previewLoad(PREVIEW.sceneId);
  }
}

function previewRenderLipsync(data) {
  const box = $('preview-lipsync');
  if (!box) return;
  const scene = previewSelectedScene();
  const providers = (studio.lipsyncProviders || []).filter((item) => item.available);
  const select = el('select', { class: 'mini-select', title: 'Lip-sync engine' });
  for (const provider of providers.length ? providers : [{ id: 'manual', name: 'Manual handoff' }]) {
    select.appendChild(el('option', { value: provider.id, text: provider.name }));
  }
  const picker = el('input', {
    type: 'file',
    accept: 'video/mp4,video/quicktime,video/webm',
  });
  picker.addEventListener('change', async (event) => {
    const file = event.target.files && event.target.files[0];
    event.target.value = '';
    if (!file || !scene) return;
    await importLipsync(scene, file);
    await previewLoad(PREVIEW.sceneId);
  });

  box.replaceChildren(
    el('p', {
      class: 'muted small',
      text: data.lipsync
        ? `Approved lip-synced clip (${previewSeconds(data.lipsync.duration_sec)}) — the preview and the render use it instead of the plain clip.`
        : 'No lip-synced clip: the render uses the plain clip, so a face on camera will not match its speech.',
    }),
    el('div', { class: 'preview-line-controls' }, [
      select,
      el('button', {
        class: 'btn',
        type: 'button',
        text: 'Prepare lip sync',
        onclick: () => scene && prepareLipsync(scene, select.value),
      }),
      el('label', { class: 'btn file-btn' }, [
        el('span', { text: 'Import synced clip' }),
        picker,
      ]),
      el('button', {
        class: 'btn btn-ghost',
        type: 'button',
        text: 'Open in scene cards',
        onclick: () => scene && goToSceneLipsync(scene.id),
      }),
    ]),
  );
}

function previewRender() {
  const data = PREVIEW.data;
  if (!data) return;
  previewMeta(data);
  previewStage(data);
  previewOptions(data);
  previewNote(data);
  previewRenderTimeline(data);
  previewRenderLipsync(data);
  const build = $('preview-build');
  if (build) build.disabled = !data.source;
}

async function previewBuild() {
  const data = PREVIEW.data;
  if (!studio.project || !data) return;
  if (!data.source) {
    toast('Approve a clip for this scene first.', 'error');
    return;
  }
  const body = {
    voice: $('preview-voice') ? $('preview-voice').value : 'dialogue',
    sfx: Boolean($('preview-sfx') && $('preview-sfx').checked),
    music: Boolean($('preview-music') && $('preview-music').checked),
  };
  const button = $('preview-build');
  if (button) button.disabled = true;
  try {
    const started = await api(
      `/api/projects/${studio.project.id}/scenes/${PREVIEW.sceneId}/preview`,
      { method: 'POST', body: JSON.stringify(body) },
    );
    if (started.reused) {
      toast('This preview already matches those options.');
    } else {
      await watchJob(started.job_id, 700);
      toast('Scene preview ready.');
    }
    PREVIEW.url = '';
    await previewLoad(PREVIEW.sceneId);
  } catch (error) {
    toast(`Preview: ${error.message}`, 'error');
  } finally {
    if (button) button.disabled = false;
  }
}

function previewOnStep(stepId) {
  if (stepId !== 'preview' || !studio.project) return;
  previewRenderScenes();
  const scenes = previewScenes();
  if (!scenes.some((scene) => scene.id === PREVIEW.sceneId)) {
    PREVIEW.sceneId = scenes.length ? scenes[0].id : '';
  }
  if (PREVIEW.sceneId) previewLoad(PREVIEW.sceneId);
}

function previewWire() {
  if (PREVIEW.wired) return;
  PREVIEW.wired = true;
  const select = $('preview-scene');
  if (select) {
    select.addEventListener('change', () => {
      PREVIEW.sceneId = select.value;
      PREVIEW.url = '';
      previewLoad(PREVIEW.sceneId);
    });
  }
  const build = $('preview-build');
  if (build) build.addEventListener('click', previewBuild);
  for (const id of ['preview-subs']) {
    const box = $(id);
    if (box) box.addEventListener('change', previewCaption);
  }
  for (const id of ['preview-voice', 'preview-sfx', 'preview-music']) {
    const input = $(id);
    if (input) {
      input.addEventListener('change', () => {
        const note = $('preview-note');
        if (note) note.textContent = 'Options changed — build the preview to hear them.';
      });
    }
  }
}

window.addEventListener('DOMContentLoaded', () => {
  previewWire();
  // The preview page loads when it is opened and after a project switch.
  if (typeof applyFlowStep === 'function' && !applyFlowStep.previewWrapped) {
    const originalStep = applyFlowStep;
    const stepWrapped = (id, options) => {
      const result = originalStep(id, options);
      previewOnStep(studio.flowStep);
      return result;
    };
    stepWrapped.previewWrapped = true;
    window.applyFlowStep = stepWrapped;
  }
  if (typeof openStoryStudio === 'function' && !openStoryStudio.previewWrapped) {
    const originalOpen = openStoryStudio;
    const openWrapped = async (...args) => {
      PREVIEW.sceneId = '';
      PREVIEW.data = null;
      PREVIEW.url = '';
      const result = await originalOpen(...args);
      previewRenderScenes();
      previewOnStep(studio.flowStep);
      return result;
    };
    openWrapped.previewWrapped = true;
    window.openStoryStudio = openWrapped;
  }
});
