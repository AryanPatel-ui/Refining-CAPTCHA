"""Checks for the production verification boundary and shared counters."""
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import database
import security


class SecurityTests(unittest.TestCase):
    def test_siteverify_requires_success_matching_host_and_action(self):
        config = {"secret": "private", "hostname": "example.com"}
        for response, expected in [
            ({"success": True, "hostname": "example.com", "action": "enquiry"}, True),
            ({"success": True, "hostname": "attacker.test", "action": "enquiry"}, False),
            ({"success": True, "hostname": "example.com", "action": "booking"}, False),
            ({"success": False, "hostname": "example.com", "action": "enquiry"}, False),
        ]:
            with self.subTest(response=response), patch.object(
                    security, "urlopen", return_value=io.BytesIO(json.dumps(response).encode())):
                self.assertEqual(security.verify_turnstile("token", "enquiry", config), expected)
        self.assertFalse(security.verify_turnstile(None, "enquiry", config))

    def test_shared_limits_and_replay_record(self):
        with TemporaryDirectory() as folder, patch.object(database, "DB_PATH", Path(folder) / "db.sqlite"):
            database.initialize()
            self.assertTrue(database.consume_limit("client", 2, 100))
            self.assertTrue(database.consume_limit("client", 2, 100))
            self.assertFalse(database.consume_limit("client", 2, 100))
            self.assertTrue(database.consume_limit("client", 2, 160))
            self.assertTrue(database.use_verified_token("digest", 100))
            self.assertFalse(database.use_verified_token("digest", 100))

    def test_production_requires_complete_configuration(self):
        with patch.dict("os.environ", {"CAPTCHA_ENV": "production"}, clear=True):
            with self.assertRaises(RuntimeError):
                security.turnstile_config()
