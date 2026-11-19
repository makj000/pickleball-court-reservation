import json
import os
import re
import sys
import urllib.request


_LEVELS = {"INFO", "WARNING", "ERROR"}
_TOKEN = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")


def _token(name, value):
    text = str(value)
    if not _TOKEN.fullmatch(text):
        raise ValueError(f"Unsafe Microlog {name}")
    return text


def _field_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return _token("field value", value)


def emit_event(app, level, event, fields=None, topic="scheduled-run"):
    if os.environ.get("MICROLOG_ENABLED", "true").strip().lower() in {
        "0",
        "false",
        "no",
        "off",
    }:
        return False

    api_key = os.environ.get("MICROLOG_API_KEY", "").strip()
    base_url = os.environ.get("MICROLOG_BASE_URL", "").strip()
    if not api_key or not base_url:
        print("Microlog event not sent: configuration is incomplete", file=sys.stderr)
        return False

    try:
        level = _token("level", level.upper())
        if level not in _LEVELS:
            raise ValueError("Unsupported Microlog level")
        app = _token("app", app)
        event = _token("event", event)
        topic = _token("topic", topic)
        message_parts = [f"[{level}]", f"event={event}"]
        for key, value in sorted((fields or {}).items()):
            if value is None:
                continue
            message_parts.append(
                f"{_token('field name', key)}={_field_value(value)}"
            )
    except ValueError as error:
        print(f"Microlog event not sent: {error}", file=sys.stderr)
        return False

    payload = {
        "log_message": " ".join(message_parts),
        "tags": {
            "app": app,
            "topic": topic,
            "client": "gydd.com",
        },
    }
    logbox_name = os.environ.get("MICROLOG_LOGBOX_NAME", "").strip()
    if logbox_name:
        payload["logbox_name"] = logbox_name

    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/logs/write",
        data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            if response.status >= 400:
                raise RuntimeError(f"HTTP {response.status}")
        return True
    except Exception as error:
        print(
            f"Microlog event not sent: {type(error).__name__}",
            file=sys.stderr,
        )
        return False
