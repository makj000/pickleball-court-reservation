from unittest.mock import patch

import pytest

import monitor


def test_scheduled_invocation_emits_completion_event():
    with (
        patch.object(monitor, "_handle_event", return_value={"ok": True}),
        patch.object(monitor.microlog_client, "emit_event") as emit_event,
    ):
        result = monitor.handler(
            {"_booking_agent": True, "phase": "report"},
            None,
        )

    assert result == {"ok": True}
    app, level, event, fields = emit_event.call_args.args
    assert app == "pickleball-court-reservation"
    assert level == "INFO"
    assert event == "booking_agent_completed"
    assert fields["phase"] == "report"
    assert isinstance(fields["duration_ms"], int)


def test_scheduled_invocation_emits_failure_and_preserves_error():
    with (
        patch.object(
            monitor,
            "_handle_event",
            side_effect=RuntimeError("private booking detail"),
        ),
        patch.object(monitor.microlog_client, "emit_event") as emit_event,
    ):
        with pytest.raises(RuntimeError, match="private booking detail"):
            monitor.handler({"source": "aws.events"}, None)

    app, level, event, fields = emit_event.call_args.args
    assert app == "pickleball-court-reservation"
    assert level == "ERROR"
    assert event == "scheduled_tick_failed"
    assert fields["error_type"] == "RuntimeError"
    assert "private booking detail" not in str(fields)


def test_http_invocation_does_not_emit_event():
    with (
        patch.object(monitor, "_handle_event", return_value={"statusCode": 200}),
        patch.object(monitor.microlog_client, "emit_event") as emit_event,
    ):
        result = monitor.handler({"requestContext": {}}, None)

    assert result == {"statusCode": 200}
    emit_event.assert_not_called()
