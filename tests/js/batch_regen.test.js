/* When every item in a batch is already current, the same control becomes a
   regenerate action. Bundles the story modules and runs them with the DOM
   stubbed to check that decision. */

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

const BUTTONS = {
  "all-images-btn": "images",
  "all-clips-btn": "clips",
  "all-voice-btn": "voice",
  "all-lines-btn": "lines",
  "all-subtitles-btn": "subtitles",
  "all-references-btn": "references",
  "all-lipsync-btn": "lip sync",
};

function fakeNode() {
  return {
    hidden: false,
    disabled: false,
    textContent: "",
    title: "",
    value: "",
    isConnected: true,
    classList: { add: () => {}, remove: () => {}, toggle: () => {} },
    addEventListener: () => {},
    querySelectorAll: () => [],
    focus: () => {},
    scrollIntoView: () => {},
  };
}

function harness() {
  const buttons = {};
  for (const id of Object.keys(BUTTONS)) buttons[id] = fakeNode();
  const context = {
    api: async () => ({}),
    $: (id) => buttons[id] || fakeNode(),
    document: {
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener: () => {},
      activeElement: null,
    },
    isLocked: () => false,
    toast: () => {},
    window: { confirm: () => true },
    console,
    setTimeout,
    clearTimeout,
  };
  vm.createContext(context);
  vm.runInContext(SOURCE, context, { filename: "story.js" });
  const studio = vm.runInContext("studio", context);
  studio.project = { id: "p1" };
  studio.production = {
    checklist: [
      {
        image: { status: "approved" },
        clip: { status: "approved" },
        voice: { status: "approved" },
        subtitle: { status: "approved" },
        lipsync: { status: "approved" },
      },
    ],
  };
  studio.flow = {
    steps: [{ id: "characters", done: true }],
    preflight: {
      checks: [{ id: "dialogue", total: 2, remaining: 0 }],
    },
  };
  return {
    studio,
    buttons,
    refresh: () => vm.runInContext("refreshBatchButtons()", context),
    onlyMissing: (kind) => vm.runInContext(`batchOnlyMissing(${JSON.stringify(kind)})`, context),
  };
}

test("a completed batch becomes a regenerate-from-the-first-item action", () => {
  const h = harness();
  h.refresh();

  expect(h.onlyMissing("image")).toBe(false);
  expect(h.onlyMissing("clip")).toBe(false);
  expect(h.onlyMissing("voice")).toBe(false);
  expect(h.onlyMissing("lines")).toBe(false);
  expect(h.onlyMissing("subtitle")).toBe(false);
  expect(h.onlyMissing("references")).toBe(false);
  expect(h.onlyMissing("lipsync")).toBe(false);
  expect(h.buttons["all-images-btn"].textContent).toBe("Regenerate all images");
  expect(h.buttons["all-lines-btn"].textContent).toBe("Regenerate all lines");
  expect(h.buttons["all-references-btn"].textContent).toBe("Regenerate all references");
});

test("one missing or stale item keeps the normal missing-work batch", () => {
  const h = harness();
  h.studio.production.checklist[0].image = { status: "stale" };
  h.studio.flow.preflight.checks[0].remaining = 1;
  h.refresh();

  expect(h.onlyMissing("image")).toBe(true);
  expect(h.onlyMissing("lines")).toBe(true);
  expect(h.onlyMissing("clip")).toBe(false);
  expect(h.buttons["all-images-btn"].textContent).toBe("Generate all images");
  expect(h.buttons["all-lines-btn"].textContent).toBe("Voice missing lines");
  expect(h.buttons["all-clips-btn"].textContent).toBe("Regenerate all clips");
});
