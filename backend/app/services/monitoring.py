import json
import os
import threading
import time
from collections import deque

from datetime import datetime, timedelta, timezone
from pathlib import Path

import psutil

from app.config import settings


COLLECTION_INTERVAL = 60
RETENTION_DAYS = 30

_storage_lock = threading.Lock()
_stop_event = threading.Event()
_collector_thread = None
_last_prune = 0.0

_api_latency_lock = threading.Lock()
_api_latency_samples = deque(maxlen=1000)


def record_api_latency(duration_ms: float) -> None:
    value = float(duration_ms)
    if 0 <= value < 300000:
        with _api_latency_lock:
            _api_latency_samples.append(value)


def consume_api_latency():
    with _api_latency_lock:
        if not _api_latency_samples:
            return None
        samples = list(_api_latency_samples)
        _api_latency_samples.clear()

    return round(sum(samples) / len(samples), 2)



def _storage_dir() -> Path:
    configured = os.getenv("MERIDIAN_MONITORING_DIR")
    if configured:
        return Path(configured).expanduser()

    upload_dir = Path(settings.upload_dir).expanduser()
    return upload_dir.resolve().parent.parent / "data" / "monitoring"


def _metrics_file() -> Path:
    return _storage_dir() / "metrics.jsonl"


def read_system_metrics(response_started=None) -> dict:
    metrics = {
        "cpu": {
            "usage_percent": round(psutil.cpu_percent(interval=None), 1),
            "cores": psutil.cpu_count(logical=True) or 1,
            "load_average": None,
            "status": "available",
        },
        "memory": {
            "total_bytes": None,
            "available_bytes": None,
            "used_bytes": None,
            "usage_percent": None,
            "status": "unavailable",
        },
        "server_uptime_seconds": None,
        "process_uptime_seconds": None,
        "api_response_time_ms": None,
        "disk": {
            "total_bytes": None,
            "used_bytes": None,
            "free_bytes": None,
            "usage_percent": None,
            "status": "unavailable",
        },
    }

    try:
        memory = psutil.virtual_memory()
        metrics["memory"] = {
            "total_bytes": memory.total,
            "available_bytes": memory.available,
            "used_bytes": memory.used,
            "usage_percent": round(memory.percent, 1),
            "status": "available",
        }
    except (OSError, RuntimeError):
        pass

    try:
        disk = psutil.disk_usage(str(Path(settings.upload_dir).expanduser()))
        metrics["disk"] = {
            "total_bytes": disk.total,
            "used_bytes": disk.used,
            "free_bytes": disk.free,
            "usage_percent": round(disk.percent, 1),
            "status": "available",
        }
    except (OSError, RuntimeError):
        pass

    try:
        metrics["server_uptime_seconds"] = max(
            0, round(time.time() - psutil.boot_time())
        )
    except (OSError, RuntimeError):
        pass

    try:
        process = psutil.Process(os.getpid())
        metrics["process_uptime_seconds"] = max(
            0, round(time.time() - process.create_time())
        )
    except (psutil.Error, OSError):
        pass

    try:
        metrics["cpu"]["load_average"] = [
            round(value, 2) for value in psutil.getloadavg()
        ]
    except (AttributeError, NotImplementedError, OSError):
        pass

    if response_started is not None:
        metrics["api_response_time_ms"] = round(
            (time.perf_counter() - response_started) * 1000, 2
        )

    return metrics


def collect_sample() -> dict:
    system_metrics = read_system_metrics()
    system_metrics["api_response_time_ms"] = consume_api_latency()

    sample = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "system_metrics": system_metrics,
    }

    path = _metrics_file()
    path.parent.mkdir(parents=True, exist_ok=True)

    global _last_prune
    with _storage_lock:
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(sample, separators=(",", ":")) + "\n")

        now = time.time()
        if now - _last_prune >= 3600:
            _prune_history(path)
            _last_prune = now

    return sample


def _prune_history(path: Path) -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
    temporary = path.with_suffix(".jsonl.tmp")

    try:
        with path.open("r", encoding="utf-8") as source, temporary.open(
            "w", encoding="utf-8"
        ) as target:
            for line in source:
                try:
                    item = json.loads(line)
                    timestamp = datetime.fromisoformat(
                        item["timestamp"].replace("Z", "+00:00")
                    )
                    if timestamp >= cutoff:
                        target.write(line)
                except (ValueError, KeyError, TypeError):
                    continue

        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def read_history(period: str) -> list[dict]:
    periods = {
        "1h": timedelta(hours=1),
        "6h": timedelta(hours=6),
        "24h": timedelta(hours=24),
        "7d": timedelta(days=7),
    }
    if period not in periods:
        raise ValueError("Unsupported monitoring history period")

    cutoff = datetime.now(timezone.utc) - periods[period]
    path = _metrics_file()
    if not path.exists():
        return []

    results = []
    with _storage_lock:
        with path.open("r", encoding="utf-8") as stream:
            for line in stream:
                try:
                    item = json.loads(line)
                    timestamp = datetime.fromisoformat(
                        item["timestamp"].replace("Z", "+00:00")
                    )
                    if timestamp >= cutoff:
                        results.append(item)
                except (ValueError, KeyError, TypeError):
                    continue

    return results[-10080:]


def _collector_loop() -> None:
    while not _stop_event.is_set():
        try:
            collect_sample()
        except Exception:
            # Monitoring must not interrupt the main application.
            pass

        _stop_event.wait(COLLECTION_INTERVAL)


def start_collector() -> None:
    global _collector_thread

    if _collector_thread and _collector_thread.is_alive():
        return

    _stop_event.clear()
    _collector_thread = threading.Thread(
        target=_collector_loop,
        name="meridian-monitoring-collector",
        daemon=True,
    )
    _collector_thread.start()


def stop_collector() -> None:
    _stop_event.set()

    if _collector_thread and _collector_thread.is_alive():
        _collector_thread.join(timeout=5)

ALERT_THRESHOLDS = {
    "cpu": {
        "metric": "cpu",
        "field": "usage_percent",
        "warning": 85,
        "critical": 95,
        "unit": "%",
    },
    "memory": {
        "metric": "memory",
        "field": "usage_percent",
        "warning": 90,
        "critical": 95,
        "unit": "%",
    },
    "disk": {
        "metric": "disk",
        "field": "usage_percent",
        "warning": 85,
        "critical": 95,
        "unit": "%",
    },
    "api_response": {
        "metric": None,
        "field": "api_response_time_ms",
        "warning": 1000,
        "critical": 3000,
        "unit": "ms",
    },
}


def evaluate_alerts(system_metrics: dict) -> list[dict]:
    alerts = []

    for alert_id, rule in ALERT_THRESHOLDS.items():
        if rule["metric"]:
            section = system_metrics.get(rule["metric"]) or {}
            value = section.get(rule["field"])
        else:
            value = system_metrics.get(rule["field"])

        if value is None:
            continue

        try:
            value = float(value)
        except (TypeError, ValueError):
            continue

        if value >= rule["critical"]:
            severity = "critical"
            threshold = rule["critical"]
        elif value >= rule["warning"]:
            severity = "warning"
            threshold = rule["warning"]
        else:
            continue

        alerts.append({
            "id": alert_id,
            "severity": severity,
            "metric": alert_id,
            "value": round(value, 2),
            "threshold": threshold,
            "unit": rule["unit"],
            "message": (
                f"{alert_id.replace('_', ' ').title()} is "
                f"{value:.2f}{rule['unit']} "
                f"(threshold: {threshold}{rule['unit']})"
            ),
        })

    return alerts

