"""Probe the real visit flow with varied synthetic bots.

Examples:
    .venv/bin/python abcd.py --count 30
    .venv/bin/python abcd.py --count 100 --seed 7
    .venv/bin/python abcd.py --count 30 --base-url http://127.0.0.1:8000

The default run uses an isolated in-process app, temporary storage, and no
Turnstile. A --base-url run sends ordinary HTTP requests to that server and is
subject to its rate limits. These synthetic probes are not an accuracy study.
"""

import argparse
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass
from http.cookiejar import CookieJar
import json
import math
from pathlib import Path
import random
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener


PROFILES = (
    "no_mouse", "keyboard_only", "touch_only", "stationary", "linear",
    "random_walk", "eased", "bezier", "replay",
)
REPLAY_POINTS = tuple((250.0 + 7 * index, 320.0 + 3 * index) for index in range(50))


def positive_count(value: str) -> int:
    try:
        count = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--count must be a positive integer") from exc
    if count < 1:
        raise argparse.ArgumentTypeError("--count must be a positive integer")
    return count


def base_url(value: str) -> str:
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
            or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise argparse.ArgumentTypeError("--base-url must be an HTTP(S) origin without a path")
    return value.rstrip("/")


def cases(count: int, rng: random.Random) -> list[str]:
    rounds, remainder = divmod(count, len(PROFILES))
    result = list(PROFILES) * rounds + rng.sample(PROFILES, remainder)
    rng.shuffle(result)
    return result


def make_events(profile: str, rng: random.Random) -> list[dict]:
    """Create one chronological trace; replay deliberately reuses coordinates."""
    count = 50 if profile == "replay" else rng.randint(35, 65)
    gaps = [rng.randint(16, 28) for _ in range(count - 1)]
    start = int(time.time() * 1000) - sum(gaps)
    times = [start]
    for gap in gaps:
        times.append(times[-1] + gap)

    if profile == "no_mouse":
        # Distinct scroll-only visits still have zero mouse coordinates.
        return [{"type": "scroll", "t": timestamp} for timestamp in times]
    if profile in {"keyboard_only", "touch_only"}:
        signal = "keydown" if profile == "keyboard_only" else "touch"
        return [{"type": signal, "t": timestamp} for timestamp in times]

    if profile == "replay":
        points = REPLAY_POINTS
    else:
        x, y = rng.uniform(250, 550), rng.uniform(500, 900)
        dx = rng.uniform(4, 12)
        angle = rng.uniform(-0.2, 0.6)
        dy = dx * math.tan(angle)
        phase = rng.uniform(0, math.tau)
        points = []
        for index in range(count):
            if profile == "stationary":
                pass
            elif profile == "linear":
                x, y = x + dx, y + dy
            elif profile == "random_walk":
                x = min(9000, max(0, x + rng.uniform(-35, 35)))
                y = min(9000, max(0, y + rng.uniform(-35, 35)))
            elif profile == "eased":
                factor = 1 + math.sin(math.pi * index / count)
                x, y = x + dx * factor, y + dy * factor
            elif profile == "bezier":
                x += dx + math.sin(index / 5 + phase) * 2
                y += dy + math.cos(index / 5 + phase) * 2
            points.append((round(x, 5), round(y, 5)))

    events = [{"type": "move", "t": timestamp, "x": x, "y": y}
              for timestamp, (x, y) in zip(times, points)]
    # One real click exercises the click counter without inventing an interval.
    events.append({"type": "click", "t": times[-1], "button": rng.randrange(3)})
    return events


def measurements(events: list[dict]) -> dict:
    moves = [event for event in events if event["type"] == "move"]
    keys = [event["t"] for event in events if event["type"] == "keydown"]
    clicks = [event["t"] for event in events if event["type"] == "click"]
    distance = sum(math.hypot(b["x"] - a["x"], b["y"] - a["y"])
                   for a, b in zip(moves, moves[1:]))
    duration = (moves[-1]["t"] - moves[0]["t"]) / 1000 if len(moves) > 1 else 0
    directions = 0
    for a, b, c in zip(moves, moves[1:], moves[2:]):
        first = (b["x"] - a["x"], b["y"] - a["y"])
        second = (c["x"] - b["x"], c["y"] - b["y"])
        if math.hypot(*first) * math.hypot(*second) and abs(
                math.atan2(first[0] * second[1] - first[1] * second[0],
                           first[0] * second[0] + first[1] * second[1])) > 0.1:
            directions += 1
    return {
        "mouse_movement_count": len(moves),
        "avg_mouse_speed": distance / duration if moves and duration else (0.0 if moves else None),
        "mouse_direction_changes": directions,
        "click_count": len(clicks),
        "avg_click_interval": ((clicks[-1] - clicks[0]) / (len(clicks) - 1)
                               if len(clicks) > 1 else None),
        "avg_key_interval_ms": ((keys[-1] - keys[0]) / (len(keys) - 1)
                                if len(keys) > 1 else None),
        "scroll_count": sum(event["type"] == "scroll" for event in events),
    }


@dataclass
class Reply:
    status: int
    body: dict


def post(session, path: str, payload: dict | None, origin: str | None) -> Reply:
    if origin is None:
        response = session.post(path, json=payload) if payload is not None else session.post(path)
        try:
            body = response.json()
        except ValueError:
            body = {}
        return Reply(response.status_code, body if isinstance(body, dict) else {})
    data = json.dumps(payload).encode() if payload is not None else b""
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    request = Request(origin + path, data=data, headers=headers, method="POST")
    try:
        response = session.open(request, timeout=10)
    except HTTPError as exc:
        response = exc
    with response:
        raw = response.read()
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            body = {}
        return Reply(response.status, body if isinstance(body, dict) else {})


def new_session(local_client, origin):
    if origin is None:
        local_client.cookies.clear()
        return local_client
    return build_opener(HTTPCookieProcessor(CookieJar()))


def send_visit(session, origin, events: list[dict]) -> Reply:
    started = post(session, "/session/start", None, origin)
    if started.status != 200 or not isinstance(started.body.get("visit_id"), str):
        return started
    visit_id = started.body["visit_id"]
    # Leave at most ten late events in the final submission; acknowledge older
    # batches before sending later timestamps.
    split = max(0, len(events) - 10)
    for offset in range(0, split, 60):
        batch = events[offset:min(offset + 60, split)]
        accepted = post(session, "/session/telemetry", {"visit_id": visit_id, "events": batch}, origin)
        if accepted.status != 200 or accepted.body.get("accepted") != len(batch):
            return accepted
    return post(session, "/session/submit", {
        "visit_id": visit_id, "measurements": measurements(events),
        "events": events[split:],
    }, origin)


def run(count: int, seed: int | None, origin: str | None) -> int:
    rng = random.Random(seed)
    planned = cases(count, rng)
    totals = {profile: Counter() for profile in PROFILES}
    scores = {profile: [] for profile in PROFILES}
    seen = set()
    with ExitStack() as stack:
        local_client = None
        if origin is None:
            from fastapi.testclient import TestClient
            import database
            import logger as app_logger
            import main
            import security

            folder = Path(stack.enter_context(TemporaryDirectory()))
            stack.enter_context(patch.object(database, "DB_PATH", folder / "probe.sqlite3"))
            stack.enter_context(patch.object(app_logger, "LOG_DIR", folder / "logs"))
            stack.enter_context(patch.object(app_logger, "CONSOLE_ENABLED", False))
            stack.enter_context(patch.object(security, "turnstile_config", return_value=None))
            # The isolated probe measures decisions, not per-IP rate limits.
            stack.enter_context(patch.object(database, "consume_limit", return_value=True))
            local_client = stack.enter_context(TestClient(main.app))

        for profile in planned:
            totals[profile]["sent"] += 1
            for _ in range(100):
                events = make_events(profile, rng)
                fingerprint = tuple((event["x"], event["y"]) for event in events
                                    if event["type"] == "move")
                if profile == "replay" or fingerprint not in seen:
                    break
            else:
                totals[profile]["errors"] += 1
                continue
            if profile != "replay" and fingerprint:
                seen.add(fingerprint)
            try:
                reply = send_visit(new_session(local_client, origin), origin, events)
            except (URLError, TimeoutError, OSError, ValueError) as exc:
                totals[profile]["errors"] += 1
                print(f"{profile}: request error ({type(exc).__name__}: {exc})", file=sys.stderr)
                continue
            if reply.status != 200:
                totals[profile]["errors"] += 1
                print(f"{profile}: HTTP {reply.status} ({reply.body.get('detail', 'unexpected response')})",
                      file=sys.stderr)
                if reply.status == 429:
                    break
                continue
            decision, status = reply.body.get("decision"), reply.body.get("status")
            if decision == "allow" and status == "accepted":
                totals[profile]["allowed"] += 1
            elif decision == "verify" and status == "pending":
                totals[profile]["challenged"] += 1
            else:
                totals[profile]["errors"] += 1
                print(f"{profile}: unexpected decision/status ({decision}, {status})", file=sys.stderr)
            score = reply.body.get("bot_score")
            if isinstance(score, (int, float)) and not isinstance(score, bool):
                scores[profile].append(float(score))

    print("Profile          Sent  Allowed  Challenged/Verify  Errors  Score range")
    overall = Counter()
    for profile in PROFILES:
        row = totals[profile]
        overall.update(row)
        values = scores[profile]
        score_range = f"{min(values):.3f}–{max(values):.3f}" if values else "n/a"
        print(f"{profile:<16} {row['sent']:>4}  {row['allowed']:>7}  "
              f"{row['challenged']:>17}  {row['errors']:>6}  {score_range}")
    print(f"Overall          {overall['sent']:>4}  {overall['allowed']:>7}  "
          f"{overall['challenged']:>17}  {overall['errors']:>6}")
    if overall["sent"] != count or overall["errors"] or overall["allowed"] or overall["challenged"] != count:
        print("FAIL: at least one bot was allowed or a visit did not complete cleanly.", file=sys.stderr)
        return 1
    print("PASS: every synthetic bot required verification.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=positive_count, default=30,
                        help="number of distinct bot visits (default: 30)")
    parser.add_argument("--seed", type=int, help="reproducible random generation")
    parser.add_argument("--base-url", type=base_url,
                        help="HTTP(S) origin of a running server; omitted means isolated TestClient")
    args = parser.parse_args()
    return run(args.count, args.seed, args.base_url)


if __name__ == "__main__":
    raise SystemExit(main())
