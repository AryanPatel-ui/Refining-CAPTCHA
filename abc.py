"""Submit one contacts form through the browser collector and visit pipeline."""

import argparse
import csv
import json
import random
import os
import sys
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch


def browser_visit(base_url):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        try:
            page = browser.new_page()
            page.set_default_timeout(10000)
            started = datetime.now().astimezone().isoformat(timespec="seconds")
            page.goto(f"{base_url}/contacts", timeout=90000)
            with page.expect_response(f"{base_url}/session/submit") as submitted:
                page.get_by_role("button", name="Score this visit").click()
            response = submitted.value
            if not response.ok:
                sys.exit(f"Submission returned HTTP {response.status}.")
            result = response.json()
            print(f"Automated visit started around {started}")
            print(f"Decision: {result['decision']}")
            print(f"Bot score: {result['bot_score']}")
            if result["bot_score"] is None:
                sys.exit("The server returned a decision without a model score.")
        finally:
            browser.close()


def local_cases(count):
    from fastapi.testclient import TestClient

    import database
    import logger
    import main

    fields = tuple(main.BrowserMeasurements.model_fields)
    dataset = Path(__file__).resolve().parent / "dataset" / "captcha_dataset.csv"
    with dataset.open(newline="") as stream:
        cases = dict.fromkeys(
            tuple(json.loads(row[name]) if row[name] else None for name in fields)
            for row in csv.DictReader(stream) if row["label"] == "1"
        )
    if not 1 <= count <= len(cases):
        sys.exit(f"Choose a count between 1 and {len(cases)} distinct bot profiles.")
    samples = random.sample(list(cases), count)
    flagged = 0
    print(f"Running {count} synthetic sessions in the local test app.", flush=True)
    with (
        TemporaryDirectory() as temp,
        patch.object(database, "DB_PATH", Path(temp) / "sessions.sqlite3"),
        patch.object(logger, "LOG_DIR", Path(temp) / "logs"),
        patch.object(logger, "CONSOLE_ENABLED", False),
        TestClient(main.app) as client,
    ):
        for number, values in enumerate(samples, 1):
            client.cookies.clear()
            visit = client.post("/session/start")
            visit.raise_for_status()
            response = client.post("/session/submit", json={
                "visit_id": visit.json()["visit_id"],
                "measurements": dict(zip(fields, values)),
            })
            response.raise_for_status()
            result = response.json()
            if result["bot_score"] is None:
                sys.exit(f"Session {number} received no model score.")
            flagged += result["decision"] == "verify"
            print(f"{number}/{count}  {result['bot_score']:.3f}  {result['decision']}", flush=True)
    print(f"Flagged: {flagged}  Allowed: {count - flagged}")


def probe_model_bypass():
    """Submit forged browser summaries through the real local scoring pipeline."""
    from fastapi.testclient import TestClient

    import database
    import logger
    import main

    profiles = (
        ("no interaction", 5, {
            "mouse_movement_count": 0, "avg_mouse_speed": None,
            "mouse_direction_changes": 0, "click_count": 1,
            "avg_click_interval": None, "avg_key_interval_ms": None,
            "scroll_count": 0,
        }),
        ("forged humanlike", 40, {
            "mouse_movement_count": 48, "avg_mouse_speed": 310.0,
            "mouse_direction_changes": 14, "click_count": 3,
            "avg_click_interval": 1150.0, "avg_key_interval_ms": 180.0,
            "scroll_count": 4,
        }),
        ("implausibly fast", 5, {
            "mouse_movement_count": 100, "avg_mouse_speed": 5000.0,
            "mouse_direction_changes": 20, "click_count": 3,
            "avg_click_interval": 1.0, "avg_key_interval_ms": 1.0,
            "scroll_count": 10,
        }),
    )
    print("Isolated local model-bypass probe; no browser events are generated.", flush=True)
    with (
        TemporaryDirectory() as temp,
        patch.object(database, "DB_PATH", Path(temp) / "sessions.sqlite3"),
        patch.object(logger, "LOG_DIR", Path(temp) / "logs"),
        patch.object(logger, "CONSOLE_ENABLED", False),
        TestClient(main.app) as client,
    ):
        if main.app.state.turnstile:
            sys.exit("Production Turnstile is configured; this probe tests only the local model gate.")
        for name, duration, measurements in profiles:
            client.cookies.clear()
            started = client.post("/session/start")
            started.raise_for_status()
            visit_id = started.json()["visit_id"]
            # Set a reproducible server-observed duration without waiting 40 seconds.
            with database.transaction() as conn:
                conn.execute("UPDATE visits SET started=? WHERE id=?", (time() - duration, visit_id))
            response = client.post("/session/submit", json={
                "visit_id": visit_id, "measurements": measurements,
            })
            response.raise_for_status()
            result = response.json()
            print(f"{name}: duration={result['measurements']['session_duration_s']:.1f}s "
                  f"score={result['bot_score']:.3f} decision={result['decision']} "
                  f"status={result['status']} receipt={'yes' if result['receipt'] else 'no'}",
                  flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--count", type=int, help="Run N distinct synthetic sessions in an isolated local app")
    mode.add_argument("--probe-bypass", action="store_true",
                      help="Test forged interaction summaries against the real model in an isolated local app")
    mode.add_argument("--browser", action="store_true", help="Submit one contacts form")
    parser.add_argument("--base-url", default=os.getenv("APP_URL") or "http://127.0.0.1:8000")
    args = parser.parse_args()
    if args.count is not None:
        local_cases(args.count)
        sys.exit(0)
    if args.probe_bypass:
        probe_model_bypass()
        sys.exit(0)
    base_url = args.base_url.rstrip("/")
    print(f"Scoring server: {base_url}", flush=True)
    try:
        from playwright.sync_api import Error
    except ImportError:
        sys.exit("Install Playwright with python -m pip install playwright and install Google Chrome.")
    try:
        browser_visit(base_url)
    except Error as exc:
        sys.exit(f"Could not complete the browser test: {exc}")
