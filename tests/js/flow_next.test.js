/* Regression: the Next button follows the backend's next_action, not the next
   tab in FLOW_STEP_IDS. Runs the real flow.js with the browser boundary stubbed. */

import { expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const SOURCE = readFileSync(
  new URL("../../app/static/js/flow.js", import.meta.url),
  "utf8",
);

function harness(nextAction) {
  const calls = [];
  const studio = { flow: { next_action: nextAction }, flowStep: "story" };
  const button = { disabled: false, isConnected: true, classList: { toggle: () => {} } };
  const context = {
    studio,
    __calls: calls,
    $: (id) => (id === "flow-next-btn" ? button : { addEventListener: () => {} }),
    document: {
      getElementById: () => null,
      querySelector: () => null,
      querySelectorAll: () => [],
      body: { dataset: {} },
      addEventListener: () => {},
    },
    toast: () => {},
    console,
  };
  vm.createContext(context);
  vm.runInContext(SOURCE, context, { filename: "flow.js" });
  // The real functions are top-level declarations; replace their bindings so
  // the test observes what runFlowNext calls without a browser.
  vm.runInContext(
    "setLock = async (kind, target, locked) => globalThis.__calls.push({ kind, target, locked });" +
      "applyFlowStep = (step) => globalThis.__calls.push({ step });",
    context,
  );
  // flow.js initializes its own flow state, so install the response after eval.
  studio.flow = { next_action: nextAction };
  return { studio, calls, button, run: () => vm.runInContext("runFlowNext()", context) };
}

test("Next locks the script when the backend asks for it", async () => {
  const h = harness({ step: "script", kind: "lock_script", label: "Lock script" });
  await h.run();
  expect(h.calls).toEqual([{ kind: "script", target: "", locked: true }]);
});

test("Next opens the backend step instead of incrementing the tab index", async () => {
  const h = harness({ step: "images", kind: "open_images", label: "Open images & clips" });
  h.studio.flowStep = "characters";
  await h.run();
  expect(h.calls).toEqual([{ step: "images" }]);
});
