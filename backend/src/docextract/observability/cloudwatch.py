"""Queue depth for CloudWatch (ARCHITECTURE.md §3.3: ECS workers autoscale on a custom metric the scheduler publishes).

With `DOCEXTRACT_CLOUDWATCH_METRICS_NAMESPACE` set, the scheduler's heartbeat (every minute) prints CloudWatch Embedded
Metric Format lines to stdout; ECS's `awslogs` driver ships them to CloudWatch Logs, which turns them into metrics —
no AWS API call, no credentials, nothing else on other platforms (Prometheus has the same numbers in
`docextract_queue_jobs`). Metrics: `WorkerJobs` (waiting + running jobs of the worker queues, the autoscaling signal)
and, per `Queue`, `Waiting` and `Running`.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Mapping
from typing import Any, TextIO

import orjson


def emf_documents(
    namespace: str, depth: Mapping[tuple[str, str], int], queues: tuple[str, ...]
) -> list[dict[str, Any]]:
    timestamp = int(time.time() * 1000)
    total = sum(count for (queue, status), count in depth.items() if queue in queues and status in ("todo", "doing"))
    documents: list[dict[str, Any]] = [
        {
            "_aws": {
                "Timestamp": timestamp,
                "CloudWatchMetrics": [
                    {"Namespace": namespace, "Dimensions": [[]], "Metrics": [{"Name": "WorkerJobs", "Unit": "Count"}]}
                ],
            },
            "WorkerJobs": total,
        }
    ]
    for queue in queues:
        documents.append(
            {
                "_aws": {
                    "Timestamp": timestamp,
                    "CloudWatchMetrics": [
                        {
                            "Namespace": namespace,
                            "Dimensions": [["Queue"]],
                            "Metrics": [{"Name": "Waiting", "Unit": "Count"}, {"Name": "Running", "Unit": "Count"}],
                        }
                    ],
                },
                "Queue": queue,
                "Waiting": depth.get((queue, "todo"), 0),
                "Running": depth.get((queue, "doing"), 0),
            }
        )
    return documents


def publish_queue_depth(
    namespace: str, depth: Mapping[tuple[str, str], int], queues: tuple[str, ...], stream: TextIO | None = None
) -> None:
    """One JSON line per document, each a whole CloudWatch Logs event."""
    out = stream or sys.stdout
    for document in emf_documents(namespace, depth, queues):
        out.write(orjson.dumps(document).decode() + "\n")
    out.flush()
