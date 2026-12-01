/* Regression: scene/character edits must expose Save even when the story
   header is read-only, and generation must persist them before reading the
   saved document. Bundles the real story modules and runs them in a VM with
   the DOM boundary stubbed. */

import { expect, test } from "bun:test";
import vm from "node:vm";

async function storyBundle() {
  const result = await Bun.build({
    entrypoints: [new URL("./story_harness.js", import.meta.url).pathname],
    format: "iife",
    target: "browser",
  });
  if (!result.success) throw new Error(result.logs.join("\n"));
  return result.outputs[0].text();
}

const SOURCE = await storyBundle();

function fakeNode() {
  const classes = new Set();
  return {
    hidden: false,
    disabled: false,
    textContent: "",
    value: "",
    title: "",
    isConnected: true,
    classList: {
      add: (name) => classes.add(name),
      remove: (name) => classes.delete(name),
      toggle: (name, force) => {
        const on = force === undefined ? !classes.has(name) : Boolean(force);
        if (on) classes.add(name);
        else classes.delete(name);
        return on;
      },
      contains: (name) => classes.has(name),
    },
    addEventListener: () => {},
    querySelectorAll: () => [],
    focus: () => {},
    scrollIntoView: () => {},
  };
}

function harness() {
  const saveBar = fakeNode();
  const saveBtn = fakeNode();
  const status = fakeNode();
  const calls = [];
  const toasts = [];
  let locked = false;
  const context = {
    api: async (path, options = {}) => {
      calls.push({ path, method: options.method || "GET" });
      const document = JSON.parse(options.body).document;
      return { document, version: { version: 2 } };
    },
    $: (id) => {
      if (id === "save-story-btn") return saveBtn;
      if (id === "save-status") return status;
      return fakeNode();
    },
    document: {
      querySelector: (selector) => (selector === ".save-bar" ? saveBar : null),
      querySelectorAll: () => [],
      addEventListener: () => {},
      activeElement: null,
    },
    isLocked: () => locked,
    toast: (message) => toasts.push(message),
    window: { confirm: () => true },
    console,
    setTimeout,
    clearTimeout,
  };
  vm.createContext(context);
  vm.runInContext(SOURCE, context, { filename: "story.js" });
  const studio = vm.runInContext("studio", context);
  studio.project = { id: "p1" };
  studio.doc = { title: "First", scenes: [], characters: [] };
  studio.savedSignature = JSON.stringify(studio.doc);
  return {
    studio,
    saveBar,
    saveBtn,
    status,
    calls,
    toasts,
    setLocked: (value) => {
      locked = value;
    },
    refresh: () => vm.runInContext("refreshStorySaveState()", context),
    markDirty: () => vm.runInContext("markStoryDirty()", context),
    persistBefore: (label) =>
      vm.runInContext(`persistBeforeGeneration(${JSON.stringify(label)})`, context),
    persistDraft: () => vm.runInContext("persistDraft()", context),
  };
}

test("Save is visible and enables as soon as a scene/character edit is unsaved", () => {
  const h = harness();
  h.refresh();
  expect(h.saveBar.hidden).toBe(false);
  expect(h.saveBtn.disabled).toBe(true);

  h.studio.doc.scenes.push({ id: "scene-001", title: "Edited" });
  h.markDirty();

  expect(h.saveBar.hidden).toBe(false);
  expect(h.saveBar.classList.contains("is-dirty")).toBe(true);
  expect(h.saveBtn.disabled).toBe(false);
  expect(h.status.textContent).toContain("Unsaved changes");
});

test("generation persists dirty edits once and does not create a version when clean", async () => {
  const h = harness();
  h.studio.doc.characters.push({ id: "character-1", name: "Asha" });
  h.markDirty();

  expect(await h.persistBefore("drawing the image")).toBe(true);
  expect(h.calls).toEqual([
    { path: "/api/projects/p1/story", method: "PUT" },
  ]);
  expect(h.saveBtn.disabled).toBe(true);
  expect(h.status.textContent).toBe("");

  expect(await h.persistDraft()).toBeNull();
  expect(h.calls).toHaveLength(1);
});

test("generation refuses to use unsaved edits when the script is locked", async () => {
  const h = harness();
  h.studio.doc.scenes.push({ id: "scene-001", title: "Edited" });
  h.markDirty();
  h.setLocked(true);

  expect(await h.persistBefore("drawing the image")).toBe(false);
  expect(h.calls).toHaveLength(0);
  expect(h.toasts.at(-1)).toContain("Save the script before drawing the image");
});
