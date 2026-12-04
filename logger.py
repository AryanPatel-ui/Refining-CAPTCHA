"""Centralized structured logging and rolling-window spike monitoring."""
from __future__ import annotations

import json
import logging
import os
from collections import deque
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from threading import Lock
from time import time
from typing import Any

LOG_DIR = Path(os.environ.get("CAPTCHA_LOG_DIR") or Path(__file__).resolve().parent / "logs")
LOG_LEVEL = os.environ.get("CAPTCHA_LOG_LEVEL", "INFO").upper()
CONSOLE_ENABLED = os.environ.get("CAPTCHA_LOG_CONSOLE", "1").lower() not in ("0", "false", "no")
SPIKE_WINDOW_SECONDS = int(os.environ.get("CAPTCHA_SPIKE_WINDOW_SECONDS", "60"))
SPIKE_REQUEST_THRESHOLD = int(os.environ.get("CAPTCHA_SPIKE_THRESHOLD", "20"))

SENSITIVE_KEYS = frozenset({
    "answer",
    "authorization",
    "cookie",
    "cookies",
    "deletion_code",
    "evaluation_id",
    "expected_answer",
    "secret",
})

_CONFIG_LOCK = Lock()
_ACTIVE_LOG_DIR: Path | None = None
_EVENT_LOGGER_NAME = "passive_captcha.events"
_APP_LOGGER_NAME = "passive_captcha"


class PrivateRotatingFileHandler(RotatingFileHandler):
    def _open(self):
        stream = super()._open()
        os.fchmod(stream.fileno(), 0o600)
        return stream


def _sanitize(value: Any) -> Any:
    """Recursively strip or redact sensitive fields before logging."""
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            lowered = str(key).lower()
            if lowered in SENSITIVE_KEYS or (lowered.startswith("visit_") and lowered != "visit_id"):
                cleaned[key] = "[REDACTED]"
            else:
                cleaned[key] = _sanitize(item)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_sanitize(item) for item in value]
    return value


class JsonLineFormatter(logging.Formatter):
    """Format log records as single-line UTF-8 JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        payload = getattr(record, "event_payload", None)
        if not isinstance(payload, dict):
            payload = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "ts": time(),
                "level": record.levelname,
                "event": "app.log",
                "message": record.getMessage(),
            }
        return json.dumps(_sanitize(payload), ensure_ascii=False, separators=(",", ":"))


class AppFormatter(logging.Formatter):
    """Human-readable formatter including structured fields when present."""

    def format(self, record: logging.LogRecord) -> str:
        timestamp = datetime.fromtimestamp(record.created, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        event = getattr(record, "event_name", record.name)
        fields = getattr(record, "event_fields", None)
        base = f"{timestamp} | {record.levelname:<7} | {event} | {record.getMessage()}"
        if fields:
            return f"{base} | {json.dumps(_sanitize(fields), ensure_ascii=False, separators=(',', ':'))}"
        return base


class SpikeMonitor:
    """Thread-safe rolling-window monitor for request spikes and CAPTCHA gating."""

    def __init__(self, window_seconds: int = SPIKE_WINDOW_SECONDS, threshold: int = SPIKE_REQUEST_THRESHOLD):
        self.window_seconds = max(1, int(window_seconds))
        self.threshold = max(1, int(threshold))
        self._lock = Lock()
        self._events: deque[tuple[float, str]] = deque()
        self._last_alert_ts: float = 0.0
        self._alert_cooldown_seconds: float = 5.0

    def reset(self, window_seconds: int | None = None, threshold: int | None = None) -> None:
        with self._lock:
            if window_seconds is not None:
                self.window_seconds = max(1, int(window_seconds))
            if threshold is not None:
                self.threshold = max(1, int(threshold))
            self._events.clear()
            self._last_alert_ts = 0.0

    def _prune(self, now: float) -> None:
        cutoff = now - self.window_seconds
        while self._events and self._events[0][0] < cutoff:
            self._events.popleft()

    def record_request(self, status_code: int, now: float | None = None) -> dict[str, Any]:
        ts = time() if now is None else now
        with self._lock:
            self._prune(ts)
            self._events.append((ts, "http_request"))
            if 400 <= status_code < 500:
                self._events.append((ts, "rejected_4xx"))
            return self._snapshot_locked(ts)

    def record_decision(self, decision: str, model_available: bool = True, now: float | None = None) -> None:
        ts = time() if now is None else now
        with self._lock:
            self._prune(ts)
            self._events.append((ts, "decision_verify" if decision == "verify" else "decision_allow"))
            if not model_available:
                self._events.append((ts, "model_outage"))

    def record_verification(self, passed: bool, now: float | None = None) -> None:
        ts = time() if now is None else now
        with self._lock:
            self._prune(ts)
            self._events.append((ts, "verify_passed" if passed else "verify_failed"))

    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        ts = time() if now is None else now
        with self._lock:
            self._prune(ts)
            return self._snapshot_locked(ts)

    def _snapshot_locked(self, now: float) -> dict[str, Any]:
        counts = {
            "http_request": 0,
            "rejected_4xx": 0,
            "decision_verify": 0,
            "decision_allow": 0,
            "model_outage": 0,
            "verify_passed": 0,
            "verify_failed": 0,
        }
        for _, kind in self._events:
            if kind in counts:
                counts[kind] += 1

        total_requests = counts["http_request"]
        verify_required = counts["decision_verify"]
        allowed = counts["decision_allow"]
        scored_attempts = verify_required + allowed
        rejected_4xx = counts["rejected_4xx"]

        if scored_attempts == 0:
            spike_status = "no_scored_submissions"
            blocked_pct = None
        elif allowed == 0 and verify_required > 0:
            spike_status = "blocked_by_verification"
            blocked_pct = 100.0
        elif verify_required > 0:
            spike_status = "partially_gated"
            blocked_pct = round(100.0 * verify_required / scored_attempts, 2)
        else:
            spike_status = "not_blocked"
            blocked_pct = 0.0

        return {
            "window_seconds": self.window_seconds,
            "spike_threshold": self.threshold,
            "spike_active": total_requests >= self.threshold,
            "total_requests": total_requests,
            "requests_per_second": round(total_requests / self.window_seconds, 3),
            "scored_attempts": scored_attempts,
            "verify_required": verify_required,
            "allowed": allowed,
            "model_outages": counts["model_outage"],
            "verify_passed": counts["verify_passed"],
            "verify_failed": counts["verify_failed"],
            "rejected_4xx": rejected_4xx,
            "blocked_by_verification_pct": blocked_pct,
            "spike_status": spike_status,
        }

    def should_emit_alert(self, snapshot: dict[str, Any], now: float | None = None) -> bool:
        if not snapshot.get("spike_active"):
            return False
        ts = time() if now is None else now
        with self._lock:
            if self._last_alert_ts == 0.0 or (ts - self._last_alert_ts) >= self._alert_cooldown_seconds:
                self._last_alert_ts = ts
                return True
            return False


spike_monitor = SpikeMonitor()


def _close_handlers(logger: logging.Logger) -> None:
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except OSError:
            pass


def configure_logging(log_dir: Path | None = None, level: str | None = None, console: bool | None = None) -> Path:
    """Configure console, human-readable file, and JSONL event loggers."""
    global _ACTIVE_LOG_DIR
    target_dir = Path(log_dir) if log_dir is not None else Path(LOG_DIR)
    resolved_level = getattr(logging, (level or LOG_LEVEL).upper(), logging.INFO)
    use_console = CONSOLE_ENABLED if console is None else console

    with _CONFIG_LOCK:
        target_dir.mkdir(parents=True, exist_ok=True)
        target_dir.chmod(0o700)
        events_path = target_dir / "events.jsonl"
        app_log_path = target_dir / "app.log"

        app_logger = logging.getLogger(_APP_LOGGER_NAME)
        app_logger.setLevel(resolved_level)
        app_logger.propagate = False
        _close_handlers(app_logger)

        app_file = PrivateRotatingFileHandler(app_log_path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
        app_file.setLevel(resolved_level)
        app_file.setFormatter(AppFormatter())
        app_logger.addHandler(app_file)

        if use_console:
            stream = logging.StreamHandler()
            stream.setLevel(resolved_level)
            stream.setFormatter(AppFormatter())
            app_logger.addHandler(stream)

        event_logger = logging.getLogger(_EVENT_LOGGER_NAME)
        event_logger.setLevel(resolved_level)
        event_logger.propagate = False
        _close_handlers(event_logger)

        events_file = PrivateRotatingFileHandler(events_path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
        events_file.setLevel(resolved_level)
        events_file.setFormatter(JsonLineFormatter())
        event_logger.addHandler(events_file)

        _ACTIVE_LOG_DIR = target_dir
        return target_dir


def ensure_configured() -> None:
    target_dir = Path(LOG_DIR)
    if _ACTIVE_LOG_DIR != target_dir:
        configure_logging(target_dir)


def log_event(event: str, message: str, level: int = logging.INFO, **fields: Any) -> None:
    """Emit a structured event to both the JSONL log and the human-readable log."""
    ensure_configured()
    now = time()
    sanitized_fields = _sanitize(fields)
    level_name = logging.getLevelName(level)
    payload = {
        "timestamp": datetime.fromtimestamp(now, tz=timezone.utc).isoformat(),
        "ts": now,
        "level": level_name,
        "event": event,
        "message": message,
        **sanitized_fields,
    }

    logging.getLogger(_APP_LOGGER_NAME).log(
        level,
        message,
        extra={"event_name": event, "event_fields": sanitized_fields},
    )
    logging.getLogger(_EVENT_LOGGER_NAME).log(
        level,
        message,
        extra={"event_payload": payload},
    )
