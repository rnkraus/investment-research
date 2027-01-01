import assert from "node:assert/strict";
import test from "node:test";

import {
  limitSidebarWidth,
  parseSidebarWidth,
  readSidebarWidth,
  saveSidebarWidth,
  setSidebarWidth,
  subscribeSidebarWidth,
} from "../src/features/archive/sidebar-width.ts";

test("the sidebar leaves more than half of the window to the research view", () => {
  assert.equal(limitSidebarWidth(100, 1280), 256);
  assert.equal(limitSidebarWidth(400.4, 1280), 400);
  assert.equal(limitSidebarWidth(900, 1280), 576);
  assert.equal(limitSidebarWidth(5000, 4000), 720);
});

test("a damaged saved width falls back to the default", () => {
  assert.equal(parseSidebarWidth("480"), 480);
  for (const value of [null, "", "12", "9999", "480px", "-480", "NaN"])
    assert.equal(parseSidebarWidth(value), null);
});

test("the width works without browser storage and tells the page about changes", () => {
  globalThis.window = {
    get localStorage() {
      throw new Error("blocked");
    },
  };
  try {
    assert.equal(readSidebarWidth(), null);
    let changes = 0;
    const stop = subscribeSidebarWidth(() => changes++);
    setSidebarWidth(480);
    saveSidebarWidth();
    stop();
    setSidebarWidth(500);
    assert.equal(readSidebarWidth(), 500);
    assert.equal(changes, 1);
  } finally {
    delete globalThis.window;
  }
});
