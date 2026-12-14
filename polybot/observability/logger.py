"""structlog config — JSON a archivo, human-readable a stdout, audit log inmutable."""
from __future__ import annotations

import json
import logging
import logging.handlers
import sys
import threading
from pathlib import Path
from typing import Any

import structlog

from polybot.utils.time import to_iso, utcnow


def configure_logging(level: str = "INFO", audit_log_path: Path | None = None) -> None:
    """Configura structlog. Idempotente."""
    log_level = getattr(logging, level.upper(), logging.INFO)

    timestamper = structlog.processors.TimeStamper(fmt="iso", utc=True)

    shared_processors = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.StackInfoRenderer(),
        timestamper,
    ]

    structlog.configure(
        processors=shared_processors
        + [structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    formatter_console = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.dev.ConsoleRenderer(colors=False),
        ],
    )

    handler_console = logging.StreamHandler(sys.stdout)
    handler_console.setFormatter(formatter_console)

    root = logging.getLogger()
    # Limpia handlers previos para idempotencia.
    root.handlers.clear()
    root.addHandler(handler_console)
    root.setLevel(log_level)

    if audit_log_path is not None:
        audit_log_path.parent.mkdir(parents=True, exist_ok=True)
        # El audit log se escribe directamente (no via logging) en write_audit().


def get_logger(name: str | None = None) -> Any:
    return structlog.get_logger(name)


# === Audit log inmutable ===

_audit_lock = threading.Lock()


def write_audit(
    audit_log_path: Path,
    event: str,
    **fields: Any,
) -> None:
    """Append-only JSONL. Cada decision/orden/fill/error queda registrada.

    Esto es el ground truth para auditar el bot. NUNCA se trunca ni se reescribe.
    """
    record = {
        "timestamp": to_iso(utcnow()),
        "event": event,
        **fields,
    }
    line = json.dumps(record, default=str, sort_keys=True) + "\n"
    audit_log_path.parent.mkdir(parents=True, exist_ok=True)
    with _audit_lock:
        with audit_log_path.open("a", encoding="utf-8") as f:
            f.write(line)
