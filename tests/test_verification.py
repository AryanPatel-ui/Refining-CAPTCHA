"""Regression checks for receipt issuance and visit-bound verification."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

import main
import database
import logger as app_logger
import security


class VerificationTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(database, "DB_PATH", Path(folder) / "visits.db"))
        self.enterContext(patch.object(app_logger, "LOG_DIR", Path(folder) / "logs"))
        self.enterContext(patch.object(app_logger, "CONSOLE_ENABLED", False))
        self.server = self.enterContext(ExitStack())
        self.client = self.server.enter_context(TestClient(main.app))
        self.measurements = dict(mouse_movement_count=0, avg_mouse_speed=None,
                                 mouse_direction_changes=0, click_count=1,
                                 avg_click_interval=None, avg_key_interval_ms=None, scroll_count=0)

    def query(self, sql, *args):
        with database.transaction() as conn:
            return conn.execute(sql, args).fetchall()

    def submit(self, score, visit_id=None, **options):
        if visit_id is None:
            visit_id = self.client.post("/session/start").json()["visit_id"]
        model = main.app.state.model["pipeline"]
        with patch.object(model, "predict_proba", return_value=np.array([[1-score, score]])):
            response = self.client.post("/session/submit", json={
                "visit_id": visit_id, "measurements": self.measurements, **options})
        response.raise_for_status()
        return visit_id, response.json()

    def test_immediate_acceptance(self):
        visit, result = self.submit(0.599)
        self.assertEqual(result["status"], "accepted")
        self.assertTrue(result["receipt"])
        self.assertEqual(self.submit(0.9, visit)[1], result)

    def test_production_verification_is_required_even_for_low_scores(self):
        config = {"site_key": "site", "secret": "private", "hostname": "example.com"}
        visit = self.client.post("/session/start").json()["visit_id"]
        body = {"visit_id": visit, "measurements": self.measurements}
        with patch.object(main.app.state, "turnstile", config), patch.object(
                security, "verify_turnstile", side_effect=lambda token, action, cfg: token == "valid") as verified:
            self.assertEqual(self.client.post("/session/submit", json=body).status_code, 403)
            model = main.app.state.model["pipeline"]
            with patch.object(model, "predict_proba", return_value=np.array([[0.1, 0.9]])):
                accepted = self.client.post("/session/submit", json={
                    **body, "turnstile_token": "valid"})
            self.assertEqual(accepted.status_code, 200)
            self.assertEqual(accepted.json()["status"], "accepted")
            self.assertIsNone(accepted.json()["bot_score"])
            self.assertIsNone(accepted.json()["challenge"])
            self.assertEqual(verified.call_count, 2)
            verified.assert_any_call("valid", "enquiry", config)
            second = self.client.post("/session/start").json()["visit_id"]
            self.assertEqual(self.client.post("/session/submit", json={
                "visit_id": second, "measurements": self.measurements,
                "turnstile_token": "valid"}).status_code, 403)
            self.assertEqual(self.client.post("/session/verify", json={
                "visit_id": visit, "challenge_id": visit, "answer": "2"}).status_code, 404)

    def test_wrong_answers_are_limited_per_visit(self):
        visit, pending = self.submit(0.9)
        body = {"visit_id": visit, "challenge_id": pending["challenge"]["id"], "answer": "wrong"}
        for _ in range(5):
            self.assertEqual(self.client.post("/session/verify", json=body).status_code, 422)
        self.assertEqual(self.client.post("/session/verify", json=body).status_code, 429)

    def test_pending_and_single_receipt(self):
        visit, result = self.submit(0.6)
        self.assertEqual(result["status"], "pending")
        self.assertIsNone(result["receipt"])
        self.assertEqual(self.submit(0.1, visit)[1], result)
        other, _ = self.submit(0.6)
        payload = dict(visit_id=visit, challenge_id=result["challenge"]["id"], answer="wrong")
        def verify(body):
            return self.client.post("/session/verify", json=body)
        self.assertEqual(verify(payload).status_code, 422)
        self.assertEqual(verify(dict(payload, visit_id=other)).status_code, 409)
        self.query("UPDATE visits SET challenge_expires=0 WHERE id=?", visit)
        self.assertEqual(verify(payload).status_code, 409)
        renewed = self.submit(0.6, visit)[1]
        self.assertEqual(renewed["measurements"], result["measurements"])
        self.assertNotEqual(renewed["challenge"]["id"], payload["challenge_id"])
        self.assertEqual(verify(payload).status_code, 409)
        payload.update(challenge_id=renewed["challenge"]["id"], answer=self.query("SELECT answer FROM visits WHERE id=?", visit)[0][0])
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(verify, [payload, payload]))
        accepted = responses[0].json()
        self.assertEqual(accepted, responses[1].json())
        self.assertTrue(accepted["receipt"])
        self.assertEqual((accepted["status"], accepted["decision"]), ("accepted", "verify"))
        self.client.cookies.clear()
        self.assertEqual(verify(payload).status_code, 403)

    def test_outage_and_expired_visit(self):
        visit = self.client.post("/session/start").json()["visit_id"]
        main.app.state.model = None
        result = self.client.post("/session/submit", json=dict(visit_id=visit, measurements=self.measurements)).json()
        self.assertIsNone(result["bot_score"])
        payload = dict(visit_id=visit, challenge_id=result["challenge"]["id"], answer=self.query("SELECT answer FROM visits WHERE id=?", visit)[0][0])
        self.assertEqual(self.client.post("/session/verify", json=payload).json()["status"], "accepted")
        self.query("UPDATE visits SET started=started-? WHERE id=?", main.VISIT_TTL, visit)
        self.assertEqual(self.client.post("/session/verify", json=payload).status_code, 410)

    def test_default_and_restart_with_consent(self):
        self.submit(0.1)
        self.assertEqual(self.query("SELECT * FROM evaluation_records"), [])
        code = "a" * 64
        visit, pending = self.submit(0.8, evaluation_opt_in=True, deletion_code=code)
        cookie = self.client.cookies.get("visit_" + visit)
        self.assertNotEqual(cookie, self.query("SELECT cookie_hash FROM visits WHERE id=?", visit)[0][0])
        self.server.close()
        with TestClient(main.app) as restarted:
            restarted.cookies.set("visit_"+visit, cookie, path="/session")
            answer = self.query("SELECT answer FROM visits WHERE id=?", visit)[0][0]
            body = dict(visit_id=visit, challenge_id=pending["challenge"]["id"], answer=answer)
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda _: restarted.post("/session/verify", json=body).json(), range(2)))
            self.assertTrue(results[0]["receipt"])
            self.assertEqual(results[0], results[1])
        rows = self.query("SELECT * FROM evaluation_records")
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["independent_label"])
        self.assertEqual(rows[0]["verification_outcome"], "passed")
        self.assertGreaterEqual(rows[0]["verification_seconds"], 0)
        self.assertTrue(rows[0]["model_version"])
        with TestClient(main.app) as visitor_without_cookie:
            self.assertEqual(visitor_without_cookie.post("/evaluation/withdraw", json={"deletion_code": code}).status_code, 204)
        self.assertEqual(self.query("SELECT * FROM evaluation_records"), [])
        self.assertIsNone(self.query("SELECT evaluation_id FROM visits WHERE id=?", visit)[0][0])

    def test_retention(self):
        visit, _ = self.submit(0.1, evaluation_opt_in=True, deletion_code="b"*64)
        self.query("UPDATE visits SET started=0 WHERE id=?", visit)
        database.purge()
        self.assertFalse(self.query("SELECT * FROM visits"))
        self.assertEqual(len(self.query("SELECT * FROM evaluation_records")), 1)
        self.query("UPDATE evaluation_records SET consented_at=0")
        database.purge()
        self.assertFalse(self.query("SELECT * FROM evaluation_records"))

    def test_passive_enquiry_request_counts(self):
        visit = self.client.post("/session/start").json()["visit_id"]
        started = self.query("SELECT started FROM visits WHERE id=?", visit)[0][0]
        body = dict(visit_id=visit, service="appointment")
        for _ in range(2):
            self.assertEqual(self.client.post("/session/service", json=body).status_code, 200)
        with patch("main.time", return_value=started + 20):
            _, result = self.submit(0.1, visit, service="appointment")
        self.assertEqual(result["measurements"]["request_frequency"], 0.15)
        self.assertEqual(result["service"], "appointment")
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(self.client.post("/session/service", json=body).status_code, 409)
        self.assertEqual(self.submit(0.8, visit)[1], result)
        short_visit = self.client.post("/session/start").json()["visit_id"]
        start = self.query("SELECT started FROM visits WHERE id=?", short_visit)[0][0]
        with patch("main.time", return_value=start + 2):
            _, direct = self.submit(0.1, short_visit)
        self.assertEqual(direct["measurements"]["request_frequency"], 0.5)
        self.assertEqual(direct["status"], "accepted")

    def test_actions_and_concurrent_bookings(self):
        enquiry, _ = self.submit(0.1)
        book = lambda body: self.client.post("/session/book", json=body)
        body = dict(visit_id=enquiry, slot="morning", measurements=self.measurements)
        self.assertEqual(book(body).status_code, 409)
        visit = self.client.post("/session/start?action=booking").json()["visit_id"]
        body["visit_id"] = visit
        self.assertEqual(self.client.post("/session/submit", json={
            "visit_id": visit, "measurements": self.measurements}).status_code, 409)
        model = main.app.state.model["pipeline"]
        with patch.object(model, "predict_proba", return_value=np.array([[0.4, 0.6]])):
            pending = book(body).json()
        self.assertEqual(pending["status"], "pending")
        self.assertFalse(self.query("SELECT * FROM bookings"))
        self.assertEqual(book(dict(body, slot="afternoon")).status_code, 409)
        payload = dict(visit_id=visit, challenge_id=pending["challenge"]["id"],
                       answer=self.query("SELECT answer FROM visits WHERE id=?", visit)[0][0])
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.client.post("/session/verify", json=payload).json(), range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(book(body).json(), results[0])
        rows = self.query("SELECT slot, confirmation FROM bookings")
        self.assertEqual([tuple(row) for row in rows], [("morning", results[0]["receipt"])])
        self.assertEqual(book(dict(body, slot="afternoon")).status_code, 409)

    def test_direct_booking_and_contract(self):
        visit = self.client.post("/session/start?action=booking").json()["visit_id"]
        model = main.app.state.model["pipeline"]
        with patch.object(model, "predict_proba", return_value=np.array([[0.9, 0.1]])):
            result = self.client.post("/session/book", json=dict(
                visit_id=visit, slot="afternoon", measurements=self.measurements)).json()
        self.assertEqual((result["status"], result["slot"]), ("accepted", "afternoon"))
        contract = self.client.get("/v1/model").json()
        self.assertEqual((contract["contract_version"], len(contract["features"])), ("1.0", 9))
        self.assertEqual(len(contract["model_version"]), 64)
        values = result["measurements"]
        for route in ("/predict", "/v1/predict"):
            with patch.dict("os.environ", CAPTCHA_PREDICT_TOKEN="test-score-key"):
                for headers in ({}, {"Authorization": "Bearer test-score-key"}):
                    self.assertEqual(self.client.post(route, json=values, headers=headers).status_code, 404)
        response = self.client.post("/session/book", json=dict(
            visit_id=visit, slot="afternoon", measurements=values))
        self.assertEqual(response.status_code, 422)

    def test_compatible_artifact_swap(self):
        import joblib
        from fastapi import FastAPI

        original = main.app.state.model
        replacement = Path(database.DB_PATH).parent / "replacement.joblib"
        joblib.dump({**original, "threshold": 0.0}, replacement, compress=1)
        with patch.object(main, "MODEL_PATH", replacement):
            isolated = FastAPI(lifespan=main.lifespan)
            isolated.add_api_route("/v1/model", main.model_info)
            isolated.add_api_route("/session/start", main.start_visit, methods=["POST"])
            isolated.add_api_route("/session/submit", main.submit_visit, methods=["POST"])
            with TestClient(isolated) as client:
                metadata = client.get("/v1/model").json()
                self.assertNotEqual(metadata["model_version"], main.app.state.model_version)
                self.assertEqual(metadata["threshold"], 0)
                visit = client.post("/session/start").json()["visit_id"]
                response = client.post("/session/submit", json=dict(visit_id=visit, measurements=self.measurements))
                self.assertEqual(response.json()["decision"], "verify")
