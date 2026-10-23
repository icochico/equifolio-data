"""Logs, error reporting and request IDs for the API and the scheduler.

* Logs are JSON lines when ``LOG_FORMAT=json`` (the default with
  ``APP_ENV=production``), plain text otherwise, and every line written while
  a request is served carries its ``request_id``.
* Sentry starts only when ``SENTRY_DSN`` is set; without it nothing is sent.
* A request's ID comes from its ``X-Request-Id`` header — the API forwards the
  one it assigned, so a dashboard request can be followed into findata — or is
  generated here, and it is returned on the response.
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import sys
import time
import uuid

REQUEST_ID_HEADER = "x-request-id"
request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
_VALID_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def json_logs() -> bool:
    fmt = os.environ.get("LOG_FORMAT")
    if fmt:
        return fmt.strip().lower() == "json"
    return os.environ.get("APP_ENV", "").strip().lower() == "production"


class _RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id.get()
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line: time, level, logger, message, request_id, extras."""

    _STANDARD = set(vars(logging.makeLogRecord({})))

    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        rid = getattr(record, "request_id", None)
        if rid:
            out["request_id"] = rid
        for k, v in vars(record).items():
            if k not in self._STANDARD and k not in out and k != "request_id":
                out[k] = v
        if record.exc_info:
            out["exception"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def configure_logging() -> None:
    """Route root and uvicorn loggers through one handler with the request ID."""
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(_RequestIdFilter())
    if json_logs():
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers[:] = []
        lg.propagate = True
    # Requests are logged by the middleware below, with their ID and timing.
    logging.getLogger("uvicorn.access").disabled = True
    quiet_http_clients()


def quiet_http_clients() -> None:
    """httpx logs every request URL at INFO, and some sources take their key in the
    query string (BEA's UserID): keep its request lines out of the logs."""
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def init_sentry(component: str) -> bool:
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    if not dsn:
        return False
    import sentry_sdk

    sentry_sdk.init(
        dsn=dsn,
        environment=os.environ.get("APP_ENV", "development"),
        send_default_pii=False,
        traces_sample_rate=0.0,
    )
    sentry_sdk.set_tag("component", component)
    return True


def _incoming_id(raw: str | None) -> str:
    return raw if raw and _VALID_ID.match(raw) else uuid.uuid4().hex


class RequestIdMiddleware:
    """ASGI middleware: assign the request ID, log one line per request."""

    def __init__(self, app) -> None:
        self.app = app
        self.log = logging.getLogger("findata.request")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        rid = _incoming_id(headers.get(REQUEST_ID_HEADER))
        token = request_id.set(rid)
        started = time.perf_counter()
        status = {"code": 500}

        async def send_with_id(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                message.setdefault("headers", [])
                message["headers"] = list(message["headers"]) + [(REQUEST_ID_HEADER.encode(), rid.encode())]
            await send(message)

        try:
            if os.environ.get("SENTRY_DSN"):
                import sentry_sdk

                sentry_sdk.set_tag("request_id", rid)
            await self.app(scope, receive, send_with_id)
        finally:
            if scope.get("path") != "/health":
                self.log.info(
                    "%s %s %s", scope.get("method"), scope.get("path"), status["code"],
                    extra={"method": scope.get("method"), "path": scope.get("path"),
                           "status": status["code"],
                           "duration_ms": round((time.perf_counter() - started) * 1000, 1)},
                )
            request_id.reset(token)
