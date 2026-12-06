import { startObservation } from "/static/collector.js";
import { setupTurnstile } from "/static/turnstile.js";

const form = document.querySelector("#contact-form");
const button = form.querySelector("button");
const draft = document.querySelector("#draft");
const status = document.querySelector("#status");
const verification = document.querySelector("#verification");
const question = document.querySelector("#question");
const answer = document.querySelector("#answer");
const widget = document.querySelector("#turnstile-check");
let visitId;
let observation;
let turnstile;
let challenge;

async function startVisit() {
  try {
    const response = await fetch("/session/start", { method: "POST" });
    if (!response.ok) throw new Error();
    visitId = (await response.json()).visit_id;
    observation = startObservation(document, visitId);
    draft.disabled = button.disabled = false;
    status.textContent = "Visit started.";
  } catch {
    status.textContent = "Could not start the visit. Reload to try again.";
  }
}

async function showResult(result) {
  document.querySelector("#result").textContent = JSON.stringify(result.measurements, null, 2);
  if (result.status === "accepted") {
    form.hidden = true;
    verification.hidden = true;
    turnstile?.remove();
    status.textContent = `Accepted. Receipt: ${result.receipt}`;
    return;
  }
  challenge = result.challenge;
  form.hidden = true;
  verification.hidden = false;
  status.textContent = "Verification required.";
  turnstile?.remove();
  turnstile = null;
  const useTurnstile = challenge.type === "turnstile";
  question.hidden = answer.hidden = useTurnstile;
  answer.required = !useTurnstile;
  widget.hidden = !useTurnstile;
  const check = verification.querySelector("button");
  check.disabled = useTurnstile;
  if (useTurnstile) {
    turnstile = await setupTurnstile(widget, challenge.site_key, "enquiry");
    check.disabled = false;
  } else {
    question.textContent = challenge.prompt;
    answer.focus();
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!observation || button.disabled) return;
  button.disabled = true;
  draft.disabled = true;
  const pendingTail = observation.stop();
  status.textContent = "Scoring…";
  try {
    const events = await pendingTail;
    if (events.length > 60) throw new Error("Interaction signals could not be sent. Retry submission.");
    const response = await fetch("/session/submit", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ visit_id: visitId, measurements: observation.snapshot(), events })
    });
    if (!response.ok) throw new Error("Submission failed.");
    await showResult(await response.json());
  } catch (error) {
    status.textContent = error.message;
    button.disabled = false;
  }
});

verification.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (turnstile && !turnstile.getToken()) {
    status.textContent = "Complete the verification check.";
    return;
  }
  const check = verification.querySelector("button");
  check.disabled = true;
  try {
    const response = await fetch("/session/verify", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ visit_id: visitId, challenge_id: challenge.id,
        ...(turnstile ? { turnstile_token: turnstile.getToken() } : { answer: answer.value }) })
    });
    const result = await response.json();
    if (!response.ok) {
      if (turnstile) turnstile.reset();
      throw new Error(result.detail || "Verification failed.");
    }
    await showResult(result);
  } catch (error) {
    status.textContent = error.message;
  } finally {
    check.disabled = false;
  }
});

window.addEventListener("pagehide", () => { void observation?.stop(); });
window.addEventListener("pageshow", (event) => { if (event.persisted) location.reload(); });
startVisit();
