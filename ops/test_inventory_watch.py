"""Regression tests for the watcher policy and persistent incident state."""

import tempfile
import unittest
from pathlib import Path

from inventory_watch import Unavailable, Watch


class ClusterRecorder:
    def __init__(self):
        self.actions = []
        self.joined = False
        self.order = None
        self.failure = None
        self.kafka_unavailable = False

    def recover(self, service):
        self.actions.append(service)
        if self.failure:
            raise Unavailable(self.failure)
        return True

    def rejoined(self, service):
        if self.kafka_unavailable:
            raise Unavailable("temporary Kafka probe failure")
        return self.joined

    def verified_order(self, since):
        if since <= 0:
            raise AssertionError("Order must be newer than Kafka recovery")
        return self.order


class TelegramRecorder:
    chat_id = -123

    def __init__(self):
        self.messages = []

    def send(self, text, buttons=()):
        self.messages.append((text, buttons))


class WatchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "state.json"
        self.cluster = ClusterRecorder()
        self.telegram = TelegramRecorder()
        self.watch = Watch(self.cluster, self.telegram, {42}, 30, self.path)

    def fail_one_service(self):
        self.watch.check_service("inventory-1", "exited", 100)
        self.assertEqual(self.telegram.messages, [])
        self.watch.check_service("inventory-1", "exited", 103)
        return self.watch.incidents["inventory-1"]

    def callback(self, action, item, *, user=42, chat=-123):
        return self.watch.handle_callback(
            {
                "from": {"id": user},
                "message": {"chat": {"id": chat}},
                "data": f"{action}:{item.code}",
            }
        )

    def test_only_the_configured_admin_in_the_configured_chat_can_act(self):
        item = self.fail_one_service()
        self.callback("recover", item, user=43)
        self.callback("recover", item, chat=-456)
        self.assertEqual(self.cluster.actions, [])
        self.callback("ack", item)
        self.assertEqual(item.acknowledged_by, 42)
        self.assertEqual(self.cluster.actions, [])

    def test_replayed_action_after_restart_does_not_repeat_recovery(self):
        item = self.fail_one_service()
        self.callback("recover", item)
        self.watch = Watch(self.cluster, self.telegram, {42}, 30, self.path)
        self.callback("recover", item)
        self.assertEqual(self.cluster.actions, ["inventory-1"])

    def test_timeout_recovers_once_and_waits_for_kafka_and_a_new_order(self):
        self.fail_one_service()
        self.watch.check_service("inventory-1", "exited", 132)
        self.assertEqual(self.cluster.actions, [])
        self.watch.check_service("inventory-1", "exited", 133)
        self.watch.check_service("inventory-1", "exited", 136)
        self.assertEqual(self.cluster.actions, ["inventory-1"])
        self.watch.check_service("inventory-1", "healthy", 139)
        self.assertEqual(len(self.telegram.messages), 1)
        self.cluster.joined = True
        self.watch.check_service("inventory-1", "healthy", 142)
        self.assertIn("inventory-1", self.watch.incidents)
        self.assertIn("đã tham gia lại Kafka", self.telegram.messages[-1][0])
        self.cluster.order = "test-order"
        self.watch.check_service("inventory-1", "healthy", 145)
        self.assertNotIn("inventory-1", self.watch.incidents)
        self.assertIn("test-order", self.telegram.messages[-1][0])

    def test_pause_blocks_timeout_but_still_allows_a_manual_request(self):
        item = self.fail_one_service()
        self.callback("pause", item)
        self.watch.check_service("inventory-1", "exited", 140)
        self.assertEqual(self.cluster.actions, [])
        self.callback("recover", item)
        self.assertEqual(self.cluster.actions, ["inventory-1"])

    def test_failed_recovery_escalates_once(self):
        self.cluster.failure = "Docker unavailable"
        self.fail_one_service()
        self.watch.check_service("inventory-1", "exited", 133)
        self.watch.check_service("inventory-1", "exited", 136)
        self.assertEqual(self.cluster.actions, ["inventory-1"])
        self.assertEqual(len(self.telegram.messages), 2)
        self.assertIn("cần xử lý thủ công", self.telegram.messages[-1][0])

    def test_failed_probe_after_rejoining_keeps_waiting_for_the_order(self):
        item = self.fail_one_service()
        self.watch.attempt(item, 110)
        self.cluster.joined = True
        self.watch.check_service("inventory-1", "healthy", 115)
        self.cluster.kafka_unavailable = True
        self.watch.check_service("inventory-1", "healthy", 240)
        self.assertEqual(item.rejoined_at, 115)
        self.assertEqual(len(self.telegram.messages), 2)
        self.cluster.kafka_unavailable = False
        self.cluster.order = "verification-order"
        self.watch.check_service("inventory-1", "healthy", 243)
        self.assertIn("đã phục hồi", self.telegram.messages[-1][0])

    def test_a_second_confirmed_stop_opens_a_new_incident_before_order_verification(
        self,
    ):
        first = self.fail_one_service()
        self.watch.attempt(first, 110)
        self.cluster.joined = True
        self.watch.check_service("inventory-1", "healthy", 115)
        self.watch.check_service("inventory-1", "exited", 240)
        self.assertIs(self.watch.incidents["inventory-1"], first)
        self.watch.check_service("inventory-1", "exited", 243)
        second = self.watch.incidents["inventory-1"]
        self.assertNotEqual(second.code, first.code)
        self.assertEqual(second.previous_code, first.code)
        self.assertEqual(second.attempted_at, 0)
        self.assertIn("Tiến trình dừng lại", self.telegram.messages[-1][0])
        self.assertEqual(self.cluster.actions, ["inventory-1"])

    def test_no_initial_join_escalates_only_after_confirmed_absence(self):
        item = self.fail_one_service()
        self.watch.attempt(item, 110)
        self.cluster.kafka_unavailable = True
        self.watch.check_service("inventory-1", "healthy", 250)
        self.assertEqual(len(self.telegram.messages), 1)
        self.cluster.kafka_unavailable = False
        self.watch.check_service("inventory-1", "healthy", 253)
        self.watch.check_service("inventory-1", "healthy", 343)
        self.assertIn(
            "Chưa thấy tiến trình trong nhóm Kafka", self.telegram.messages[-1][0]
        )

    def test_kafka_loss_after_join_is_reported_as_a_later_change(self):
        item = self.fail_one_service()
        self.watch.attempt(item, 110)
        self.cluster.joined = True
        self.watch.check_service("inventory-1", "healthy", 115)
        self.cluster.joined = False
        self.watch.check_service("inventory-1", "healthy", 125)
        self.watch.check_service("inventory-1", "healthy", 215)
        self.assertIn("từng tham gia lại Kafka", self.telegram.messages[-1][0])
        self.assertEqual(item.rejoined_at, 115)
        self.cluster.joined = True
        self.watch.check_service("inventory-1", "healthy", 220)
        self.assertEqual(item.rejoined_at, 220)


if __name__ == "__main__":
    unittest.main()
