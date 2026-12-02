"""Submit one contacts form through the browser collector and visit pipeline."""

import argparse
import os
import sys
from datetime import datetime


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
    try:
        from playwright.sync_api import Error
    except ImportError:
        sys.exit("Install Playwright with python -m pip install playwright and install Google Chrome.")
    try:
        browser_visit(base_url)
    except Error as exc:
        sys.exit(f"Could not complete the browser test: {exc}")
