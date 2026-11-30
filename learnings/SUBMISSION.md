# Passive CAPTCHA | Reviewer guide

A resident chooses a service topic or appointment window. During that ordinary task the browser summarizes seven interactions. FastAPI adds two server measurements and uses a saved Random Forest to decide whether to issue a receipt immediately or request one additional interaction.

## Architecture

```mermaid
flowchart TD
  E["Enquiry · JavaScript or React"] --> C["Shared browser collector"]
  B["Appointment booking · React"] --> C
  C -->|"7 aggregates + visit cookie"| S["FastAPI · validate visit, action and measurements"]
  S -->|"add duration and request frequency"| M["Saved Random Forest · 9 inputs"]
  M -->|"score below 0.6"| A["Accept original action"]
  M -->|"score at least 0.6"| V["Visit-bound verification question"]
  S -->|"scorer unavailable"| V
  V -->|"correct answer before expiry"| A
  A --> R["Issue one receipt; record booking for booking actions"]
  S <--> D[("SQLite · operational visits")]
  R --> D
  S -->|"explicit evaluation opt-in"| O[("SQLite · optional evaluation copy")]
  V -->|"update opted-in outcome"| O
  W["Private withdrawal code"] -->|"delete matching copy"| O
```

The two database nodes represent different records in the same local SQLite file. Visit state lasts 30 minutes, a verification question lasts up to five minutes, and evaluation copies expire after 30 days. [Database implementation](database.py) · [Privacy review](PRIVACY.md)

## Requirements and evidence

| UIDAI requirement | What a reviewer can inspect or run | Scope of the evidence |
|---|---|---|
| 3.1 Passive measurements and minimal interaction | Submit the default enquiry without typing. Expand the measurements. Optionally look up service details before submitting a fresh enquiry. [Signals and units](dataset/dataset.md) · [collector](static/collector.js) | Browser event checks and automated short visits. Human challenge rate and real-user verification time remain unmeasured. |
| 3.2 Framework-compatible collection | Compare the plain JavaScript enquiry and React enquiry. Both import the same collector. [React integration](frontend/src/enquiry.tsx) · [collector lifecycle test](tests/collector.test.mjs) | Desktop keyboard and emulated touch reached receipts. Physical handset testing is deferred. |
| 3.3 Pluggable backend model | Inspect the model version, submit a sample, and compare enquiry and booking authorization. [API and device check record](BACKEND-CONTRACT.md) · [backend tests](tests/test_verification.py) | Tests cover compatible model replacement, action isolation, outage fallback and single receipt issuance. Load performance and DoS/DDoS protection have not been demonstrated. |
| 3.4 Privacy | Complete a visit with the evaluation box unchecked, then demonstrate opt-in and withdrawal on a fresh visit. [Visitor notice](static/privacy.html) · [local privacy audit](PRIVACY.md) | SQLite behavior, local permissions and launch settings were checked. Deployment-specific review and formal UIDAI approval remain outstanding. |
| Expected solution | Run the frontend, FastAPI service, saved model and database together using the [setup instructions](README.md#run-locally). [Training code](train.py) · [dataset generator](dataset/build_dataset.py) | Local academic prototype. The arithmetic challenge demonstrates the verification flow. |

## Five-minute presentation

1. **Introduce the working system.** Start FastAPI using the README. Open [model metadata](http://127.0.0.1:8000/v1/model) and show the model version and cutoff. Explain that 1,449 of 1,500 held-out synthetic visits were correctly classified (96.60%). Sixteen of 750 synthetic human visits were flagged and 35 of 750 synthetic bot visits passed.
2. **Show an enquiry.** Open [the enquiry](http://127.0.0.1:8000/demo), select a topic and submit. Show the seven browser measurements and the two server measurements. On an allowed visit the receipt appears immediately. Live decisions depend on the model; use the controlled checks below to reliably demonstrate each branch.
3. **Show a different protected action.** Open [appointment booking](http://127.0.0.1:8000/demo/booking), select a window, and submit. If challenged, answer the labeled question with the keyboard. Show the booking confirmation. The server binds the approval to that visit, action and window.
4. **Show an opt-in and withdrawal.** On a fresh plain JavaScript enquiry, tick the optional evaluation box and save the private code off-screen. Submit. Open the privacy notice, enter the code and delete the evaluation copy. The original operational receipt remains valid for its visit lifetime. The automated withdrawal check independently confirms database deletion.
5. **Demonstrate predictable outcomes.** Run the command below with the Python environment active. The first test fixes the score just below the cutoff and checks immediate acceptance. The second fixes it at the cutoff, completes a pending booking, and confirms that concurrent retries produce one booking. The third checks consent, restart recovery and withdrawal. These tests use temporary databases and controlled scores.

```bash
PYTHONPATH=tests python -m unittest -v \
  test_verification.VerificationTests.test_immediate_acceptance \
  test_verification.VerificationTests.test_actions_and_concurrent_bookings \
  test_verification.VerificationTests.test_default_and_restart_with_consent
```

## Deferred work

Physical-phone testing, a consented real-participant pilot and backend performance measurement remain deferred. The reported classifier accuracy applies to the synthetic test set. The tests above establish functional behavior on the local setup.

## Fresh setup verification

On 29 November 2026 the current submission sources were copied to a new directory without installed packages, Git history or private visit data. A new Python 3.14 environment installed the dependencies from the requirements file. The nine backend tests and three targeted presentation checks passed. A clean npm install from the lockfile using cached packages passed TypeScript checking, rebuilt the React bundle, and the collector test passed. An isolated local server served the JavaScript enquiry, React enquiry and booking pages; desktop Chrome keyboard input and Chrome touch emulation reached a receipt on each page. This setup check used a temporary database.
