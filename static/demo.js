import { startObservation } from "./collector.js";

let collector;
const form = document.querySelector("#demo-form");
const button = form.querySelector('button[type="submit"]');
const service = document.querySelector("#service");
const lookup = document.querySelector("#lookup");
const serviceDetails = document.querySelector("#service-details");
const statusText = document.querySelector("#status");
let visitId;
let snapshot;
const consent = document.querySelector("#consent");
let deletionCode;
consent.addEventListener("change", () => {
  deletionCode = consent.checked
    ? Array.from(crypto.getRandomValues(new Uint8Array(32)), byte => byte.toString(16).padStart(2, "0")).join("")
    : undefined;
  document.querySelector("#code-note").hidden = !consent.checked;
  document.querySelector("#deletion-code").textContent = deletionCode || "";
});

async function startVisit() {
  try {
    const response = await fetch("/session/start", { method: "POST" });
    if (!response.ok) throw new Error();
    visitId = (await response.json()).visit_id;
    collector = startObservation();
    service.disabled = false;
    lookup.disabled = false;
    button.disabled = false;
    statusText.textContent = "Visit started.";
  } catch {
    statusText.textContent = "Could not start the visit.";
    document.querySelector("#restart").hidden = false;
  }
}

service.addEventListener("change", () => { serviceDetails.textContent = ""; });
lookup.addEventListener("click", async () => {
  service.disabled = lookup.disabled = button.disabled = true;
  try {
    const response = await fetch("/session/service", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ visit_id: visitId, service: service.value })
    });
    if (!response.ok) throw new Error();
    serviceDetails.textContent = (await response.json()).description;
  } catch {
    serviceDetails.textContent = "Details unavailable. You can still submit your enquiry.";
  } finally {
    service.disabled = lookup.disabled = button.disabled = false;
  }
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!visitId || button.disabled) return;
  button.disabled = true;
  service.disabled = true;
  lookup.disabled = true;
  consent.disabled = true;
  collector.stop();
  snapshot ??= collector.snapshot();
  statusText.textContent = "Scoring your visit…";
  try {
    const response = await fetch("/session/submit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ visit_id: visitId, measurements: snapshot, service: service.value,
        evaluation_opt_in: consent.checked, deletion_code: deletionCode })
    });
    if ([403, 410, 422].includes(response.status)) {
      statusText.textContent = "This visit cannot be submitted. Start a new visit.";
      document.querySelector("#restart").hidden = false;
      return;
    }
    if (!response.ok) throw new Error();
    const result = await response.json();
    showResult(result);
  } catch {
    statusText.textContent = "Could not get a score. Retry with the same measurements.";
    button.textContent = "Retry submission";
    button.disabled = false;
  }
});

const verification = document.querySelector("#verification");
const answer = document.querySelector("#answer");
const renew = document.querySelector("#renew");
let challengeId;

function showResult(result) {
  const accepted = result.status === "accepted";
  if (deletionCode) document.querySelector("#result").append(document.querySelector("#code-note"));
  form.hidden = true;
  statusText.textContent = "";
  document.querySelector("#result").hidden = false;
  const title = document.querySelector("#result-title");
  title.textContent = accepted ? "Submission accepted" : "Verification required";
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
    title.focus();
  } else {
    challengeId = result.challenge.id;
    document.querySelector("#question").textContent = result.challenge.prompt;
    answer.value = "";
    answer.focus();
  }
}

async function sendVerification(path, body, control) {
  control.disabled = true;
  try {
    const response = await fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ visit_id: visitId, ...body })
    });
    const result = await response.json();
    if (response.ok) {
      showResult(result);
      return;
    }
    statusText.textContent = typeof result.detail === "string" ? result.detail : "Check your answer.";
    if (response.status === 410 || response.status === 403) {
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
    statusText.textContent = "Connection interrupted. Please retry.";
  } finally {
    control.disabled = false;
  }
}

verification.addEventListener("submit", (event) => {
  event.preventDefault();
  const check = verification.querySelector("button");
  if (!check.disabled) sendVerification("/session/verify", { challenge_id: challengeId, answer: answer.value }, check);
});
renew.addEventListener("click", () => sendVerification("/session/submit", { measurements: snapshot }, renew));

startVisit();

window.addEventListener("pagehide", () => collector?.stop());
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });
