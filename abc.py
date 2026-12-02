
import argparse
import csv
import json
import os
import random
import sys
from datetime import datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen


BATCH_SIZE = 90

def score_bot_examples(base_url):
    dataset = Path(__file__).resolve().parent / "dataset" / "captcha_dataset.csv"
    with dataset.open(newline="") as stream:
        candidates = [(i, row) for i, row in enumerate(csv.DictReader(stream)) if row["label"] == "1"]
    if len(candidates) < BATCH_SIZE:
        sys.exit(f"Need {BATCH_SIZE} labeled bot rows, found {len(candidates)}.")
    rows = random.sample(candidates, BATCH_SIZE)

    print("Dataset row index | Bot score | Decision")
    flagged = 0
    for index, row in rows:
        measurements = {
            name: json.loads(value) if value else None
            for name, value in row.items() if name != "label"
        }
        request = Request(f"{base_url}/v1/predict",
                          data=json.dumps(measurements).encode(),
                          headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=90) as response:
                prediction = json.load(response)
        except (URLError, TimeoutError) as exc:
            sys.exit(f"Scoring row {index} failed: {exc}. Check the FastAPI server at {base_url}.")
        decision = prediction["decision"]
        flagged += decision == "verify"
        print(f"{index:17} | {prediction['bot_score']:9.3f} | {decision}")
    print(f"Flagged {flagged} of {len(rows)} labeled bots.")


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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", action="store_true", help="Submit one contacts form")
    parser.add_argument("--base-url", default=os.getenv("APP_URL") or "http://127.0.0.1:8000")
    args = parser.parse_args()
    base_url = args.base_url.rstrip("/")
    print(f"Scoring server: {base_url}", flush=True)
    if args.browser:
        from playwright.sync_api import Error

        try:
            browser_visit(base_url)
        except Error as exc:
            sys.exit(f"Could not complete the local browser test: {exc}")
    else:
        score_bot_examples(base_url)
