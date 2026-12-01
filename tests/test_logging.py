"""Tests for structured step logging, privacy redaction, and bot-swarm spike analysis."""
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

import database
import inspect_logs
import logger as app_logger
import main


class LoggingAndSpikeTests(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(TemporaryDirectory())
        self.log_dir = Path(self.folder) / "logs"
        self.enterContext(patch.object(database, "DB_PATH", Path(self.folder) / "visits.db"))
        self.enterContext(patch.object(app_logger, "LOG_DIR", self.log_dir))
        self.enterContext(patch.object(app_logger, "CONSOLE_ENABLED", False))
        self.bot_measurements = {
            "mouse_movement_count": 0,
            "avg_mouse_speed": None,
            "mouse_direction_changes": 0,
            "click_count": 1,
            "avg_click_interval": None,
            "avg_key_interval_ms": None,
            "scroll_count": 0,
        }
        self.human_measurements = {
            "mouse_movement_count": 48,
            "avg_mouse_speed": 310.0,
            "mouse_direction_changes": 14,
            "click_count": 3,
            "avg_click_interval": 1150.0,
            "avg_key_interval_ms": 180.0,
            "scroll_count": 4,
        }

    def query(self, sql, *args):
        with database.transaction() as conn:
            return conn.execute(sql, args).fetchall()

    def test_all_steps_logged_and_secrets_redacted(self):
        deletion_code = "f" * 64
        with ExitStack() as stack:
            client = stack.enter_context(TestClient(main.app))
            model = main.app.state.model["pipeline"]

            # 1. Human allowed path + service lookup + evaluation opt-in + withdrawal
            visit_allow = client.post("/session/start").json()["visit_id"]
            self.assertEqual(
                client.post("/session/service", json={"visit_id": visit_allow, "service": "appointment"}).status_code,
                200,
            )
            with patch.object(model, "predict_proba", return_value=np.array([[0.9, 0.1]])):
                res = client.post(
                    "/session/submit",
                    json={
                        "visit_id": visit_allow,
                        "measurements": self.human_measurements,
                        "service": "appointment",
                        "evaluation_opt_in": True,
                        "deletion_code": deletion_code,
                    },
                )
                self.assertEqual(res.status_code, 200)
                self.assertEqual(res.json()["decision"], "allow")

            self.assertEqual(client.post("/evaluation/withdraw", json={"deletion_code": deletion_code}).status_code, 204)

            # 2. Flagged path + failed verify + passed verify
            visit_verify = client.post("/session/start?action=booking").json()["visit_id"]
            with patch.object(model, "predict_proba", return_value=np.array([[0.15, 0.85]])):
                pending = client.post(
                    "/session/book",
                    json={"visit_id": visit_verify, "slot": "morning", "measurements": self.bot_measurements},
                ).json()
            self.assertEqual(pending["decision"], "verify")
            challenge_id = pending["challenge"]["id"]
            wrong_answer = "99999"
            self.assertEqual(
                client.post(
                    "/session/verify",
                    json={"visit_id": visit_verify, "challenge_id": challenge_id, "answer": wrong_answer},
                ).status_code,
                422,
            )
            right_answer = self.query("SELECT answer FROM visits WHERE id=?", visit_verify)[0][0]
            self.assertEqual(
                client.post(
                    "/session/verify",
                    json={"visit_id": visit_verify, "challenge_id": challenge_id, "answer": right_answer},
                ).status_code,
                200,
            )

            # 3. Standalone /v1/predict + /v1/model + purge
            self.assertEqual(client.get("/v1/model").status_code, 200)
            self.assertEqual(
                client.post(
                    "/v1/predict",
                    json={**self.bot_measurements, "session_duration_s": 5.0, "request_frequency": 0.2},
                ).status_code,
                200,
            )
            self.query("UPDATE visits SET started=0 WHERE id=?", visit_allow)
            database.purge()

        events_path = self.log_dir / "events.jsonl"
        app_log_path = self.log_dir / "app.log"
        self.assertTrue(events_path.exists())
        self.assertTrue(app_log_path.exists())

        events = inspect_logs.load_events(events_path)
        event_names = {e["event"] for e in events}
        expected_events = {
            "app.startup",
            "model.loaded",
            "db.initialized",
            "cleanup.started",
            "http.request",
            "session.started",
            "session.service_lookup",
            "session.scored",
            "session.accepted",
            "session.evaluation_recorded",
            "evaluation.withdrawn",
            "session.challenge_issued",
            "session.verify_failed",
            "session.verify_passed",
            "model.info",
            "predict.scored",
            "db.purge",
            "app.shutdown",
        }
        self.assertTrue(expected_events.issubset(event_names), f"Missing: {expected_events - event_names}")

        # visit_id should be preserved for cross-step correlation, while secrets stay redacted.
        scored_visit_ids = {e.get("visit_id") for e in events if e.get("event") == "session.scored"}
        self.assertIn(visit_allow, scored_visit_ids)
        self.assertIn(visit_verify, scored_visit_ids)

        # Privacy check: deletion code, evaluation digest, cookies, and raw answers must not be logged.
        raw_jsonl = events_path.read_text(encoding="utf-8")
        raw_app_log = app_log_path.read_text(encoding="utf-8")
        eval_digest = main.digest(deletion_code)
        for blob in (raw_jsonl, raw_app_log):
            self.assertNotIn(deletion_code, blob)
            self.assertNotIn(eval_digest, blob)
            self.assertNotIn(wrong_answer, blob)
            self.assertNotIn("visit_" + visit_allow + "=", blob)

    def test_bot_swarm_spike_detected_and_reported_as_gated(self):
        with ExitStack() as stack:
            client = stack.enter_context(TestClient(main.app))
            # Configure lower spike threshold for the test burst after lifespan reset.
            app_logger.spike_monitor.reset(window_seconds=60, threshold=12)

            # Simulate a 10-bot swarm rapidly hitting /session/start and /session/submit (20 requests total).
            # Using the real trained model (no mocking) with instant bot-like 0-mouse submissions!
            for _ in range(10):
                visit_id = client.post("/session/start").json()["visit_id"]
                resp = client.post(
                    "/session/submit",
                    json={"visit_id": visit_id, "measurements": self.bot_measurements},
                )
                self.assertEqual(resp.status_code, 200)
                body = resp.json()
                self.assertEqual(body["decision"], "verify")
                self.assertEqual(body["status"], "pending")

        events = inspect_logs.load_events(self.log_dir / "events.jsonl")
        spike_alerts = [e for e in events if e.get("event") == "spike.detected"]
        self.assertTrue(spike_alerts, "Expected spike.detected alert during bot swarm burst")
        self.assertEqual(spike_alerts[-1]["spike_status"], "blocked_by_verification")
        self.assertEqual(spike_alerts[-1]["allowed"], 0)
        self.assertGreaterEqual(spike_alerts[-1]["verify_required"], 1)

        report = inspect_logs.analyze_events(events, window_seconds=60, spike_threshold=12)
        peak = report["spike_analysis"]["peak_window"]
        self.assertIsNotNone(peak)
        self.assertTrue(peak["spike_detected"])
        self.assertEqual(peak["scored_attempts"], 10)
        self.assertEqual(peak["verify_required"], 10)
        self.assertEqual(peak["allowed"], 0)
        self.assertEqual(peak["blocked_by_verification_pct"], 100.0)
        self.assertEqual(peak["spike_status"], "blocked_by_verification")

        formatted = inspect_logs.format_report(report, self.log_dir / "events.jsonl")
        self.assertIn("blocked_by_verification", formatted)
        self.assertIn("100.0%", formatted)

    def test_analyze_events_flags_partial_bypass_when_spike_allowed(self):
        fake_events = []
        base_ts = 1_700_000_000.0
        for i in range(10):
            fake_events.append({"ts": base_ts + i * 0.1, "event": "http.request", "status_code": 200, "duration_ms": 5.0})
            fake_events.append({
                "ts": base_ts + i * 0.1,
                "event": "session.scored",
                "decision": "allow" if i < 3 else "verify",
                "bot_score": 0.2 if i < 3 else 0.9,
                "measurements": self.bot_measurements,
            })
        report = inspect_logs.analyze_events(fake_events, window_seconds=60, spike_threshold=10)
        peak = report["spike_analysis"]["peak_window"]
        self.assertTrue(peak["spike_detected"])
        self.assertEqual(peak["spike_status"], "partially_gated")
        self.assertEqual(peak["allowed"], 3)
        self.assertEqual(peak["verify_required"], 7)
        self.assertEqual(peak["blocked_by_verification_pct"], 70.0)


if __name__ == "__main__":
    unittest.main()
