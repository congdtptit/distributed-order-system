"""Collect a bounded incident snapshot for the Inventory watcher."""

import json
import math
import re
import time
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock

WINDOW_S = 300
SAMPLE_S = 10
ACCESS_LOG = re.compile(r'"[A-Z]+ (\S+) HTTP/[\d.]+" ([1-5]\d{2})\b')
CPU = re.compile(r"\d+(?:\.\d+)?%")
MEMORY = re.compile(r"\d+(?:\.\d+)?\s*(?:B|[KMGTPE]i?B)", re.IGNORECASE)
TOPIC = re.compile(r"(?:order-events\.[A-Z0-9]+|stock-commands)")

# Report known symptoms only. Log lines can contain identifiers, credentials or user data.
LOG_SYMPTOMS = (
    (re.compile(r"OOMKilled|out of memory", re.IGNORECASE), "container hết bộ nhớ"),
    (
        re.compile(r"transient DB error|(?:psycopg.*)?OperationalError", re.IGNORECASE),
        "lỗi kết nối PostgreSQL",
    ),
    (
        re.compile(r"deadlock detected|DeadlockDetected", re.IGNORECASE),
        "deadlock PostgreSQL",
    ),
    (
        re.compile(r"KafkaException|Kafka error|not acknowledged", re.IGNORECASE),
        "lỗi giao tiếp Kafka",
    ),
    (
        re.compile(
            r"worker (?:consumer|outbox-relay|heartbeat) stopped", re.IGNORECASE
        ),
        "tiến trình nền dừng do lỗi",
    ),
    (
        re.compile(r"Shutting down|Application shutdown complete"),
        "ứng dụng nhận tín hiệu dừng",
    ),
)


ERROR_LOG = re.compile(r"\b(?:ERROR|CRITICAL):|\b(?:ERROR|CRITICAL) [\w.]+:")


def summarize_logs(logs):
    total = errors = 0
    symptoms = {}
    for line in logs.splitlines():
        match = ACCESS_LOG.search(line)
        if match and match[1].split("?", 1)[0] not in {"/health", "/monitor"}:
            total += 1
            errors += int(match[2].startswith("5"))
        classified = False
        for pattern, label in LOG_SYMPTOMS:
            if pattern.search(line):
                symptoms[label] = symptoms.get(label, 0) + 1
                classified = True
        if not classified and ERROR_LOG.search(line):
            label = "lỗi ứng dụng chưa phân loại"
            symptoms[label] = symptoms.get(label, 0) + 1
    return total, errors, sorted(symptoms.items(), key=lambda item: -item[1])


def percentile_95(values):
    return sorted(values)[math.ceil(0.95 * len(values)) - 1] if values else None


class Diagnostics:
    def __init__(self, cluster, ports, request_json, unavailable):
        self.cluster = cluster
        self.ports = ports
        self.request_json = request_json
        self.unavailable = unavailable
        self.samples = {name: deque(maxlen=60) for name in ports}
        self.resources = {}
        self.lock = Lock()
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.pending: Future | None = None
        self.next_sample = 0

    def safely(self, function, *args):
        try:
            return function(*args)
        except (self.unavailable, ValueError, KeyError, TypeError):
            return None

    def schedule(self, now):
        if now >= self.next_sample and (self.pending is None or self.pending.done()):
            self.next_sample = now + SAMPLE_S
            self.pending = self.pool.submit(self.sample)

    def probe(self, port):
        started = time.perf_counter()
        response = self.safely(self.request_json, f"http://127.0.0.1:{port}/stock")
        return (
            round((time.perf_counter() - started) * 1000)
            if response is not None
            else None
        )

    def sample(self):
        with ThreadPoolExecutor(max_workers=len(self.ports) + 1) as pool:
            probes = {
                name: pool.submit(self.probe, port) for name, port in self.ports.items()
            }
            stats = pool.submit(self.safely, self.live_resources)
            measurements = {name: result.result() for name, result in probes.items()}
            resources = stats.result() or {}
        with self.lock:
            now = time.time()
            for name, latency in measurements.items():
                self.samples[name].append((now, latency))
            self.resources.update(
                {name: (now, *values) for name, values in resources.items()}
            )

    def live_resources(self):
        rows = self.cluster.container_rows()
        by_id = {
            row["ID"]: row["Service"]
            for row in rows
            if row.get("State") == "running"
            and row.get("Service") in self.ports
            and re.fullmatch(r"[0-9a-f]{12,64}", row.get("ID", ""))
        }
        if not by_id:
            return {}
        raw = self.cluster.docker(
            "stats", "--no-stream", "--format", "{{json .}}", *by_id, timeout=8
        )
        resources = {}
        for line in raw.splitlines():
            row = json.loads(line)
            container_id = row["Container"]
            name = next(
                (
                    name
                    for key, name in by_id.items()
                    if key.startswith(container_id) or container_id.startswith(key)
                ),
                None,
            )
            cpu = row["CPUPerc"]
            usage, _, limit = row["MemUsage"].partition(" / ")
            if (
                name
                and CPU.fullmatch(cpu)
                and MEMORY.fullmatch(usage)
                and MEMORY.fullmatch(limit)
            ):
                resources[name] = (cpu, usage, limit)
        return resources

    def timeline(self, service):
        now = time.time()
        with self.lock:
            return (
                self.resources.get(service),
                [
                    latency
                    for ts, latency in self.samples[service]
                    if now - ts <= WINDOW_S
                ],
            )

    def kafka_line(self, peer):
        current = self.request_json(f"http://127.0.0.1:{self.ports[peer]}/monitor")
        if not current["kafka_reachable"]:
            return "Kafka: instance còn lại báo không kết nối được broker."
        topics = [
            topic for topic in current["topics"] if TOPIC.fullmatch(topic["topic"])
        ]
        total = sum(topic["unread"] for topic in topics)
        age = max((topic["oldest_unread_age_s"] or 0 for topic in topics), default=0)
        worst = max(topics, key=lambda topic: topic["unread"], default=None)
        extra = (
            f"; cao nhất {worst['topic']} ({worst['unread']})"
            if worst and total
            else ""
        )
        return f"Kafka lag toàn nhóm: {total} bản tin; lâu nhất {age}s{extra}."

    def exit_line(self, service):
        row = next(
            (row for row in self.cluster.container_rows() if row["Service"] == service),
            None,
        )
        if not row:
            return None
        container_id = row.get("ID", "")
        if not re.fullmatch(r"[0-9a-f]{12,64}", container_id):
            return None
        data = self.cluster.docker(
            "inspect",
            "--format",
            "{{.State.ExitCode}} {{.State.OOMKilled}} {{.RestartCount}}",
            container_id,
            timeout=5,
        )
        if not re.fullmatch(r"-?\d+ (?:true|false) \d+", data):
            return None
        exit_code, oom, restarts = data.split()
        reason = f"exit {exit_code}, " if row["State"] in {"exited", "dead"} else ""
        return f"Docker {row['State']}: {reason}OOM {'có' if oom == 'true' else 'không'}, restart {restarts}."

    def snapshot(self, service):
        peer = next(name for name in self.ports if name != service)
        with ThreadPoolExecutor(max_workers=5) as pool:
            kafka = pool.submit(self.safely, self.kafka_line, peer)
            exit_info = pool.submit(self.safely, self.exit_line, service)
            active = pool.submit(self.probe, self.ports[peer])
            logs = pool.submit(self.safely, self.cluster.logs, service)
            current = pool.submit(self.safely, self.live_resources)
            exit_summary = exit_info.result()
            lag_summary = kafka.result()
            peer_ms = active.result()
            log_lines = logs.result()
            resources = current.result() or {}
        with self.lock:
            now = time.time()
            self.resources.update(
                {name: (now, *values) for name, values in resources.items()}
            )

        lines = [line for line in (exit_summary,) if line]
        for name in (service, peer):
            resource, samples = self.timeline(name)
            parts = []
            if resource:
                measured_at, cpu, usage, limit = resource
                age = max(0, round(time.time() - measured_at))
                parts.append(f"CPU {cpu}, RAM {usage}/{limit} (mẫu {age}s trước)")
            else:
                parts.append("chưa có mẫu CPU/RAM")
            if samples:
                successful = [sample for sample in samples if sample is not None]
                p95 = percentile_95(successful)
                timing = f"p95 {p95} ms, " if p95 is not None else ""
                parts.append(
                    f"/stock 5 phút: {timing}{len(samples) - len(successful)}/{len(samples)} probe lỗi"
                )
            lines.append(f"{name}: " + "; ".join(parts) + ".")
        db_health = (
            f"OK trong {peer_ms} ms" if peer_ms is not None else "kiểm tra thất bại"
        )
        lines.append(f"POSTGRES qua /stock của {peer}: {db_health}.")
        lines.append(lag_summary or "Kafka lag: chưa đọc được.")
        if log_lines is not None:
            total, errors, symptoms = summarize_logs(log_lines)
            rate = (
                f"{errors}/{total} ({errors / total:.1%})" if total else "chưa có mẫu"
            )
            lines.append(f"HTTP 5xx của {service} (log 5 phút): {rate}.")
            if symptoms:
                summary = ", ".join(
                    f"{label} ×{count}" for label, count in symptoms[:3]
                )
                lines.append(f"Log {service}: {summary}.")
            else:
                lines.append(f"Log {service}: chưa thấy nhóm lỗi đã nhận diện.")
        else:
            lines.append(f"Log {service}: chưa đọc được.")
        return "\n".join(lines)
