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

// Start one independent observation. Call stop() when its owner unmounts.
export function startObservation(target = document) {
  const observation = new AbortController();
  const options = { signal: observation.signal };
  let previousPosition = null;
  let firstMouseTime = null;
  let lastMouseTime = null;
  let previousAngle = null;
  let distance = 0;
  let movements = 0;
  let turns = 0;
  let scrolls = 0;

  const clicks = intervalTracker();
  const keys = intervalTracker();

  target.addEventListener("pointermove", (event) => {
    if (event.pointerType !== "mouse") return;
    const { clientX: x, clientY: y, timeStamp } = event;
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
  }, options);

  target.addEventListener("click", (event) => clicks.record(event.timeStamp), options);
  target.addEventListener("keydown", (event) => {
    if (!event.repeat) keys.record(event.timeStamp);
  }, options);
  target.addEventListener("scroll", () => scrolls++, options);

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


  return { snapshot, stop: () => observation.abort() };
}
