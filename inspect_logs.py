"""Inspect structured Passive CAPTCHA logs, feature distributions, and bot-swarm spikes."""
from __future__ import annotations

import argparse
import json
import os
from http.client import HTTPSConnection, HTTPException
from urllib.parse import urlencode, urlsplit
import sqlite3
import statistics
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path
from time import time
from typing import Any

from logger import LOG_DIR, SPIKE_REQUEST_THRESHOLD, SPIKE_WINDOW_SECONDS
from database import DB_PATH, VISIT_TTL

FEATURES = (
    "session_duration_s",
    "mouse_movement_count",
    "avg_mouse_speed",
    "mouse_direction_changes",
    "click_count",
    "avg_click_interval",
    "avg_key_interval_ms",
    "scroll_count",
    "request_frequency",
)


def load_events(log_file: Path, since_minutes: float | None = None) -> list[dict[str, Any]]:
    if not log_file.exists():
        return []
    cutoff = (time() - since_minutes * 60.0) if since_minutes is not None else None
    events: list[dict[str, Any]] = []
    with log_file.open("r", encoding="utf-8") as stream:
        for line in stream:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = record.get("ts")
            if cutoff is not None and isinstance(ts, (int, float)) and ts < cutoff:
                continue
            events.append(record)
    return events


def _summarize_numbers(values: list[float]) -> dict[str, float | int] | None:
    if not values:
        return None
    return {
        "count": len(values),
        "min": round(min(values), 4),
        "median": round(statistics.median(values), 4),
        "mean": round(statistics.mean(values), 4),
        "max": round(max(values), 4),
    }


def _evaluate_window(window_events: list[dict[str, Any]], window_seconds: int, spike_threshold: int) -> dict[str, Any]:
    http_events = [e for e in window_events if e.get("event") in ("http.request", "http.error")]
    scored_events = [e for e in window_events if e.get("event") in ("session.scored", "predict.scored")]
    verify_passed = sum(1 for e in window_events if e.get("event") == "session.verify_passed")
    verify_failed = sum(1 for e in window_events if e.get("event") in ("session.verify_failed", "session.verify_rejected"))
    rejected_4xx = sum(1 for e in http_events if 400 <= int(e.get("status_code") or 0) < 500)

    verify_required = sum(1 for e in scored_events if e.get("decision") == "verify")
    allowed = sum(1 for e in scored_events if e.get("decision") == "allow")
    scored_attempts = verify_required + allowed
    total_requests = len(http_events)

    if scored_attempts == 0:
        status = "no_scored_submissions"
        blocked_pct = None
    elif allowed == 0 and verify_required > 0:
        status = "blocked_by_verification"
        blocked_pct = 100.0
    elif verify_required > 0:
        status = "partially_gated"
        blocked_pct = round(100.0 * verify_required / scored_attempts, 2)
    else:
        status = "not_blocked"
        blocked_pct = 0.0

    timestamps = [e["ts"] for e in window_events if isinstance(e.get("ts"), (int, float))]
    return {
        "window_start_ts": min(timestamps) if timestamps else None,
        "window_end_ts": max(timestamps) if timestamps else None,
        "window_seconds": window_seconds,
        "spike_threshold": spike_threshold,
        "spike_detected": total_requests >= spike_threshold,
        "total_requests": total_requests,
        "requests_per_second": round(total_requests / window_seconds, 3),
        "scored_attempts": scored_attempts,
        "verify_required": verify_required,
        "allowed": allowed,
        "verify_passed": verify_passed,
        "verify_failed": verify_failed,
        "rejected_4xx": rejected_4xx,
        "blocked_by_verification_pct": blocked_pct,
        "spike_status": status,
    }


def analyze_events(
    events: list[dict[str, Any]],
    window_seconds: int = SPIKE_WINDOW_SECONDS,
    spike_threshold: int = SPIKE_REQUEST_THRESHOLD,
) -> dict[str, Any]:
    event_counts = Counter(e.get("event", "unknown") for e in events)
    http_events = [e for e in events if e.get("event") in ("http.request", "http.error")]
    status_counts = Counter(str(e.get("status_code")) for e in http_events if e.get("status_code") is not None)
    latencies = [float(e["duration_ms"]) for e in http_events if isinstance(e.get("duration_ms"), (int, float))]

    scored_events = [e for e in events if e.get("event") in ("session.scored", "predict.scored")]
    allow_scores = [float(e["bot_score"]) for e in scored_events if e.get("decision") == "allow" and e.get("bot_score") is not None]
    verify_scores = [float(e["bot_score"]) for e in scored_events if e.get("decision") == "verify" and e.get("bot_score") is not None]
    outage_count = sum(1 for e in scored_events if e.get("model_available") is False)

    challenged_visits = {
        e["visit_id"]
        for e in events
        if e.get("event") == "session.challenge_issued" and e.get("visit_id")
    }
    passed_visits = {
        e["visit_id"]
        for e in events
        if e.get("event") == "session.verify_passed" and e.get("visit_id")
    }
    failed_verify_attempts = sum(1 for e in events if e.get("event") == "session.verify_failed")

    feature_summary: dict[str, dict[str, Any]] = {"allow": {}, "verify": {}}
    for decision in ("allow", "verify"):
        subset = [e.get("measurements") or {} for e in scored_events if e.get("decision") == decision]
        for feature in FEATURES:
            vals = [float(m[feature]) for m in subset if isinstance(m.get(feature), (int, float))]
            summary = _summarize_numbers(vals)
            if summary is not None:
                feature_summary[decision][feature] = summary

    # Sliding window scan over HTTP & scoring events to detect peak traffic and spikes.
    timeline = sorted(
        [
            e
            for e in events
            if isinstance(e.get("ts"), (int, float))
            and e.get("event") in (
                "http.request",
                "http.error",
                "session.scored",
                "predict.scored",
                "session.verify_passed",
                "session.verify_failed",
                "session.verify_rejected",
            )
        ],
        key=lambda e: e["ts"],
    )

    peak_window = None
    spike_windows: list[dict[str, Any]] = []
    if timeline:
        left = 0
        best_requests = -1
        for right in range(len(timeline)):
            if right + 1 < len(timeline) and timeline[right + 1]["ts"] == timeline[right]["ts"]:
                continue
            while timeline[right]["ts"] - timeline[left]["ts"] > window_seconds:
                left += 1
            window_slice = timeline[left : right + 1]
            http_count = sum(1 for e in window_slice if e.get("event") in ("http.request", "http.error"))
            if http_count > best_requests:
                best_requests = http_count
                peak_window = _evaluate_window(window_slice, window_seconds, spike_threshold)

        # Also group into fixed buckets of window_seconds to list distinct spike periods.
        buckets: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for event in timeline:
            bucket = int(event["ts"] // window_seconds)
            buckets[bucket].append(event)
        for bucket in sorted(buckets):
            summary = _evaluate_window(buckets[bucket], window_seconds, spike_threshold)
            if summary["spike_detected"]:
                spike_windows.append(summary)

    spike_alerts_logged = event_counts.get("spike.detected", 0)
    overall_scored = len(scored_events)
    overall_verify = sum(1 for e in scored_events if e.get("decision") == "verify")
    overall_allow = sum(1 for e in scored_events if e.get("decision") == "allow")

    return {
        "total_events": len(events),
        "event_counts": dict(sorted(event_counts.items())),
        "http": {
            "total_requests": len(http_events),
            "status_counts": dict(sorted(status_counts.items())),
            "latency_ms": _summarize_numbers(latencies),
        },
        "scoring": {
            "total_scored": overall_scored,
            "allowed": overall_allow,
            "verify_required": overall_verify,
            "model_outages": outage_count,
            "allow_score_stats": _summarize_numbers(allow_scores),
            "verify_score_stats": _summarize_numbers(verify_scores),
        },
        "verification": {
            "challenged_visits": len(challenged_visits),
            "verified_visits": len(challenged_visits & passed_visits),
            "unverified_visits": len(challenged_visits - passed_visits),
            "failed_attempts": failed_verify_attempts,
        },
        "features_by_decision": feature_summary,
        "spike_analysis": {
            "window_seconds": window_seconds,
            "spike_threshold": spike_threshold,
            "spike_alerts_logged": spike_alerts_logged,
            "spike_bucket_count": len(spike_windows),
            "peak_window": peak_window,
            "spike_buckets": spike_windows,
        },
    }


def format_report(report: dict[str, Any], log_file: Path) -> str:
    lines = [
        f"Log file: {log_file}",
        f"Total logged events: {report['total_events']}",
        "",
        "=== HTTP Requests ===",
        f"Total requests: {report['http']['total_requests']} | Status codes: {report['http']['status_counts'] or '{}'}",
    ]
    if report["http"]["latency_ms"]:
        lat = report["http"]["latency_ms"]
        lines.append(
            f"Latency (ms): min={lat['min']} median={lat['median']} mean={lat['mean']} max={lat['max']}"
        )

    lines.extend(["", "=== Pipeline Steps (Event Counts) ==="])
    for event_name, count in report["event_counts"].items():
        lines.append(f"  {event_name:<34} {count}")

    scoring = report["scoring"]
    verif = report["verification"]
    lines.extend([
        "",
        "=== Scoring & Verification Summary ===",
        f"Scored sessions: {scoring['total_scored']} | Allowed: {scoring['allowed']} | Verify required: {scoring['verify_required']} | Outages: {scoring['model_outages']}",
        f"Challenged visits: {verif['challenged_visits']} | Passed verification: {verif['verified_visits']} | Unverified/abandoned: {verif['unverified_visits']} | Failed attempts: {verif['failed_attempts']}",
    ])

    lines.extend(["", "=== Feature Averages by Decision (Improvise / Tune Threshold) ==="])
    for decision in ("allow", "verify"):
        feats = report["features_by_decision"][decision]
        if not feats:
            lines.append(f"  [{decision}] no samples")
            continue
        summary_parts = [f"{name}={stats['mean']} (med={stats['median']})" for name, stats in feats.items()]
        lines.append(f"  [{decision}] " + ", ".join(summary_parts))

    spike = report["spike_analysis"]
    peak = spike["peak_window"]
    lines.extend([
        "",
        "=== Bot Swarm / Spike Check ===",
        f"Rule: >= {spike['spike_threshold']} requests in {spike['window_seconds']}s | Logged spike.detected alerts: {spike['spike_alerts_logged']}",
    ])
    if peak is None:
        lines.append("No HTTP/scoring traffic recorded yet.")
    else:
        lines.extend([
            f"Peak window: {peak['total_requests']} requests ({peak['requests_per_second']} req/s) | Spike detected: {peak['spike_detected']}",
            f"During peak: scored={peak['scored_attempts']}, verify_required={peak['verify_required']}, allowed={peak['allowed']}, rejected_4xx={peak['rejected_4xx']}, verify_passed={peak['verify_passed']}, verify_failed={peak['verify_failed']}",
            f"Blocked/gated by verification: {peak['blocked_by_verification_pct']}% | Verdict: {peak['spike_status']}",
        ])
    return "\n".join(lines)


def latest_visit(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    now = time()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        row = conn.execute(
            "SELECT started, action, result, challenge_expires FROM visits "
            "WHERE started > ? ORDER BY started DESC, rowid DESC LIMIT 1",
            (now - VISIT_TTL,),
        ).fetchone()
    if row is None:
        return None
    started, action, raw_result, expires = row
    result = json.loads(raw_result) if raw_result else {}
    if not result:
        verification = "no decision yet"
    elif result["decision"] == "allow":
        verification = "not required"
    elif result["status"] == "accepted":
        verification = "passed"
    elif now >= expires:
        verification = "challenge expired"
    else:
        verification = "pending"
    return {
        "started": datetime.fromtimestamp(started).astimezone().isoformat(timespec="seconds"),
        "action": action,
        "decision": result.get("decision"),
        "bot_score": result.get("bot_score"),
        "verification": verification,
    }


def recent_visits(log_file: Path, limit: int, since_minutes: float | None) -> list[dict]:
    starts = {}
    scores = {}
    # Newer files can contain scores for visits started before rotation.
    for index in range(6):
        path = log_file if index == 0 else log_file.with_name(f"{log_file.name}.{index}")
        for event in reversed(load_events(path, since_minutes)):
            if event.get("event") == "predict.scored" and event.get("request_id"):
                key = ("prediction", event["request_id"])
                starts.setdefault(key, event)
                scores.setdefault(key, event)
                continue
            visit_id = event.get("visit_id")
            if not visit_id:
                continue
            if event.get("event") == "session.scored":
                scores.setdefault(visit_id, event)
            elif event.get("event") == "session.started":
                starts.setdefault(visit_id, event)
        if len(starts) >= limit:
            break
    rows = []
    for visit_id, start in sorted(starts.items(), key=lambda item: item[1]["ts"], reverse=True)[:limit]:
        result = scores.get(visit_id, {})
        score = result.get("bot_score")
        decision = result.get("decision")
        verdict = "no model score"
        if score is not None and decision in ("allow", "verify"):
            verdict = "likely human" if decision == "allow" else "suspected bot"
        rows.append(dict(started=datetime.fromtimestamp(start["ts"]).astimezone().isoformat(timespec="seconds"),
                         action="api-score" if start["event"] == "predict.scored" else start.get("action"),
                         bot_score=score, decision=decision, verdict=verdict))
    return rows


def hosted_report(base_url, params):
    target = urlsplit(base_url)
    if target.scheme != "https" or not target.hostname or target.username or target.password or target.path.strip("/") or target.query or target.fragment:
        raise SystemExit("Use the HTTPS service URL without a page path.")
    token = os.getenv("CAPTCHA_REPORT_TOKEN")
    if not token:
        raise SystemExit("Set CAPTCHA_REPORT_TOKEN to your service's report token.")
    conn = HTTPSConnection(target.hostname, target.port, timeout=90)
    try:
        conn.request("GET", "/admin/report?" + urlencode(params),
                     headers={"Authorization": f"Bearer {token}"})
        response = conn.getresponse()
        if response.status != 200:
            raise SystemExit(f"Hosted report returned HTTP {response.status}. Check the deployment and report token.")
        return json.load(response)
    except (OSError, HTTPException, ValueError) as exc:
        raise SystemExit(f"Could not read hosted report: {exc}") from None
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect Passive CAPTCHA logs and check bot-swarm spike gating.")
    parser.add_argument("--log-file", type=Path, default=LOG_DIR / "events.jsonl", help="Path to events.jsonl")
    parser.add_argument("--since-minutes", type=float, default=None, help="Only inspect events from the last N minutes")
    parser.add_argument("--window-seconds", type=int, default=SPIKE_WINDOW_SECONDS, help="Spike window duration in seconds")
    parser.add_argument("--spike-threshold", type=int, default=SPIKE_REQUEST_THRESHOLD, help="Requests per window to treat as a spike")
    parser.add_argument("--json", action="store_true", help="Output analysis as JSON")
    visits = parser.add_mutually_exclusive_group()
    visits.add_argument("--latest-visit", action="store_true", help="Show the newest unexpired visit in the local database")
    visits.add_argument("--last-visits", type=int, metavar="N", help="Show the last N visits and standalone API scores in retained event logs")
    parser.add_argument("--base-url", default=os.getenv("APP_URL"), help="Hosted HTTPS service URL (default: APP_URL)")
    args = parser.parse_args()
    params = {}
    if args.since_minutes is not None:
        params["since_minutes"] = args.since_minutes

    if args.last_visits is not None:
        if args.last_visits < 1:
            parser.error("--last-visits requires a positive count")
        if args.base_url:
            rows = hosted_report(args.base_url, dict(params, mode="recent", limit=args.last_visits))
        else:
            rows = recent_visits(args.log_file, args.last_visits, args.since_minutes)
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            print(f"{len(rows)} visits and standalone API scores, newest first")
            print(f"{'STARTED':25}  {'ACTION':10}  {'SCORE':6}  {'DECISION':8}  MODEL VERDICT")
            for row in rows:
                score = row["bot_score"]
                print(f"{row['started']:25}  {row['action'] or '-':10}  {str(score) if score is not None else '-':6}  "
                      f"{row['decision'] or '-':8}  {row['verdict']}")
        return

    if args.latest_visit:
        visit = hosted_report(args.base_url, {"mode": "latest"}) if args.base_url else latest_visit(DB_PATH)
        if args.json:
            print(json.dumps(visit, indent=2))
        elif visit is None:
            print("No visit started in the last 30 minutes.")
        else:
            for field, value in visit.items():
                print(f"{field}: {value if value is not None else 'unavailable'}")
        return

    if args.base_url:
        report = hosted_report(args.base_url, dict(params, mode="summary", window_seconds=args.window_seconds,
                                                  spike_threshold=args.spike_threshold))
    else:
        events = load_events(args.log_file, since_minutes=args.since_minutes)
        report = analyze_events(events, window_seconds=args.window_seconds, spike_threshold=args.spike_threshold)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_report(report, args.base_url or args.log_file))


if __name__ == "__main__":
    main()
