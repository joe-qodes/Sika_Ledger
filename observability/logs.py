"""Structured (JSON) logging (Bit 13).

One JSON object per line, instead of free text:

    {"ts": "...", "level": "INFO", "logger": "sika.request", "msg": "request",
     "request_id": "3f2a...", "method": "POST", "route": "v1/transfers", "status": 201, ...}

Log platforms (Loki, Elasticsearch, CloudWatch) can then FILTER and COUNT
by field ("all 5xx for client 7 in the last hour") instead of searching text.
"""

import json
import logging
from datetime import UTC, datetime

from .context import request_id

# Attributes every LogRecord has; anything else was passed via extra={...}.
_STANDARD = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


class RequestIdFilter(logging.Filter):
    def filter(self, record):
        record.request_id = request_id.get()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        entry.update(
            {k: v for k, v in vars(record).items() if k not in _STANDARD and not k.startswith("_")}
        )
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)
