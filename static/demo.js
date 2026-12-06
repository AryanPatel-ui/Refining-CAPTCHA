import { startObservation } from "./collector.js";
import { setupTurnstile } from "./turnstile.js";

const bookingMode = location.pathname === "/demo/booking";
const action = bookingMode ? "booking" : "enquiry";
let collector;
const form = document.querySelector("#demo-form");
const button = form.querySelector('button[type="submit"]');
const service = document.querySelector("#service");
const slot = document.querySelector("#slot");
const lookup = document.querySelector("#lookup");
const serviceDetails = document.querySelector("#service-details");
const statusText = document.querySelector("#status");
let visitId;
let turnstile;
let snapshot;
const consent = document.querySelector("#consent");
let deletionCode;
if (bookingMode) {
  document.title = "Appointment booking · Demo portal";
  document.querySelector("#page-title").textContent = "Appointment booking";
  document.querySelector("#intro-text").textContent = "Choose a window and book a demo appointment.";
  document.querySelector("#enquiry-fields").hidden = true;
  document.querySelector("#booking-fields").hidden = false;
  document.querySelector("#other-action").href = "/demo";
  document.querySelector("#other-action").textContent = "Submit a service enquiry";
  document.querySelectorAll('a[href="/demo"]').forEach(link => {
    if (link.id !== "other-action") link.href = "/demo/booking";
  });
  button.textContent = "Book appointment";
}
consent.addEventListener("change", () => {
  deletionCode = consent.checked
    ? Array.from(crypto.getRandomValues(new Uint8Array(32)), byte => byte.toString(16).padStart(2, "0")).join("")
    : undefined;
  document.querySelector("#code-note").hidden = !consent.checked;
  document.querySelector("#deletion-code").textContent = deletionCode || "";
});

async function startVisit() {
  try {
    console.info("[passive-captcha] step=visit_start_request");
    const response = await fetch(bookingMode ? "/session/start?action=booking" : "/session/start",
      { method: "POST" });
    if (!response.ok) throw new Error();
    const started = await response.json();
    visitId = started.visit_id;
    collector = startObservation(document, visitId);
    if (bookingMode) slot.disabled = false;
    else service.disabled = lookup.disabled = false;
    button.disabled = false;
    statusText.textContent = "Visit started.";
    console.info("[passive-captcha] step=visit_started", { visitId });
  } catch {
    console.warn("[passive-captcha] step=visit_start_failed");
    statusText.textContent = "Could not start the visit.";
    document.querySelector("#restart").hidden = false;
  }
}

service.addEventListener("change", () => { serviceDetails.textContent = ""; });
lookup.addEventListener("click", async () => {
  service.disabled = lookup.disabled = button.disabled = true;
  console.info("[passive-captcha] step=service_lookup_request", { visitId, service: service.value });
  try {
    const response = await fetch("/session/service", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ visit_id: visitId, service: service.value })
    });
    if (!response.ok) throw new Error();
    serviceDetails.textContent = (await response.json()).description;
    console.info("[passive-captcha] step=service_lookup_success", { visitId, service: service.value });
  } catch {
    console.warn("[passive-captcha] step=service_lookup_failed", { visitId, service: service.value });
    serviceDetails.textContent = "Details unavailable. You can still submit your enquiry.";
  } finally {
    service.disabled = lookup.disabled = button.disabled = false;
  }
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!visitId || button.disabled) return;
  button.disabled = true;
  if (bookingMode) slot.disabled = true;
  else service.disabled = lookup.disabled = true;
  consent.disabled = true;
  const pendingTail = collector.stop();
  snapshot ??= collector.snapshot();
  statusText.textContent = "Scoring your visit…";
  console.info("[passive-captcha] step=submit_request", { visitId, action,
    selection: bookingMode ? slot.value : service.value,
    evaluationOptIn: consent.checked, measurements: snapshot });
  try {
    const events = await pendingTail;
    if (events.length > 60) throw new Error("Interaction signals could not be sent. Retry submission.");
    const response = await fetch(bookingMode ? "/session/book" : "/session/submit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ visit_id: visitId, measurements: snapshot,
        ...(bookingMode ? { slot: slot.value } : { service: service.value }),
        evaluation_opt_in: consent.checked, deletion_code: deletionCode, events })
    });
    if ([403, 410, 422].includes(response.status)) {
      console.warn("[passive-captcha] step=submit_rejected", { visitId, status: response.status });
      statusText.textContent = "This visit cannot be submitted. Start a new visit.";
      document.querySelector("#restart").hidden = false;
      return;
    }
    if (!response.ok) throw new Error();
    const result = await response.json();
    console.info("[passive-captcha] step=submit_result", { visitId, decision: result.decision, status: result.status, botScore: result.bot_score, threshold: result.threshold });
    await showResult(result);
  } catch {
    console.warn("[passive-captcha] step=submit_error", { visitId });
    statusText.textContent = "Could not complete submission. Retry with the same measurements.";
    button.textContent = "Retry submission";
    button.disabled = false;
  }
});

const verification = document.querySelector("#verification");
const answer = document.querySelector("#answer");
const question = document.querySelector("#question");
const turnstileCheck = document.querySelector("#turnstile-check");
const renew = document.querySelector("#renew");
let challengeId;

async function showResult(result) {
  const accepted = result.status === "accepted";
  if (deletionCode) document.querySelector("#result").append(document.querySelector("#code-note"));
  form.hidden = true;
  statusText.textContent = "";
  document.querySelector("#result").hidden = false;
  const title = document.querySelector("#result-title");
  title.textContent = accepted ? (bookingMode ? "Booking confirmed" : "Submission accepted")
    : "Verification required";
  document.querySelector("#score").textContent = result.bot_score === null
    ? "Scoring unavailable. Verification was requested."
    : `Model decision: ${result.decision} · Score ${result.bot_score} · Threshold ${result.threshold}`;
  document.querySelector("#snapshot").textContent = JSON.stringify(result.measurements, null, 2);
  const receipt = document.querySelector("#receipt");
  receipt.hidden = !accepted;
  receipt.textContent = accepted ? "Receipt: " + result.receipt : "";
  verification.hidden = accepted;
  renew.hidden = true;
  if (accepted) {
    turnstile?.remove();
    turnstile = null;
    title.focus();
  } else {
    challengeId = result.challenge.id;
    const turnstileChallenge = result.challenge.type === "turnstile";
    question.hidden = answer.hidden = turnstileChallenge;
    answer.required = !turnstileChallenge;
    turnstileCheck.hidden = !turnstileChallenge;
    const check = verification.querySelector("button");
    check.disabled = turnstileChallenge;
    turnstile?.remove();
    turnstile = null;
    if (turnstileChallenge) {
      turnstile = await setupTurnstile(turnstileCheck, result.challenge.site_key, action);
      check.disabled = false;
    } else {
      question.textContent = result.challenge.prompt;
      answer.value = "";
      answer.focus();
    }
  }
}

async function sendVerification(path, body, control) {
  control.disabled = true;
  console.info("[passive-captcha] step=verification_request", { visitId, path });
  try {
    const response = await fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ visit_id: visitId, ...body })
    });
    const result = await response.json();
    if (response.ok) {
      console.info("[passive-captcha] step=verification_response", { visitId, path, status: result.status, decision: result.decision });
      await showResult(result);
      return;
    }
    console.warn("[passive-captcha] step=verification_rejected", { visitId, path, httpStatus: response.status });
    statusText.textContent = typeof result.detail === "string" ? result.detail : "Check your answer.";
    if (response.status === 403 && turnstile) {
      turnstile.reset();
    } else if (response.status === 410 || response.status === 403) {
      verification.hidden = true;
      renew.hidden = true;
      document.querySelector("#restart").hidden = false;
      document.querySelector("#restart").focus();
    } else if (response.status === 409) {
      verification.hidden = true;
      renew.hidden = false;
      renew.focus();
    } else {
      answer.focus();
      answer.select();
    }
  } catch {
    console.warn("[passive-captcha] step=verification_error", { visitId, path });
    statusText.textContent = "Connection interrupted. Please retry.";
  } finally {
    control.disabled = false;
  }
}

verification.addEventListener("submit", (event) => {
  event.preventDefault();
  const check = verification.querySelector("button");
  if (turnstile && !turnstile.getToken()) {
    statusText.textContent = "Complete the verification check.";
    return;
  }
  if (!check.disabled) sendVerification("/session/verify", { challenge_id: challengeId,
    ...(turnstile ? { turnstile_token: turnstile.getToken() } : { answer: answer.value }) }, check);
});
renew.addEventListener("click", () => sendVerification(
  bookingMode ? "/session/book" : "/session/submit",
  { measurements: snapshot, ...(bookingMode ? { slot: slot.value } : {}) }, renew));

startVisit();

window.addEventListener("pagehide", () => { void collector?.stop(); });
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });
