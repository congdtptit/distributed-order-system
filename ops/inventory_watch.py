"""Watch the two Inventory services in the local Compose project."""

import argparse
import json
import logging
import os
import socket
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from inventory_diagnostics import Diagnostics

ROOT = Path(__file__).resolve().parents[1]
PORTS = {"inventory-1": 8101, "inventory-2": 8102}
CHECK_INTERVAL = 3
RECOVERY_TIMEOUT = 90
LOG = logging.getLogger(__name__)

# The existing tools container can reach the Kafka network.
KAFKA_PROBE = """
import json
import os
import sys
from confluent_kafka.admin import AdminClient
from inventory_service.app import CONSUMER_GROUP

admin = AdminClient({"bootstrap.servers": os.environ["KAFKA_BOOTSTRAP"]})
group = admin.describe_consumer_groups([CONSUMER_GROUP], request_timeout=4)[CONSUMER_GROUP].result()
print(json.dumps(any(
    member.client_id == sys.argv[1] and member.assignment.topic_partitions
    for member in group.members
)))
"""


class Unavailable(Exception):
    """An external check or command failed."""


def request_json(url, payload=None):
    try:
        request = Request(
            url,
            data=None if payload is None else json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urlopen(request, timeout=5) as response:
            return json.load(response)
    except HTTPError as exc:
        raise Unavailable(f"HTTP {exc.code}") from None
    except (OSError, ValueError, HTTPException) as exc:
        # HTTP errors can include the Bot API URL and its token.
        raise Unavailable(f"HTTP request failed ({type(exc).__name__})") from None


class Telegram:
    def __init__(self, token, chat_id):
        self.token = token
        self.chat_id = chat_id

    def call(self, method, **payload):
        result = request_json(
            f"https://api.telegram.org/bot{self.token}/{method}", payload
        )
        if not result.get("ok"):
            raise Unavailable(f"Telegram {method} failed")
        return result["result"]

    def send(self, text, buttons=()):
        payload = {"chat_id": self.chat_id, "text": text}
        if buttons:
            payload["reply_markup"] = {
                "inline_keyboard": [
                    [{"text": label, "callback_data": data}] for label, data in buttons
                ]
            }
        self.call("sendMessage", **payload)


class Cluster:
    def docker(self, *args, timeout=15, merge_stderr=False):
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("TELEGRAM_")
        }
        try:
            result = subprocess.run(
                ("docker", *args),
                cwd=ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
                text=True,
                encoding="utf-8",
                timeout=timeout,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise Unavailable(
                f"Docker {args[0]} failed ({type(exc).__name__})"
            ) from None
        return result.stdout.strip()

    def compose(self, *args, **options):
        return self.docker("compose", "--profile", "full", *args, **options)

    def container_rows(self):
        output = self.compose("ps", "--all", "--format", "json", *PORTS)
        try:
            return (
                json.loads(output)
                if output.startswith("[")
                else [json.loads(line) for line in output.splitlines()]
            )
        except ValueError:
            raise Unavailable("Unexpected Docker Compose status output") from None

    def statuses(self):
        try:
            return {
                row["Service"]: (row.get("Health") or "running")
                if row["State"] == "running"
                else row["State"]
                for row in self.container_rows()
                if row["Service"] in PORTS
            }
        except (ValueError, KeyError, TypeError):
            raise Unavailable("Unexpected Docker Compose status output") from None

    def logs(self, service):
        return self.compose(
            "logs",
            "--no-color",
            "--since",
            "5m",
            "--tail",
            "1500",
            service,
            timeout=6,
            merge_stderr=True,
        )

    def recover(self, service):
        if service not in PORTS:
            raise Unavailable("Recovery is limited to the two Inventory services")
        statuses = self.statuses()
        state = statuses.get(service)
        if state in {"healthy", "starting", "restarting"}:
            return False
        if state == "exited":
            self.compose("start", service)
            return True
        if state == "unhealthy":
            peer = next(name for name in PORTS if name != service)
            if statuses.get(peer) == "healthy":
                # The peer's stock endpoint verifies that the shared DB is reachable.
                request_json(f"http://127.0.0.1:{PORTS[peer]}/stock")
                self.compose("restart", service)
                return True
        raise Unavailable(f"No eligible recovery for {service} ({state})")

    def rejoined(self, service):
        health = request_json(f"http://127.0.0.1:{PORTS[service]}/health")
        if health.get("service") != "inventory" or not health.get("instance"):
            return False
        client_id = f"{health['instance']}-consumer"
        return (
            self.compose("exec", "-T", "tools", "python", "-c", KAFKA_PROBE, client_id)
            == "true"
        )

    def verified_order(self, since):
        orders = request_json("http://127.0.0.1:8301/orders?limit=30")
        recent = {
            order["order_id"]
            for order in orders
            if order["status"] == "DA_GIU"
            and datetime.fromisoformat(order["created_at"]).timestamp() >= since
        }
        if not recent:
            return None
        tickets = request_json("http://127.0.0.1:8201/tickets")
        return next(
            (
                ticket["order_id"]
                for ticket in tickets
                if ticket["status"] == "CHO_NAU" and ticket["order_id"] in recent
            ),
            None,
        )


@dataclass
class Incident:
    service: str
    code: str
    detected_at: float
    alerted_at: float = 0
    acknowledged_by: int | None = None
    paused: bool = False
    attempted_at: float = 0
    failure: str = ""
    failure_sent: bool = False
    rejoined_at: float = 0
    rejoined_sent: bool = False
    diagnostics_sent: bool = False
    kafka_loss_sent: bool = False
    previous_code: str = ""

    @property
    def label(self):
        return f"[{self.code}] {self.service}"

    def buttons(self):
        return (
            ("Đã nhận", f"ack:{self.code}"),
            ("Khôi phục ngay", f"recover:{self.code}"),
            ("Tạm hoãn", f"pause:{self.code}"),
            ("Chẩn đoán", f"details:{self.code}"),
        )


class Watch:
    def __init__(self, cluster, telegram, admins, auto_after, path, diagnostics=None):
        self.cluster = cluster
        self.telegram = telegram
        self.admins = admins
        self.auto_after = auto_after
        self.path = path
        self.diagnostics = diagnostics
        self.failures = dict.fromkeys(PORTS, 0)
        self.missing_since = {}
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        self.incidents = {
            service: Incident(**data)
            for service, data in state.get("incidents", {}).items()
            if service in PORTS and data["service"] == service
        }
        self.offset = state.get("offset", 0)

    def save(self):
        pending = self.path.with_suffix(".tmp")
        pending.write_text(
            json.dumps(
                {
                    "incidents": {
                        service: asdict(item)
                        for service, item in self.incidents.items()
                    },
                    "offset": self.offset,
                }
            ),
            encoding="utf-8",
        )
        pending.replace(self.path)

    def attempt(self, item, now):
        if item.attempted_at:
            return "Sự cố đã có lần yêu cầu khôi phục."
        if item.rejoined_at:
            return "Tiến trình đã tham gia lại nhóm Kafka."
        # Persist before Docker so a replayed callback cannot rerun the action.
        item.attempted_at = now
        self.save()
        try:
            requested = self.cluster.recover(item.service)
        except Unavailable as exc:
            item.failure = str(exc)
            self.save()
            return "Chưa thể khôi phục. Hệ thống sẽ báo cần xử lý thủ công."
        if not requested:
            return "Tiến trình đang chạy hoặc đang khởi động. Đang kiểm tra lại."
        return "Đã yêu cầu khôi phục. Đang kiểm tra Kafka và luồng đơn."

    def handle_callback(self, query):
        user_id = query.get("from", {}).get("id")
        chat_id = query.get("message", {}).get("chat", {}).get("id")
        action, _, code = query.get("data", "").partition(":")
        if chat_id != self.telegram.chat_id or user_id not in self.admins:
            return "Tài khoản này chưa được cấp quyền xử lý sự cố."
        item = next(
            (item for item in self.incidents.values() if item.code == code), None
        )
        if item is None:
            return "Sự cố đã đóng hoặc nút đã hết hiệu lực."
        if action == "ack":
            if item.acknowledged_by is None:
                item.acknowledged_by = user_id
                self.save()
            return f"Đã ghi nhận người trực cho sự cố {item.code}."
        if action == "pause":
            item.paused = True
            self.save()
            return "Đã tạm hoãn tự khôi phục. Người trực vẫn có thể yêu cầu khôi phục."
        if action == "recover":
            return self.attempt(item, time.time())
        if action == "details" and self.diagnostics:
            self.send_diagnostics(item)
            return "Đã gửi số liệu chẩn đoán hiện tại."
        return "Thao tác không hợp lệ."

    def send_diagnostics(self, item):
        details = self.diagnostics.snapshot(item.service)
        self.telegram.send(f"{item.label} · Chẩn đoán\n{details}", item.buttons())
        item.diagnostics_sent = True
        self.save()

    def handle_updates(self):
        updates = self.telegram.call(
            "getUpdates",
            offset=self.offset,
            timeout=0,
            allowed_updates=["callback_query"],
        )
        for update in updates:
            callback = update.get("callback_query")
            message = self.handle_callback(callback) if callback else None
            self.offset = update["update_id"] + 1
            self.save()
            if message:
                try:
                    self.telegram.call(
                        "answerCallbackQuery",
                        callback_query_id=callback["id"],
                        text=message,
                    )
                except Unavailable as exc:
                    LOG.warning("%s", exc)

    def check_service(self, service, state, now):
        failed = state in {"exited", "unhealthy"}
        self.failures[service] = self.failures[service] + 1 if failed else 0
        item = self.incidents.get(service)
        if item is None or (failed and item.rejoined_at):
            if self.failures[service] < 2:
                return
            previous_code = item.code if item else ""
            item = Incident(service, uuid4().hex[:12], now, previous_code=previous_code)
            self.incidents[service] = item
            self.missing_since.pop(service, None)
            self.save()

        if not item.alerted_at:
            details = self.diagnostics.snapshot(service) if self.diagnostics else ""
            previous = (
                f"Tiến trình dừng lại trong lúc chờ đơn xác minh của sự cố {item.previous_code}.\n"
                if item.previous_code
                else ""
            )
            self.telegram.send(
                f"{item.label} gặp sự cố lúc {datetime.fromtimestamp(item.detected_at):%H:%M:%S}.\n"
                + previous
                + "Kiểm tra đơn mới ở POS01 và phiếu tương ứng tại Bếp."
                + (f"\n\n{details}" if details else ""),
                item.buttons(),
            )
            item.alerted_at = time.time() if self.diagnostics else now
            item.diagnostics_sent = bool(details)
            self.save()
        elif self.diagnostics and not item.diagnostics_sent:
            self.send_diagnostics(item)

        joined = False if failed else None
        if state == "healthy":
            try:
                joined = self.cluster.rejoined(service)
            except Unavailable as exc:
                LOG.warning("%s Kafka check: %s", service, exc)
        if joined is True:
            self.missing_since.pop(service, None)
            if item.kafka_loss_sent:
                item.kafka_loss_sent = False
                item.rejoined_at = now
                item.rejoined_sent = False
                self.save()
            if not item.rejoined_at:
                item.rejoined_at = now
                item.failure = ""
                self.save()
            if not item.rejoined_sent:
                self.telegram.send(
                    f"{item.label} đã tham gia lại Kafka. Hãy tạo một đơn còn hàng tại POS01 "
                    "và để phiếu ở Chờ nấu để kiểm tra luồng."
                )
                item.rejoined_sent = True
                self.save()
            order_id = self.cluster.verified_order(item.rejoined_at)
            if order_id:
                self.telegram.send(
                    f"{item.label} đã phục hồi. Đơn kiểm tra {order_id} đã giữ kho và tới Bếp."
                )
                del self.incidents[service]
                self.save()
                return
        elif joined is None:
            self.missing_since.pop(service, None)

        if (
            failed
            and self.auto_after
            and not item.paused
            and not item.attempted_at
            and now >= item.alerted_at + self.auto_after
        ):
            self.attempt(item, now)
        missing_too_long = False
        if joined is False and (item.attempted_at or item.rejoined_at):
            since = self.missing_since.setdefault(service, now)
            missing_too_long = now >= since + RECOVERY_TIMEOUT
        if (
            missing_too_long
            and item.attempted_at
            and not item.failure
            and not item.rejoined_at
        ):
            item.failure = "Chưa thấy tiến trình trong nhóm Kafka suốt thời gian xác minh khôi phục."
            self.save()
        if missing_too_long and item.rejoined_at and not item.kafka_loss_sent:
            self.telegram.send(
                f"{item.label} từng tham gia lại Kafka. Hiện chưa thấy tiến trình trong nhóm "
                "sau nhiều lần kiểm tra. Đang chờ Kafka ổn định trước khi xác minh đơn."
            )
            item.kafka_loss_sent = True
            self.save()
        if item.failure and not item.failure_sent and not item.rejoined_at:
            self.telegram.send(f"{item.label} cần xử lý thủ công. {item.failure}")
            item.failure_sent = True
            self.save()

    def check_cluster(self):
        try:
            statuses = self.cluster.statuses()
        except Unavailable:
            self.missing_since.clear()
            raise
        now = time.time()
        if self.diagnostics:
            self.diagnostics.schedule(now)
        for service in PORTS:
            try:
                self.check_service(service, statuses.get(service), now)
            except Unavailable as exc:
                LOG.warning("%s: %s", service, exc)

    def run(self):
        while True:
            for poll in (self.handle_updates, self.check_cluster):
                try:
                    poll()
                except Unavailable as exc:
                    LOG.warning("%s", exc)
            time.sleep(CHECK_INTERVAL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--auto-after", type=int, default=90, help="Seconds after alert. 0 disables."
    )
    parser.add_argument(
        "--telegram-ids", action="store_true", help="List chat and sender IDs."
    )
    parser.add_argument("--diagnostics", choices=PORTS, help="Print a local snapshot.")
    args = parser.parse_args()
    if args.diagnostics:
        collector = Diagnostics(Cluster(), PORTS, request_json, Unavailable)
        collector.sample()
        print(collector.snapshot(args.diagnostics))
        return
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        parser.error("Set TELEGRAM_BOT_TOKEN.")
    if args.auto_after < 0:
        parser.error("--auto-after must be zero or positive.")
    if args.telegram_ids:
        try:
            updates = Telegram(token, 0).call(
                "getUpdates", timeout=0, allowed_updates=["message"]
            )
        except Unavailable as exc:
            parser.exit(1, f"{exc}\n")
        found = False
        for update in updates:
            message = update.get("message")
            if message and "from" in message:
                print(
                    f"chat_id={message['chat']['id']} user_id={message['from']['id']}"
                )
                found = True
        if not found:
            print("No chat IDs found. Send /start@your_bot in the group and try again.")
        return
    try:
        chat = int(os.environ["TELEGRAM_CHAT_ID"])
        admins = {int(admin) for admin in os.environ["TELEGRAM_ADMIN_IDS"].split(",")}
    except (KeyError, ValueError):
        parser.error("Set TELEGRAM_CHAT_ID and comma-separated TELEGRAM_ADMIN_IDS.")

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    # Serialize polling and local state updates even across watcher processes.
    with socket.socket() as guard:
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                guard.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            guard.bind(("127.0.0.1", 8769))
            guard.listen()
        except OSError:
            parser.exit(1, "Inventory watcher could not acquire local port 8769.\n")
        cluster = Cluster()
        watch = Watch(
            cluster,
            Telegram(token, chat),
            admins,
            args.auto_after,
            ROOT / ".inventory-watch.json",
            diagnostics=Diagnostics(cluster, PORTS, request_json, Unavailable),
        )
        LOG.info(
            "Watching %s. Automatic recovery delay: %s seconds.",
            ", ".join(PORTS),
            args.auto_after,
        )
        try:
            watch.run()
        except KeyboardInterrupt:
            LOG.info("Inventory watcher stopped.")


if __name__ == "__main__":
    main()
