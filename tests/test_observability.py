import json
import logging

from src import observability as obs


def test_incoming_ids_are_kept_only_when_plain():
    assert obs._incoming_id("abc-123_X") == "abc-123_X"
    assert len(obs._incoming_id("has space")) == 32
    assert len(obs._incoming_id(None)) == 32


def test_json_lines_carry_the_request_id_and_extras():
    rec = logging.makeLogRecord({"name": "t", "levelname": "INFO", "msg": "GET /v1/x 200",
                                 "status": 200, "request_id": "r1"})
    line = json.loads(obs.JsonFormatter().format(rec))
    assert line["message"] == "GET /v1/x 200"
    assert line["request_id"] == "r1" and line["status"] == 200


def test_json_logs_default_on_in_production(monkeypatch):
    monkeypatch.delenv("LOG_FORMAT", raising=False)
    monkeypatch.setenv("APP_ENV", "production")
    assert obs.json_logs()
    monkeypatch.setenv("LOG_FORMAT", "text")
    assert not obs.json_logs()


def test_configure_logging_silences_httpx_request_lines():
    import logging

    from src.observability import configure_logging
    logging.getLogger("httpx").setLevel(logging.NOTSET)
    logging.getLogger("httpcore").setLevel(logging.NOTSET)
    configure_logging()
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING
