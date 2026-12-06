"""Server-side features and dual Random Forest decision for a visit."""

import math
import statistics
from dataclasses import dataclass

from mouse_features import trajectory_features

LEGACY_MIN_MOUSE_POINTS = 5000
LEGACY_THRESHOLD = 0.70
LEGACY_FEATURE_NAMES = (
    "error_fraction", "get_fraction", "left_clicks", "mean_response_bytes",
    "mean_step_px", "median_mouse_gap_ms", "median_request_gap_s",
    "median_step_px", "middle_clicks", "mouse_distance_px", "mouse_duration_s",
    "mouse_points", "request_count", "request_duration_s", "right_clicks",
    "static_fraction", "stationary_fraction", "unique_paths",
)


@dataclass(frozen=True)
class Assessment:
    decision: str
    bot_score: float
    threshold: float
    mouse_score: float
    legacy_score: float | None
    model_used: str


def feature_row(visit) -> dict[str, float]:
    """Match the 18 CERTH features plus the 12 trajectory features."""
    requests = sorted(visit.requests)
    times = [item[0] for item in requests]
    paths = [item[2] for item in requests]
    gaps = [b - a for a, b in zip(times, times[1:])]
    count = len(requests)

    moves = visit.moves
    mouse_times = [item[0] for item in moves]
    mouse_gaps = [b - a for a, b in zip(mouse_times, mouse_times[1:]) if b > a]
    steps = [math.hypot(b[1] - a[1], b[2] - a[2]) for a, b in zip(moves, moves[1:])]
    row = {
        "request_count": count,
        "request_duration_s": times[-1] - times[0] if count > 1 else 0,
        "unique_paths": len(set(paths)),
        "get_fraction": sum(item[1] == "GET" for item in requests) / count if count else 0,
        "error_fraction": sum(item[3] >= 400 for item in requests) / count if count else 0,
        "static_fraction": sum(path.endswith((".js", ".css", ".png", ".jpg", ".ico"))
                               for path in paths) / count if count else 0,
        "mean_response_bytes": statistics.mean(item[4] for item in requests) if count else 0,
        "median_request_gap_s": statistics.median(gaps) if gaps else 0,
        "mouse_points": len(moves),
        "mouse_duration_s": (mouse_times[-1] - mouse_times[0]) / 1000 if len(moves) > 1 else 0,
        "left_clicks": visit.left_clicks,
        "right_clicks": visit.right_clicks,
        "middle_clicks": visit.middle_clicks,
        "mouse_distance_px": sum(steps),
        "median_step_px": statistics.median(steps) if steps else 0,
        "mean_step_px": statistics.mean(steps) if steps else 0,
        "stationary_fraction": sum(step == 0 for step in steps) / len(steps) if steps else 0,
        "median_mouse_gap_ms": statistics.median(mouse_gaps) if mouse_gaps else 0,
    }
    row.update(trajectory_features(moves) or {})
    return row


def _bot_score(artifact, features, bot_label):
    names = artifact["features"]
    values = []
    for name in names:
        value = features[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{name} must be numeric")
        value = float(value)
        if not math.isfinite(value) or value < 0 or (name.endswith("_fraction") and value > 1):
            raise ValueError(f"Invalid {name}")
        values.append(value)
    model = artifact["model"]
    column = list(model.classes_).index(bot_label)
    return float(model.predict_proba([values])[0][column])


def assess(features, mouse_artifact, legacy_artifact) -> Assessment:
    """Only use the CERTH model for visits as long as its training examples."""
    if mouse_artifact is None or legacy_artifact is None:
        raise ValueError("Both models are required")
    mouse_score = _bot_score(mouse_artifact, features, 1)
    mouse_threshold = float(mouse_artifact["threshold"])
    legacy_score = None
    if features["mouse_points"] >= LEGACY_MIN_MOUSE_POINTS:
        legacy_score = _bot_score(legacy_artifact, features, "bot")
    mouse_gate = mouse_score >= mouse_threshold
    legacy_gate = legacy_score is not None and legacy_score >= LEGACY_THRESHOLD
    model_used = "legacy" if legacy_score is not None and not mouse_gate and legacy_score > mouse_score else "mouse"
    return Assessment(
        decision="verify" if mouse_gate or legacy_gate else "allow",
        bot_score=legacy_score if model_used == "legacy" else mouse_score,
        threshold=LEGACY_THRESHOLD if model_used == "legacy" else mouse_threshold,
        mouse_score=mouse_score, legacy_score=legacy_score, model_used=model_used,
    )
