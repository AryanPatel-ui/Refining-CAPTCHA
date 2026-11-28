# Remaining tasks

## 1. Define the session features

- [x] Document how to calculate each of the nine inputs in `dataset/captcha_dataset.csv`, including its unit, valid range, and observation window.
- [x] Resolve whether `typing_speed` represents characters per second or milliseconds between keystrokes. Align the generator, CSV, and documentation with that decision.
- [x] Define how to represent missing interactions, including sessions with no mouse, no typing, or fewer than two clicks. Distinguish an unavailable measurement from a measured zero.
- [x] Verify the regenerated CSV against the schema and record its missing-value counts in `dataset/dataset.md`.

## 2. Train and evaluate the models

- [ ] Adapt the example in `tasks.txt` into `train.py`. Read the actual CSV, select the nine agreed features, and use `label` as the target (0 for human, 1 for bot).
- [ ] Add scikit-learn and joblib to the project dependencies.
- [ ] Create reproducible, stratified training, validation, and test splits. Fit preprocessing on training data only.
- [ ] Train a Logistic Regression baseline and a Random Forest classifier. Bundle each model with its required preprocessing.
- [ ] Compare models on validation data using human false-positive rate, bot recall, and confusion matrices. Record the reason for selecting the model.
- [ ] Evaluate the selected model on the held-out test set. Record results as synthetic-data performance.
- [ ] Save the selected pipeline with its feature names, expected order, and positive class. Verify that reloading it reproduces a sample score.

## 3. Serve predictions with FastAPI

- [ ] Define the request schema for one session and the response schema for its bot score.
- [ ] Load the saved pipeline at startup and implement `POST /predict` in `main.py`.
- [ ] Submit a CSV row without its label through `/docs`. Check that the API score matches the saved pipeline's score for that row.
- [ ] Test invalid values, missing measurements, and an unavailable model.

## 4. Collect and validate live session data

- [ ] Build a demo page that aggregates mouse, click, scroll, and keystroke timing signals without storing typed text.
- [ ] Measure request frequency on the server and combine it with the browser summary for the same session and observation window.
- [ ] Verify that live measurements match the training schema and units.
- [ ] Collect labeled sessions from consenting users and controlled automation. Include mobile, keyboard-only, and short sessions.
- [ ] Evaluate real-session results separately from synthetic results. Record missed bots and legitimate users flagged, including by interaction type.

## 5. Implement adaptive verification

- [ ] Define the behavioral rules and how each contributes to a decision alongside the model score.
- [ ] Choose thresholds using validation results and document the trade-off between missed bots and unnecessary challenges.
- [ ] Implement allow, verify, and restrict outcomes. Define the outcome for insufficient evidence or unavailable scoring.
- [ ] Connect an accessible verification step and handle successful, failed, and expired challenges.
- [ ] Create an anonymous session when the form opens. Give the browser a random session ID in a cookie and store the decision on the server. Visitors can use the demo without an account.
- [ ] Authorize the protected submission on the server using the saved cutoff of `0.6`. Below the cutoff, allow that submission. At or above the cutoff, require successful verification. Bind approval to the session and intended submission, give it an expiry, and consume it once.

## 6. Store sessions and evaluation results

- [ ] For the single-process demo, keep active sessions, pending submissions, and verification state in memory. A server restart expires outstanding approvals.
- [ ] When consented evaluation begins, use SQLite to save session summaries across restarts. Define a retention period and keep the model score, verification outcome, and independently established human/bot label in separate fields.
- [ ] If deployment uses multiple server processes, move shared session and approval records to PostgreSQL. Ensure simultaneous submissions can consume an approval only once.

## 7. Verify the integrated system

- [ ] Test the full path from a browser session through feature extraction and scoring to each of the three outcomes.
- [ ] Verify that a legitimate user can complete verification and continue, including with keyboard-only input.
- [ ] Confirm that direct access, a browser-supplied allow decision, another session's approval, and expired or reused approvals cannot complete the protected action.
- [ ] During evaluation, restart the app and confirm that consented SQLite records remain available for analysis.
- [ ] Exercise short sessions, missing signals, malformed requests, and scoring failures end to end.
- [ ] Update `README.md` with setup, training, API startup, demo instructions, evaluation results, and known limitations.
