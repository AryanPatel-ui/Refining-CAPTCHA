import { test } from "node:test";
import assert from "node:assert/strict";
import { startObservation } from "../static/collector.js";

test("separate observations count once, freeze on stop, and restart empty", () => {
  const target = new EventTarget();
  const first = startObservation(target);
  target.dispatchEvent(new Event("click"));
  const second = startObservation(target);
  target.dispatchEvent(new Event("click"));
  assert.equal(first.snapshot().click_count, 2);
  assert.equal(second.snapshot().click_count, 1);
  first.stop();
  first.stop();
  target.dispatchEvent(new Event("click"));
  assert.equal(first.snapshot().click_count, 2);
  assert.equal(second.snapshot().click_count, 2);
  second.stop();
  const reopened = startObservation(target);
  assert.deepEqual(reopened.snapshot(), {
    mouse_movement_count: 0, avg_mouse_speed: null, mouse_direction_changes: 0,
    click_count: 0, avg_click_interval: null, avg_key_interval_ms: null, scroll_count: 0
  });
  reopened.stop();
});
