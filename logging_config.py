"""
Structured logging configuration for Portfolio Visualizer

Provides JSON logging for Cloud Logging and human-readable logging for local development.
Includes in-memory log buffer for web-based log viewer.
"""

import logging
import json
import sys
import traceback
from datetime import datetime
from typing import Any, Dict, List
from collections import deque
import threading
import uuid

from config import Config


class JSONFormatter(logging.Formatter):
    """Format log records as JSON for Cloud Logging."""

    def format(self, record: logging.LogRecord) -> str:
        """Format the log record as a JSON string."""
        log_data: Dict[str, Any] = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "severity": record.levelname,
            "message": record.getMessage(),
            "logger": record.name,
            "module": record.module,
            "function": record.funcName,
            "line": record.lineno,
        }

        # Add request ID if available
        if hasattr(record, "request_id"):
            log_data["request_id"] = record.request_id

        # Add exception info if present
        if record.exc_info:
            log_data["exception"] = {
                "type": record.exc_info[0].__name__,
                "message": str(record.exc_info[1]),
                "traceback": traceback.format_exception(*record.exc_info),
            }

        # Add any extra fields
        if hasattr(record, "extra_fields"):
            log_data.update(record.extra_fields)

        return json.dumps(log_data)


class RequestIDFilter(logging.Filter):
    """Add request ID to log records."""

    def __init__(self):
        super().__init__()
        self._request_id = None

    def set_request_id(self, request_id: str):
        """Set the current request ID."""
        self._request_id = request_id

    def clear_request_id(self):
        """Clear the current request ID."""
        self._request_id = None

    def filter(self, record: logging.LogRecord) -> bool:
        """Add request ID to the record if available."""
        if self._request_id:
            record.request_id = self._request_id
        return True


# Global request ID filter instance
_request_id_filter = RequestIDFilter()

# In-memory log buffer (thread-safe circular buffer)
_log_buffer = deque(maxlen=500)  # Keep last 500 log entries
_log_buffer_lock = threading.Lock()


class MemoryHandler(logging.Handler):
    """Handler that stores log records in memory for web viewing."""

    def emit(self, record: logging.LogRecord):
        """Store log record in memory buffer."""
        try:
            log_entry = {
                "timestamp": datetime.utcfromtimestamp(record.created).isoformat() + "Z",
                "level": record.levelname,
                "logger": record.name,
                "message": record.getMessage(),
                "module": record.module,
                "function": record.funcName,
                "line": record.lineno,
            }

            # Add request ID if available
            if hasattr(record, "request_id"):
                log_entry["request_id"] = record.request_id

            # Add exception info if present
            if record.exc_info:
                log_entry["exception"] = {
                    "type": record.exc_info[0].__name__,
                    "message": str(record.exc_info[1]),
                    "traceback": "".join(traceback.format_exception(*record.exc_info)),
                }

            with _log_buffer_lock:
                _log_buffer.append(log_entry)
        except Exception:
            # Don't let logging errors crash the app
            pass


def setup_logging():
    """Configure logging based on environment."""
    logger = logging.getLogger()
    logger.setLevel(getattr(logging, Config.LOG_LEVEL))

    # Remove existing handlers
    logger.handlers.clear()

    # Create console handler
    handler = logging.StreamHandler(sys.stdout)

    # Use JSON formatter for production, human-readable for development
    if Config.USE_CLOUD_LOGGING or Config.is_production():
        handler.setFormatter(JSONFormatter())
    else:
        # Human-readable format for local development
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s [%(name)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"
        )
        handler.setFormatter(formatter)

    logger.addHandler(handler)

    # Add memory handler for web log viewer
    memory_handler = MemoryHandler()
    memory_handler.setLevel(logging.DEBUG)  # Capture all levels
    logger.addHandler(memory_handler)

    # Add request ID filter
    logger.addFilter(_request_id_filter)

    return logger


def get_request_id() -> str:
    """Generate a new request ID."""
    return str(uuid.uuid4())


def set_request_id(request_id: str):
    """Set the request ID for the current request."""
    _request_id_filter.set_request_id(request_id)


def clear_request_id():
    """Clear the request ID after request completes."""
    _request_id_filter.clear_request_id()


def log_with_context(logger: logging.Logger, level: int, message: str, **kwargs):
    """Log a message with additional context fields."""
    extra = {"extra_fields": kwargs}
    logger.log(level, message, extra=extra)


def get_recent_logs(limit: int = 500) -> List[Dict]:
    """Get recent log entries from memory buffer.

    Args:
        limit: Maximum number of log entries to return

    Returns:
        List of log entries (newest first)
    """
    with _log_buffer_lock:
        logs = list(_log_buffer)

    # Return newest first
    logs.reverse()
    return logs[:limit]


def clear_log_buffer():
    """Clear the in-memory log buffer."""
    with _log_buffer_lock:
        _log_buffer.clear()
