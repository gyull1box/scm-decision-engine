"""Internal, single-process exporters. No user, SKU, UUID or URL labels."""
import logging
import math
import os
from pathlib import Path
import time

import psycopg
from psycopg.rows import dict_row
from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, start_http_server
from prometheus_client.core import GaugeMetricFamily

LOG = logging.getLogger(__name__)
REGISTRY = CollectorRegistry()
REQUESTS = Counter("scm_http_requests", "Completed HTTP requests", ["status"], registry=REGISTRY)
LATENCY = Histogram("scm_http_duration_seconds", "ASGI response time including body",
                    buckets=(.005, .01, .025, .05, .1, .25, .5, 1, 2.5, 5, 15, 60),
                    registry=REGISTRY)
for code in ("2xx", "3xx", "4xx", "5xx"):
    REQUESTS.labels(code)


class ObserveHTTP:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = time.monotonic()
        code = "5xx"

        async def capture(message):
            nonlocal code
            if message["type"] == "http.response.start":
                code = str(message["status"] // 100) + "xx"
            await send(message)

        try:
            await self.app(scope, receive, capture)
        except Exception:
            code = "5xx"
            raise
        finally:
            try:
                REQUESTS.labels(code).inc()
                LATENCY.observe(time.monotonic() - started)
            except Exception:
                LOG.warning("HTTP observation dropped")


def snapshot():
    sql = (Path(__file__).resolve().parents[2] / "sql/16_observability.sql").read_text("utf-8")
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row, connect_timeout=2,
                         options="-c statement_timeout=2500 -c default_transaction_read_only=on") as db:
        return db.execute(sql).fetchone()


def gauge(name, value):
    return GaugeMetricFamily("scm_" + name, name.replace("_", " "), value=value)


def group(name, label, values):
    family = GaugeMetricFamily("scm_" + name, name.replace("_", " "), labels=[label])
    for key, value in values.items():
        family.add_metric([key], value)
    return family


def models(row):
    result = row["result"]
    if not result:
        return []
    families = []
    for field in ("wmape", "coverage", "pinball"):
        values = {k: result[k][field] for k in ("incumbent", "challenger")}
        for v in values.values():
            if (type(v) not in (int, float) or not math.isfinite(v) or v < 0
                    or (field == "coverage" and v > 1)):
                raise ValueError("bad metric")
        families.append(group("evaluation_" + field, "model", values))
    return families + [gauge("evaluation_timestamp_seconds", float(row["evaluated"]))]


class Business:
    def collect(self):
        # Build each source independently. Failed reads omit samples instead of reporting zero.
        try:
            row = snapshot()
            yield group("drift_24h", "signal", {k: row[k] for k in ("data_count", "concept_count", "held")})
            yield group("proposals", "state", {k: row[k] for k in
                        ("pending", "approved", "edited", "rejected", "expired", "holds")})
        except Exception:
            yield gauge("database_up", 0)
            yield gauge("evaluation_available", 0)
        else:
            yield gauge("database_up", 1)
            try:
                series = models(row)
            except (KeyError, ValueError, TypeError, OverflowError):
                series = []
            yield gauge("evaluation_available", int(bool(series)))
            yield from series
        try:
            from src.api.overview import policy_snapshot
            policies = policy_snapshot()["policies"]
            for field in ("otd", "turns", "total"):
                yield group("simulation_" + field, "policy", {k: v[field] for k, v in policies.items()})
        except Exception:
            yield gauge("simulation_available", 0)
        else:
            yield gauge("simulation_available", 1)


def serve(registry):
    try:
        return start_http_server(9100, registry=registry)
    except Exception as exc:
        LOG.warning("Metrics disabled (%s)", type(exc).__name__)
        return None


def worker_metrics(interval):
    registry = CollectorRegistry()
    success = Gauge("scm_worker_success", "Last poll succeeded", registry=registry)
    last = Gauge("scm_worker_last_success_seconds", "Last successful poll", registry=registry)
    failures = Counter("scm_worker_failures", "Failed polls", registry=registry)
    Gauge("scm_worker_timeout_seconds", "Heartbeat TTL", registry=registry).set(interval + 180)
    serve(registry)

    def record(ok):
        success.set(int(ok))
        if ok:
            last.set_to_current_time()
        else:
            failures.inc()
    return record


REGISTRY.register(Business())
