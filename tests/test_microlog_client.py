import json
from io import StringIO
from unittest.mock import MagicMock, patch

import microlog_client


def test_emit_event_posts_sanitized_payload(monkeypatch):
    monkeypatch.setenv("MICROLOG_API_KEY", "test-key")
    monkeypatch.setenv("MICROLOG_BASE_URL", "https://logs.example/api/v1/")
    monkeypatch.setenv("MICROLOG_LOGBOX_NAME", "automation")
    response = MagicMock()
    response.__enter__.return_value.status = 201

    with patch.object(
        microlog_client.urllib.request,
        "urlopen",
        return_value=response,
    ) as urlopen:
        sent = microlog_client.emit_event(
            "pickleball-court-reservation",
            "INFO",
            "scheduled_scan_completed",
            {"duration_ms": 1200, "result_count": 3},
        )

    assert sent is True
    request = urlopen.call_args.args[0]
    payload = json.loads(request.data)
    assert request.full_url == "https://logs.example/api/v1/logs/write"
    assert request.get_header("Authorization") == "Bearer test-key"
    assert urlopen.call_args.kwargs["timeout"] == 5
    assert payload == {
        "log_message": (
            "[INFO] event=scheduled_scan_completed "
            "duration_ms=1200 result_count=3"
        ),
        "logbox_name": "automation",
        "tags": {
            "app": "pickleball-court-reservation",
            "topic": "scheduled-run",
            "client": "gydd.com",
        },
    }


def test_emit_event_rejects_unsafe_field(monkeypatch):
    monkeypatch.setenv("MICROLOG_API_KEY", "test-key")
    monkeypatch.setenv("MICROLOG_BASE_URL", "https://logs.example/api/v1")

    with patch.object(
        microlog_client.urllib.request,
        "urlopen",
    ) as urlopen:
        sent = microlog_client.emit_event(
            "pickleball-court-reservation",
            "ERROR",
            "scan_failed",
            {"account": "person@example.com"},
        )

    assert sent is False
    urlopen.assert_not_called()


def test_emit_event_hides_transport_error_details(monkeypatch):
    monkeypatch.setenv("MICROLOG_API_KEY", "test-key")
    monkeypatch.setenv("MICROLOG_BASE_URL", "https://logs.example/api/v1")
    stderr = StringIO()

    with (
        patch.object(
            microlog_client.urllib.request,
            "urlopen",
            side_effect=RuntimeError("private response body"),
        ),
        patch("sys.stderr", stderr),
    ):
        sent = microlog_client.emit_event(
            "pickleball-court-reservation",
            "ERROR",
            "scan_failed",
            {"error_type": "TimeoutError"},
        )

    assert sent is False
    assert "RuntimeError" in stderr.getvalue()
    assert "private response body" not in stderr.getvalue()
