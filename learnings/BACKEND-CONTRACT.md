# Passive CAPTCHA integration contract v1.0

## Score a complete session

Read `GET /v1/model` for the contract version, SHA-256 model file version, current threshold and input order. `POST /v1/predict` (also available as `/predict`) scores a JSON object with all nine fields. Use JSON numbers, whole numbers for counts, and explicit null for unavailable measurements. All defined values must be finite and nonnegative. Extra fields are rejected. JSON key order is flexible; the server arranges columns using the artifact's feature list.

| Current model column order | Unit and value |
|---|---|
| session_duration_s | Seconds observed. |
| mouse_movement_count | Count of position changes. |
| avg_mouse_speed | CSS pixels/second. Null for unavailable speed, including zero movements. |
| mouse_direction_changes | Count of turns of at least 45 degrees. At most max(0, movements minus one). |
| click_count | Count of click events. |
| avg_click_interval | Milliseconds between clicks. Null exactly when there are fewer than two. |
| avg_key_interval_ms | Milliseconds between non-repeat key presses. Null with fewer than two. |
| scroll_count | Count of document scroll events. |
| request_frequency | Eligible application requests/second. Null exactly when duration is zero. |

Example request from the portal backend:

```json
{"session_duration_s":20,"mouse_movement_count":0,"avg_mouse_speed":null,"mouse_direction_changes":0,"click_count":1,"avg_click_interval":null,"avg_key_interval_ms":null,"scroll_count":0,"request_frequency":0.05}
```

The response contains `bot_score` (the trained model's class-1 score), `threshold`, and `decision`. The default artifact returns `verify` at or above 0.6 and `allow` below. Invalid measurements return 422. Missing model or unavailable scoring returns 503. A standalone score creates no authorization or receipt.

## Protect an action

1. Start a visit with `POST /session/start?action=enquiry` or `?action=booking`. Enquiry is the default for existing clients. Keep the visit ID and use the same-origin session cookie. Each visit owns one action.
2. Enquiry clients call `POST /session/submit` with `visit_id`, seven browser `measurements`, and optionally `service` (appointment or status). Booking clients call `POST /session/book` with `visit_id`, those seven measurements and `slot` (morning or afternoon). The two omitted model inputs are server duration and request frequency. The server counts successful enquiry lookups and the first action submission in the observation window. Replays reuse the first result.
3. Read the returned action, slot or service, measurements, score, threshold, decision and status. On `accepted`, display the receipt. On `pending`, display the supplied challenge. A model outage yields pending verification with null score and threshold.
4. To answer, send `visit_id`, `challenge_id` and `answer` to `POST /session/verify`. The server completes the original stored action in one transaction. A booking creates one local booking record for the chosen window. Resubmitting returns its original receipt. Demo bookings expire with visits after 30 minutes. They do not reserve a real appointment or manage appointment capacity.
5. A missing ownership cookie returns 403 and an expired visit returns 410. Start a new visit in either case. Action or slot conflicts return 409; use a new visit for a different request. Renew an expired question by resubmitting the original action and parameters. Wrong answers return 422.

## Replace the scorer

Build and evaluate a compatible joblib bundle containing a fitted `pipeline`, ordered `features` and numeric `threshold`. The pipeline must support the documented null inputs, expose binary `classes_` including bot label 1, and implement `predict_proba`. Only load trusted project artifacts. Deploy it at `models/random_forest.joblib` and restart FastAPI. Verify the new digest and threshold through `/v1/model` and compare a known sample with direct pipeline output before serving visits. Both frontends use the same response contract. Incompatible field or decision changes require a new contract version.

## Device acceptance record

Desktop Chrome keyboard navigation (Tab/Enter) and Chrome touch emulation at 390 × 844 were exercised on the plain enquiry, React enquiry and React booking. Six short visits reached receipts. Each retained the seven browser fields, zero mouse movements and null mouse speed; the touch-only runs had null key intervals. All fit within the viewport. These are functional checks, not a human-user accuracy study.

Physical handset check pending. On an available phone, open the demo from an approved private test environment reachable by that handset (`localhost` on the phone refers to the phone). Submit one enquiry and one booking, including a short visit without typing. Test scrolling, tap selection, visible labels, zoom and challenge input. Confirm a receipt and inspect the interaction summary. Record handset, OS/browser, outcomes and any input or layout issues before marking hardware testing complete.
