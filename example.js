import { startObservation } from "/static/collector.js";
import { setupTurnstile } from "/static/turnstile.js";

// Added: these elements are supplied by the page that loads this module.
const form = document.querySelector("#contact-form");
const button = form.querySelector("button");
const draft = document.querySelector("#draft");
const status = document.querySelector("#status");

// Originally these values were created at the top level:
//   const { visit_id } = await response.json();
//   const observation = startObservation();
// That worked. Now startVisit() assigns them and the submit handler reads them.
// Declaring them with const inside startVisit() would hide them from the handler.
let visitId;
let observation;
let turnstile;

// Your original startup steps are inside this function so errors appear on the page.
async function startVisit() {
  try {
    console.info("[passive-captcha] step=visit_start_request");
    const response = await fetch("/session/start", { method: "POST" });
    if (!response.ok) throw new Error();
    const started = await response.json();
    visitId = started.visit_id;
    turnstile = await setupTurnstile(document.querySelector("#turnstile-check"),
      started.turnstile_site_key, "enquiry");
    observation = startObservation();
    // Enable the form only after we have the visit ID and a running collector.
    draft.disabled = false;
    button.disabled = false;
    status.textContent = "Visit started.";
    console.info("[passive-captcha] step=visit_started", { visitId });
  } catch {
    console.warn("[passive-captcha] step=visit_start_failed");
    status.textContent = "Could not start the visit. Use the link below to try again.";
  }
}

// Your original script ended after starting observation. This handler sends the data.
// Wrong placement: observation.stop(); here would stop collection before any interaction.
form.addEventListener("submit", async (event) => {
  event.preventDefault(); // Keep the page open while FastAPI processes the request.
  if (!observation || button.disabled) return;
  if (turnstile && !turnstile.getToken()) {
    status.textContent = "Complete the verification check before submitting.";
    return;
  }
  button.disabled = true;
  draft.disabled = true;
  observation.stop();
  status.textContent = "Scoring…";
  const snapshot = observation.snapshot();
  console.info("[passive-captcha] step=submit_request", { visitId, measurements: snapshot });
  try {
    const response = await fetch("/session/submit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      // Send the frozen measurements and visit ID. The draft text stays on this page.
      body: JSON.stringify({ visit_id: visitId, measurements: snapshot,
        turnstile_token: turnstile?.getToken() })
    });
    if (response.status === 403 && turnstile) {
      turnstile.reset();
      status.textContent = "Verification expired or failed. Complete the check and retry.";
      button.disabled = false;
      return;
    }
    if (response.status === 403 || response.status === 410) {
      console.warn("[passive-captcha] step=submit_rejected", { visitId, status: response.status });
      status.textContent = "Visit unavailable. Start a new visit below.";
      return;
    }
    if (!response.ok) throw new Error();
    const result = await response.json();
    console.info("[passive-captcha] step=submit_result", { visitId, decision: result.decision, status: result.status, botScore: result.bot_score });
    status.textContent = `Model decision: ${result.decision}. Bot score: ${result.bot_score ?? "unavailable"}.`;
    document.querySelector("#result").textContent = JSON.stringify(result.measurements, null, 2);
  } catch {
    console.warn("[passive-captcha] step=submit_error", { visitId });
    status.textContent = "Could not retrieve the score. Retry with the same measurements.";
    button.disabled = false;
  }
});

// Added: stop listening when the visitor leaves; start fresh after a cached return.
window.addEventListener("pagehide", () => observation?.stop());
window.addEventListener("pageshow", (event) => { if (event.persisted) location.reload(); });
// The old top-level code ran on load. This call starts the new function on load.
startVisit();
