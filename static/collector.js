function intervalTracker() {
  let count = 0;
  let first;
  let last;
  return {
    record(time) {
      if (count === 0) first = time;
      last = time;
      count++;
    },
    get count() { return count; },
    get mean() { return count > 1 ? (last - first) / (count - 1) : null; }
  };
}

// One observation owns its listeners, timer, and serialized telemetry queue.
export function startObservation(target = document, visitId = null) {
  const observation = new AbortController();
  const options = { signal: observation.signal };
  const rawEvents = [];
  const clicks = intervalTracker();
  const keys = intervalTracker();
  let previousPosition = null;
  let firstMouseTime = null;
  let lastMouseTime = null;
  let previousAngle = null;
  let distance = 0;
  let movements = 0;
  let turns = 0;
  let scrolls = 0;
  let seenPointerMove = false;
  let lastRawMoveAt = -Infinity;
  let lastTimestamp = 0;
  let stopped = false;
  let autoScheduled = false;
  let sendChain = Promise.resolve();

  function timestamp() {
    // A system-clock correction must not make the server reject later batches.
    lastTimestamp = Math.max(lastTimestamp, Date.now());
    return lastTimestamp;
  }

  function schedule(mode) {
    const task = sendChain.then(async () => {
      if (!visitId) return rawEvents.slice();
      while (rawEvents.length && (mode === "all" ||
          (mode === "periodic" && rawEvents.length >= 50) ||
          (mode === "tail" && rawEvents.length > 60))) {
        const batch = rawEvents.slice(0, Math.min(60, rawEvents.length));
        let acknowledged = false;
        try {
          const response = await fetch("/session/telemetry", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            credentials: "same-origin",
            keepalive: true,
            body: JSON.stringify({ visit_id: visitId, events: batch })
          });
          acknowledged = response.ok;
        } catch {
          // Retain the full batch, in order, for a later retry or submit tail.
        }
        if (!acknowledged) break;
        rawEvents.splice(0, batch.length);
      }
      return rawEvents.slice();
    });
    // A failed fetch resolves with the unsent tail, so later sends can retry.
    sendChain = task.then(() => {}, () => {});
    return task;
  }

  function queuePeriodic(force = false) {
    if (!visitId || stopped || rawEvents.length < (force ? 1 : 50) || autoScheduled) return;
    autoScheduled = true;
    void schedule(force ? "all" : "periodic").finally(() => { autoScheduled = false; });
  }

  function record(event) {
    rawEvents.push(event);
    queuePeriodic();
  }

  function onMove(event) {
    if (event.type === "pointermove") {
      if (event.pointerType !== "mouse") return;
      seenPointerMove = true;
    } else if (seenPointerMove) {
      return;
    }
    const { clientX: x, clientY: y, timeStamp } = event;
    const now = timestamp();
    if (now - lastRawMoveAt >= 16) {
      record({ type: "move", t: now, x, y });
      lastRawMoveAt = now;
    }
    if (previousPosition === null) {
      firstMouseTime = timeStamp;
    } else {
      const dx = x - previousPosition.x;
      const dy = y - previousPosition.y;
      if (dx === 0 && dy === 0) return;
      distance += Math.hypot(dx, dy);
      movements++;
      const angle = Math.atan2(dy, dx);
      if (previousAngle !== null) {
        const delta = angle - previousAngle;
        const turn = Math.abs(Math.atan2(Math.sin(delta), Math.cos(delta)));
        if (turn >= Math.PI / 4) turns++;
      }
      previousAngle = angle;
    }
    previousPosition = { x, y };
    lastMouseTime = timeStamp;
  }

  target.addEventListener("pointermove", onMove, options);
  target.addEventListener("mousemove", onMove, options);
  target.addEventListener("click", event => {
    clicks.record(event.timeStamp);
    if (Number.isInteger(event.button) && event.button >= 0 && event.button <= 2)
      record({ type: "click", t: timestamp(), button: event.button });
  }, options);
  target.addEventListener("pointerdown", event => {
    if (event.pointerType === "touch") record({ type: "touch", t: timestamp() });
  }, options);
  target.addEventListener("touchstart", () => {
    record({ type: "touch", t: timestamp() });
  }, options);
  target.addEventListener("keydown", event => {
    if (!event.repeat) {
      keys.record(event.timeStamp);
      record({ type: "keydown", t: timestamp() });
    }
  }, options);
  target.addEventListener("scroll", () => {
    scrolls++;
    record({ type: "scroll", t: timestamp() });
  }, options);

  const timer = visitId ? setInterval(() => queuePeriodic(true), 1000) : null;
  const page = target.defaultView || (typeof window === "undefined" ? null : window);
  if (page) {
    page.addEventListener("pagehide", () => {
      if (!stopped) void schedule("all");
    }, { capture: true, signal: observation.signal });
  }

  function snapshot() {
    const elapsedSeconds = (lastMouseTime - firstMouseTime) / 1000;
    return {
      mouse_movement_count: movements,
      avg_mouse_speed: elapsedSeconds > 0 ? distance / elapsedSeconds : null,
      mouse_direction_changes: turns,
      click_count: clicks.count,
      avg_click_interval: clicks.mean,
      avg_key_interval_ms: keys.mean,
      scroll_count: scrolls
    };
  }

  function stop() {
    if (!stopped) {
      stopped = true;
      observation.abort();
      if (timer !== null) clearInterval(timer);
    }
    // Wait for any active fetch, then leave at most one batch for the submit body.
    return schedule("tail");
  }

  return { snapshot, flush: () => schedule("all"), stop };
}
