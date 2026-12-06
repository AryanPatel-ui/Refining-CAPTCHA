import { useEffect, useRef, useState, type FormEvent } from "react";
import { createRoot } from "react-dom/client";
import { startObservation } from "/static/collector.js";
import type { BrowserMeasurements } from "/static/collector.js";
import { setupTurnstile, type TurnstileCheck } from "/static/turnstile.js";

interface Result {
  status: "accepted" | "pending";
  decision?: "allow" | "verify";
  bot_score?: number | null;
  threshold?: number | null;
  receipt: string | null;
  challenge: { id: string; prompt: string } | null;
  measurements: BrowserMeasurements & { session_duration_s: number; request_frequency: number | null };
}

const booking = location.pathname === "/demo/booking";

function Enquiry() {
  const collector = useRef<ReturnType<typeof startObservation> | null>(null);
  const turnstile = useRef<TurnstileCheck | null>(null);
  const turnstileContainer = useRef<HTMLDivElement>(null);
  const [visit, setVisit] = useState("");
  const [topic, setTopic] = useState(booking ? "morning" : "appointment");
  const [result, setResult] = useState<Result | null>(null);
  const [answer, setAnswer] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [renew, setRenew] = useState(false);
  const [frozen, setFrozen] = useState(false);
  const answerField = useRef<HTMLInputElement>(null);

  useEffect(() => {
    document.title = booking ? "Demo appointment booking" : "Service enquiry";
    const request = new AbortController();
    async function start() {
      try {
        console.info("[passive-captcha] step=visit_start_request", { booking });
        const response = await fetch(booking ? "/session/start?action=booking" : "/session/start", { method: "POST", signal: request.signal });
        if (!response.ok) throw new Error();
        const data = await response.json();
        if (request.signal.aborted) return;
        turnstile.current = await setupTurnstile(turnstileContainer.current!, data.turnstile_site_key,
          booking ? "booking" : "enquiry");
        if (request.signal.aborted) { turnstile.current?.remove(); return; }
        collector.current = startObservation();
        setVisit(data.visit_id);
        console.info("[passive-captcha] step=visit_started", { visitId: data.visit_id, booking });
      } catch {
        if (!request.signal.aborted) {
          console.warn("[passive-captcha] step=visit_start_failed", { booking });
          setError("Could not start this visit. Open a new enquiry.");
        }
      }
    }
    void start();
    return () => {
      request.abort();
      collector.current?.stop();
      turnstile.current?.remove();
    };
  }, []);

  useEffect(() => { answerField.current?.focus(); }, [result]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !visit || !collector.current) return;
    const checking = Boolean(result?.challenge) && !renew;
    if (!checking && turnstile.current && !turnstile.current.getToken()) {
      setError("Complete the verification check before submitting.");
      return;
    }
    collector.current.stop();
    setFrozen(true);
    setBusy(true);
    setError("");
    const body = checking
      ? { visit_id: visit, challenge_id: result!.challenge!.id, answer }
      : { visit_id: visit, ...(booking ? { slot: topic } : { service: topic }),
          measurements: collector.current.snapshot(), turnstile_token: turnstile.current?.getToken() };
    const endpoint = checking ? "/session/verify" : booking ? "/session/book" : "/session/submit";
    console.info("[passive-captcha] step=form_submit", { visitId: visit, endpoint, checking });
    try {
      const response = await fetch(endpoint, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
      });
      const data = await response.json();
      if (!response.ok) {
        console.warn("[passive-captcha] step=form_rejected", { visitId: visit, endpoint, status: response.status });
        if (checking && response.status === 409) setRenew(true);
        if (!checking && response.status === 403) turnstile.current?.reset();
        throw new Error(typeof data.detail === "string" ? data.detail : "Please retry.");
      }
      console.info("[passive-captcha] step=form_result", { visitId: visit, endpoint, status: data.status, decision: data.decision, botScore: data.bot_score });
      setResult(data);
      setRenew(false);
      setAnswer("");
    } catch (e) {
      console.warn("[passive-captcha] step=form_error", { visitId: visit, endpoint });
      setError(e instanceof Error ? e.message : "Could not submit. Please retry.");
    } finally {
      setBusy(false);
    }
  }

  return <main>
    <h1>{booking ? "Book a demo appointment" : "Service enquiry"}</h1>
    <p>{booking ? "Choose an appointment window to receive a demo booking confirmation." : "Choose a topic to request a demo receipt."} This React example uses temporary visit storage.
      {" "}<a href="/static/privacy.html" target="_blank" rel="noopener">Privacy details</a></p>
    {result?.status === "accepted"
      ? <section role="status"><h2>{booking ? "Booking confirmed" : "Submission accepted"}</h2><p>Receipt: {result.receipt}</p></section>
      : <form onSubmit={submit}>
        {result?.challenge
          ? !renew && <><label htmlFor="answer">{result.challenge.prompt}</label>
            <input id="answer" ref={answerField} inputMode="numeric" required autoComplete="off"
              value={answer} onChange={e => setAnswer(e.target.value)} /></>
          : <><label htmlFor="topic">{booking ? "Appointment window" : "Enquiry topic"}</label>
            <select id="topic" disabled={!visit || frozen} value={topic} onChange={e => setTopic(e.target.value)}>
              {booking ? <><option value="morning">Morning</option><option value="afternoon">Afternoon</option></> : <><option value="appointment">Appointment information</option>
                <option value="status">Enquiry follow-up</option></>}
            </select></>}
        <div ref={turnstileContainer}></div>
        <button disabled={!visit || busy}>{renew ? "Get current question" : result ? "Check answer" : booking ? "Book appointment" : "Submit enquiry"}</button>
      </form>}
    {booking && <p><a href="/demo">Service enquiries</a></p>}
    {error && <p role="alert">{error}</p>}
    {result && <details><summary>View session measurements</summary><pre>{JSON.stringify(result.measurements, null, 2)}</pre></details>}
    {(result || error) && <p><a href={location.pathname}>Start a new visit</a></p>}
  </main>;
}

const root = createRoot(document.getElementById("app")!);
root.render(<Enquiry />);
window.addEventListener("pagehide", () => root.unmount(), { once: true });
window.addEventListener("pageshow", event => { if (event.persisted) location.reload(); });
