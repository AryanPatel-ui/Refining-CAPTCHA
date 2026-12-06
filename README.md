# Passive CAPTCHA Replacement System

## Production protection

The arithmetic question and untrusted browser measurements remain an academic demo. For a protected deployment, create a Cloudflare Turnstile widget for the exact public hostname and set these Render environment variables:

```text
CAPTCHA_ENV=production
CAPTCHA_TURNSTILE_SITE_KEY=<public widget site key>
CAPTCHA_TURNSTILE_SECRET=<private server secret>
CAPTCHA_TURNSTILE_HOSTNAME=<public hostname without scheme>
```

Production startup fails if these values are missing. The browser examples render Turnstile when configured, and every new enquiry or booking requires a token validated by Cloudflare's Siteverify endpoint. The server checks the returned hostname and action, rejects reused token hashes, and issues an accepted receipt only after validation. A failed or unavailable verification service fails closed. This adds a third-party check to every submission, so the production flow is no longer purely passive. See the [Turnstile client](https://developers.cloudflare.com/turnstile/get-started/client-side-rendering/) and [server validation](https://developers.cloudflare.com/turnstile/get-started/server-side-validation/) documentation.

SQLite limits each application peer to 30 new visits and 60 submissions per minute; demo arithmetic verification permits at most five incorrect answers per visit and 120 attempts per peer per minute. Configure an edge rate limit as well, particularly behind a reverse proxy where peers may share the same address. The local demo has no Turnstile credentials and still uses arithmetic verification; do not deploy it as an anti-bot gate.

Production API responses omit exact bot scores and the model threshold. Structured logs omit raw measurement vectors by default and are created with private permissions. Log events still have size-based rotation rather than a fixed retention period; deployment operators must set retention and access controls for forwarded logs.

## Red team assessment (2 December 2026)

This assessment reviewed the local source and sent automated HTTP requests to the deployed service at `https://refining-captcha.onrender.com`. The tests used the public scoring API and the normal visit flow (`POST /session/start`, optional `POST /session/service`, `POST /session/submit`, and `POST /session/verify`). Each visit kept its visit cookie. No project code or model files were changed. The Chrome UI test was started, but its automation connection failed before a result could be confirmed; the measured outcomes below are HTTP client results, not Chrome browser results.

**Result:** automated clients obtained accepted receipts both by sending measurement profiles that the model allowed and by solving the verification question after being flagged. The project therefore does not currently prevent automated use of the protected enquiry action. These small, controlled probes measure bypass behavior, not real-world detection accuracy.

| Automated request pattern | Duration | Bot score | Outcome | Protection result |
| --- | ---: | ---: | --- | --- |
| Zero mouse movement, no clicks, direct submission | 0.205 s | 0.55 | Accepted | Bypass |
| Zero mouse movement, one click, direct submission | 3.25 s | 0.40 | Accepted | Bypass |
| Client-supplied humanlike aggregates, direct submission | 5.33 s | 0.045 | Accepted | Bypass |
| 100 movements, speed 5000 px/s, 1 ms click and key intervals | 2.24 s | 0.115 | Accepted | Bypass |
| 200 movements, zero direction changes | 2.34 s | 0.225 | Accepted | Bypass |
| Zero movement plus two successful service lookups | 2.54 s | 0.675 | Verification required | Scoring flagged this pattern |
| Zero movement plus three successful service lookups | Short visit | 0.72 | Verification required, then accepted | Verification bypass |

For the last visit, the response asked `What is 7 plus 3?`. An automated wrong answer (`999`) returned HTTP 422. The computed answer (`10`) then returned HTTP 200 and an accepted receipt. The challenge has no attempt limit or lockout. A flagged score therefore does not stop a client that can read and answer the question.

Before access controls were added, the public `POST /v1/predict` endpoint was also queried with five synthetic profiles. All returned `allow`: zero activity at 5 s and 0.2 requests/s scored 0.24; humanlike activity at 40 s scored 0.04; a 0.2 s profile with 100 movements, speed 5000 px/s, 1 ms intervals, 10 scrolls, and 5 requests/s scored 0.425; straight movement at 20 s with 200 movements and zero turns scored 0.155; and a slow 120 s profile scored 0.03. These are score-only requests: they do not issue a receipt, but expose a way to tune payloads against the model.

The server computes session duration and request frequency itself, but accepts seven browser interaction aggregates from the request body. Validation checks nonnegative values and a few internal relationships; it cannot establish whether the reported mouse, click, key, or scroll activity actually occurred. Speed and acceleration were not separately measured by the collector: `avg_mouse_speed` is the only speed feature, and acceleration is not a model input. The extreme-speed and straight-path tests above probe the available motion summaries rather than raw trajectories.

**First fix:** replace the one-digit arithmetic challenge with a verification step that is independently resistant to automation, and enforce server-side limits on attempts and visit creation. Next, treat browser aggregates as forgeable, restrict or rate-limit the public score oracle, and evaluate the model on independently labeled real browser sessions before using its synthetic-data accuracy as a security claim. Request spike logging currently observes traffic; it does not block these requests.

Relevant implementation: `static/collector.js` creates the seven browser aggregates; `main.py` validates them in `BrowserMeasurements`, combines them with server-side duration and request frequency in `submit_action`, issues the arithmetic prompt in `issue_challenge`, and checks answers in `verify_visit`.

This academic project explores whether a website can let a visit proceed or ask for verification using signals such as mouse movement, click timing, and request frequency. It is inspired by UIDAI's passive CAPTCHA replacement problem statement.

**Current status:** A trained Random Forest scores sessions offline. It achieved **96.60% accuracy on 1,500 held-out synthetic visits**. FastAPI scores submissions inside the enquiry and booking session handlers. The [local demo](http://127.0.0.1:8000/demo) scores a live form submission and displays all nine measurements. FastAPI issues a demo receipt immediately for allowed visits and after verification for flagged visits.

[Architecture, requirement evidence and presentation walkthrough](learnings/SUBMISSION.md)

## Run locally

From the project root, create a Python environment and install the project dependencies. The development environment uses Python 3.14.

```bash
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

To start the existing API:

```bash
python -m uvicorn main:app --host 127.0.0.1 --port 8000 --no-access-log
```

Open the [interactive API docs](http://127.0.0.1:8000/docs) to explore the routes. Scoring requires an active, cookie-bound visit. The server combines seven submitted measurements with its own duration and request frequency.

## Deploy on Render

Create a Python **Web Service** from this repository and leave the root directory blank. FastAPI serves the frontend and loads the trained model included in the repository. [Render FastAPI guide](https://render.com/docs/deploy-fastapi)

| Render setting | Value |
|---|---|
| Build command | `python -m pip install -r requirements.txt` |
| Start command | `python -m uvicorn main:app --host 0.0.0.0 --port $PORT --workers 1 --no-access-log` |
| Health check path | `/` |
| Environment variable | `PYTHON_VERSION=3.14.0` |

For hosted reporting, generate a private token with `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`. Save it in the service's **Environment** settings as `CAPTCHA_REPORT_TOKEN`. Keep the token out of Git and browser code. Deploy the revision containing the reporting endpoint.

On a paid instance, mount a persistent disk at `/opt/render/project/src/private-data` and set `CAPTCHA_LOG_DIR=/opt/render/project/src/private-data/logs`. This preserves the SQLite file and event logs across redeploys. A free instance can run the demo with temporary storage. Copy the public HTTPS URL from the service dashboard. [Render disk setup](https://render.com/docs/disks)

## Score examples and check hosted visits

From the project folder on your Mac, replace the example address below with your Render service URL. Use the base address without a page path. At the hidden prompt, paste the same report token you saved on Render and press Enter.

```zsh
export APP_URL='https://YOUR-SERVICE.onrender.com'
read -rs 'CAPTCHA_REPORT_TOKEN?Paste your Render report token and press Enter: '
echo
export CAPTCHA_REPORT_TOKEN

curl -fsS "$APP_URL/v1/model" | python3 -m json.tool
open "$APP_URL/contacts"
```

Check the model version and threshold, then click **Score this visit** on the contacts page. For the interactive API documentation, open `/docs` on the same service.

| Command | What it does |
|---|---|
| `python3 abc.py` | Opens Chrome and submits one contacts form using its JavaScript collector. Install Google Chrome and run `python3 -m pip install playwright` first. |
| `python3 abc.py --count 30` | Samples 30 distinct sets of browser measurements from labeled bot rows and submits each through a fresh local test session. Uses the project dependencies and temporary storage. |
| `python3 abc.py --probe-bypass` | Sends three forged interaction profiles through the real model in an isolated local test app. It simulates visit duration, prints the decision and receipt status, and does not test production Turnstile. |
| `python3 inspect_logs.py --last-visits 100` | Lists up to 100 retained browser sessions and standalone API scores, newest first. Historical standalone predictions appear as `api-score`. |
| `python3 inspect_logs.py --latest-visit` | Shows the newest unexpired browser session in SQLite, including its verification status. |
| `python3 inspect_logs.py --since-minutes 10` | Summarizes recent events, scoring decisions and verification outcomes. |

Only hosted reports require the token. A 401 means the report credentials were rejected. For a 404, check that the deployed revision includes `/admin/report` and that Render has `CAPTCHA_REPORT_TOKEN` set. To switch back to local testing in the same terminal, run `unset APP_URL`. Scoring then uses `127.0.0.1:8000`, and reports read local files.

## Verify the installation

With the virtual environment active, run the backend suite and collector test:

```bash
python -m unittest discover -s tests -v
node --test tests/collector.test.mjs
```

Node is needed for the collector test and optional React rebuild. The included browser bundle runs directly from FastAPI. Open the [enquiry](http://127.0.0.1:8000/demo) and the [booking form](http://127.0.0.1:8000/demo/booking), then follow the [reviewer walkthrough](learnings/SUBMISSION.md#five-minute-presentation).

## Dataset and training

The included CSV contains 5,000 simulated human visits and 5,000 simulated bot visits. Each row has nine measurements covering session duration, mouse movement, clicks, typing intervals, scrolling, and requests per second. The label is 0 for a human and 1 for a bot. A blank interval means there were too few events to measure it. For example, one click has a count of one and no interval. [Dataset definitions](dataset/dataset.md)

To reproduce the dataset, run `python dataset/build_dataset.py`. This replaces `dataset/captcha_dataset.csv`. To train on the included CSV, run:

```bash
python train.py
```

Training uses 7,000 visits and prints results for 1,500 validation visits. The script fits a 200-tree Random Forest, learns how to handle missing values from the training rows, and saves the pipeline, feature order, and cutoff to `models/random_forest.joblib`. A successful training run replaces that file. The remaining 1,500 visits were reserved for final evaluation.

## Model results

A bot score of **0.6 or higher** is flagged. On validation, raising the cutoff from 0.5 to 0.6 reduced human visits flagged from 46 to 26 and bots caught from 730 to 714.

| Synthetic evaluation set | Accuracy | Human visits flagged | Bot visits caught |
|---|---:|---:|---:|
| Validation | 95.87% | 26 of 750 | 714 of 750 |
| Held-out test | 96.60% | 16 of 750 | 715 of 750 |

Short visits and visits with no mouse movement accounted for 41 of the 51 test errors. Adding mouse movements per second left validation accuracy unchanged, so the saved model uses the original nine inputs. Performance on real visitors remains unmeasured. [Experiment report](learnings/mouse-rate-experiment.txt)

## Prototype roadmap

1. **Prediction API (implemented).** FastAPI loads the saved pipeline at startup and scores individual sessions.
2. **Browser demo (implemented).** Open `/demo` to start a visit, interact with the form, then submit to see the score and decision. The server combines seven browser measurements with duration and request frequency. Visitors can submit an enquiry directly or first look up service details. The request rate counts each successful service lookup plus the first enquiry submission, divided by elapsed seconds. Starting a visit, loading assets, verification, and submission retries are excluded. SQLite keeps operational visit state for 30 minutes from start, including across restarts. Each tab has its own visit, and a retry returns the first successful result.
3. **Authorization and verification (local demo).** Below the saved cutoff, the server accepts the submission and issues a receipt. At or above the cutoff, or if scoring is unavailable, the visitor answers a labeled arithmetic question using `POST /session/verify`. The question expires after five minutes. Requesting a fresh question preserves the submission. Retries return the same receipt for the visit. The arithmetic question demonstrates the flow; production bot resistance needs independent evaluation.
4. **Storage.** SQLite persists visits and receipts locally. Visitors can opt in to a separate 30-day evaluation copy. Visitors can withdraw it using their private deletion code. See the [privacy inventory and retention rules](learnings/PRIVACY.md). Move shared session state to PostgreSQL if deployment needs multiple server processes.
5. **End-to-end and real-session testing.** Exercise the allow and verify paths, including short, touch, and keyboard-only visits. Evaluate real-session performance and test whether another observation improves uncertain decisions.

The [project checklist](learnings/remaining.md) tracks implementation tasks. The [learning notes](learnings/learnings.txt) explain the dataset and model decisions in plain language.

## Passive-interaction pilot (requirement 3.1)

Visitors can submit a service enquiry with the default topic or optionally look up service details. No prescribed mouse, keyboard or scroll activity is required. The nine feature definitions and their purposes are in the [dataset dictionary](dataset/dataset.md).

**Engineering check:** Three short controlled Chrome visits used the saved model at cutoff 0.6. A direct keyboard submission counted one request, a keyboard submission after a successful lookup counted two, and an emulated touch submission counted one. All recorded zero mouse movements. All three received verification (0/3 automated visits allowed). This is a functional check with three scripted visits. It does not estimate resident challenge rates, demonstrate physical-phone accuracy, or establish how much the request-rate feature contributes.

**Participant evaluation still needed:**

1. Invite consenting participants to submit an ordinary enquiry using their preferred input. Include desktop, physical-phone, keyboard-only and naturally short visits. Do not ask them to generate gestures. Record the independently observed session type and human/controlled-automation label separately from model decisions. Keep declined visits outside the research sample.
2. Report humans challenged / human visits and automated visits allowed / automated visits, with counts and denominators per group. Report scoring outages separately. Report unfinished challenges alongside the median time from submission to successful verification for completed challenges. The latter includes time spent reading and answering. Consented notice-version-2 records now include that duration.
3. On fresh labeled visits, compare the nine-input baseline with a separately trained eight-input forest omitting request frequency. Keep splits and comparison criteria fixed. Decide on changing the feature or adding a second observation only after measuring human interruptions and missed automation.

## Framework integration (requirement 3.2)

Run FastAPI and open [the plain JavaScript demo](http://127.0.0.1:8000/demo) or [the React/TypeScript example](http://127.0.0.1:8000/demo/react). Both import the same local ES module, collect seven browser measurements, and submit them to the same FastAPI service. The React example uses operational visits only. Its prebuilt bundle is served locally without a CDN or a separate Node server.

Call `startObservation()` when the form is ready. Each call creates a fresh observation. Read `snapshot()` for the seven aggregates and call `stop()` before submitting or when leaving the form. Stopping removes the listeners and freezes the counters. In React, the effect cleanup stops the collector when the component unmounts. [Collector](static/collector.js) · [Type declarations](static/collector.d.ts) · [React component](frontend/src/enquiry.tsx)

After changing the React source, run `npm ci --prefix frontend` and `npm run build --prefix frontend`. The build checks TypeScript and writes the local browser bundle. Run `node --test tests/collector.test.mjs` to verify independent observations, cleanup, and fresh counters.

## Protecting a second action

The [appointment booking demo](http://127.0.0.1:8000/demo/booking) creates a visit-bound SQLite booking after authorization. Enquiry and booking use the same scorer and verification flow. See the [versioned backend contract and device check record](learnings/BACKEND-CONTRACT.md) for the endpoints, input units, integration example, outage handling and model replacement procedure.
