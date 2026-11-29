# Project completion checklist

## Built and checked

- [x] Defined nine measurements, generated 10,000 synthetic visits, and checked the CSV against the definitions.
- [x] Trained and saved the Random Forest. At the selected cutoff of 0.6, accuracy was 95.87% on validation sessions and 96.60% on held-out synthetic test sessions.
- [x] Connected the model to FastAPI and checked that API scores match offline predictions.
- [x] Connected the browser’s seven measurements to server-measured duration and request frequency.
- [x] Implemented anonymous visit cookies, server-side authorization, expiring questions, and a single receipt per accepted submission using SQLite storage.
- [x] Tested the score boundary, model outage, incorrect answers, expiry, cookie ownership, concurrent retries, and keyboard-only verification.

- [x] Implemented passive collection during an ordinary enquiry (3.1), the shared JavaScript collector and React/TypeScript example (3.2), and the local privacy and SQLite controls (3.4).

## Demonstrate backend integration (3.3)

- [x] Document a versioned scoring contract covering feature order, units, optional values, model version, and outage behavior.
- [x] Connect a second protected backend action to shared scoring and authorization. Verify that one action’s approval cannot authorize another and that retries complete the intended action only once.
- [ ] Measure scoring latency and ordinary concurrent request handling. Document the deployment boundary for traffic without a browser.

## Finish the local prototype

- [ ] Test on a physical phone. Tap, type, scroll, and submit. Inspect all nine measurements and confirm touch scrolling leaves mouse movement at zero.
- [x] Walk through a short visit and a visit with minimal interaction. Confirm valid empty measurements reach the model and both the immediate and verified receipt paths can be demonstrated.
- [x] Restart FastAPI with a submission pending. Confirm an unexpired visit can finish after restart, and expired visits require a fresh start.
- [x] Run the verification tests from the project root with `.venv/bin/python -m unittest discover -s tests` and resolve any failures.
- [x] Verify setup from a clean source copy and package a short demonstration of both receipt paths, restart recovery, and the second protected action. Map each challenge requirement to its implementation and evidence.

## Collect and evaluate real visits

- [x] Define consent and retention for evaluation records. Add SQLite storage for the nine measurements, score, decision, verification outcome, and independently established label when available.
- [x] Confirm evaluation records survive a restart and retries produce one record per submission.
- [ ] Collect labeled short, touch, keyboard-only, and other human visits from consenting participants, plus labeled controlled automation.
- [ ] Evaluate on fresh held-out visits. Report humans flagged and bots missed by interaction type, separately from synthetic results.
- [ ] If testing “need more evidence,” collect early and later snapshots, keep each visit in one data split, and measure corrected decisions, new errors, and visitors delayed.

## If moving beyond the local demo

- [ ] Select and evaluate a production verification method for accessibility and bot resistance.
- [ ] For multiple server processes, move shared visit and authorization records to PostgreSQL and verify concurrent submissions still issue one receipt.

## Demonstration environment privacy check

- [x] Verified the running local server’s access-log setting and loopback binding, SQLite permissions, Time Machine configuration, default opt-out, consented retention and withdrawal. See the dated [privacy audit](../PRIVACY.md#local-demonstration-environment-check--29-november-2026).
