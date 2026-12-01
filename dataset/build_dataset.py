"""Generate the reproducible passive CAPTCHA training fixture."""

import csv
import math
import sys
from pathlib import Path
from random import Random
from tempfile import NamedTemporaryFile

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from logger import log_event

OUTPUT = Path(__file__).with_name("captcha_dataset.csv")
SESSIONS_PER_CLASS = 5_000
TURN_DEGREES = 45


def event_times(rng, duration, rate):
    """Sample event timestamps in seconds within the observation window."""
    times = []
    t = rng.expovariate(rate)
    while t <= duration:
        times.append(t)
        t += rng.expovariate(rate)
    return times


def mean_interval_ms(times):
    if len(times) < 2:
        return None
    return 1000 * (times[-1] - times[0]) / (len(times) - 1)


def mouse_features(rng, times):
    x = y = distance = 0.0
    heading = rng.uniform(-math.pi, math.pi)
    previous_angle = None
    turns = 0
    for _ in times[1:]:
        heading += rng.gauss(0, 0.8)
        step = rng.uniform(2, 45)
        next_x = x + step * math.cos(heading)
        next_y = y + step * math.sin(heading)
        dx, dy = next_x - x, next_y - y
        distance += math.hypot(dx, dy)
        angle = math.atan2(dy, dx)
        if previous_angle is not None:
            delta = math.remainder(angle - previous_angle, math.tau)
            turns += abs(math.degrees(delta)) >= TURN_DEGREES
        previous_angle = angle
        x, y = next_x, next_y

    elapsed = times[-1] - times[0] if times else 0
    speed = distance / elapsed if elapsed > 0 else None
    return max(0, len(times) - 1), speed, turns


def session(rng, label):
    duration = rng.uniform(2, 180)
    activity = rng.lognormvariate(0, 0.7)
    pointer_rate = (1.6, 0.9)[label] * activity
    positions = event_times(rng, duration, pointer_rate) if rng.random() < 0.85 else []
    movements, speed, turns = mouse_features(rng, positions)
    clicks = event_times(rng, duration, (0.12, 0.16)[label] * activity)
    keys = []
    if rng.random() < 0.65:
        # A typing burst can occupy only part of the observation window.
        burst_duration = rng.uniform(0, min(duration, 12))
        keys = event_times(rng, burst_duration, (4, 6)[label] * activity)
    scrolls = event_times(rng, duration, (0.15, 0.10)[label] * activity)
    requests = event_times(rng, duration, (0.45, 0.9)[label] * activity)
    return {
        "session_duration_s": duration,
        "mouse_movement_count": movements,
        "avg_mouse_speed": speed,
        "mouse_direction_changes": turns,
        "click_count": len(clicks),
        "avg_click_interval": mean_interval_ms(clicks),
        "avg_key_interval_ms": mean_interval_ms(keys),
        "scroll_count": len(scrolls),
        "request_frequency": len(requests) / duration,
        "label": label,
    }


def main():
    log_event(
        "dataset.build_started",
        "Generating synthetic CAPTCHA dataset",
        sessions_per_class=SESSIONS_PER_CLASS,
        output=OUTPUT.name,
    )
    rng = Random(42)
    rows = [session(rng, label) for label in (0, 1) for _ in range(SESSIONS_PER_CLASS)]
    rng.shuffle(rows)
    with NamedTemporaryFile(mode="w", newline="", dir=OUTPUT.parent, delete=False) as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    Path(stream.name).replace(OUTPUT)
    log_event(
        "dataset.build_completed",
        f"Wrote {len(rows):,} synthetic sessions to {OUTPUT.name}",
        total_rows=len(rows),
        sessions_per_class=SESSIONS_PER_CLASS,
        output=OUTPUT.name,
    )
    print(f"Wrote {len(rows):,} synthetic sessions to {OUTPUT.name}")


if __name__ == "__main__":
    main()
