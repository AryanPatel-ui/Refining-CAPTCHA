# Training datasets and models

The raw datasets are kept locally under `dataset/` and ignored by Git. CERTH phase 2 was removed because training uses only phase 1; the publisher archive contains phase 2 and can restore it if downloaded again. The two trained artifacts in `models/` are separate from these raw files.

| Dataset | Local path | Used for | Source and terms |
| --- | --- | --- | --- |
| DELBOT | `dataset.tar.gz` | 12-feature mouse model | [DELBOT-Mouse](https://github.com/chrisgdt/DELBOT-Mouse/blob/master/python/dataset.tar.gz). Its repository has an MIT software license, but does not clearly grant dataset redistribution. |
| AdSERP | `mouse-movement-data/` | 12-feature mouse model, participant-separated human samples | [Zenodo record](https://zenodo.org/records/15236546), CC BY 4.0; attribution required. |
| CERTH Web Bot Detection Dataset | `web_bot_detection_dataset/phase1/` | 18-feature HTTP/mouse model | [Publisher](https://m4d.iti.gr/web-bot-detection-dataset/), CC BY-NC-SA; noncommercial and share-alike terms apply. |

`train_mouse_model.py` reads DELBOT and AdSERP, generates additional scripted trajectories, and writes `models/random_forest_mouse.joblib`. It samples at 16 ms and derives these 12 features from the first 50 moves, requiring at least 20: `trajectory_duration_s`, `trajectory_distance_px`, `trajectory_median_step_px`, `trajectory_mean_step_px`, `trajectory_stationary_fraction`, `trajectory_path_efficiency`, `trajectory_median_gap_ms`, `trajectory_step_cv`, `trajectory_gap_cv`, `trajectory_median_turn_rad`, `trajectory_sharp_turn_fraction`, and `trajectory_speed_cv`.

`train_random_forest.py` reads CERTH phase 1 annotations, web logs and mouse records and writes `models/random_forest_both.joblib`. Its 8 HTTP features are `request_count`, `request_duration_s`, `unique_paths`, `get_fraction`, `error_fraction`, `static_fraction`, `mean_response_bytes`, and `median_request_gap_s`. Its 10 mouse/click summary features are `mouse_points`, `mouse_duration_s`, `left_clicks`, `right_clicks`, `middle_clicks`, `mouse_distance_px`, `median_step_px`, `mean_step_px`, `stationary_fraction`, and `median_mouse_gap_ms`. The model is only eligible for visits with at least 5,000 moves.

Use `.venv/bin/python download_data.py` to obtain missing raw data from the publishers, `.venv/bin/python train_random_forest.py --features-only` to check CERTH extraction, and the two training scripts to regenerate the models. Retraining changes artifact digests and may change decisions; evaluate the output before replacing a deployed model.
