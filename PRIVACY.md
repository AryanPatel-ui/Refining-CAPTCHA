# Privacy review for the local academic demo

The visitor-facing notice is served at `/static/privacy.html` and linked from the form. Notice version 2 covers the local prototype. The operator is the person running it. Use sample visits and keep the server on loopback during local evaluation.

## Data inventory

| Field or group | Origin and purpose | Handling |
|---|---|---|
| Mouse movement count | Browser counts position changes to summarize activity | Numeric count |
| Average mouse speed | Browser uses distance and elapsed time | CSS pixels per second, nullable |
| Mouse direction changes | Browser counts turns of at least 45 degrees | Numeric count |
| Click count | Browser counts clicks | Numeric count |
| Average click interval | Browser uses click timestamps | Milliseconds, nullable |
| Average key interval | Browser uses non-repeating key press times | Milliseconds, nullable |
| Scroll count | Browser counts page scroll events | Numeric count |
| Session duration | Server measures start to submission | Seconds |
| Request frequency | Server counts completed service lookups plus the first enquiry submission over that duration | Requests per second, nullable |
| Visit ID, cookie and times | Associate one visit with the submitting browser and determine expiry | Random per visit. Cookie is HttpOnly, SameSite Strict, Secure on HTTPS, scoped to /session. Only its SHA-256 digest is stored. |
| Score, cutoff, decision and status | Explain scoring, verification and submission state | Score and cutoff may be empty on model outage. |
| Challenge ID, prompt, expected answer and expiry | Validate the fallback for a pending submission | Valid for five minutes or until visit expiry, whichever comes first. Replaced on renewal and cleared on acceptance. |
| Action, enquiry topic, demo booking window and lookup count | Bind acceptance to the requested action and count eligible requests | Held only with the 30-minute visit. Lookup history is not stored. |
| Receipt | Confirm the same accepted submission on retry | Random identifier for the visit |
| Evaluation metadata | Reproduce an opted-in observation | Consent time, notice version, model artifact digest if scored, measurements, score, cutoff, decision, verification outcome, seconds from submission to successful verification (version 2), nullable independently known label |
| Withdrawal code | Delete a participant’s evaluation copy | Generated in the browser; only its digest is stored. Treat the displayed code as private. |

Pointer coordinates and event times are used in browser memory to calculate summaries. The application sends the seven browser aggregates. It does not request names, Aadhaar numbers, contact information, field contents or device fingerprints. The separate arithmetic answer goes to the verification route.

## Storage, access and deletion

```text
Browser → FastAPI → SQLite visits (temporary operation, including retries)
                       └─ optional evaluation_id → evaluation_records (opt-in)
Browser + private deletion code → withdrawal route → erase evaluation copy
```

Confirmed demo bookings are keyed by visit ID and deleted with their visit. Booking windows stay out of evaluation records.

The application creates `private-data/demo.sqlite3` locally. Only the app and people with access to the local database or its host can read it. New private directories and database files are created with owner-only permissions, and the directory is excluded from Git. SQLite here uses ordinary filesystem storage; use a protected host and encrypted volume if retaining participant data. There is no public endpoint to list visits or evaluation records.

* **Operational state:** the visit and its response, including the nine measurements needed to replay the first result, expire 30 minutes after start. SQLite serializes updates to prevent duplicate receipts. UTC epoch timestamps preserve deadlines across restarts.
* **Evaluation:** an unchecked checkbox controls a separate evaluation copy. The demo accepts submissions either way. The optional row expires 30 days after opt-in. This is a project default. Its independent label starts empty; answering a question only updates the verification outcome.
* **Withdrawal:** use the private code at `/static/privacy.html` even after visit expiry. Deletion is transactional and removes the temporary link from the visit. Replaying an earlier submission does not restore the copy.
* **Cleanup:** expiry is checked before a visit can be used. Database cleanup runs on startup and every minute while running. If the service is stopped, expired rows are purged at next startup. Secure deletion is enabled for SQLite operations; host snapshots and external backups require their own deletion process.
* **Logs:** the scoring error message is generic. Use the README's Uvicorn command with access logging disabled for participant sessions. Other launchers, proxies, hosting platforms or debug tooling may record addresses, paths or payloads. Review these settings before external collection. Keep database contents, cookies and withdrawal codes out of exports and logs.

## UIDAI policy review

UIDAI's published website policy covers purpose, session cookies, limited identification, protection of information, and user choices. Here those topics map to the field inventory, short-lived visit cookie, storage boundaries, optional evaluation and withdrawal. The 30-minute and 30-day periods are local design choices. [UIDAI website privacy policy, sections C–H](https://uidai.gov.in/en/website-policies)

Review deployment-specific requirements with the responsible operator before resident-facing use, including hosting and backup access, retention, permitted processing, notices and a contact for privacy enquiries. This implementation and its tests provide evidence for requirement 3.4; formal UIDAI approval remains outstanding.

## Local demonstration environment check — 29 November 2026

| Check | Observed on the demo machine |
|---|---|
| Listener and logging | The process listening on port 8000 was Uvicorn bound to 127.0.0.1 with `--no-access-log` in its running command. This disables Uvicorn’s per-request access log. Startup and application errors can still reach the operator’s terminal. |
| SQLite access | The private directory was owner-only (0700) and the database owner-readable/writable (0600), with no additional ACL entries listed. The demo runs as the file owner. Programs running as that user and privileged host administrators can access the file. Git ignores the private directory. |
| Default choice | A synthetic submission without evaluation opt-in created a temporary visit with no evaluation-record link. |
| Optional retention | A separate synthetic submission with explicit opt-in created one evaluation row under notice version 2. Its independently known label was empty. |
| Withdrawal | A fresh client with the private deletion code and no visit cookie received HTTP 204. A database read confirmed removal of the matching evaluation row and the link from the active visit. Retrying the original submission returned its existing result without recreating the evaluation row. The two operational test visits follow normal expiry. |
| Backups | Time Machine reported no configured destination. Its exclusion check marked the private directory **included**, so a future configured destination could copy the database. The app creates no backups. Manual copies, historic snapshots, other backup agents, access to any such copies, and volume encryption were not established by this check. Withdrawal deletes the local evaluation row; external copies require their own retention and access controls. |

The audit used synthetic visits and inspected only their database records. No host backup settings were changed. Recheck the listener, logging, permissions, and backup destination if the deployment changes.
