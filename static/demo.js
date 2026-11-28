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

const clicks = intervalTracker();
const keys = intervalTracker();

function startObservation() {
  document.addEventListener("pointermove", (event) => {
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

  document.addEventListener("click", (event) => clicks.record(event.timeStamp), options);
  document.addEventListener("keydown", (event) => {
    if (!event.repeat) keys.record(event.timeStamp);
  }, options);
  document.addEventListener("scroll", () => scrolls++, options);
}

function freezeSnapshot() {
  observation.abort();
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

const form = document.querySelector("#demo-form");
const button = form.querySelector("button");
const input = document.querySelector("#sample");
const statusText = document.querySelector("#status");
let visitId;
let snapshot;

async function startVisit() {
  try {
    const response = await fetch("/session/start", { method: "POST" });
    if (!response.ok) throw new Error();
    visitId = (await response.json()).visit_id;
    startObservation();
    input.disabled = false;
    button.disabled = false;
    statusText.textContent = "Visit started.";
  } catch {
    statusText.textContent = "Could not start the visit.";
    document.querySelector("#restart").hidden = false;
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!visitId || button.disabled) return;
  button.disabled = true;
  input.disabled = true;
  snapshot ??= freezeSnapshot();
  statusText.textContent = "Scoring your visit…";
  try {
    const response = await fetch("/session/submit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ visit_id: visitId, measurements: snapshot })
    });
    if ([403, 410, 422].includes(response.status)) {
      statusText.textContent = "This visit cannot be submitted. Start a new visit.";
      document.querySelector("#restart").hidden = false;
      return;
    }
    if (!response.ok) throw new Error();
    const result = await response.json();
    document.querySelector("#result-title").textContent = "Decision: " + result.decision;
    document.querySelector("#score").textContent =
      "Bot score " + result.bot_score + " · Verification threshold " + result.threshold;
    document.querySelector("#snapshot").textContent = JSON.stringify(result.measurements, null, 2);
    form.hidden = true;
    statusText.textContent = "";
    document.querySelector("#result").hidden = false;
    document.querySelector("#result-title").focus();
  } catch {
    statusText.textContent = "Could not get a score. Retry with the same measurements.";
    button.textContent = "Retry submission";
    button.disabled = false;
  }
});

startVisit();
