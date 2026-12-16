import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from inventory_diagnostics import percentile_95, summarize_logs
from inventory_watch import Incident, Watch


class DiagnosticTests(unittest.TestCase):
    def test_http_rate_excludes_health_and_does_not_export_raw_logs(self):
        logs = (
            'INFO: "GET /health HTTP/1.1" 503 Service Unavailable\n'
            'INFO: "GET /stock?token=private HTTP/1.1" 200 OK\n'
            'INFO: "POST /stock/receipts HTTP/1.1" 500 Internal Server Error\n'
            "ERROR: transient DB error: postgresql://user:pass@db/demo\n"
            "ERROR: unexpected payload=private"
        )
        requests, errors, symptoms = summarize_logs(logs)
        self.assertEqual((requests, errors), (2, 1))
        self.assertEqual(
            dict(symptoms),
            {
                "lỗi kết nối PostgreSQL": 1,
                "lỗi ứng dụng chưa phân loại": 1,
            },
        )
        self.assertNotIn("private", str(symptoms))
        self.assertNotIn("user:pass", str(symptoms))

    def test_p95_uses_observed_values(self):
        self.assertIsNone(percentile_95([]))
        self.assertEqual(percentile_95([42]), 42)
        self.assertEqual(percentile_95(list(range(20, 0, -1))), 19)

    def test_existing_alert_receives_diagnostics_once_and_keeps_incident_code(self):
        class TelegramRecorder:
            chat_id = -123

            def __init__(self):
                self.messages = []

            def send(self, text, buttons):
                self.messages.append((text, buttons))

        class DiagnosticRecorder:
            def snapshot(self, service):
                return f"CPU of {service}"

        with TemporaryDirectory() as folder:
            state = Path(folder) / "watch.json"
            old = Watch(None, None, set(), 0, state)
            old.incidents["inventory-1"] = Incident("inventory-1", "old-code", 10, 12)
            old.save()
            telegram = TelegramRecorder()
            watch = Watch(None, telegram, {42}, 0, state, DiagnosticRecorder())
            watch.check_service("inventory-1", "exited", 20)
            watch.check_service("inventory-1", "exited", 21)
            self.assertEqual(len(telegram.messages), 1)
            message, buttons = telegram.messages[0]
            self.assertIn("old-code", message)
            self.assertIn(("Chẩn đoán", "details:old-code"), buttons)
            self.assertTrue(watch.incidents["inventory-1"].diagnostics_sent)


if __name__ == "__main__":
    unittest.main()
