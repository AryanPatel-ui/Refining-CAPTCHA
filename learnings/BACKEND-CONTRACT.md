# Passive CAPTCHA integration contract v2.0

## Model and input data

`GET /v1/model` returns `contract_version: "2.0"`, `model_version` and `features` for the 12-feature `models/random_forest_mouse.joblib`, and `legacy_model_version` and `legacy_features` for the 18-feature `models/random_forest_both.joblib`. Versions are SHA-256 digests of the model artifacts. It also returns `legacy_min_mouse_points: 5000`. Local thresholds are `threshold: 0.65` and `legacy_threshold: 0.70`; both are `null` when Turnstile is configured. The server computes model inputs from visit-bound events and HTTP request records; submitted aggregate measurements do not decide access.

| Ordered model feature | Unit or meaning |
|---|---|
| trajectory_duration_s | Seconds between the first and last of up to 50 mouse moves. |
| trajectory_distance_px | Total path length in CSS pixels. |
| trajectory_median_step_px | Median distance between consecutive points. |
| trajectory_mean_step_px | Mean distance between consecutive points. |
| trajectory_stationary_fraction | Fraction of zero-distance steps. |
| trajectory_path_efficiency | Straight-line distance divided by path length. |
| trajectory_median_gap_ms | Median interval between points in milliseconds. |
| trajectory_step_cv | Coefficient of variation of step lengths. |
| trajectory_gap_cv | Coefficient of variation of time gaps. |
| trajectory_median_turn_rad | Median turn angle in radians. |
| trajectory_sharp_turn_fraction | Fraction of turns greater than one radian. |
| trajectory_speed_cv | Coefficient of variation of step speeds. |

The 18-feature model uses 8 HTTP features (`request_count`, `request_duration_s`, `unique_paths`, `get_fraction`, `error_fraction`, `static_fraction`, `mean_response_bytes`, `median_request_gap_s`) and 10 mouse/click summary features (`mouse_points`, `mouse_duration_s`, `left_clicks`, `right_clicks`, `middle_clicks`, `mouse_distance_px`, `median_step_px`, `mean_step_px`, `stationary_fraction`, `median_mouse_gap_ms`). Visit-bound API requests are recorded after completion; telemetry and verification requests are excluded. Page assets loaded before a visit starts cannot be attributed to that visit. Visit-specific cookies remain scoped to `/session` to preserve multi-tab isolation.

Fewer than 20 moves require verification. The server hashes the first 50 coordinate pairs to identify repeated traces across visits. A replay also requires verification. For eligible traces, the 12-feature mouse score at or above 0.65 requires verification. Only when there are at least 5,000 moves does the 18-feature score run; a score at or above 0.70 also requires verification. If either model is unavailable, verification is required. The trained Random Forests and local synthetic probes do not establish real-world accuracy.

## Start and observe a visit

1. `POST /session/start?action=enquiry` or `?action=booking` returns a visit ID. Preserve the same-origin HttpOnly visit cookie. Each visit owns one action and expires 30 minutes after start.
2. `POST /session/telemetry` accepts JSON `{ "visit_id": "...", "events": [...] }` with that cookie. Each event has a non-decreasing numeric `t` in Unix milliseconds. Supported events are `move` with numeric `x` and `y`, `click` with button `0`, `1` or `2`, and `touch`, `keydown` or `scroll` with no extra fields. Typed keys and form contents are not sent.
3. Telemetry requests are capped at 64 KiB and 60 events. A visit accepts at most 10,000 moves. Coordinates must be finite and within `[-100, 10000]`; the event timestamp span cannot exceed server-observed visit duration by more than five seconds. Invalid order or values return `403`, oversized bodies or batches return `413`, and a move-cap breach returns `429`. `POST /session/submit` and `/session/book` can carry a final `events` tail under the same rules. The collector streams ordered batches and waits for outstanding sends before submitting the tail.

## Protect an action

1. Enquiries use `POST /session/submit` with `visit_id`, the seven displayed browser `measurements`, optional `service`, and optional final `events`. Bookings use `POST /session/book` with `visit_id`, `slot` and the same measurement and event fields. Aggregate measurements remain in the result and optional evaluation copy, but the server scores its own trajectory features.
2. An `allow` decision returns `status: "accepted"` and one receipt immediately, with no Turnstile token. A model gate, fewer than 20 moves, a replayed trace or a model outage returns `decision: "verify"`, `status: "pending"`, and a challenge. A pending booking creates no booking record until verification succeeds.
3. A local challenge has `type: "arithmetic"`, `id` and `prompt`. Send `visit_id`, `challenge_id` and `answer` to `POST /session/verify`; wrong answers return `422`, and repeated wrong answers are rate-limited. A production challenge has `type: "turnstile"`, `id` and public `site_key`, with no arithmetic prompt. Render Turnstile only then, and send `visit_id`, `challenge_id` and `turnstile_token` to `/session/verify`. Missing, invalid, wrong-action or reused tokens return `403`. The server validates the Cloudflare hostname and action before issuing the receipt.
4. Challenges expire after five minutes. Resubmitting the original action and parameters renews an expired challenge. Resubmission after acceptance returns the original action result; verification cannot create a second receipt or booking. A missing ownership cookie returns `403`, an expired visit returns `410`, and action or slot conflicts return `409`.

Production responses hide bot scores and thresholds. The local arithmetic question demonstrates the flow and is not a production anti-bot check. The operator should separately validate physical phone, keyboard-only and short-visit behavior before deployment.

## Browser integration

`/demo` and `/demo/booking` serve the same plain HTML page and `static/demo.js` controller. The controller starts an `enquiry` or `booking` visit based on the URL, sends the final collector tail to `/session/submit` or `/session/book`, and renders an arithmetic or Turnstile challenge only when the server returns `pending`. Booking supplies `slot: "morning"` or `"afternoon"` and uses the `booking` Turnstile action. `/contacts` is a separate plain JavaScript integration example. No Node, React, TypeScript, or build step is needed to serve these pages.

## Replace the scorer

Run `train_mouse_model.py` and `train_random_forest.py` against the ignored local `dataset/` inputs. The mouse bundle must contain `model`, 12 ordered `features`, and numeric `threshold`, with bot class `1`. The CERTH bundle must contain `model` and 18 ordered `features`, with bot class `"bot"`. Both classifiers must implement `predict_proba`. Deploy to `models/random_forest_mouse.joblib` and `models/random_forest_both.joblib`, restart FastAPI, and verify both digests and feature orders through `/v1/model`. Model training and device acceptance results must be recorded separately from this API contract.
