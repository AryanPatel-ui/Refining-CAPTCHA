# CAPTCHA session dataset

## Baseline schema

Each row represents one session observed from the start of measurement until the CAPTCHA decision. Use the same window and measurement rules for human and bot sessions. The training CSV contains nine input features and one target column.

| Model input | Unit | Measurement rule |
|---|---|---|
| `session_duration_s` | seconds | Elapsed time from observation start to the decision. |
| `mouse_movement_count` | movements | Count changes in recorded mouse position. The first position provides the starting point. |
| `avg_mouse_speed` | CSS pixels/second | Sum the distances between consecutive recorded mouse positions and divide by elapsed time from the first to the last position. Leave empty with fewer than two positions or zero elapsed time. |
| `mouse_direction_changes` | turns | Count turns between consecutive nonzero movement segments that meet a documented minimum angle. The generator counts turns of at least 45 degrees. Use the same threshold in the browser. Fewer than two segments yield zero turns. |
| `click_count` | clicks | Count click events in the window, once per event. |
| `avg_click_interval` | milliseconds | Mean elapsed time between consecutive clicks. Leave empty with fewer than two clicks. |
| `avg_key_interval_ms` | milliseconds | Mean elapsed time between consecutive non-repeat key presses. Use timestamps only. Leave empty with fewer than two qualifying presses. |
| `scroll_count` | scroll events | Count recorded scroll events from one consistently defined event source. A gesture can produce several events. |
| `request_frequency` | requests/second | Divide the server-observed count of eligible application requests by `session_duration_s`. Synthetic request events represent application traffic only. In the portal, count successful POST /session/service lookups before submission plus the first POST /session/submit. Replaying a submission keeps the original measurement. Leave empty for a zero-duration window. |

**Training target.** Store `label` as an integer with 0 for human and 1 for bot. If browser and server records need joining, keep `session_id` as metadata outside the model inputs.

**CSV conventions.** Counts are nonnegative integers. Durations, intervals, speeds, and rates are finite and nonnegative when defined. Use an empty CSV field for an unavailable measurement. For example, a one-click session has `click_count = 1` and an empty `avg_click_interval`.

## Passive signals in the portal

The browser summarizes interaction during an ordinary service enquiry. Mouse count measures activity, speed measures pace, and turns describe changes in direction. Click count and interval describe selection activity and timing. Key interval describes typing pace when key events occur. Scroll count describes navigation. Server duration sets the observation window; request frequency describes service traffic in that window. These are candidate statistical clues. Absence of mouse or typing activity is valid. The model uses their combined score at the saved cutoff of 0.6. No single missing signal triggers a question.

A session can submit directly, optionally requesting service details first. Successful lookups are counted individually, even when a visitor requests the same details again. Failed lookups, post-submission requests, verification and static assets do not count. For a 20-second visit with two lookups and one enquiry, the rate is 3 / 20 = 0.15 requests per second. The count is maintained on the server. The prototype uses seven interaction summaries and two server measurements. It does not collect a device fingerprint or require special gestures.

## Generated dataset

Run `python3 dataset/build_dataset.py` from the repository root to replace [captcha_dataset.csv](captcha_dataset.csv). The generator uses seed 42 and produces 5,000 synthetic human-labeled and 5,000 synthetic bot-labeled sessions. Both classes draw durations uniformly from 2 to 180 seconds. Class-specific event rates are simulation assumptions. Counts and averages summarize the simulated events.

The generated CSV has 10,000 unique rows. Empty-field counts for this seed are shown below.

| Field | Human | Bot |
|---|---:|---:|
| `avg_mouse_speed` | 772 | 809 |
| `avg_click_interval` | 548 | 394 |
| `avg_key_interval_ms` | 1969 | 1858 |

Start model evaluation with all nine inputs. Fit imputation and scaling on training data only. Evaluate on real labeled sessions before using scores to challenge users.
