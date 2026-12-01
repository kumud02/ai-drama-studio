/* Regression: Start must refetch the pre-flight even when the drawer still has
   a cached "script locked" copy. Runs the real pipeline.js in a VM with the
   browser boundary stubbed, so deleting the fresh fetch fails this test. */

import { expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const SOURCE = readFileSync(
  new URL("../../app/static/js/pipeline.js", import.meta.url),
  "utf8",
);

function preflight(scriptOk) {
  return {
    ready: scriptOk,
    open: scriptOk ? 0 : 1,
    checks: [
      { id: "story", ok: true, title: "Story", detail: "3 scenes" },
      { id: "script", ok: scriptOk, title: "Script locked", detail: "" },
      { id: "voices", ok: true, title: "Character voices", detail: "" },
      { id: "dialogue", ok: true, title: "Dialogue tested", detail: "" },
    ],
  };
}

function harness({ cachedScriptOk, freshScriptOk }) {
  const studio = { project: { id: "p1" }, production: null };
  const calls = [];
  const toasts = [];
  const fresh = {
    preflight: preflight(freshScriptOk),
    run: null,
    checklist: [],
    validation: {},
  };
  const context = {
    studio,
    api: async (path, options = {}) => {
      calls.push({ path, method: options.method || "GET" });
      if ((options.method || "GET") === "POST") return { job_id: null };
      return fresh;
    },
    toast: (message) => toasts.push(message),
    productionOpen: () => {},
    productionProviders: () => ({ image_provider: "mock", video_provider: "mock" }),
    productionAutoApprove: () => true,
    watchJob: async () => {},
    loadMedia: async () => {},
    renderStory: () => {},
    loadFlow: async () => {},
    studioIsEditing: () => false,
    refreshStudioCards: () => {},
    // A missing drawer/summary makes the real renderers return immediately;
    // productionStart still toggles the job bar.
    $: (id) => (id === "job-bar" ? { hidden: false } : null),
    window: { addEventListener: () => {} },
    document: {
      body: { classList: { contains: () => false, toggle: () => {} } },
      activeElement: null,
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener: () => {},
    },
    console,
    setTimeout,
    clearTimeout,
  };
  vm.createContext(context);
  vm.runInContext(SOURCE, context, { filename: "pipeline.js" });
  const productionStart = vm.runInContext("productionStart", context);
  studio.production = { preflight: preflight(cachedScriptOk), run: null };
  return { studio, calls, toasts, fresh, productionStart };
}

test("Start refetches and blocks a just-unlocked script despite a cached locked preflight", async () => {
  const h = harness({ cachedScriptOk: true, freshScriptOk: false });

  await h.productionStart();

  expect(h.calls.filter((call) => call.method === "GET")).toEqual([
    { path: "/api/projects/p1/production", method: "GET" },
  ]);
  expect(h.calls.filter((call) => call.method === "POST")).toEqual([]);
  expect(h.studio.production).toBe(h.fresh);
  expect(h.toasts.at(-1)).toBe("Start blocked — lock the script.");
});

test("Start proceeds when the fresh preflight is ready", async () => {
  const h = harness({ cachedScriptOk: false, freshScriptOk: true });

  await h.productionStart();

  const gets = h.calls.filter((call) => call.method === "GET");
  expect(gets[0].path).toBe("/api/projects/p1/production");
  const post = h.calls.find((call) => call.method === "POST");
  expect(post).toBeTruthy();
  expect(post.path).toBe("/api/projects/p1/production");
  expect(h.calls.indexOf(post)).toBeGreaterThan(0);
});
