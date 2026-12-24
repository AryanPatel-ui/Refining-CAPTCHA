# Passive CAPTCHA Replacement System

## Production protection

The local arithmetic question remains an academic demo. For a protected deployment, create a Cloudflare Turnstile widget for the exact public hostname and set these Render environment variables:

```text
CAPTCHA_ENV=production
CAPTCHA_TURNSTILE_SITE_KEY=<public widget site key>
CAPTCHA_TURNSTILE_SECRET=<private server secret>
CAPTCHA_TURNSTILE_HOSTNAME=<public hostname without scheme>
```

Production startup fails if these values are missing. The server scores validated visit telemetry with both models, applying the 18-feature model only after 5,000 moves. An allowed enquiry or booking receives a receipt immediately. A flagged visit receives a pending Turnstile challenge; the browser renders it then, and `POST /session/verify` validates its token with Cloudflare before issuing a receipt. The server checks the returned hostname and action and rejects reused tokens. If either model is missing or there are fewer than 20 moves, the visit requires verification. A failed or unavailable verification service does not grant access. See the [Turnstile client](https://developers.cloudflare.com/turnstile/get-started/client-side-rendering/) and [server validation](https://developers.cloudflare.com/turnstile/get-started/server-side-validation/) documentation.

SQLite uses sliding windows to limit each application peer to 30 new visits and 60 submissions per minute; demo arithmetic verification permits at most five incorrect answers per visit and 120 attempts per peer per minute. Configure an edge rate limit as well, particularly behind a reverse proxy where peers may share the same address. The local demo has no Turnstile credentials and still uses arithmetic verification; do not deploy it as an anti-bot gate.

Production API responses omit exact bot scores and both model thresholds. Structured logs omit raw coordinates and are created with private permissions. Log events have size-based rotation; deployment operators must set retention and access controls for forwarded logs.

**Current status:** FastAPI accepts bounded raw pointer, click, key, and scroll events through `POST /session/telemetry` or a final submit tail. It scores 12 trajectory features with `models/random_forest_mouse.joblib` at threshold 0.65 and, for visits with at least 5,000 moves, 18 HTTP/mouse features with `models/random_forest_both.joblib` at threshold 0.70. Fewer than 20 moves, a repeated coordinate trace, or an unavailable model requires verification. The [local demo](http://127.0.0.1:8000/demo) uses an arithmetic fallback; configured production uses Turnstile only for flagged visits.

## Run locally

From the project root, create a Python 3.15 environment and install the project dependencies. The tested local environment uses Python 3.15.2.

```bash
python3.15 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

To start the existing API:

```bash
python -m uvicorn main:app --host 127.0.0.1 --port 8000 --no-access-log
```

Open the [interactive API docs](http://127.0.0.1:8000/docs) to explore the routes. Scoring requires an active, cookie-bound visit. The server derives its model features from validated events and visit-owned API requests; submitted aggregate measurements are retained for display and optional evaluation.

## Deploy on Render

Create a Python **Web Service** from this repository and leave the root directory blank. FastAPI serves the frontend and loads both trained models included in the repository. [Render FastAPI guide](https://render.com/docs/deploy-fastapi)

| Render setting | Value |
|---|---|
| Build command | `python -m pip install -r requirements.txt` |
| Start command | `python -m uvicorn main:app --host 0.0.0.0 --port $PORT --workers 1 --no-access-log` |
| Health check path | `/` |
| Environment variable | `PYTHON_VERSION=3.15.2` |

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

Check both model versions; production hides the thresholds. Then use the contacts page to start a visit. For interactive API documentation, open `/docs` on the same service.

| Command | What it does |
|---|---|
| `.venv/bin/python abcd.py --count 30 --base-url http://127.0.0.1:8000` | Sends 30 varied synthetic bot visits through an isolated local app; reports allowed, challenged, and error counts. |
| `python3 inspect_logs.py --last-visits 100` | Lists up to 100 retained browser sessions and standalone API scores, newest first. Historical standalone predictions appear as `api-score`. |
| `python3 inspect_logs.py --latest-visit` | Shows the newest unexpired browser session in SQLite, including its verification status. |
| `python3 inspect_logs.py --since-minutes 10` | Summarizes recent events, scoring decisions and verification outcomes. |

Only hosted reports require the token. A 401 means the report credentials were rejected. For a 404, check that the deployed revision includes `/admin/report` and that Render has `CAPTCHA_REPORT_TOKEN` set. To switch back to local testing in the same terminal, run `unset APP_URL`. Scoring then uses `127.0.0.1:8000`, and reports read local files.

## Verify the installation

With the virtual environment active, run the synthetic bot probe and CERTH feature extraction check:

```bash
.venv/bin/python abcd.py --count 30
.venv/bin/python abcd.py --count 100 --seed 7
.venv/bin/python train_random_forest.py --features-only
```

Omit `--seed` for fresh random cases, or supply an integer to repeat a run. To send requests to a running server, add `--base-url http://127.0.0.1:8000`; that mode uses the server's normal rate limits. The probe returns a failure code if any bot is allowed or a request fails. It is a synthetic detection check, not a full regression suite or an accuracy estimate. The plain HTML/JavaScript pages run directly from FastAPI. Open the [enquiry](http://127.0.0.1:8000/demo) and the [booking form](http://127.0.0.1:8000/demo/booking).

## Dataset and training

The local `dataset/` directory contains DELBOT and AdSERP mouse traces for the 12-feature trajectory model and CERTH web logs and mouse traces for the 18-feature model. Raw files are ignored by Git because of size and separate license terms. [Datasets, features, and attributions](dataset/dataset.md)

To obtain missing upstream data and retrain both models, run:

```bash
.venv/bin/python download_data.py
.venv/bin/python train_mouse_model.py
.venv/bin/python train_random_forest.py --features-only
.venv/bin/python train_random_forest.py
```

`download_data.py` fetches the publisher archives, including CERTH phase 2 if CERTH must be downloaded again. Only phase 1 is used by `train_random_forest.py`; phase 2 was removed from this local copy. The training scripts write `models/random_forest_mouse.joblib` and `models/random_forest_both.joblib`. Retraining changes model digests and may change decisions; evaluate the outputs before replacing a deployed artifact.

## Model results

The 12-feature mouse score requires verification at **0.65**. The 18-feature CERTH/mouse score runs only for visits with at least **5,000 moves** and requires verification at **0.70**. Fewer than 20 moves, replayed traces, and missing model artifacts also require verification. Performance on real visitors remains unmeasured.

## Prototype roadmap

1. **Dual-model scoring (implemented).** FastAPI loads both models at startup and computes their inputs from validated, visit-bound telemetry and request records. `GET /v1/model` reports both versions, feature lists, and local thresholds; production responses hide thresholds.
2. **Browser demo (implemented).** Open `/demo` to start a visit, interact with the form, then submit. The collector streams ordered event batches during the visit and attaches the unacknowledged tail to the submission. Failed batches stay queued for retry. SQLite keeps operational visit state for 30 minutes from start, including across restarts. A retry returns the first successful submission result.
3. **Adaptive verification (implemented).** A visit passing the eligible model gates receives a receipt immediately. A flagged score, repeated trace, fewer than 20 moves, or a model outage returns a pending challenge. Local visits receive an arithmetic question; production visits receive a Turnstile site key and verify with `POST /session/verify`. The challenge expires after five minutes. Production bot resistance and interruption rates still need real-session evaluation.
4. **Storage.** SQLite persists visits and receipts locally. Visitors can opt in to a separate 30-day evaluation copy. Visitors can withdraw it using their private deletion code. See the [privacy inventory and retention rules](learnings/PRIVACY.md). Move shared session state to PostgreSQL if deployment needs multiple server processes.
5. **End-to-end and real-session testing.** Exercise the allow and verify paths, including short, touch, and keyboard-only visits. Evaluate real-session performance and test whether another observation improves uncertain decisions.

## Passive-interaction pilot (requirement 3.1)

Visitors can submit a service enquiry with the default topic or optionally look up service details. No prescribed mouse, keyboard or scroll activity is required. The current feature definitions and data sources are in the [dataset dictionary](dataset/dataset.md). Visits with fewer than 20 moves require verification.

**Participant evaluation still needed:**

1. Invite consenting participants to submit an ordinary enquiry using their preferred input. Include desktop, physical-phone, keyboard-only and naturally short visits. Do not ask them to generate gestures. Record the independently observed session type and human/controlled-automation label separately from model decisions. Keep declined visits outside the research sample.
2. Report humans challenged / human visits and automated visits allowed / automated visits, with counts and denominators per group. Report scoring outages separately. Report unfinished challenges alongside the median time from submission to successful verification for completed challenges. The latter includes time spent reading and answering. Consented notice-version-3 records include that duration.
3. On fresh labeled visits, compare the 12-feature trajectory model with the eligible 18-feature model. Keep splits and comparison criteria fixed. Decide on changing features only after measuring human interruptions and missed automation.

## Framework integration (requirement 3.2)

Run FastAPI and open [the enquiry page](http://127.0.0.1:8000/demo) or [the booking page](http://127.0.0.1:8000/demo/booking). Both use the same plain HTML page, JavaScript controller, and local collector. The controller chooses the correct visit action and submission endpoint from the page URL. No Node or browser build step is required.

Call `startObservation()` when the form is ready. Each call creates a fresh observation. Read `snapshot()` for the seven aggregates and call `stop()` before submitting or when leaving the form. Stopping removes the listeners and freezes the counters. [Collector](static/collector.js) · [Page controller](static/demo.js)

## Protecting a second action

The [appointment booking demo](http://127.0.0.1:8000/demo/booking) creates a visit-bound SQLite booking after authorization. Enquiry and booking use the same scorer and verification flow. See the [versioned backend contract and device check record](learnings/BACKEND-CONTRACT.md) for the endpoints, input units, integration example, outage handling and model replacement procedure.

## License

Copyright (c) 2026 Aryan Patel. All rights reserved.

The [proprietary license](LICENSE) requires prior written permission for commercial use, modification, redistribution, resale and commercial deployment, subject to applicable law and GitHub’s viewing and forking permissions. For commercial licensing, contact [Aryan Patel](https://github.com/AryanPatel-ui).

Third-party libraries, datasets and model artifacts have separate terms. Review the [dataset restrictions and model sources](dataset/dataset.md), including CERTH’s noncommercial and share-alike requirements.
