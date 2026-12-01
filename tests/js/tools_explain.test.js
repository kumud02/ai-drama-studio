/* The Start missing action must explain the empty case instead of failing
   silently when nothing is installed-but-stopped. Runs the real tools.js with
   just the browser boundary stubbed. */

import { expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const SOURCE = readFileSync(
  new URL("../../app/static/js/tools.js", import.meta.url),
  "utf8",
);

function fakeNode() {
  return {
    textContent: "",
    title: "",
    disabled: false,
    hidden: false,
    className: "",
    classList: { add: () => {}, remove: () => {} },
    addEventListener: () => {},
    setAttribute: () => {},
  };
}

function harness() {
  const nodes = {
    "tools-note": fakeNode(),
    "tools-start-missing": fakeNode(),
    "tools-open": fakeNode(),
    "tools-close": fakeNode(),
    "tools-refresh": fakeNode(),
  };
  const toasts = [];
  const context = {
    $: (id) => nodes[id] || null,
    el: (tag, props = {}) => Object.assign(fakeNode(), props),
    document: { addEventListener: () => {} },
    toast: (message) => toasts.push(message),
    api: async () => ({}),
    formatBytes: () => "",
    window: {},
    console,
    setTimeout,
    clearInterval,
  };
  vm.createContext(context);
  vm.runInContext(SOURCE, context, { filename: "tools.js" });
  return {
    nodes,
    toasts,
    explain: (data) =>
      vm.runInContext(`explainNothingToStart(${JSON.stringify(data)})`, context),
  };
}

test("Start missing explains only not-installed tools", () => {
  const h = harness();
  h.explain({ counts: { startable: 0, not_installed: 5, stopped: 0 } });

  expect(h.nodes["tools-note"].textContent).toContain("5 tools not installed");
  expect(h.toasts.at(-1)).toContain("5 tools not installed");
});

test("Start missing explains stopped tools without a start command", () => {
  const h = harness();
  h.explain({ counts: { startable: 0, not_installed: 0, stopped: 2 } });

  expect(h.nodes["tools-note"].textContent).toContain("no safe start command");
});

test("Start missing explains when everything startable is already running", () => {
  const h = harness();
  h.explain({ counts: { startable: 0, not_installed: 0, stopped: 0 } });

  expect(h.nodes["tools-note"].textContent).toContain("already running");
});
