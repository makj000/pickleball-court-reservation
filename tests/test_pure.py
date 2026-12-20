"""Unit tests for pure functions that require no external dependencies."""
import io
import json
import os
import sys
from datetime import date, datetime, timezone

os.environ.setdefault("EMAIL", "x")
os.environ.setdefault("PASSWORD", "x")
os.environ.setdefault("SCANS_ENABLED", "1")
os.environ.setdefault("AUTO_BOOKING_ENABLED", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import pytest

from config import _time_text_to_hhmm, _HHMM_TO_TIME_TEXT, build_next_dates, SLOT_TIMES
from state import (
    _normalize_court_number, _normalize_time_availability, _empty_court_availability,
    _normalize_notified_slots, _sanitize_chat_history, _auto_book_slot_is_too_close,
)
from http_utils import get_path, get_method, summarize_results
from message_format import with_weekday_dates
from notify import ordinal, _alert_lines_for_open_targets, _ordered_open_courts
from scheduler import _effective_scan_interval_hours, _should_run_scheduled_tick
from scanner import _auto_book_priority_key
from booking import _apply_booked_slots
from calendar_sync import _calendar_delete_body, _calendar_event_body, _calendar_event_id


# ── config ────────────────────────────────────────────────────────────────────

def test_time_text_to_hhmm():
    assert _time_text_to_hhmm("9:00 AM") == "09:00"
    assert _time_text_to_hhmm("8:00 AM") == "08:00"
    assert _time_text_to_hhmm("4:00 PM") == "16:00"
    assert _time_text_to_hhmm("invalid") == ""


def test_hhmm_to_time_text_roundtrip():
    for t in SLOT_TIMES:
        hhmm = _time_text_to_hhmm(t)
        assert _HHMM_TO_TIME_TEXT.get(hhmm) == t


def test_build_next_dates():
    start = date(2026, 1, 1)
    result = build_next_dates(3, start=start)
    assert result == [date(2026, 1, 1), date(2026, 1, 2), date(2026, 1, 3)]


def test_build_next_dates_default_start():
    result = build_next_dates(1)
    assert result == [date.today()]


def test_scanner_paired_court_order_prefers_4_before_5_after_6():
    import scanner as scanner_mod

    assert scanner_mod._paired_court_order([]) == ["6", "4", "5"]
    assert scanner_mod._paired_court_order(["6"]) == ["4", "5"]


def test_scheduler_paired_court_order_prefers_4_before_5_after_6():
    import scheduler as scheduler_mod

    assert scheduler_mod._paired_court_order([]) == ["6", "4", "5"]
    assert scheduler_mod._paired_court_order(["6"]) == ["4", "5"]


# ── state ─────────────────────────────────────────────────────────────────────

def test_normalize_court_number_valid():
    assert _normalize_court_number("6") == "6"
    assert _normalize_court_number("4") == "4"
    assert _normalize_court_number("5") == "5"


def test_normalize_court_number_string_prefix():
    assert _normalize_court_number("Court 6") == "6"
    assert _normalize_court_number("court 4") == "4"


def test_normalize_court_number_invalid():
    assert _normalize_court_number("9") is None
    assert _normalize_court_number(None) is None
    assert _normalize_court_number("abc") is None


def test_normalize_time_availability_dict():
    result = _normalize_time_availability({"6": True, "4": False, "5": None})
    assert result["6"] is True
    assert result["4"] is False
    assert result["5"] is None


def test_normalize_time_availability_false():
    result = _normalize_time_availability(False)
    assert all(v is False for v in result.values())


def test_normalize_time_availability_true():
    result = _normalize_time_availability(True)
    assert all(v is None for v in result.values())


def test_normalize_notified_slots_three_parts():
    result = _normalize_notified_slots(["2026-06-01|9:00 AM|6"])
    assert result == ["2026-06-01|9:00 AM|6"]


def test_normalize_notified_slots_deduplication():
    result = _normalize_notified_slots(["2026-06-01|9:00 AM|6", "2026-06-01|9:00 AM|6"])
    assert len(result) == 1


def test_auto_book_slot_is_too_close_uses_32_hour_cutoff():
    now = datetime(2026, 6, 1, 8, 0, tzinfo=timezone.utc)
    assert not _auto_book_slot_is_too_close("2026-06-02", "9:00 AM", now=now)
    assert _auto_book_slot_is_too_close("2026-06-02", "8:00 AM", now=now)


def test_sanitize_chat_history_drops_orphan_tool_result():
    history = [
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "{}"}]},
        {"role": "user", "content": "hello"},
    ]
    assert _sanitize_chat_history(history) == [{"role": "user", "content": "hello"}]


def test_sanitize_chat_history_keeps_matched_tool_result():
    history = [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "toolu_1", "name": "scan_now", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "{}"}]},
    ]
    assert _sanitize_chat_history(history) == history


def test_normalize_state_strips_too_close_auto_book_slots(monkeypatch):
    import state as state_mod

    monkeypatch.setattr(state_mod, "date", type("FixedDate", (date,), {
        "today": classmethod(lambda cls: cls(2026, 7, 1)),
    }))
    monkeypatch.setattr(state_mod, "_auto_book_slot_is_too_close", lambda slot_date, slot_time, now=None: slot_time == "9:00 AM")
    normalized = state_mod._normalize_state({
        "auto_book_slots": [
            {"date": "2026-07-14", "time": "9:00 AM"},
            {"date": "2026-07-14", "time": "10:00 AM"},
        ]
    })
    assert normalized["auto_book_slots"] == [{"date": "2026-07-14", "time": "10:00 AM"}]


def test_normalize_state_clamps_auto_book_count_any_day(monkeypatch):
    import state as state_mod

    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 5, 30)

    monkeypatch.setattr(state_mod, "date", FixedDate)
    monkeypatch.setattr(state_mod, "_auto_book_slot_is_too_close", lambda slot_date, slot_time, now=None: False)
    normalized = state_mod._normalize_state({
        "auto_book_slots": [
            {"date": "2026-06-06", "time": "9:00 AM", "count": 5},  # Saturday, over max -> clamped to 3
            {"date": "2026-06-08", "time": "9:00 AM", "count": 2},  # Monday, weekday -> count honored too
        ]
    })
    assert normalized["auto_book_slots"] == [
        {"date": "2026-06-06", "time": "9:00 AM", "count": 3},
        {"date": "2026-06-08", "time": "9:00 AM", "count": 2},
    ]


def test_normalize_state_preserves_release_probe_fields():
    import state as state_mod

    normalized = state_mod._normalize_state({
        "release_probe_session_date": "2026-05-30",
        "last_release_probe_session": "2026-05-30T15:58:14.000Z",
        "release_probe_log": [
            {
                "ts": "2026-05-30T15:58:14.000Z",
                "phase": "burst",
                "result": "open",
                "targets": [
                    {
                        "date": "2026-06-13",
                        "times": ["9:00 AM"],
                        "courts": {
                            "9:00 AM": {"6": True, "4": False, "5": False}
                        },
                    }
                ],
            }
        ],
    })
    assert normalized["release_probe_session_date"] == "2026-05-30"
    assert normalized["last_release_probe_session"] == "2026-05-30T15:58:14.000Z"
    assert normalized["release_probe_log"] == [
        {
            "ts": "2026-05-30T15:58:14.000Z",
            "phase": "burst",
            "result": "open",
            "targets": [
                {
                    "date": "2026-06-13",
                    "times": ["9:00 AM"],
                    "courts": {
                        "9:00 AM": {"6": True, "4": False, "5": False}
                    },
                }
            ],
        }
    ]


def test_weekend_target_checked_times_reads_auto_book_slots_only_for_that_date():
    import state as state_mod

    state = {
        "auto_book_slots": [
            {"date": "2026-06-13", "time": "9:00 AM"},
            {"date": "2026-06-13", "time": "10:00 AM"},
            {"date": "2026-06-20", "time": "8:00 AM"},  # different date, must not leak in
        ],
    }
    assert state_mod._weekend_target_checked_times(state, "2026-06-13") == ("9:00 AM", "10:00 AM")
    assert state_mod._weekend_target_checked_times(state, "2026-06-20") == ("8:00 AM",)
    assert state_mod._weekend_target_checked_times(state, "2026-06-27") == ()


def test_set_weekend_target_defaults_writes_auto_book_and_watch_all_courts():
    import state as state_mod

    state = {"auto_book_slots": [], "watched_slots": [], "weekend_target_prefilled_dates": []}
    state_mod._set_weekend_target_defaults(
        state, "2026-06-13", auto_book_times=["8:00 AM", "9:00 AM"], watch_times=["10:00 AM"],
    )
    assert sorted((s["time"] for s in state["auto_book_slots"]), key=str) == ["8:00 AM", "9:00 AM"]
    assert {s["court"] for s in state["watched_slots"]} == {"6", "4", "5"}
    assert all(s["time"] == "10:00 AM" for s in state["watched_slots"])
    assert state_mod._is_weekend_target_prefilled(state, "2026-06-13") is True
    assert state_mod._is_weekend_target_prefilled(state, "2026-06-20") is False


def test_normalize_state_keeps_friend_reservations_and_removes_overlap_with_mine():
    import state as state_mod

    normalized = state_mod._normalize_state({
        "my_reservations": [
            {"date": "2026-06-01", "time": "9:00 AM", "court": "6"},
        ],
        "friend_reservations": [
            {"date": "2026-06-01", "time": "9:00 AM", "court": "6"},
            {"date": "2026-06-01", "time": "10:00 AM", "court": "4"},
        ],
    })
    assert normalized["my_reservations"] == [
        {"date": "2026-06-01", "time": "9:00 AM", "court": "6"},
    ]
    assert normalized["friend_reservations"] == [
        {"date": "2026-06-01", "time": "10:00 AM", "court": "4"},
    ]


def test_normalize_state_preserves_my_reservation_account_metadata():
    import state as state_mod

    normalized = state_mod._normalize_state({
        "my_reservations": [
            {
                "date": "2026-07-15",
                "time": "8:00 AM",
                "court": "6",
                "account_index": 3,
                "account_email": "player2@example.com",
                "booking_id": "booking-3",
                "reservation_id": "reservation-3",
                "facility_rental_id": "facility-3",
                "invoice_number": "invoice-3",
                "transaction_number": "transaction-3",
            },
        ],
    })

    assert normalized["my_reservations"] == [
        {
            "date": "2026-07-15",
            "time": "8:00 AM",
            "court": "6",
            "account_index": 3,
            "account_email": "player2@example.com",
            "booking_id": "booking-3",
            "reservation_id": "reservation-3",
            "facility_rental_id": "facility-3",
            "invoice_number": "invoice-3",
            "transaction_number": "transaction-3",
        },
    ]


def test_normalize_state_strips_past_reservation_artifacts(monkeypatch):
    import state as state_mod

    monkeypatch.setattr(state_mod, "date", type("FixedDate", (date,), {
        "today": classmethod(lambda cls: cls(2026, 10, 14)),
    }))
    normalized = state_mod._normalize_state({
        "my_reservations": [
            {
                "date": "2026-10-13",
                "time": "8:00 AM",
                "court": "6",
                "confirmation_invoice_screenshot_url": "https://example.com/past.png",
                "confirmation_invoice_pdf_url": "https://example.com/past.pdf",
            },
            {
                "date": "2026-10-14",
                "time": "8:00 AM",
                "court": "4",
                "confirmation_invoice_screenshot_url": "https://example.com/today.png",
            },
        ],
    })

    past, today_slot = normalized["my_reservations"]
    assert "confirmation_invoice_screenshot_url" not in past
    assert "confirmation_invoice_pdf_url" not in past
    assert today_slot["confirmation_invoice_screenshot_url"] == "https://example.com/today.png"


def test_reservation_artifact_s3_key_only_accepts_owned_prefix(monkeypatch):
    import state as state_mod

    monkeypatch.setattr(state_mod, "STATE_BUCKET", "pickleball-monitor-kma")

    assert state_mod._reservation_artifact_s3_key(
        "https://pickleball-monitor-kma.s3.us-west-2.amazonaws.com/img/reservation-artifacts/a.png"
    ) == "img/reservation-artifacts/a.png"
    assert state_mod._reservation_artifact_s3_key(
        "https://pickleball-monitor-kma.s3.us-west-2.amazonaws.com/reservation-artifacts/legacy.png"
    ) == "reservation-artifacts/legacy.png"
    assert state_mod._reservation_artifact_s3_key(
        "https://pickleball-monitor-kma.s3.us-west-2.amazonaws.com/index.html"
    ) is None
    assert state_mod._reservation_artifact_s3_key(
        "https://other-bucket.s3.us-west-2.amazonaws.com/reservation-artifacts/a.png"
    ) is None


def test_sync_rec_my_reservations_preserves_invoice_artifacts(monkeypatch):
    import rec_api as rec_api_mod

    monkeypatch.setattr(rec_api_mod, "_configured_rec_accounts", lambda: [{"index": 1}])
    monkeypatch.setattr(rec_api_mod, "fetch_rec_my_reservations", lambda: [{
        "date": "2026-10-25",
        "time": "9:00 AM",
        "court": "6",
        "booking_id": "booking-9",
    }])
    monkeypatch.setattr(rec_api_mod, "record_booking_history_from_reservations", lambda state: False)
    state = {
        "my_reservations": [{
            "date": "2026-10-25",
            "time": "9:00 AM",
            "court": "6",
            "booking_id": "booking-9",
            "invoice_number": "INV-9",
            "confirmation_invoice_screenshot_url": "https://example.com/invoice.jpg",
        }],
    }

    assert rec_api_mod.sync_rec_my_reservations(state) is True
    assert state["my_reservations"][0]["invoice_number"] == "INV-9"
    assert state["my_reservations"][0]["confirmation_invoice_screenshot_url"] == "https://example.com/invoice.jpg"


def test_state_route_exposes_reservation_accounts(monkeypatch):
    import json
    import routes as routes_mod

    monkeypatch.setattr(routes_mod, "date", type("FixedDate", (date,), {
        "today": classmethod(lambda cls: cls(2026, 7, 15)),
    }))
    monkeypatch.setattr(routes_mod, "_load_telegram_usage", lambda: [])
    monkeypatch.setattr(
        routes_mod,
        "load_state",
        lambda: {
            "my_reservations": [
                {
                    "date": "2026-07-15",
                    "time": "8:00 AM",
                    "court": "6",
                    "account_index": 3,
                    "account_email": "player2@example.com",
                    "facility_rental_id": "rental-3",
                    "invoice_number": "invoice-3",
                    "transaction_number": "transaction-3",
                    "confirmation_invoice_screenshot_url": "https://example.com/invoice.png",
                    "confirmation_invoice_pdf_url": "https://example.com/invoice.pdf",
                    "confirmation_email_screenshot_url": "https://example.com/confirmation.png",
                },
            ],
        },
    )

    response = routes_mod.handle_state({})
    body = json.loads(response["body"])
    slot = next(
        s for s in body["grid"][0]["slots"]
        if s["time"] == "8:00 AM" and s["court"] == "6"
    )

    assert slot["mine"] is True
    assert slot["reservation_accounts"] == [
        {
            "index": 3,
            "email": "player2@example.com",
            "label": "player2",
            "facility_rental_id": "rental-3",
            "invoice_number": "invoice-3",
            "transaction_number": "transaction-3",
            "confirmation_invoice_screenshot_url": "https://example.com/invoice.png",
            "confirmation_invoice_pdf_url": "https://example.com/invoice.pdf",
            "confirmation_email_screenshot_url": "https://example.com/confirmation.png",
        },
    ]


# ── http_utils ────────────────────────────────────────────────────────────────

def test_get_path_strips_stage():
    event = {"requestContext": {"http": {"path": "/prod/scan"}, "stage": "prod"}}
    assert get_path(event) == "/scan"

def test_get_path_default():
    assert get_path({}) == "/"

def test_get_method_http_v2():
    event = {"requestContext": {"http": {"method": "PUT"}}}
    assert get_method(event) == "PUT"

def test_get_method_default():
    assert get_method({}) == "GET"

def test_summarize_results_empty():
    result = summarize_results({})
    assert result["days_with_availability"] == 0
    assert result["slots_found"] == 0

def test_summarize_results():
    data = {"Monday": [{"time": "9:00 AM"}, {"time": "10:00 AM"}], "Tuesday": [{"time": "9:00 AM"}]}
    result = summarize_results(data)
    assert result["days_with_availability"] == 2
    assert result["slots_found"] == 3


# ── notify ────────────────────────────────────────────────────────────────────

def test_ordinal():
    assert ordinal(1) == "1st"
    assert ordinal(2) == "2nd"
    assert ordinal(3) == "3rd"
    assert ordinal(4) == "4th"
    assert ordinal(11) == "11th"
    assert ordinal(12) == "12th"
    assert ordinal(13) == "13th"
    assert ordinal(21) == "21st"


def test_ordered_open_courts_preference_order():
    avail = {"6": True, "4": True, "5": False}
    result = _ordered_open_courts(avail)
    assert result == ["6", "4"]


def test_ordered_open_courts_none_available():
    avail = {"6": False, "4": False, "5": False}
    assert _ordered_open_courts(avail) == []


def test_alert_lines_skip_satisfied_auto_book_count():
    state = {
        "auto_book_slots": [{"date": "2026-07-25", "time": "5:00 PM", "count": 2}],
        "my_reservations": [
            {"date": "2026-07-25", "time": "5:00 PM", "court": "6"},
            {"date": "2026-07-25", "time": "5:00 PM", "court": "5"},
        ],
        "watched_slots": [],
    }
    scanned = {
        "2026-07-25": {
            "5:00 PM": {"6": False, "4": True, "5": False},
        },
    }

    assert _alert_lines_for_open_targets(state, scanned) == []


def test_alert_lines_only_reports_remaining_auto_book_courts():
    state = {
        "auto_book_slots": [{"date": "2026-07-25", "time": "5:00 PM", "count": 2}],
        "my_reservations": [
            {"date": "2026-07-25", "time": "5:00 PM", "court": "6"},
        ],
        "watched_slots": [],
    }
    scanned = {
        "2026-07-25": {
            "5:00 PM": {"6": False, "4": True, "5": True},
        },
    }

    assert _alert_lines_for_open_targets(state, scanned) == [
        "2026-07-25 5:00 PM: open Court 4 (auto-book)"
    ]


def test_apply_booked_slots_clears_completed_auto_book_count():
    state = {
        "auto_book_slots": [{"date": "2026-07-25", "time": "5:00 PM", "count": 2}],
        "my_reservations": [
            {"date": "2026-07-25", "time": "5:00 PM", "court": "6"},
        ],
    }

    _apply_booked_slots(state, [{"date": "2026-07-25", "time": "5:00 PM", "court": "4"}])

    assert state["auto_book_slots"] == []


def test_apply_booked_slots_keeps_incomplete_auto_book_count():
    state = {
        "auto_book_slots": [{"date": "2026-07-25", "time": "5:00 PM", "count": 3}],
        "my_reservations": [
            {"date": "2026-07-25", "time": "5:00 PM", "court": "6"},
        ],
    }

    _apply_booked_slots(state, [{"date": "2026-07-25", "time": "5:00 PM", "court": "4"}])

    assert state["auto_book_slots"] == [{"date": "2026-07-25", "time": "5:00 PM", "count": 3}]


def test_apply_booked_slots_clears_already_satisfied_auto_book_count_without_new_booking():
    state = {
        "auto_book_slots": [{"date": "2026-07-25", "time": "5:00 PM", "count": 2}],
        "my_reservations": [
            {"date": "2026-07-25", "time": "5:00 PM", "court": "6"},
            {"date": "2026-07-25", "time": "5:00 PM", "court": "5"},
        ],
    }

    _apply_booked_slots(state, [])

    assert state["auto_book_slots"] == []


def test_auto_book_priority_prefers_release_day_and_9am():
    preferred_date = date(2026, 6, 13)
    items = [
        ("2026-06-13", "8:00 AM"),
        ("2026-06-13", "9:00 AM"),
        ("2026-06-13", "10:00 AM"),
        ("2026-06-14", "9:00 AM"),
    ]
    result = sorted(
        items,
        key=lambda item: _auto_book_priority_key(item[0], item[1], preferred_date=preferred_date),
    )
    assert result == [
        ("2026-06-13", "9:00 AM"),
        ("2026-06-13", "8:00 AM"),
        ("2026-06-13", "10:00 AM"),
        ("2026-06-14", "9:00 AM"),
    ]


def test_release_probe_auto_books_preferred_release_day_first(monkeypatch):
    import scanner as scanner_mod

    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 5, 30)

    monkeypatch.setattr(scanner_mod, "date", FixedDate)

    state = {"my_reservations": [], "app_booking_log": [], "auto_book_failures": []}
    saved_states = []

    def fake_save_state(value):
        saved_states.append({
            "app_booking_log": [
                {
                    "date": entry["date"],
                    "time": entry["time"],
                    "court": entry["court"],
                }
                for entry in (value.get("app_booking_log") or [])
            ],
        })

    def fake_fetch_availability(target_times_by_date=None):
        return {
            "2026-06-13": {
                "8:00 AM": {"6": True, "4": False, "5": False},
                "9:00 AM": {"6": True, "4": False, "5": False},
                "10:00 AM": {"6": True, "4": False, "5": False},
            },
            "2026-06-14": {
                "8:00 AM": {"6": True, "4": False, "5": False},
                "9:00 AM": {"6": True, "4": False, "5": False},
                "10:00 AM": {"6": True, "4": False, "5": False},
            },
            "2026-06-15": {
                "8:00 AM": {"6": True, "4": False, "5": False},
                "9:00 AM": {"6": True, "4": False, "5": False},
                "10:00 AM": {"6": True, "4": False, "5": False},
            },
        }

    booked_calls = []

    monkeypatch.setattr(scanner_mod, "load_state", lambda: state)
    monkeypatch.setattr(scanner_mod, "save_state", fake_save_state)
    monkeypatch.setattr(scanner_mod, "_api_fetch_availability", fake_fetch_availability)
    monkeypatch.setattr(scanner_mod, "_recent_booking_count", lambda state: 0)
    monkeypatch.setattr(
        scanner_mod,
        "book_slot_api",
        lambda jwt, slot_date, time_text, court, transaction_log=None: booked_calls.append(
            (slot_date.isoformat(), time_text, court)
        ) or True,
    )
    monkeypatch.setattr(scanner_mod, "send_telegram", lambda msg: None)

    new_avail, booked = scanner_mod._api_scan(
        auto_book_slots=[
            {"date": "2026-06-13", "time": "8:00 AM"},
            {"date": "2026-06-13", "time": "9:00 AM"},
            {"date": "2026-06-13", "time": "10:00 AM"},
            {"date": "2026-06-14", "time": "8:00 AM"},
            {"date": "2026-06-14", "time": "9:00 AM"},
            {"date": "2026-06-14", "time": "10:00 AM"},
            {"date": "2026-06-15", "time": "8:00 AM"},
            {"date": "2026-06-15", "time": "9:00 AM"},
            {"date": "2026-06-15", "time": "10:00 AM"},
        ],
        jwt="test-jwt",
    )

    assert booked == [
        {"date": "2026-06-13", "time": "9:00 AM", "court": "6"},
        {"date": "2026-06-13", "time": "8:00 AM", "court": "6"},
        {"date": "2026-06-13", "time": "10:00 AM", "court": "6"},
        {"date": "2026-06-14", "time": "9:00 AM", "court": "6"},
        {"date": "2026-06-14", "time": "8:00 AM", "court": "6"},
        {"date": "2026-06-14", "time": "10:00 AM", "court": "6"},
        {"date": "2026-06-15", "time": "9:00 AM", "court": "6"},
        {"date": "2026-06-15", "time": "8:00 AM", "court": "6"},
        {"date": "2026-06-15", "time": "10:00 AM", "court": "6"},
    ]
    assert booked_calls == [
        ("2026-06-13", "9:00 AM", "6"),
        ("2026-06-13", "8:00 AM", "6"),
        ("2026-06-13", "10:00 AM", "6"),
        ("2026-06-14", "9:00 AM", "6"),
        ("2026-06-14", "8:00 AM", "6"),
        ("2026-06-14", "10:00 AM", "6"),
        ("2026-06-15", "9:00 AM", "6"),
        ("2026-06-15", "8:00 AM", "6"),
        ("2026-06-15", "10:00 AM", "6"),
    ]
    assert [entry["app_booking_log"][0] for entry in saved_states] == [
        {"date": "2026-06-13", "time": "9:00 AM", "court": "6"},
        {"date": "2026-06-13", "time": "8:00 AM", "court": "6"},
        {"date": "2026-06-13", "time": "10:00 AM", "court": "6"},
        {"date": "2026-06-14", "time": "9:00 AM", "court": "6"},
        {"date": "2026-06-14", "time": "8:00 AM", "court": "6"},
        {"date": "2026-06-14", "time": "10:00 AM", "court": "6"},
        {"date": "2026-06-15", "time": "9:00 AM", "court": "6"},
        {"date": "2026-06-15", "time": "8:00 AM", "court": "6"},
        {"date": "2026-06-15", "time": "10:00 AM", "court": "6"},
    ]


def test_weekend_auto_book_uses_main_account_for_saturday_targets(monkeypatch):
    import copy
    import scanner as scanner_mod

    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 5, 30)

    state = {"my_reservations": [], "app_booking_log": [], "auto_book_failures": []}
    saved_states = []
    booked_calls = []

    def fake_save_state(value):
        saved_states.append(copy.deepcopy(value))

    monkeypatch.setattr(scanner_mod, "date", FixedDate)
    monkeypatch.setattr(scanner_mod, "load_state", lambda: state)
    monkeypatch.setattr(scanner_mod, "save_state", fake_save_state)
    monkeypatch.setattr(scanner_mod, "_recent_booking_count", lambda state: 0)
    monkeypatch.setattr(
        scanner_mod,
        "_api_fetch_availability",
        lambda target_times_by_date=None: {
            "2026-06-13": {
                "8:00 AM": {"6": True, "4": True, "5": True},
                "9:00 AM": {"6": True, "4": True, "5": True},
            },
        },
    )
    monkeypatch.setattr(
        scanner_mod,
        "_rec_booking_sessions",
        lambda state: [
            {"account_index": 1, "jwt": "jwt-1", "participant_user_id": "user-1"},
            {"account_index": 2, "jwt": "jwt-2", "participant_user_id": "user-2"},
        ],
    )
    monkeypatch.setattr(scanner_mod, "send_telegram", lambda msg: None)

    def fake_book_slot(jwt, slot_date, time_text, court, transaction_log=None, participant_user_id=None):
        booked_calls.append((jwt, participant_user_id, slot_date.isoformat(), time_text, court))
        return True

    monkeypatch.setattr(scanner_mod, "book_slot_api", fake_book_slot)

    _, booked = scanner_mod._api_scan(
        auto_book_slots=[
            {"date": "2026-06-13", "time": "8:00 AM"},
            {"date": "2026-06-13", "time": "9:00 AM"},
        ],
    )

    assert booked == [
        {"date": "2026-06-13", "time": "9:00 AM", "court": "6", "account_index": 1},
        {"date": "2026-06-13", "time": "8:00 AM", "court": "6", "account_index": 1},
    ]
    assert booked_calls == [
        ("jwt-1", "user-1", "2026-06-13", "9:00 AM", "6"),
        ("jwt-1", "user-1", "2026-06-13", "8:00 AM", "6"),
    ]
    assert len(saved_states[-1]["app_booking_log"]) == 2


def test_auto_book_records_payment_identifiers(monkeypatch):
    import copy
    import scanner as scanner_mod

    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 5, 30)

    state = {"my_reservations": [], "app_booking_log": [], "auto_book_failures": []}
    saved_states = []

    def fake_save_state(value):
        saved_states.append(copy.deepcopy(value))

    def fake_book_slot(jwt, slot_date, time_text, court, transaction_log=None, participant_user_id=None):
        transaction_log["identifiers"] = {
            "order_id": "order-123",
            "invoice_number": "inv-456",
            "transaction_number": "txn-789",
            "facility_rental_id": "rental-012",
            "payment_id": "pay-abc",
            "payment_intent_id": "pi-def",
        }
        return True

    monkeypatch.setattr(scanner_mod, "date", FixedDate)
    monkeypatch.setattr(scanner_mod, "load_state", lambda: state)
    monkeypatch.setattr(scanner_mod, "save_state", fake_save_state)
    monkeypatch.setattr(scanner_mod, "_recent_booking_count", lambda state: 0)
    monkeypatch.setattr(
        scanner_mod,
        "_api_fetch_availability",
        lambda target_times_by_date=None: {
            "2026-06-13": {"9:00 AM": {"6": True, "4": False, "5": False}},
        },
    )
    monkeypatch.setattr(scanner_mod, "book_slot_api", fake_book_slot)
    monkeypatch.setattr(scanner_mod, "send_telegram", lambda msg: None)

    _, booked = scanner_mod._api_scan(
        auto_book_slots=[{"date": "2026-06-13", "time": "9:00 AM"}],
        jwt="test-jwt",
    )

    assert booked == [{
        "date": "2026-06-13",
        "time": "9:00 AM",
        "court": "6",
        "order_id": "order-123",
        "invoice_number": "inv-456",
        "transaction_number": "txn-789",
        "facility_rental_id": "rental-012",
        "payment_id": "pay-abc",
        "payment_intent_id": "pi-def",
    }]
    assert saved_states[-1]["app_booking_log"][0]["invoice_number"] == "inv-456"
    assert saved_states[-1]["app_booking_log"][0]["transaction_number"] == "txn-789"


def test_booking_payment_identifiers_extracts_live_and_synced_ids():
    import rec_api as rec_api_mod

    live = rec_api_mod._booking_payment_identifiers({
        "reservation": {"response": {"body": {"data": {
            "id": "order-live",
            "invoiceNumber": "inv-live",
            "facilityRentalId": "rental-live",
        }}}},
        "payment": {
            "response": {
                "body": {
                    "included": {
                        "payments": [{
                            "id": "pay-live",
                            "gatewayData": {"paymentIntentId": "pi-live", "chargeId": "ch-live"},
                        }],
                    },
                },
            },
        },
    })
    synced = rec_api_mod._booking_payment_identifiers({
        "booking": {
            "response": {
                "body": {
                    "data": {
                        "orderId": "order-sync",
                        "invoice_number": "inv-sync",
                        "facility_rental_id": "rental-sync",
                        "paymentId": "pay-sync",
                        "transactionId": "txn-sync",
                    },
                },
            },
        },
    })

    assert live == {
        "order_id": "order-live",
        "invoice_number": "inv-live",
        "payment_id": "pay-live",
        "payment_intent_id": "pi-live",
        "transaction_number": "ch-live",
        "facility_rental_id": "rental-live",
    }
    assert synced == {
        "order_id": "order-sync",
        "invoice_number": "inv-sync",
        "payment_id": "pay-sync",
        "transaction_number": "txn-sync",
        "facility_rental_id": "rental-sync",
    }


def test_weekend_auto_book_honors_per_slot_count(monkeypatch):
    import copy
    import scanner as scanner_mod

    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 5, 30)

    state = {"my_reservations": [], "app_booking_log": [], "auto_book_failures": []}
    saved_states = []
    booked_calls = []

    def fake_save_state(value):
        saved_states.append(copy.deepcopy(value))

    monkeypatch.setattr(scanner_mod, "date", FixedDate)
    monkeypatch.setattr(scanner_mod, "load_state", lambda: state)
    monkeypatch.setattr(scanner_mod, "save_state", fake_save_state)
    monkeypatch.setattr(scanner_mod, "_recent_booking_count", lambda state: 0)
    monkeypatch.setattr(
        scanner_mod,
        "_api_fetch_availability",
        lambda target_times_by_date=None: {
            "2026-06-13": {
                "9:00 AM": {"6": True, "4": True, "5": True},
            },
        },
    )
    monkeypatch.setattr(
        scanner_mod,
        "_rec_booking_sessions",
        lambda state: [
            {"account_index": 1, "jwt": "jwt-1", "participant_user_id": "user-1"},
            {"account_index": 2, "jwt": "jwt-2", "participant_user_id": "user-2"},
            {"account_index": 3, "jwt": "jwt-3", "participant_user_id": "user-3"},
        ],
    )
    monkeypatch.setattr(scanner_mod, "send_telegram", lambda msg: None)

    def fake_book_slot(jwt, slot_date, time_text, court, transaction_log=None, participant_user_id=None):
        booked_calls.append((jwt, court))
        return True

    monkeypatch.setattr(scanner_mod, "book_slot_api", fake_book_slot)

    # 2026-06-13 is a Saturday; count=2 should book 2 courts via 2 distinct accounts.
    _, booked = scanner_mod._api_scan(
        auto_book_slots=[{"date": "2026-06-13", "time": "9:00 AM", "count": 2}],
    )

    assert len(booked) == 2
    assert {b["account_index"] for b in booked} == {1, 2}
    assert {c[0] for c in booked_calls} == {"jwt-1", "jwt-2"}


def test_auto_book_count_includes_existing_slot_reservations(monkeypatch):
    import copy
    import scanner as scanner_mod

    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 7, 21)

    state = {
        "my_reservations": [
            {"date": "2026-08-01", "time": "6:00 PM", "court": "6", "account_index": 1},
            {"date": "2026-08-01", "time": "6:00 PM", "court": "5", "account_index": 2},
        ],
        "app_booking_log": [],
        "auto_book_failures": [],
    }
    saved_states = []
    detailed_log = []

    def fake_save_state(value):
        saved_states.append(copy.deepcopy(value))

    monkeypatch.setattr(scanner_mod, "date", FixedDate)
    monkeypatch.setattr(scanner_mod, "load_state", lambda: state)
    monkeypatch.setattr(scanner_mod, "save_state", fake_save_state)
    monkeypatch.setattr(scanner_mod, "_recent_booking_count", lambda state: 0)
    monkeypatch.setattr(
        scanner_mod,
        "_api_fetch_availability",
        lambda target_times_by_date=None: {
            "2026-08-01": {
                "6:00 PM": {"6": False, "4": True, "5": False},
            },
        },
    )
    monkeypatch.setattr(
        scanner_mod,
        "_rec_booking_sessions",
        lambda state: [
            {"account_index": 1, "jwt": "jwt-1", "participant_user_id": "user-1"},
            {"account_index": 2, "jwt": "jwt-2", "participant_user_id": "user-2"},
            {"account_index": 3, "jwt": "jwt-3", "participant_user_id": "user-3"},
        ],
    )
    monkeypatch.setattr(scanner_mod, "book_slot_api", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("should not book")))
    monkeypatch.setattr(scanner_mod, "send_telegram", lambda msg: None)

    _, booked = scanner_mod._api_scan(
        auto_book_slots=[{"date": "2026-08-01", "time": "6:00 PM", "count": 2}],
        detailed_log=detailed_log,
    )

    assert booked == []
    assert detailed_log[0]["result"] == "already_reserved"
    assert detailed_log[0]["reserved_count"] == 2
    assert detailed_log[0]["target_count"] == 2


def test_auto_book_only_fills_remaining_slot_count(monkeypatch):
    import copy
    import scanner as scanner_mod

    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 7, 21)

    state = {
        "my_reservations": [
            {"date": "2026-08-01", "time": "6:00 PM", "court": "6", "account_index": 1},
            {"date": "2026-08-01", "time": "6:00 PM", "court": "5", "account_index": 2},
        ],
        "app_booking_log": [],
        "auto_book_failures": [],
    }
    saved_states = []
    booked_calls = []

    def fake_save_state(value):
        saved_states.append(copy.deepcopy(value))

    monkeypatch.setattr(scanner_mod, "date", FixedDate)
    monkeypatch.setattr(scanner_mod, "load_state", lambda: state)
    monkeypatch.setattr(scanner_mod, "save_state", fake_save_state)
    monkeypatch.setattr(scanner_mod, "_recent_booking_count", lambda state: 0)
    monkeypatch.setattr(
        scanner_mod,
        "_api_fetch_availability",
        lambda target_times_by_date=None: {
            "2026-08-01": {
                "6:00 PM": {"6": True, "4": True, "5": True},
            },
        },
    )
    monkeypatch.setattr(
        scanner_mod,
        "_rec_booking_sessions",
        lambda state: [
            {"account_index": 1, "jwt": "jwt-1", "participant_user_id": "user-1"},
            {"account_index": 2, "jwt": "jwt-2", "participant_user_id": "user-2"},
            {"account_index": 3, "jwt": "jwt-3", "participant_user_id": "user-3"},
        ],
    )
    monkeypatch.setattr(scanner_mod, "send_telegram", lambda msg: None)

    def fake_book_slot(jwt, slot_date, time_text, court, transaction_log=None, participant_user_id=None):
        booked_calls.append((jwt, court))
        return True

    monkeypatch.setattr(scanner_mod, "book_slot_api", fake_book_slot)

    _, booked = scanner_mod._api_scan(
        auto_book_slots=[{"date": "2026-08-01", "time": "6:00 PM", "count": 3}],
    )

    assert booked == [{"date": "2026-08-01", "time": "6:00 PM", "court": "4", "account_index": 3}]
    assert booked_calls == [("jwt-3", "4")]


def test_release_probe_window_does_not_call_api_scan(monkeypatch):
    import copy
    import scheduler as scheduler_mod
    from config import PT

    class FixedDateTime(datetime):
        calls = 0

        @classmethod
        def now(cls, tz=None):
            cls.calls += 1
            if cls.calls <= 2:
                value = datetime(2026, 5, 30, 8, 0, 0, tzinfo=PT)
            else:
                value = datetime(2026, 5, 30, 8, 2, 1, tzinfo=PT)
            return value.astimezone(tz) if tz is not None else value

    state = {
        "my_reservations": [],
        "auto_book_slots": [
            {"date": "2026-06-13", "time": "8:00 AM"},
            {"date": "2026-06-13", "time": "9:00 AM"},
        ],
        "release_probe_log": [],
        "app_booking_log": [],
    }
    api_scan_calls = []
    book_calls = []

    def fake_save_state(value):
        snapshot = copy.deepcopy(value)
        state.clear()
        state.update(snapshot)

    monkeypatch.setattr(scheduler_mod, "datetime", FixedDateTime)
    monkeypatch.setattr(scheduler_mod, "load_state", lambda: state)
    monkeypatch.setattr(scheduler_mod, "save_state", fake_save_state)
    monkeypatch.setattr(
        scheduler_mod,
        "_rec_booking_sessions",
        lambda st: [
            {"account_index": 1, "jwt": "jwt-1", "participant_user_id": "user-1"},
            {"account_index": 2, "jwt": "jwt-2", "participant_user_id": "user-2"},
        ],
    )
    def fake_book_slot(jwt, slot_date, time_text, court, transaction_log=None, participant_user_id=None):
        book_calls.append((jwt, participant_user_id, slot_date.isoformat(), time_text, court))
        return False

    monkeypatch.setattr(scheduler_mod, "book_slot_api", fake_book_slot)
    monkeypatch.setattr(scheduler_mod, "_apply_booked_slots", lambda st, booked: None)
    monkeypatch.setattr(scheduler_mod, "_notify_booked_slots", lambda booked: None)
    monkeypatch.setattr(scheduler_mod, "_enqueue_work", lambda *args, **kwargs: False)
    monkeypatch.setattr(scheduler_mod, "send_telegram", lambda msg: None)
    monkeypatch.setattr(scheduler_mod.time, "sleep", lambda seconds: None)

    def fake_api_scan(*args, **kwargs):
        api_scan_calls.append(kwargs)
        return ({"2026-06-13": {"9:00 AM": {"6": False, "4": False, "5": False}}}, [])

    monkeypatch.setattr(scheduler_mod, "_api_scan", fake_api_scan)

    scheduler_mod._run_release_probe_session()

    assert api_scan_calls == []
    assert book_calls
    # Both 8:00 AM and 9:00 AM are checked, so both pre-authenticated accounts
    # get paired one-per-time and tried in parallel.
    assert {call[0] for call in book_calls} == {"jwt-1", "jwt-2"}


def test_queue_release_probe_allows_late_eventbridge_tick(monkeypatch):
    import copy
    import config as config_mod
    import scheduler as scheduler_mod
    from config import PT

    state = {
        "auto_book_slots": [{"date": "2026-07-25", "time": "8:00 AM"}],
        "watched_slots": [],
    }
    saved_states = []
    enqueued = []

    def fake_save_state(value):
        snapshot = copy.deepcopy(value)
        state.clear()
        state.update(snapshot)
        saved_states.append(snapshot)

    monkeypatch.setattr(config_mod, "WORK_QUEUE_URL", "https://sqs.example/queue")
    monkeypatch.setattr(scheduler_mod, "save_state", fake_save_state)
    monkeypatch.setattr(scheduler_mod, "_rec_booking_sessions", lambda st: [{"jwt": "jwt"}])
    monkeypatch.setattr(
        scheduler_mod,
        "_enqueue_work",
        lambda kind, payload=None, delay_seconds=0: enqueued.append((kind, payload, delay_seconds)) or True,
    )

    queued = scheduler_mod._queue_release_probe_session_if_needed(
        state,
        now_pt=datetime(2026, 5, 30, 7, 46, tzinfo=PT),
    )

    assert queued is True
    assert state["release_probe_session_date"] == "2026-05-30"
    assert enqueued == [("release_probe_session", {}, 780)]
    assert saved_states


def test_queue_release_probe_dedupes_within_window(monkeypatch):
    import config as config_mod
    import scheduler as scheduler_mod
    from config import PT

    state = {
        "release_probe_session_date": "2026-05-30",
        "auto_book_slots": [{"date": "2026-07-25", "time": "8:00 AM"}],
    }

    monkeypatch.setattr(config_mod, "WORK_QUEUE_URL", "https://sqs.example/queue")
    monkeypatch.setattr(scheduler_mod, "save_state", lambda value: None)
    monkeypatch.setattr(scheduler_mod, "_rec_booking_sessions", lambda st: [{"jwt": "jwt"}])
    monkeypatch.setattr(
        scheduler_mod,
        "_enqueue_work",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("should not enqueue twice")),
    )

    queued = scheduler_mod._queue_release_probe_session_if_needed(
        state,
        now_pt=datetime(2026, 5, 30, 7, 50, tzinfo=PT),
    )

    assert queued is True


def test_forced_full_refresh_clears_auto_book_failures(monkeypatch):
    import copy
    import scheduler as scheduler_mod

    state = {
        "availability": {},
        "watched_slots": [],
        "auto_book_slots": [],
        "auto_book_failures": [
            {"date": "2026-07-25", "time": "9:00 AM", "error": "old failure"}
        ],
    }
    saved_states = []

    def fake_save_state(value):
        snapshot = copy.deepcopy(value)
        state.clear()
        state.update(snapshot)
        saved_states.append(snapshot)

    monkeypatch.setattr(scheduler_mod, "load_state", lambda: state)
    monkeypatch.setattr(scheduler_mod, "save_state", fake_save_state)
    monkeypatch.setattr(scheduler_mod, "_full_scan_targets", lambda: {"2026-07-25": ["9:00 AM"]})
    monkeypatch.setattr(scheduler_mod, "_api_scan", lambda **kwargs: ({"2026-07-25": {"9:00 AM": {"6": False, "4": False, "5": False}}}, []))
    monkeypatch.setattr(scheduler_mod, "_alert_lines_for_open_targets", lambda st, avail: [])
    monkeypatch.setattr(scheduler_mod, "sync_rec_my_reservations", lambda st: None)
    monkeypatch.setattr(scheduler_mod, "_apply_booked_slots", lambda st, slots: None)
    monkeypatch.setattr(scheduler_mod, "_notify_booked_slots", lambda slots: None)

    scheduler_mod._run_full_refresh_worker(force=True)

    assert saved_states[0]["auto_book_failures"] == []
    assert state["auto_book_failures"] == []


def test_one_off_probe_blind_books_exact_target(monkeypatch):
    import copy
    import scheduler as scheduler_mod

    state = {
        "availability": {},
        "recent_scan_history": [],
        "my_reservations": [],
        "auto_book_slots": [],
        "app_booking_log": [],
    }
    book_calls = []

    def fake_save_state(value):
        snapshot = copy.deepcopy(value)
        state.clear()
        state.update(snapshot)

    monkeypatch.setattr(scheduler_mod, "load_state", lambda: state)
    monkeypatch.setattr(scheduler_mod, "save_state", fake_save_state)
    monkeypatch.setattr(
        scheduler_mod,
        "_api_scan",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("one-off should not scan")),
    )
    monkeypatch.setattr(
        scheduler_mod,
        "_rec_booking_sessions",
        lambda st: [
            {"account_index": 1, "jwt": "jwt-1", "participant_user_id": "user-1"},
            {"account_index": 2, "jwt": "jwt-2", "participant_user_id": "user-2"},
        ],
    )
    monkeypatch.setattr(scheduler_mod, "send_telegram", lambda msg: None)
    monkeypatch.setattr(scheduler_mod, "_apply_booked_slots", lambda st, booked: None)
    monkeypatch.setattr(scheduler_mod, "_notify_booked_slots", lambda booked: None)

    def fake_book_slot(jwt, target_day, target_time, court, transaction_log=None, participant_user_id=None):
        book_calls.append((jwt, participant_user_id, target_day.isoformat(), target_time, court))
        return True

    monkeypatch.setattr(scheduler_mod, "book_slot_api", fake_book_slot)

    scheduler_mod._run_one_off_probe("2026-07-10", "9:00 AM", max_bookings=2, courts=["6", "5"])

    assert book_calls == [
        ("jwt-1", "user-1", "2026-07-10", "9:00 AM", "6"),
        ("jwt-2", "user-2", "2026-07-10", "9:00 AM", "5"),
    ]
    assert state["last_scan_kind"] == "one_off_probe"
    assert len(state["app_booking_log"]) == 2


def test_book_slot_api_reservation_body_uses_site_activity_ids(monkeypatch):
    import rec_api as rec_api_mod

    bodies = []

    def fake_rec_api(url, method="GET", body=None, jwt="", timeout=15):
        bodies.append(body)
        return 409, {"type": "E_CONFLICT"}

    monkeypatch.setattr(rec_api_mod, "_rec_api", fake_rec_api)

    assert rec_api_mod.book_slot_api(
        "jwt", date(2026, 10, 25), "8:00 AM", "6", participant_user_id="user-1",
    ) is False
    assert bodies == [{
        "customerUserId": "user-1",
        "siteActivityIds": ["81a3ab35-8551-4d1c-9f68-711908b482cc"],
        "from": {"date": "2026-10-25", "time": "08:00:00"},
        "participantUserId": "user-1",
        "to": {"date": "2026-10-25", "time": "09:00:00"},
    }]


@pytest.fixture
def saved_card(monkeypatch):
    monkeypatch.setattr("rec_api._saved_card", lambda jwt, user: {"id": "saved", "referenceId": "pm_test"})


def test_book_slot_api_payment_body_includes_cart_version(monkeypatch, saved_card):
    import rec_api as rec_api_mod

    calls = []

    def fake_rec_api(url, method="GET", body=None, jwt="", timeout=15):
        calls.append((url, body))
        if url.endswith("/reservations"):
            return 201, {"data": {
                "id": "order-id",
                "total": 400,
                "maxCreditAdjustmentAllowed": 0,
                "updatedAt": "2026-10-11T15:00:03.433Z",
                "items": [
                    {"id": "item-1", "updatedAt": "2026-10-11T15:00:03.500Z"},
                    {"id": "item-2", "updatedAt": "2026-10-11T15:00:03.100Z"},
                ],
            }}
        return 200, {"data": {"status": "paid"}}

    monkeypatch.setattr(rec_api_mod, "_rec_api", fake_rec_api)

    assert rec_api_mod.book_slot_api(
        "jwt", date(2026, 10, 25), "8:00 AM", "6", participant_user_id="user-1",
    ) is True
    pay_body = calls[1][1]["data"]
    assert pay_body["version"] == 1791730803500
    assert pay_body["auditAffectedOrderItemIds"] == ["item-1", "item-2"]


def test_book_slot_api_retries_without_customer_user_id_on_invalid_body(monkeypatch, saved_card):
    import rec_api as rec_api_mod

    bodies = []

    def fake_rec_api(url, method="GET", body=None, jwt="", timeout=15):
        if url.endswith("/reservations"):
            bodies.append(body)
            if "customerUserId" in body:
                return 422, {"type": "E_INVALID_BODY"}
            return 201, {"data": {"id": "order-id", "total": 400, "maxCreditAdjustmentAllowed": 0}}
        return 200, {"data": {"status": "paid"}}

    monkeypatch.setattr(rec_api_mod, "_rec_api", fake_rec_api)

    transaction_log = {}
    assert rec_api_mod.book_slot_api(
        "jwt", date(2026, 10, 25), "8:00 AM", "6",
        transaction_log=transaction_log, participant_user_id="user-1",
    ) is True
    assert len(bodies) == 2
    assert "customerUserId" not in bodies[1]
    assert bodies[1]["siteActivityIds"] == bodies[0]["siteActivityIds"]
    assert transaction_log["reservation"]["response"]["status"] == 422
    assert transaction_log["reservation_fallback"]["response"]["status"] == 201


def test_book_slot_api_trusts_paid_payment_status(monkeypatch, saved_card):
    import rec_api as rec_api_mod

    api_calls = []

    def fake_rec_api(url, method="GET", body=None, jwt="", timeout=15):
        api_calls.append((url, method, body))
        if url.endswith("/reservations"):
            return 201, {
                "data": {
                    "id": "order-id",
                    "total": 400,
                    "maxCreditAdjustmentAllowed": 0,
                }
            }
        return 200, {"data": {"status": "paid"}}

    monkeypatch.setattr(rec_api_mod, "_rec_api", fake_rec_api)
    monkeypatch.setattr(
        rec_api_mod,
        "fetch_rec_my_reservations",
        lambda jwt=None: (_ for _ in ()).throw(AssertionError("should not check reservations immediately")),
    )

    transaction_log = {}
    assert rec_api_mod.book_slot_api(
        "jwt",
        date(2026, 6, 21),
        "9:00 AM",
        "5",
        transaction_log=transaction_log,
    ) is True
    assert len(api_calls) == 2
    assert transaction_log["reservation"]["response"]["status"] == 201
    assert transaction_log["payment"]["response"]["body"] == {"data": {"status": "paid"}}
    assert transaction_log["verification"]["confirmed"] is True
    assert transaction_log["verification"]["source"] == "payment"
    assert transaction_log["verification"]["attempts"] == []


def test_book_slot_api_trusts_successful_stripe_confirm(monkeypatch, saved_card):
    import rec_api as rec_api_mod

    def fake_rec_api(url, method="GET", body=None, jwt=""):
        if url.endswith("/reservations"):
            return 201, {
                "data": {
                    "id": "order-id",
                    "total": 400,
                    "maxCreditAdjustmentAllowed": 0,
                }
            }
        return 200, {
            "data": {"status": "pending"},
            "included": {
                "payments": [{
                    "gatewayData": {
                        "paymentIntentId": "pi_test",
                        "clientSecret": "secret",
                        "paymentMethods": [{"id": "pm_test"}],
                    },
                }],
            },
        }

    monkeypatch.setattr(rec_api_mod, "_rec_api", fake_rec_api)
    monkeypatch.setattr(rec_api_mod, "_stripe_confirm_payment_intent", lambda pi, cs, pm: (200, {"status": "succeeded"}))
    monkeypatch.setattr(
        rec_api_mod,
        "fetch_rec_my_reservations",
        lambda jwt=None: (_ for _ in ()).throw(AssertionError("should not check reservations immediately")),
    )

    transaction_log = {}
    assert rec_api_mod.book_slot_api(
        "jwt",
        date(2026, 6, 21),
        "9:00 AM",
        "5",
        transaction_log=transaction_log,
    ) is True
    assert transaction_log["stripe_confirm"]["body"]["status"] == "succeeded"
    assert transaction_log["verification"]["confirmed"] is True
    assert transaction_log["verification"]["stripe_confirmed"] is True


@pytest.mark.parametrize("credit", [0, 150])
def test_book_slot_api_selects_saved_card_before_payment(monkeypatch, credit):
    import rec_api as rec_api_mod

    confirms = []

    def fake_rec_api(url, method="GET", body=None, jwt=""):
        if url.endswith("/reservations"):
            return 201, {"data": {"id": "order-id", "total": 400, "maxCreditAdjustmentAllowed": credit}}
        if url.endswith("/payment-methods"):
            assert "user-1" in url
            return 200, {"data": [
                {"id": "bank", "displayData": {"type": "us_bank_account"}, "referenceId": "pm_bank"},
                {"id": "old", "displayData": {"type": "card"}, "archivedAt": "2026-01-01T00:00:00Z",
                 "referenceId": "pm_archived"},
                {"id": "expired", "displayData": {"type": "card"}, "expiresAt": "2020-01-01T00:00:00Z",
                 "referenceId": "pm_expired"},
                {"id": "temp", "displayData": {"type": "card"}, "isTransient": True, "referenceId": "pm_temp"},
                {"id": "cur", "displayData": {"type": "card"}, "archivedAt": None, "referenceId": "pm_saved"},
            ]}
        assert url.endswith("/orders/order-id/pay")
        expected = [{"paymentMethodType": "organization-credit", "amountCents": credit}] if credit else []
        expected.append({"paymentMethodType": "card-online", "amountCents": 400 - credit,
                         "paymentMethodId": "cur"})
        assert body["data"]["payments"] == expected
        return 200, {
            "data": {"status": "pending", "creatorUserId": "user-1"},
            "included": {"payments": ([{"gatewayData": {}}] if credit else []) + [{"gatewayData": {
                "paymentIntentId": "pi_test", "clientSecret": "secret", "paymentMethods": [],
            }}]},
        }

    def fake_confirm(pi, cs, pm):
        confirms.append((pi, cs, pm))
        return 200, {"status": "succeeded"}

    monkeypatch.setattr(rec_api_mod, "_rec_api", fake_rec_api)
    monkeypatch.setattr(rec_api_mod, "STRIPE_PUBLISHABLE_KEY", "pk_test")
    monkeypatch.setattr(rec_api_mod, "_stripe_confirm_payment_intent", fake_confirm)

    transaction_log = {}
    assert rec_api_mod.book_slot_api(
        "jwt", date(2026, 10, 25), "8:00 AM", "6",
        transaction_log=transaction_log, participant_user_id="user-1",
    ) is True
    assert confirms == [("pi_test", "secret", "pm_saved")]
    assert transaction_log["verification"]["stripe_confirmed"] is True


def test_book_slot_api_skips_payment_without_saved_card(monkeypatch):
    import rec_api as rec

    def fake_api(url, method="GET", body=None, jwt=""):
        if url.endswith("/reservations"):
            return 201, {"data": {"id": "order", "total": 400}}
        assert url.endswith("/users/user-1/payment-methods")
        return 200, {"data": []}

    monkeypatch.setattr(rec, "_rec_api", fake_api)
    log = {}
    assert not rec.book_slot_api("jwt", date(2027, 1, 2), "8:00 AM", "6", log, "user-1")
    assert "card" in log["error"]


def test_book_slot_api_pays_remaining_amount_when_total_includes_existing_items(monkeypatch):
    import rec_api as rec_api_mod

    api_calls = []

    def fake_rec_api(url, method="GET", body=None, jwt=""):
        api_calls.append((url, method, body))
        if url.endswith("/reservations"):
            return 201, {
                "data": {
                    "id": "order-id",
                    "total": 800,
                    "totalAmountRemaining": 400,
                    "maxCreditAdjustmentAllowed": 800,
                }
            }
        return 200, {"data": {"status": "succeeded"}}

    monkeypatch.setattr(rec_api_mod, "_rec_api", fake_rec_api)

    assert rec_api_mod.book_slot_api(
        "jwt",
        date(2026, 9, 26),
        "9:00 AM",
        "6",
        participant_user_id="user-1",
    ) is True

    payment_body = api_calls[1][2]
    assert payment_body == {
        "data": {
            "payments": [
                {"paymentMethodType": "organization-credit", "amountCents": 400},
            ]
        }
    }


def test_book_slot_api_rejects_unconfirmed_payment(monkeypatch, saved_card):
    import rec_api as rec_api_mod

    def fake_rec_api(url, method="GET", body=None, jwt=""):
        if url.endswith("/reservations"):
            return 201, {
                "data": {
                    "id": "order-id",
                    "total": 400,
                    "maxCreditAdjustmentAllowed": 0,
                }
            }
        return 200, {"data": {"status": "declined"}}

    monkeypatch.setattr(rec_api_mod, "_rec_api", fake_rec_api)
    monkeypatch.setattr(
        rec_api_mod,
        "fetch_rec_my_reservations",
        lambda jwt=None: (_ for _ in ()).throw(AssertionError("should not check reservations immediately")),
    )

    transaction_log = {}
    assert rec_api_mod.book_slot_api(
        "jwt",
        date(2026, 6, 21),
        "9:00 AM",
        "5",
        transaction_log=transaction_log,
    ) is False
    assert transaction_log["verification"]["confirmed"] is False
    assert transaction_log["verification"]["payment_status"] == "declined"
    assert transaction_log["verification"]["attempts"] == []


def test_book_slot_api_reconciles_pending_credit_payment_with_confirmed_booking(monkeypatch):
    import rec_api as rec_api_mod

    calls = []
    sleeps = []

    def fake_rec_api(url, method="GET", body=None, jwt="", timeout=15):
        calls.append((url, method))
        if url.endswith("/reservations"):
            return 201, {"data": {
                "id": "order-id",
                "total": 400,
                "maxCreditAdjustmentAllowed": 400,
                "items": [{
                    "id": "item-1",
                    "details": {
                        "bookingId": "booking-id",
                        "timestampRange": ["2026-11-28 08:00:00", "2026-11-28 09:00:00"],
                        "sites": [{"name": "Court 6 - Pickleball"}],
                    },
                }],
            }}
        if url.endswith("/pay"):
            return 200, {"data": {"status": "pending"}}
        booking_checks = sum(1 for called_url, _ in calls if called_url.endswith("/bookings/booking-id"))
        status = "confirmed" if booking_checks == 4 else "pending"
        return 200, {"data": {"booking": {"id": "booking-id", "status": status}}}

    monkeypatch.setattr(rec_api_mod, "_rec_api", fake_rec_api)
    monkeypatch.setattr(rec_api_mod.time, "sleep", sleeps.append)

    transaction_log = {}
    assert rec_api_mod.book_slot_api(
        "jwt", date(2026, 11, 28), "8:00 AM", "6",
        transaction_log=transaction_log, participant_user_id="user-1",
    ) is True
    assert [url for url, method in calls if url.endswith("/reservations")] == [
        "https://api.rec.us/v1/reservations"
    ]
    assert sleeps == [1.0, 1.0, 1.0]
    assert transaction_log["verification"]["confirmed"] is True
    assert transaction_log["verification"]["source"] == "booking"
    assert transaction_log["verification"]["booking_id"] == "booking-id"
    assert len(transaction_log["verification"]["attempts"]) == 4


def test_book_slot_api_rejects_pending_credit_when_booking_never_confirms(monkeypatch):
    import rec_api as rec_api_mod

    def fake_rec_api(url, method="GET", body=None, jwt="", timeout=15):
        if url.endswith("/reservations"):
            return 201, {"data": {
                "id": "order-id",
                "total": 400,
                "maxCreditAdjustmentAllowed": 400,
                "items": [{
                    "details": {
                        "bookingId": "booking-id",
                        "timestampRange": ["2026-11-28 08:00:00", "2026-11-28 09:00:00"],
                        "sites": [{"name": "Court 6 - Pickleball"}],
                    },
                }],
            }}
        if url.endswith("/pay"):
            return 200, {"data": {"status": "pending"}}
        return 200, {"data": {"booking": {"id": "booking-id", "status": "pending"}}}

    monkeypatch.setattr(rec_api_mod, "_rec_api", fake_rec_api)
    monkeypatch.setattr(rec_api_mod.time, "sleep", lambda seconds: None)

    transaction_log = {}
    assert rec_api_mod.book_slot_api(
        "jwt", date(2026, 11, 28), "8:00 AM", "6",
        transaction_log=transaction_log, participant_user_id="user-1",
    ) is False
    assert transaction_log["verification"]["confirmed"] is False
    assert len(transaction_log["verification"]["attempts"]) == 6


def test_pending_credit_reconciliation_continues_after_transport_error(monkeypatch):
    from urllib.error import URLError
    import rec_api as rec_api_mod

    booking_checks = 0

    def fake_rec_api(url, method="GET", body=None, jwt="", timeout=15):
        nonlocal booking_checks
        if url.endswith("/reservations"):
            return 201, {"data": {
                "id": "order-id", "total": 400, "maxCreditAdjustmentAllowed": 400,
                "items": [{"details": {
                    "bookingId": "booking-id",
                    "timestampRange": ["2026-11-28 08:00:00", "2026-11-28 09:00:00"],
                    "sites": [{"name": "Court 6 - Pickleball"}],
                }}],
            }}
        if url.endswith("/pay"):
            return 200, {"data": {"status": "pending"}}
        booking_checks += 1
        assert timeout == 2.0
        if booking_checks == 1:
            raise URLError("temporary timeout")
        return 200, {"data": {"booking": {
            "id": "booking-id", "status": "confirmed", "canceledAt": None,
        }}}

    monkeypatch.setattr(rec_api_mod, "_rec_api", fake_rec_api)
    monkeypatch.setattr(rec_api_mod.time, "sleep", lambda seconds: None)

    transaction_log = {}
    assert rec_api_mod.book_slot_api(
        "jwt", date(2026, 11, 28), "8:00 AM", "6",
        transaction_log=transaction_log, participant_user_id="user-1",
    ) is True
    assert booking_checks == 2
    assert "URLError" in transaction_log["verification"]["attempts"][0]["error"]


def test_pending_credit_reconciliation_rejects_canceled_booking(monkeypatch):
    import rec_api as rec_api_mod

    def fake_rec_api(url, method="GET", body=None, jwt="", timeout=15):
        if url.endswith("/reservations"):
            return 201, {"data": {
                "id": "order-id", "total": 400, "maxCreditAdjustmentAllowed": 400,
                "items": [{"details": {
                    "bookingId": "booking-id",
                    "timestampRange": ["2026-11-28 08:00:00", "2026-11-28 09:00:00"],
                    "sites": [{"name": "Court 6 - Pickleball"}],
                }}],
            }}
        if url.endswith("/pay"):
            return 200, {"data": {"status": "pending"}}
        return 200, {"data": {"booking": {
            "id": "booking-id", "status": "confirmed", "canceledAt": "2026-11-14T16:00:08Z",
        }}}

    monkeypatch.setattr(rec_api_mod, "_rec_api", fake_rec_api)
    monkeypatch.setattr(rec_api_mod.time, "sleep", lambda seconds: None)

    transaction_log = {}
    assert rec_api_mod.book_slot_api(
        "jwt", date(2026, 11, 28), "8:00 AM", "6",
        transaction_log=transaction_log, participant_user_id="user-1",
    ) is False
    assert transaction_log["verification"]["confirmed"] is False
    assert all(attempt["canceled_at"] for attempt in transaction_log["verification"]["attempts"])


def test_free_pending_order_does_not_enter_credit_reconciliation(monkeypatch):
    import rec_api as rec_api_mod

    calls = []

    def fake_rec_api(url, method="GET", body=None, jwt="", timeout=15):
        calls.append(url)
        if url.endswith("/reservations"):
            return 201, {"data": {
                "id": "order-id", "total": 0, "maxCreditAdjustmentAllowed": 0,
                "items": [{"details": {
                    "bookingId": "booking-id",
                    "timestampRange": ["2026-11-28 08:00:00", "2026-11-28 09:00:00"],
                    "sites": [{"name": "Court 6 - Pickleball"}],
                }}],
            }}
        return 200, {"data": {"status": "pending"}}

    monkeypatch.setattr(rec_api_mod, "_rec_api", fake_rec_api)

    assert rec_api_mod.book_slot_api(
        "jwt", date(2026, 11, 28), "8:00 AM", "6", participant_user_id="user-1",
    ) is False
    assert not any("/bookings/" in url for url in calls)


def test_handle_force_book_scans_auto_book_slots_and_applies_bookings(monkeypatch):
    import json
    import routes as routes_mod

    state = {
        "auto_book_slots": [{"date": "2026-08-25", "time": "9:00 AM", "count": 1}],
        "availability": {},
        "my_reservations": [],
    }
    saved = []
    scan_calls = []
    applied = []
    notified = []

    monkeypatch.setattr(routes_mod, "AUTO_BOOKING_ENABLED", True)
    monkeypatch.setattr(routes_mod, "date", type("FixedDate", (date,), {
        "today": classmethod(lambda cls: cls(2026, 7, 19)),
    }))
    monkeypatch.setattr(routes_mod, "_auto_book_time_map", lambda slots: {"2026-08-25": ["9:00 AM"]})
    monkeypatch.setattr(routes_mod, "load_state", lambda: state)
    monkeypatch.setattr(routes_mod, "save_state", lambda value: saved.append(value.copy()))

    def fake_api_scan(target_times_by_date=None, auto_book_slots=None, detailed_log=None):
        scan_calls.append((target_times_by_date, auto_book_slots))
        if detailed_log is not None:
            detailed_log.append({"date": "2026-08-25", "time": "9:00 AM", "result": "booked"})
        return (
            {"2026-08-25": {"9:00 AM": {"6": False, "4": True, "5": False}}},
            [{"date": "2026-08-25", "time": "9:00 AM", "court": "6"}],
        )

    monkeypatch.setattr(routes_mod, "_api_scan", fake_api_scan)
    monkeypatch.setattr(routes_mod, "_apply_booked_slots", lambda st, slots: applied.extend(slots))
    monkeypatch.setattr(routes_mod, "_notify_booked_slots", lambda slots: notified.extend(slots))
    monkeypatch.setattr(routes_mod, "sync_rec_my_reservations", lambda st: True)

    response = routes_mod.handle_force_book({})
    body = json.loads(response["body"])

    assert response["statusCode"] == 200
    assert scan_calls == [
        (
            {"2026-08-25": ["9:00 AM"]},
            [{"date": "2026-08-25", "time": "9:00 AM", "count": 1}],
        )
    ]
    assert applied == [{"date": "2026-08-25", "time": "9:00 AM", "court": "6"}]
    assert notified == applied
    assert body["booked_slots"] == applied
    assert body["attempt_log"] == [{"date": "2026-08-25", "time": "9:00 AM", "result": "booked"}]
    assert saved[-1]["availability"]["2026-08-25"]["9:00 AM"] == {"6": False, "4": True, "5": False}


def test_handle_cancel_reservation_calls_rec_cancel_and_syncs(monkeypatch):
    import json
    import routes as routes_mod

    state = {
        "my_reservations": [
            {
                "date": "2026-07-25",
                "time": "9:00 AM",
                "court": "6",
                "account_index": 2,
                "account_email": "two@example.com",
                "booking_id": "booking-2",
                "reservation_id": "reservation-2",
                "facility_rental_id": "facility-2",
            }
        ],
    }
    saved = []
    cancel_calls = []
    sync_calls = []
    calendar_deletes = []

    def fake_sync(st):
        sync_calls.append(len(sync_calls) + 1)
        if len(sync_calls) == 2:
            st["my_reservations"] = []
            st["my_reservations_synced_at"] = "2026-07-19T12:00:00.000Z"
        return True

    def fake_cancel(jwt, booking_id, transaction_log=None):
        cancel_calls.append((jwt, booking_id))
        if transaction_log is not None:
            transaction_log["cancel"] = {"response": {"status": 200}}
        return True, {"data": {"id": booking_id, "status": "canceled"}}

    monkeypatch.setattr(routes_mod, "load_state", lambda: state)
    monkeypatch.setattr(routes_mod, "save_state", lambda value: saved.append(json.loads(json.dumps(value))))
    monkeypatch.setattr(routes_mod, "sync_rec_my_reservations", fake_sync)
    monkeypatch.setattr(
        routes_mod,
        "_configured_rec_accounts",
        lambda: [{"index": 2, "email": "two@example.com", "password": "pw"}],
    )
    monkeypatch.setattr(routes_mod, "_get_cached_jwt", lambda st, account_index: "jwt-2")
    monkeypatch.setattr(routes_mod, "cancel_booking_api", fake_cancel)
    monkeypatch.setattr(routes_mod, "enqueue_calendar_event_delete", lambda slot: calendar_deletes.append(slot.copy()))

    response = routes_mod.handle_cancel_reservation({
        "body": json.dumps({
            "date": "2026-07-25",
            "time": "9:00 AM",
            "court": "6",
            "account_index": 2,
            "booking_id": "booking-2",
        })
    })
    body = json.loads(response["body"])

    assert response["statusCode"] == 200
    assert cancel_calls == [("jwt-2", "booking-2")]
    assert sync_calls == [1, 2]
    assert body["ok"] is True
    assert body["slot"]["booking_id"] == "booking-2"
    assert calendar_deletes == [{
        "date": "2026-07-25",
        "time": "9:00 AM",
        "court": "6",
        "account_index": 2,
        "account_email": "two@example.com",
        "booking_id": "booking-2",
        "reservation_id": "reservation-2",
        "facility_rental_id": "facility-2",
    }]
    assert saved[-1]["my_reservations"] == []


def test_with_weekday_dates_adds_weekday_to_iso_dates():
    message = "2026-06-01 9:00 AM and 2026-06-06 8:00 AM"
    assert with_weekday_dates(message) == (
        "2026-06-01 (Monday) 9:00 AM and 2026-06-06 (Saturday) 8:00 AM"
    )


def test_with_weekday_dates_leaves_invalid_dates_and_timestamps():
    message = "Bad 2026-02-31; stamp 2026-06-01T15:00:00Z"
    assert with_weekday_dates(message) == message


def test_with_weekday_dates_does_not_duplicate_existing_weekday():
    message = "2026-06-01 (Monday), 2026-06-01 Monday, Monday 2026-06-01"
    assert with_weekday_dates(message) == message


# ── calendar_sync ─────────────────────────────────────────────────────────────

def test_calendar_event_id_is_stable():
    slot = {"date": "2026-06-01", "time": "9:00 AM", "court": "6"}
    assert _calendar_event_id(slot) == _calendar_event_id(dict(slot))


def test_calendar_event_body_uses_one_hour_pt_slot():
    slot = {"date": "2026-06-01", "time": "9:00 AM", "court": "6"}
    body = _calendar_event_body(slot)
    assert body["action"] == "create"
    assert body["summary"] == "Pickleball Court 6"
    assert body["start_iso"] == "2026-06-01T09:00:00-07:00"
    assert body["end_iso"] == "2026-06-01T10:00:00-07:00"
    assert body["time_zone"] == "America/Los_Angeles"


def test_calendar_delete_body_targets_same_source_id():
    slot = {"date": "2026-06-01", "time": "9:00 AM", "court": "6"}
    body = _calendar_delete_body(slot)
    assert body["action"] == "delete"
    assert body["source_id"] == _calendar_event_id(slot)
    assert body["start_iso"] == "2026-06-01T09:00:00-07:00"
    assert body["end_iso"] == "2026-06-01T10:00:00-07:00"


def test_calendar_event_body_invites_configured_attendees(monkeypatch):
    monkeypatch.setenv("GOOGLE_CALENDAR_ATTENDEES", "player1@example.com")
    slot = {"date": "2026-06-01", "time": "9:00 AM", "court": "6"}
    body = _calendar_event_body(slot)
    assert body["attendees"] == ["player1@example.com"]


def test_calendar_event_body_includes_apps_script_secret(monkeypatch):
    monkeypatch.setenv("GOOGLE_APPS_SCRIPT_SECRET", "test-secret")
    slot = {"date": "2026-06-01", "time": "9:00 AM", "court": "6"}
    body = _calendar_event_body(slot)
    assert body["secret"] == "test-secret"


# ── scheduler ─────────────────────────────────────────────────────────────────

def test_release_probe_session_blind_books_weekend_target_and_persists_log(monkeypatch):
    import copy
    import scheduler as scheduler_mod
    from config import PT

    class FixedDateTime(datetime):
        calls = 0

        @classmethod
        def now(cls, tz=None):
            cls.calls += 1
            if cls.calls <= 2:
                value = datetime(2026, 5, 30, 7, 58, 0, tzinfo=PT)
            else:
                value = datetime(2026, 5, 30, 8, 2, 1, tzinfo=PT)
            return value.astimezone(tz) if tz is not None else value

    state = {
        "cached_jwt": "jwt",
        "cached_jwt_expires_at": "2026-05-30T16:30:00.000Z",
        "my_reservations": [],
        "auto_book_slots": [
            {"date": "2026-06-13", "time": "8:00 AM"},
            {"date": "2026-06-13", "time": "9:00 AM"},
        ],
        "release_probe_log": [],
        "app_booking_log": [],
    }
    saved_states = []
    book_calls = []

    def fake_save_state(value):
        snapshot = copy.deepcopy(value)
        state.clear()
        state.update(snapshot)
        saved_states.append(snapshot)

    monkeypatch.setattr(scheduler_mod, "datetime", FixedDateTime)
    monkeypatch.setattr(scheduler_mod, "load_state", lambda: state)
    monkeypatch.setattr(scheduler_mod, "save_state", fake_save_state)
    monkeypatch.setattr(
        scheduler_mod,
        "_rec_booking_sessions",
        lambda st: [
            {"account_index": 1, "jwt": "jwt-1", "participant_user_id": "user-1"},
            {"account_index": 2, "jwt": "jwt-2", "participant_user_id": "user-2"},
        ],
    )
    monkeypatch.setattr(scheduler_mod, "_get_cached_jwt", lambda value: "jwt")
    monkeypatch.setattr(scheduler_mod, "_firebase_login", lambda: (_ for _ in ()).throw(AssertionError("login should not run")))
    monkeypatch.setattr(scheduler_mod, "_apply_booked_slots", lambda st, booked: None)
    monkeypatch.setattr(scheduler_mod, "_notify_booked_slots", lambda booked: None)
    monkeypatch.setattr(scheduler_mod, "_enqueue_work", lambda *args, **kwargs: False)
    monkeypatch.setattr(scheduler_mod, "send_telegram", lambda msg: None)
    monkeypatch.setattr(scheduler_mod.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(scheduler_mod, "_api_scan", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("probe scan should not run")))

    def fake_book_slot(jwt, slot_date, time_text, court, transaction_log=None, participant_user_id=None):
        book_calls.append((jwt, participant_user_id, slot_date.isoformat(), time_text, court))
        transaction_log["payment"] = {"response": {"status": 200}}
        transaction_log["verification"] = {"confirmed": True}
        state["my_reservations"].append({
            "date": slot_date.isoformat(),
            "time": time_text,
            "court": court,
        })
        return True

    monkeypatch.setattr(
        scheduler_mod,
        "book_slot_api",
        fake_book_slot,
    )

    scheduler_mod._run_release_probe_session()

    assert set(book_calls) == {
        ("jwt-1", "user-1", "2026-06-13", "8:00 AM", "6"),
        ("jwt-2", "user-2", "2026-06-13", "9:00 AM", "6"),
    }
    assert saved_states[-1]["last_release_probe_session"] is not None
    booked_entries = [
        entry for entry in saved_states[-1]["release_probe_log"]
        if entry.get("phase") == "burst" and entry.get("result") == "booked"
    ]
    assert sorted(entry["booked"][0] for entry in booked_entries) == [
        "2026-06-13 8:00 AM Court 6",
        "2026-06-13 9:00 AM Court 6",
    ]
    assert any(
        entry.get("phase") == "burst"
        and entry.get("booked") == [
            "2026-06-13 8:00 AM Court 6",
        ]
        and entry.get("booking_attempts")
        and entry["booking_attempts"][0]["transaction"]["verification"]["confirmed"] is True
        and entry.get("targets")
        for entry in saved_states[-1]["release_probe_log"]
    )


def test_release_probe_session_blind_books_entire_two_minute_window(monkeypatch):
    import copy
    import scheduler as scheduler_mod
    from config import PT

    class FixedDateTime(datetime):
        calls = 0

        @classmethod
        def now(cls, tz=None):
            cls.calls += 1
            if cls.calls == 1:
                value = datetime(2026, 5, 30, 7, 58, 0, tzinfo=PT)
            elif cls.calls == 2:
                value = datetime(2026, 5, 30, 8, 0, 10, tzinfo=PT)
            else:
                value = datetime(2026, 5, 30, 8, 2, 1, tzinfo=PT)
            return value.astimezone(tz) if tz is not None else value

    state = {
        "cached_jwt": "jwt",
        "cached_jwt_expires_at": "2026-05-30T16:30:00.000Z",
        "my_reservations": [],
        "auto_book_slots": [
            {"date": "2026-06-13", "time": "8:00 AM"},
            {"date": "2026-06-13", "time": "9:00 AM"},
        ],
        "release_probe_log": [],
        "app_booking_log": [],
        "auto_book_failures": [],
    }
    saved_states = []
    book_calls = []

    def fake_save_state(value):
        snapshot = copy.deepcopy(value)
        state.clear()
        state.update(snapshot)
        saved_states.append(snapshot)

    monkeypatch.setattr(scheduler_mod, "datetime", FixedDateTime)
    monkeypatch.setattr(scheduler_mod, "load_state", lambda: state)
    monkeypatch.setattr(scheduler_mod, "save_state", fake_save_state)
    monkeypatch.setattr(
        scheduler_mod,
        "_rec_booking_sessions",
        lambda st: [{"account_index": 1, "jwt": "jwt-1", "participant_user_id": "user-1"}],
    )
    monkeypatch.setattr(scheduler_mod, "_get_cached_jwt", lambda value: "jwt")
    monkeypatch.setattr(scheduler_mod, "_firebase_login", lambda: (_ for _ in ()).throw(AssertionError("login should not run")))
    monkeypatch.setattr(scheduler_mod, "_apply_booked_slots", lambda st, booked: None)
    monkeypatch.setattr(scheduler_mod, "_notify_booked_slots", lambda booked: None)
    monkeypatch.setattr(scheduler_mod, "_enqueue_work", lambda *args, **kwargs: False)
    monkeypatch.setattr(scheduler_mod, "send_telegram", lambda msg: None)
    monkeypatch.setattr(scheduler_mod.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(scheduler_mod, "_api_scan", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("probe scan should not run")))

    def fake_book_slot(jwt, slot_date, time_text, court, transaction_log=None, participant_user_id=None):
        book_calls.append((slot_date.isoformat(), time_text, court))
        transaction_log["reservation"] = {"response": {"status": 409}}
        return False

    monkeypatch.setattr(scheduler_mod, "book_slot_api", fake_book_slot)

    scheduler_mod._run_release_probe_session()

    assert len(book_calls) == 24
    assert book_calls[:6] == [
        ("2026-06-13", "8:00 AM", "6"),
        ("2026-06-13", "9:00 AM", "6"),
        ("2026-06-13", "8:00 AM", "4"),
        ("2026-06-13", "9:00 AM", "4"),
        ("2026-06-13", "8:00 AM", "5"),
        ("2026-06-13", "9:00 AM", "5"),
    ]
    assert book_calls[6:12] == [
        ("2026-06-13", "8:00 AM", "6"),
        ("2026-06-13", "9:00 AM", "6"),
        ("2026-06-13", "8:00 AM", "4"),
        ("2026-06-13", "9:00 AM", "4"),
        ("2026-06-13", "8:00 AM", "5"),
        ("2026-06-13", "9:00 AM", "5"),
    ]
    burst_failures = [
        entry for entry in saved_states[-1]["release_probe_log"]
        if entry.get("phase") == "burst" and entry.get("result") == "failed"
    ]
    assert len(burst_failures) == 4


def test_weekend_late_probe_uses_blind_booking(monkeypatch):
    import copy
    import scheduler as scheduler_mod

    state = {
        "my_reservations": [],
        "app_booking_log": [],
        "auto_book_failures": [],
    }
    saved_states = []
    book_calls = []

    def fake_save_state(value):
        snapshot = copy.deepcopy(value)
        state.clear()
        state.update(snapshot)
        saved_states.append(snapshot)

    monkeypatch.setattr(scheduler_mod, "load_state", lambda: state)
    monkeypatch.setattr(scheduler_mod, "save_state", fake_save_state)
    monkeypatch.setattr(
        scheduler_mod,
        "_rec_booking_sessions",
        lambda st: [{"account_index": 1, "jwt": "jwt-1", "participant_user_id": "user-1"}],
    )
    monkeypatch.setattr(scheduler_mod, "_apply_booked_slots", lambda st, booked: None)
    monkeypatch.setattr(scheduler_mod, "_notify_booked_slots", lambda booked: None)
    monkeypatch.setattr(scheduler_mod.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(scheduler_mod, "_api_scan", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("late retry should not scan")))

    def fake_book_slot(jwt, slot_date, time_text, court, transaction_log=None, participant_user_id=None):
        book_calls.append((jwt, participant_user_id, slot_date.isoformat(), time_text, court))
        return len(book_calls) == 1

    monkeypatch.setattr(scheduler_mod, "book_slot_api", fake_book_slot)

    scheduler_mod._run_weekend_late_probes("2026-06-13", "9:00 AM")

    assert book_calls == [("jwt-1", "user-1", "2026-06-13", "9:00 AM", "6")]
    assert saved_states[-1]["app_booking_log"][0]["date"] == "2026-06-13"


def test_release_probe_session_skips_weekday_before_login(monkeypatch):
    import scheduler as scheduler_mod
    from config import PT

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = datetime(2026, 6, 8, 7, 58, 0, tzinfo=PT)
            return value.astimezone(tz) if tz is not None else value

    monkeypatch.setattr(scheduler_mod, "datetime", FixedDateTime)
    monkeypatch.setattr(
        scheduler_mod,
        "load_state",
        lambda: (_ for _ in ()).throw(AssertionError("state should not be loaded")),
    )
    monkeypatch.setattr(
        scheduler_mod,
        "_firebase_login",
        lambda: (_ for _ in ()).throw(AssertionError("login should not run")),
    )
    monkeypatch.setattr(
        scheduler_mod,
        "send_telegram",
        lambda text: (_ for _ in ()).throw(AssertionError("message should not be sent")),
    )

    scheduler_mod._run_release_probe_session()


def test_release_probe_session_skips_when_no_weekend_targets_checked(monkeypatch):
    """Empty auto_book_slots for the target weekend must never fall back to a
    hardcoded default — it means the user decided not to book that weekend."""
    import scheduler as scheduler_mod
    from config import PT

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = datetime(2026, 5, 30, 7, 58, 0, tzinfo=PT)
            return value.astimezone(tz) if tz is not None else value

    state = {
        "auto_book_slots": [{"date": "2026-06-20", "time": "9:00 AM"}],  # a different date
        "release_probe_log": [],
    }

    monkeypatch.setattr(scheduler_mod, "datetime", FixedDateTime)
    monkeypatch.setattr(scheduler_mod, "load_state", lambda: state)
    monkeypatch.setattr(
        scheduler_mod,
        "_rec_booking_sessions",
        lambda st: (_ for _ in ()).throw(AssertionError("should not log in")),
    )
    monkeypatch.setattr(
        scheduler_mod,
        "book_slot_api",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not book anything")),
    )

    scheduler_mod._run_release_probe_session()


def test_booking_agent_weekday_report_is_short_and_skips_model(monkeypatch):
    import booking_agent as booking_agent_mod
    from config import PT

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = datetime(2026, 6, 8, 8, 30, 0, tzinfo=PT)
            return value.astimezone(tz) if tz is not None else value

    messages = []
    monkeypatch.setattr(booking_agent_mod, "datetime", FixedDateTime)
    monkeypatch.setattr(booking_agent_mod, "load_state", lambda: {"app_booking_log": []})
    monkeypatch.setattr(booking_agent_mod, "send_telegram", messages.append)
    monkeypatch.setattr(
        booking_agent_mod.anthropic,
        "Anthropic",
        lambda: (_ for _ in ()).throw(AssertionError("model should not run")),
    )

    assert booking_agent_mod.run_agent("report") is True
    assert messages == []


def test_booking_agent_prep_skips_model_when_nothing_actionable(monkeypatch):
    """When every visible future weekend is already prefilled or blocked and
    there is no imminent release target, prep must not spend a model call."""
    import booking_agent as booking_agent_mod
    from config import PT

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = datetime(2026, 6, 9, 7, 30, 0, tzinfo=PT)  # a Tuesday
            return value.astimezone(tz) if tz is not None else value

    class FixedDate(date):
        @classmethod
        def today(cls):
            return date(2026, 6, 9)

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(booking_agent_mod, "datetime", FixedDateTime)
    monkeypatch.setattr(booking_agent_mod, "date", FixedDate)
    monkeypatch.setattr(booking_agent_mod, "load_state", lambda: {
        "auto_book_slots": [],
        "watched_slots": [],
        "weekend_target_prefilled_dates": [
            "2026-06-13", "2026-06-14",
            "2026-06-20", "2026-06-21",
            "2026-06-27",
        ],
        "blocked_days": ["2026-06-28"],
        "booking_history": [],
    })
    monkeypatch.setattr(
        booking_agent_mod.anthropic,
        "Anthropic",
        lambda: (_ for _ in ()).throw(AssertionError("model should not run")),
    )

    assert booking_agent_mod.run_agent("prep") is True


def test_saturday_of_returns_the_weekends_saturday():
    import booking_agent as booking_agent_mod

    saturday = date(2026, 6, 13)
    sunday = date(2026, 6, 14)
    assert booking_agent_mod._saturday_of(saturday) == saturday
    assert booking_agent_mod._saturday_of(sunday) == saturday


def test_weekend_is_holiday_adjacent_true_for_july_4th_weekend():
    import booking_agent as booking_agent_mod

    # 2026-07-04 is a Saturday.
    assert booking_agent_mod._weekend_is_holiday_adjacent(date(2026, 7, 4)) is True


def test_weekend_is_holiday_adjacent_false_for_ordinary_weekend():
    import booking_agent as booking_agent_mod

    assert booking_agent_mod._weekend_is_holiday_adjacent(date(2026, 6, 13)) is False


def test_get_prep_context_flags_candidates_and_imminent_target(monkeypatch):
    import booking_agent as booking_agent_mod
    from config import PT

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = datetime(2026, 6, 13, 7, 30, 0, tzinfo=PT)  # a Saturday
            return value.astimezone(tz) if tz is not None else value

    class FixedDate(date):
        @classmethod
        def today(cls):
            return date(2026, 6, 13)

    state = {
        "auto_book_slots": [{"date": "2026-06-28", "time": "9:00 AM"}],  # +15 days, a Sunday
        "watched_slots": [],
        "weekend_target_prefilled_dates": ["2026-07-04"],  # +21 days, already prefilled
        "booking_history": [],
    }

    monkeypatch.setattr(booking_agent_mod, "datetime", FixedDateTime)
    monkeypatch.setattr(booking_agent_mod, "date", FixedDate)
    monkeypatch.setattr(booking_agent_mod, "load_state", lambda: state)

    context = booking_agent_mod._get_prep_context()

    by_date = {c["date"]: c for c in context["candidates"]}
    assert by_date["2026-07-04"]["already_prefilled"] is True
    assert by_date["2026-07-04"]["is_holiday_adjacent"] is True  # July 4th weekend
    assert by_date["2026-07-05"]["already_prefilled"] is False

    assert context["imminent_target"]["date"] == "2026-06-28"
    assert context["imminent_target"]["checked_auto_book_times"] == ["9:00 AM"]
    assert context["imminent_target"]["nothing_queued"] is False


def test_get_prep_context_covers_visible_calendar_and_skips_blocked(monkeypatch):
    import booking_agent as booking_agent_mod
    from config import PT

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = datetime(2026, 6, 13, 7, 30, 0, tzinfo=PT)  # a Saturday
            return value.astimezone(tz) if tz is not None else value

    class FixedDate(date):
        @classmethod
        def today(cls):
            return date(2026, 6, 13)

    state = {
        "auto_book_slots": [],
        "watched_slots": [],
        "weekend_target_prefilled_dates": ["2026-06-14", "2026-06-20"],
        "blocked_days": ["2026-06-21", "2026-07-11"],
        "extra_lookahead_days": 7,  # visible offsets 1..29 -> through 2026-07-12
        "booking_history": [],
    }

    monkeypatch.setattr(booking_agent_mod, "datetime", FixedDateTime)
    monkeypatch.setattr(booking_agent_mod, "date", FixedDate)
    monkeypatch.setattr(booking_agent_mod, "load_state", lambda: state)

    context = booking_agent_mod._get_prep_context()
    dates = [c["date"] for c in context["candidates"]]

    assert "2026-06-13" not in dates  # today excluded
    assert "2026-06-21" not in dates  # blocked excluded
    assert "2026-07-11" not in dates  # blocked in extra week excluded
    assert dates == [
        "2026-06-14",
        "2026-06-20",
        "2026-06-27",
        "2026-06-28",
        "2026-07-04",
        "2026-07-05",
        "2026-07-12",  # +29 days, visible via extra_lookahead_days
    ]
    by_date = {c["date"]: c for c in context["candidates"]}
    assert by_date["2026-06-14"]["already_prefilled"] is True
    assert by_date["2026-07-12"]["already_prefilled"] is False


def test_set_weekend_targets_tool_writes_and_refuses_to_overwrite(monkeypatch):
    import booking_agent as booking_agent_mod

    state = {"auto_book_slots": [], "watched_slots": [], "weekend_target_prefilled_dates": []}
    monkeypatch.setattr(booking_agent_mod, "load_state", lambda: state)
    monkeypatch.setattr(booking_agent_mod, "save_state", lambda s: state.update(s))

    result = booking_agent_mod._set_weekend_targets_tool({
        "date": "2026-06-13",
        "auto_book_times": ["8:00 AM", "9:00 AM", "10:00 AM"],
        "watch_times": [],
    })
    assert result["ok"] is True
    assert len(state["auto_book_slots"]) == 3

    # Second call for the same date must be a no-op, even with different args.
    result2 = booking_agent_mod._set_weekend_targets_tool({
        "date": "2026-06-13",
        "auto_book_times": [],
        "watch_times": ["8:00 AM", "9:00 AM", "10:00 AM"],
    })
    assert result2["ok"] is False
    assert len(state["auto_book_slots"]) == 3  # unchanged


def test_weekday_report_includes_booking_made_today():
    import booking_agent as booking_agent_mod
    from config import PT

    now_pt = datetime(2026, 6, 8, 8, 30, 0, tzinfo=PT)
    state = {
        "app_booking_log": [
            {
                "booked_at": "2026-06-08T15:01:00+00:00",
                "date": "2026-06-22",
                "time": "9:00 AM",
                "court": "6",
            },
            {
                "booked_at": "2026-06-07T15:01:00+00:00",
                "date": "2026-06-21",
                "time": "9:00 AM",
                "court": "4",
            },
        ]
    }

    assert booking_agent_mod._weekday_report_text(state, now_pt) == (
        "Booked: Court 6 2026-06-22 9:00 AM."
    )


def test_should_run_scheduled_tick_1h():
    state = {"scan_interval_hours": 1.0}
    # Should run at the top of any hour
    now = datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc)
    assert _should_run_scheduled_tick(state, now) is True
    # Should not run at :15
    now2 = datetime(2026, 5, 1, 10, 15, tzinfo=timezone.utc)
    assert _should_run_scheduled_tick(state, now2) is False


def test_should_run_scheduled_tick_30m():
    state = {"scan_interval_hours": 0.5}
    assert _should_run_scheduled_tick(state, datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc)) is True
    assert _should_run_scheduled_tick(state, datetime(2026, 5, 1, 10, 30, tzinfo=timezone.utc)) is True
    assert _should_run_scheduled_tick(state, datetime(2026, 5, 1, 10, 15, tzinfo=timezone.utc)) is False


def test_should_run_scheduled_tick_sub_15m():
    state = {"scan_interval_hours": 0.1}
    # Always true for sub-15min intervals
    assert _should_run_scheduled_tick(state, datetime(2026, 5, 1, 10, 7, tzinfo=timezone.utc)) is True


def test_should_run_scheduled_tick_daily_fires_only_at_10pm_pt():
    from config import PT

    state = {"scan_interval_hours": 24.0}
    assert _should_run_scheduled_tick(state, datetime(2026, 5, 1, 22, 0, tzinfo=PT)) is True
    assert _should_run_scheduled_tick(state, datetime(2026, 5, 1, 22, 15, tzinfo=PT)) is False
    assert _should_run_scheduled_tick(state, datetime(2026, 5, 1, 9, 0, tzinfo=PT)) is False
    # Same instant expressed in UTC must still resolve to 10 PM PT.
    assert _should_run_scheduled_tick(state, datetime(2026, 5, 1, 22, 0, tzinfo=PT).astimezone(timezone.utc)) is True


def test_effective_scan_interval_speeds_up_when_checklist_nonempty():
    empty_state = {"scan_interval_hours": 24.0, "watched_slots": [], "auto_book_slots": []}
    assert _effective_scan_interval_hours(empty_state) == 24.0

    watched_state = {
        "scan_interval_hours": 24.0,
        "watched_slots": [{"date": "2099-10-17", "time": "9:00 AM", "court": "6"}],
        "auto_book_slots": [],
    }
    assert _effective_scan_interval_hours(watched_state) == 2.0

    auto_book_state = {
        "scan_interval_hours": 24.0,
        "watched_slots": [],
        "auto_book_slots": [{"date": "2099-10-17", "time": "9:00 AM"}],
    }
    assert _effective_scan_interval_hours(auto_book_state) == 2.0

    # A manual setting already faster than the active ceiling is left alone.
    fast_state = {
        "scan_interval_hours": 1.0,
        "watched_slots": [{"date": "2099-10-17", "time": "9:00 AM", "court": "6"}],
        "auto_book_slots": [],
    }
    assert _effective_scan_interval_hours(fast_state) == 1.0


def test_should_run_scheduled_tick_speeds_up_to_2h_when_watching():
    from config import PT

    state = {
        "scan_interval_hours": 24.0,
        "watched_slots": [{"date": "2099-10-17", "time": "9:00 AM", "court": "6"}],
        "auto_book_slots": [],
    }
    # Would only fire at 10 PM PT if still daily; with something watched it
    # must follow the every-2-hours cadence instead.
    assert _should_run_scheduled_tick(state, datetime(2026, 5, 1, 8, 0, tzinfo=PT)) is True
    assert _should_run_scheduled_tick(state, datetime(2026, 5, 1, 9, 0, tzinfo=PT)) is False
    assert _should_run_scheduled_tick(state, datetime(2026, 5, 1, 10, 0, tzinfo=PT)) is True


def test_booking_history_records_synced_reservations():
    import state as state_mod

    state = {
        "my_reservations": [
            {"date": "2026-08-15", "time": "9:00 AM", "court": "6", "account_index": 1},
            {"date": "2026-08-15", "time": "9:00 AM", "court": "6", "account_index": 1},
        ],
    }

    assert state_mod.record_booking_history_from_reservations(state) is True
    assert state["booking_history"] == [
        {
            "date": "2026-08-15",
            "weekday": "Saturday",
            "time": "9:00 AM",
            "court": "6",
            "source": "rec_us_sync",
            "first_seen_at": state["booking_history"][0]["first_seen_at"],
            "last_seen_at": state["booking_history"][0]["last_seen_at"],
            "account_index": "1",
        }
    ]


# ── browser ───────────────────────────────────────────────────────────────────

def test_browser_args_single_process_only_off_macos(monkeypatch):
    import browser

    monkeypatch.setattr(browser.sys, "platform", "darwin")
    assert "--single-process" not in browser._browser_args()
    monkeypatch.setattr(browser.sys, "platform", "linux")
    assert "--single-process" in browser._browser_args()


def test_fetch_availability_map_closes_browser_on_error(monkeypatch):
    import asyncio
    import browser

    closed = []

    class FakePage:
        async def goto(self, *args, **kwargs):
            raise RuntimeError("navigation failed")

    class FakeBrowser:
        async def close(self):
            closed.append(True)

    class FakePlaywright:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    async def fake_new_page(pw):
        return FakeBrowser(), None, FakePage()

    monkeypatch.setattr(browser, "async_playwright", lambda: FakePlaywright())
    monkeypatch.setattr(browser, "_new_page", fake_new_page)

    with pytest.raises(RuntimeError):
        asyncio.run(browser.fetch_availability_map([date(2026, 8, 15)]))
    assert closed == [True]


# ── failure alerts ────────────────────────────────────────────────────────────

def test_run_agent_sends_telegram_when_model_call_fails(monkeypatch):
    import booking_agent

    sent = []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(booking_agent, "send_telegram", sent.append)
    monkeypatch.setattr(booking_agent, "_prefill_defaults_without_model", lambda: None)
    monkeypatch.setattr(
        booking_agent, "_get_prep_context",
        lambda: {"today": "2026-10-30", "candidates": [{"already_prefilled": False}], "imminent_target": None},
    )

    class FailingClient:
        class messages:
            @staticmethod
            def create(**kwargs):
                raise RuntimeError("credit balance is too low")

    monkeypatch.setattr(booking_agent.anthropic, "Anthropic", lambda: FailingClient)

    booking_agent.run_agent("prep")
    assert len(sent) == 1
    assert "prep" in sent[0] and "credit balance is too low" in sent[0]


def test_anthropic_credit_check_succeeds_silently(monkeypatch):
    import booking_agent

    calls = []
    sent = []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(booking_agent, "send_telegram", sent.append)

    class Client:
        class messages:
            @staticmethod
            def create(**kwargs):
                calls.append(kwargs)

    monkeypatch.setattr(booking_agent.anthropic, "Anthropic", lambda **kwargs: Client)

    assert booking_agent.run_agent("credit_check") is True
    assert len(calls) == 1
    assert calls[0]["max_tokens"] == 1
    assert sent == []


def test_anthropic_credit_check_warns_the_evening_before(monkeypatch):
    import booking_agent

    sent = []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(booking_agent, "send_telegram", sent.append)

    class FailingClient:
        class messages:
            @staticmethod
            def create(**kwargs):
                raise RuntimeError("credit balance is too low")

    monkeypatch.setattr(booking_agent.anthropic, "Anthropic", lambda **kwargs: FailingClient)

    assert booking_agent.run_agent("credit_check") is False
    assert len(sent) == 1
    assert "credit check failed tonight" in sent[0]
    assert "before tomorrow morning's booking-agent run" in sent[0]
    assert "credit balance is too low" in sent[0]


def test_anthropic_credit_check_warns_when_api_key_is_missing(monkeypatch):
    import booking_agent

    sent = []
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(booking_agent, "send_telegram", sent.append)

    assert booking_agent.run_agent("credit_check") is False
    assert len(sent) == 1
    assert "API_KEY is not set" in sent[0]


def test_anthropic_credit_check_raises_when_warning_cannot_be_delivered(monkeypatch):
    import booking_agent

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    def fail_to_send(text):
        raise RuntimeError("Telegram unavailable")

    monkeypatch.setattr(booking_agent, "send_telegram", fail_to_send)

    with pytest.raises(RuntimeError, match="Telegram unavailable"):
        booking_agent.run_agent("credit_check")


def test_anthropic_credit_check_schedule_runs_friday_and_saturday_evenings():
    from pathlib import Path

    template = (Path(__file__).resolve().parents[1] / "infra" / "pickleball-monitor.yaml").read_text()
    rule = template.split("  AnthropicCreditCheckRule:", 1)[1].split("\n  ReleaseProbeQueueRule:", 1)[0]
    assert "ScheduleExpression: cron(0 3 ? * SAT,SUN *)" in rule
    assert 'Input: \'{"_booking_agent":true,"phase":"credit_check"}\'' in rule


def test_release_session_sends_telegram_when_no_release_targets(monkeypatch):
    import scheduler

    sent = []
    fake_now = datetime(2026, 10, 24, 7, 58, tzinfo=scheduler.PT)

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fake_now

    monkeypatch.setattr(scheduler, "AUTO_BOOKING_ENABLED", True)
    monkeypatch.setattr(scheduler, "datetime", FakeDatetime)
    monkeypatch.setattr(scheduler, "load_state", lambda: {})
    monkeypatch.setattr(scheduler, "_weekend_release_booking_times", lambda d, s: ())
    monkeypatch.setattr(scheduler, "send_telegram", sent.append)

    scheduler._run_release_probe_session()
    assert len(sent) == 1
    assert "2026-11-07" in sent[0]


def test_run_agent_prep_prefills_defaults_when_model_fails(monkeypatch):
    import booking_agent

    state = {"auto_book_slots": [], "watched_slots": [], "weekend_target_prefilled_dates": []}
    sent = []
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setattr(booking_agent, "send_telegram", sent.append)
    monkeypatch.setattr(booking_agent, "load_state", lambda: state)
    monkeypatch.setattr(booking_agent, "save_state", lambda s: None)
    monkeypatch.setattr(
        booking_agent, "_get_prep_context",
        lambda: {
            "today": "2026-10-24",
            "candidates": [{
                "date": "2026-11-14", "weekday_name": "Saturday",
                "already_prefilled": "2026-11-14" in state["weekend_target_prefilled_dates"],
                "is_holiday_adjacent": False,
            }],
            "imminent_target": None,
        },
    )

    class FailingClient:
        class messages:
            @staticmethod
            def create(**kwargs):
                raise RuntimeError("credit balance is too low")

    monkeypatch.setattr(booking_agent.anthropic, "Anthropic", lambda: FailingClient)

    booking_agent.run_agent("prep")
    assert {(a["date"], a["time"]) for a in state["auto_book_slots"]} == {
        ("2026-11-14", "8:00 AM"), ("2026-11-14", "9:00 AM"), ("2026-11-14", "10:00 AM"),
    }
    assert state["weekend_target_prefilled_dates"] == ["2026-11-14"]
    assert any("without the model" in m for m in sent)


def test_weekday_holiday_reminder_fires_22_days_before_weekday_holiday():
    import booking_agent

    msg = booking_agent._weekday_holiday_reminder(date(2026, 10, 20))
    assert "Veterans Day" in msg and "2026-11-11 (Wednesday)" in msg
    assert "2026-10-28 (Wednesday)" in msg


def test_weekday_holiday_reminder_skips_ordinary_days_and_weekend_holidays():
    import booking_agent

    assert booking_agent._weekday_holiday_reminder(date(2026, 10, 21)) is None
    # 2026-07-04 is a Saturday: covered by the weekend planner, not this reminder.
    assert booking_agent._weekday_holiday_reminder(date(2026, 6, 12)) is None


def test_fetch_my_reservations_includes_every_hour_of_a_multi_hour_booking(monkeypatch):
    import rec_api as rec_api_mod

    site = {"id": "site-4", "courtNumber": "Court 4 - Pickleball"}
    first = {"id": "res-1", "facilityRentalId": "fr-1",
             "reservationTimestampRange": ["2099-11-11 08:00:00", "2099-11-11 09:00:00"]}
    second = {"id": "res-2", "facilityRentalId": "fr-1",
              "reservationTimestampRange": ["2099-11-11 09:00:00", "2099-11-11 10:00:00"]}
    list_page = {
        "data": [{"id": "bk-1", "status": "confirmed", "timeStatus": "future", "facilityRentalId": "fr-1"}],
        "included": {"reservations": [first], "sites": [site], "reservationSiteIds": {"res-1": ["site-4"]}},
        "meta": {"pg": {"num": 1, "size": 100, "totalResults": 1}},
    }
    detail = {"included": {"reservations": [first, second], "sites": [site],
                           "reservationSiteIds": {"res-1": ["site-4"], "res-2": ["site-4"]}}}

    def fake_rec_api(url, **kwargs):
        return 200, (detail if "/v1/bookings/bk-1" in url else {})

    monkeypatch.setattr(rec_api_mod, "_rec_user_id", lambda jwt: "user-1")
    monkeypatch.setattr(rec_api_mod, "_rec_api_required", lambda url, **kwargs: list_page)
    monkeypatch.setattr(rec_api_mod, "_rec_api", fake_rec_api)

    slots = rec_api_mod.fetch_rec_my_reservations("jwt")
    assert [(s["time"], s["court"], s["booking_id"]) for s in slots] == [
        ("8:00 AM", "4", "bk-1"), ("9:00 AM", "4", "bk-1"),
    ]


def test_bookings_needing_screenshot_dedups_hours_and_skips_imaged_and_past():
    import booking_screenshots as bs

    state = {"my_reservations": [
        {"date": "2026-11-11", "time": "8:00 AM", "court": "4", "booking_id": "bk-1", "account_index": 1},
        {"date": "2026-11-11", "time": "9:00 AM", "court": "4", "booking_id": "bk-1", "account_index": 1},
        {"date": "2026-11-11", "time": "8:00 AM", "court": "5", "booking_id": "bk-2", "account_index": 2,
         "confirmation_invoice_screenshot_url": "https://x/y.jpg"},
        {"date": "2026-11-01", "time": "8:00 AM", "court": "6", "booking_id": "bk-3", "account_index": 1},
        {"date": "2026-11-12", "time": "8:00 AM", "court": "6", "booking_id": "bk-4"},
    ]}
    needed = bs.bookings_needing_screenshot(state, today=date(2026, 11, 6))
    assert needed == {"bk-1": {"date": "2026-11-11", "account_index": 1, "has_image": False}}

    assert bs.attach_screenshot(state, "bk-1", "https://x/new.jpg") == 2
    assert bs.bookings_needing_screenshot(state, today=date(2026, 11, 6)) == {}


def _screenshot_queue_env(monkeypatch, enqueue):
    import scheduler as scheduler_mod

    store = {"screenshots_queued_on": None}
    alerts = []
    monkeypatch.setattr(scheduler_mod, "_enqueue_work", enqueue)
    monkeypatch.setattr(scheduler_mod, "load_state", lambda: dict(store))
    monkeypatch.setattr(scheduler_mod, "save_state", lambda state: store.update(state))
    monkeypatch.setattr(scheduler_mod, "send_telegram", lambda text: alerts.append(text))
    return scheduler_mod, store, alerts


def test_screenshots_are_queued_once_per_day_from_10pm_and_not_in_the_report_phase(monkeypatch):
    from config import PT

    queued = []
    scheduler_mod, store, _ = _screenshot_queue_env(monkeypatch, lambda kind, *a, **k: queued.append(kind) or True)
    due = scheduler_mod._queue_booking_screenshots_if_due

    for hour, minute in ((8, 30), (21, 45)):
        assert due(datetime(2026, 6, 8, hour, minute, tzinfo=PT)) is False
    assert queued == []
    assert due(datetime(2026, 6, 8, 22, 0, tzinfo=PT)) is True
    assert store["screenshots_queued_on"] == "2026-06-08"
    for hour, minute in ((22, 15), (22, 45), (23, 45)):
        assert due(datetime(2026, 6, 8, hour, minute, tzinfo=PT)) is False
    assert queued == ["booking_screenshots"]
    assert due(datetime(2026, 6, 9, 22, 0, tzinfo=PT)) is True
    assert queued == ["booking_screenshots"] * 2


def test_screenshot_queue_failure_alerts_once_and_a_later_tick_catches_up(monkeypatch, capsys):
    from config import PT

    calls = []

    def flaky(kind, *a, **k):
        calls.append(kind)
        if len(calls) == 1:
            raise RuntimeError("sqs down")
        return True

    scheduler_mod, store, alerts = _screenshot_queue_env(monkeypatch, flaky)
    due = scheduler_mod._queue_booking_screenshots_if_due

    assert due(datetime(2026, 6, 8, 22, 0, tzinfo=PT)) is False
    assert "sqs down" in capsys.readouterr().out
    assert len(alerts) == 1 and "sqs down" in alerts[0]
    assert store["screenshots_queued_on"] is None
    assert due(datetime(2026, 6, 8, 22, 15, tzinfo=PT)) is True
    assert store["screenshots_queued_on"] == "2026-06-08"
    assert len(alerts) == 1


def test_screenshot_queue_without_work_queue_alerts_and_does_not_mark_the_day(monkeypatch):
    from config import PT

    scheduler_mod, store, alerts = _screenshot_queue_env(monkeypatch, lambda *a, **k: False)
    assert scheduler_mod._queue_booking_screenshots_if_due(datetime(2026, 6, 8, 22, 0, tzinfo=PT)) is False
    assert store["screenshots_queued_on"] is None and len(alerts) == 1


def test_screenshots_queue_state_keys_survive_normalization():
    import state as state_mod

    normalized = state_mod._normalize_state({"screenshots_queued_on": "2026-06-08", "last_screenshot_run": {"captured": 2}})
    assert normalized["screenshots_queued_on"] == "2026-06-08"
    assert normalized["last_screenshot_run"] == {"captured": 2}


def test_backfill_screenshots_skips_failed_booking_and_respects_limit(monkeypatch):
    import asyncio
    import booking_screenshots as bs

    state = {"my_reservations": [
        {"date": "2099-01-01", "time": "8:00 AM", "court": "4", "booking_id": "bk-bad", "account_index": 1},
        {"date": "2099-01-02", "time": "8:00 AM", "court": "4", "booking_id": "bk-1", "account_index": 1},
        {"date": "2099-01-03", "time": "8:00 AM", "court": "4", "booking_id": "bk-2", "account_index": 1},
    ]}
    saved = []

    async def fake_capture(account, booking_id):
        if booking_id == "bk-bad":
            raise RuntimeError("login failed")
        return b"jpg"

    monkeypatch.setattr(bs, "_configured_rec_accounts", lambda: [{"index": 1, "email": "e", "password": "p"}])
    monkeypatch.setattr(bs, "load_state", lambda: state)
    monkeypatch.setattr(bs, "save_state", lambda s: saved.append(1))
    monkeypatch.setattr(bs, "capture_booking_screenshot", fake_capture)
    monkeypatch.setattr(bs, "upload_booking_screenshot", lambda b, d, img: f"https://x/{b}.jpg")

    done = asyncio.run(bs.backfill_screenshots(limit=1))
    assert list(done) == ["bk-1"]
    assert len(saved) == 1
    assert state["my_reservations"][1]["confirmation_invoice_screenshot_url"] == "https://x/bk-1.jpg"


def test_presign_reservation_artifacts_only_signs_private_prefix(monkeypatch):
    import state as state_mod

    monkeypatch.setattr(state_mod, "STATE_BUCKET", "pickleball-monitor-kma")

    class FakeS3:
        def generate_presigned_url(self, op, Params, ExpiresIn):
            return f"signed://{Params['Key']}?ttl={ExpiresIn}"

    monkeypatch.setattr(state_mod.boto3, "client", lambda *a, **k: FakeS3())
    base = "https://pickleball-monitor-kma.s3.us-west-2.amazonaws.com/"
    reservations = [
        {"date": "2099-01-01", "confirmation_invoice_screenshot_url": base + "reservation-artifacts/a-invoice.jpg"},
        {"date": "2099-01-02", "confirmation_invoice_screenshot_url": base + "img/reservation-artifacts/old.jpg"},
        {"date": "2099-01-03"},
    ]
    signed = state_mod.presign_reservation_artifacts(reservations)
    assert signed[0]["confirmation_invoice_screenshot_url"] == "signed://reservation-artifacts/a-invoice.jpg?ttl=3600"
    assert signed[1] == reservations[1]
    assert signed[2] == reservations[2]
    assert reservations[0]["confirmation_invoice_screenshot_url"].startswith("https://")


def test_booking_screenshots_use_private_prefix_and_accept_account_index_zero():
    import booking_screenshots as bs
    from state import PUBLIC_RESERVATION_ARTIFACT_PREFIX

    assert not bs.RESERVATION_ARTIFACT_PREFIX.startswith("img/")
    assert not PUBLIC_RESERVATION_ARTIFACT_PREFIX == bs.RESERVATION_ARTIFACT_PREFIX
    state = {"my_reservations": [
        {"date": "2026-11-11", "time": "8:00 AM", "court": "4", "booking_id": "bk-0", "account_index": 0},
    ]}
    assert "bk-0" in bs.bookings_needing_screenshot(state, today=date(2026, 11, 6))


def test_screenshot_run_alerts_only_for_failed_bookings_within_three_days(monkeypatch):
    import booking_screenshots as bs
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    dates = {"bk-soon": today + timedelta(days=2), "bk-far": today + timedelta(days=10)}
    state = {"my_reservations": [
        {"date": d.isoformat(), "time": "8:00 AM", "court": "4", "booking_id": b, "account_index": 1}
        for b, d in dates.items()
    ]}
    sent = []

    async def fake_backfill(**kwargs):
        kwargs["failed"].extend(dates)
        return {}

    monkeypatch.setattr(bs, "load_state", lambda: state)
    monkeypatch.setattr(bs, "save_state", lambda s: None)
    monkeypatch.setattr(bs, "sync_rec_my_reservations", lambda s: None)
    monkeypatch.setattr(bs, "backfill_screenshots", fake_backfill)
    monkeypatch.setattr(bs, "send_telegram", lambda text: sent.append(text))

    bs.run_booking_screenshots_work()
    assert len(sent) == 1 and "bk-soon" in sent[0] and "bk-far" not in sent[0]
    assert state["last_screenshot_run"]["failed"] == 2 and state["last_screenshot_run"]["captured"] == 0

    sent.clear()
    dates["bk-soon"] = today + timedelta(days=5)
    state["my_reservations"][0]["date"] = dates["bk-soon"].isoformat()
    bs.run_booking_screenshots_work()
    assert sent == []


def test_screenshot_run_is_silent_on_success_but_still_recorded(monkeypatch):
    import booking_screenshots as bs

    state = {"my_reservations": [
        {"date": "2099-01-01", "time": "8:00 AM", "court": "4", "booking_id": "bk-ok", "account_index": 1},
    ]}
    sent = []

    async def fake_backfill(**kwargs):
        return {"bk-ok": "https://x/ok.jpg"}

    monkeypatch.setattr(bs, "load_state", lambda: state)
    monkeypatch.setattr(bs, "save_state", lambda s: None)
    monkeypatch.setattr(bs, "sync_rec_my_reservations", lambda s: None)
    monkeypatch.setattr(bs, "backfill_screenshots", fake_backfill)
    monkeypatch.setattr(bs, "send_telegram", lambda text: sent.append(text))

    bs.run_booking_screenshots_work()
    assert sent == []
    assert state["last_screenshot_run"]["captured"] == 1 and state["last_screenshot_run"]["failed"] == 0


def _tiny_jpeg(width: int, height: int) -> bytes:
    sof = b"\xff\xc0" + (17).to_bytes(2, "big") + b"\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big") + b"\x03" + b"\x01\x11\x00\x02\x11\x00\x03\x11\x00"
    return b"\xff\xd8" + sof + b"\xff\xd9"


def test_jpegs_to_pdf_builds_one_page_per_image():
    import pdf_util

    pdf = pdf_util.jpegs_to_pdf([_tiny_jpeg(1280, 900), _tiny_jpeg(1280, 700), _tiny_jpeg(640, 480)])
    assert pdf.startswith(b"%PDF-1.4") and pdf.rstrip().endswith(b"%%EOF")
    assert b"/Count 3" in pdf
    assert b"/Width 1280 /Height 900" in pdf and b"/MediaBox [0 0 768.00 540.00]" in pdf
    startxref = int(pdf.rsplit(b"startxref\n", 1)[1].split(b"\n")[0])
    assert pdf[startxref:startxref + 4] == b"xref"


def test_day_receipt_pages_dedups_bookings_skips_other_days_and_adds_placeholder_when_no_jpeg(monkeypatch):
    import routes
    import state as state_mod

    monkeypatch.setattr(state_mod, "STATE_BUCKET", "pickleball-monitor-kma")
    base = "https://pickleball-monitor-kma.s3.us-west-2.amazonaws.com/reservation-artifacts/"
    reservations = [
        {"date": "2026-11-21", "time": "8:00 AM", "court": "6", "booking_id": "bk-1",
         "confirmation_invoice_screenshot_url": base + "a.jpg"},
        {"date": "2026-11-21", "time": "9:00 AM", "court": "6", "booking_id": "bk-1",
         "confirmation_invoice_screenshot_url": base + "a.jpg"},
        {"date": "2026-11-21", "time": "10:00 AM", "court": "4", "booking_id": "bk-2",
         "confirmation_invoice_screenshot_url": base + "b.jpg"},
        {"date": "2026-11-21", "time": "8:00 AM", "court": "5", "booking_id": "bk-3"},
        {"date": "2026-11-21", "time": "9:00 AM", "court": "5", "booking_id": "bk-5",
         "confirmation_invoice_screenshot_url": base + "e.png"},
        {"date": "2026-11-22", "time": "8:00 AM", "court": "6", "booking_id": "bk-4",
         "confirmation_invoice_screenshot_url": base + "c.jpg"},
    ]
    pages = routes.day_receipt_pages(reservations, "2026-11-21")
    assert pages[:2] == ["reservation-artifacts/a.jpg", "reservation-artifacts/b.jpg"]
    assert len(pages) == 4
    missing_no_image, missing_png = pages[2], pages[3]
    assert "Booking ID: bk-3" in missing_no_image and "Time: 8:00 AM" in missing_no_image
    assert "https://www.rec.us/app/bookings/bk-3" in missing_no_image
    assert "Booking ID: bk-5" in missing_png


def test_pages_to_pdf_mixes_image_and_text_pages():
    import pdf_util

    pdf = pdf_util.pages_to_pdf([_tiny_jpeg(1280, 900), ["Receipt screenshot not available", "Booking ID: a(b)"]])
    assert b"/Count 2" in pdf and b"/BaseFont /Helvetica" in pdf
    assert b"(Booking ID: a\\(b\\)) '" in pdf
    startxref = int(pdf.rsplit(b"startxref\n", 1)[1].split(b"\n")[0])
    assert pdf[startxref:startxref + 4] == b"xref"


def test_booking_screenshots_pdf_handler(monkeypatch):
    import base64
    import io
    import routes
    import state as state_mod

    base = "https://pickleball-monitor-kma.s3.us-west-2.amazonaws.com/reservation-artifacts/"
    monkeypatch.setattr(routes, "load_state", lambda: {"my_reservations": [
        {"date": "2026-11-21", "time": "8:00 AM", "court": "6", "booking_id": "bk-1",
         "confirmation_invoice_screenshot_url": base + "a.jpg"},
        {"date": "2026-11-21", "time": "10:00 AM", "court": "4", "booking_id": "bk-2",
         "confirmation_invoice_screenshot_url": base + "b.jpg"},
    ]})
    monkeypatch.setattr(routes, "STATE_BUCKET", "pickleball-monitor-kma")
    monkeypatch.setattr(state_mod, "STATE_BUCKET", "pickleball-monitor-kma")

    class FakeS3:
        def get_object(self, Bucket, Key):
            return {"Body": io.BytesIO(_tiny_jpeg(1280, 900))}

    monkeypatch.setattr(routes.boto3, "client", lambda *a, **k: FakeS3())

    ok = routes.handle_booking_screenshots_pdf({"queryStringParameters": {"date": "2026-11-21"}})
    assert ok["statusCode"] == 200 and ok["isBase64Encoded"] is True
    assert ok["headers"]["Content-Type"] == "application/pdf"
    assert b"/Count 2" in base64.b64decode(ok["body"])

    assert routes.handle_booking_screenshots_pdf({"queryStringParameters": {"date": "2026-11-22"}})["statusCode"] == 404
    assert routes.handle_booking_screenshots_pdf({"queryStringParameters": {"date": "bad"}})["statusCode"] == 400


def test_weekend_receipts_download_combines_six_bookings_without_duplicate_hours(monkeypatch):
    import base64
    import io
    import routes
    import state as state_mod

    bucket = "pickleball-monitor-kma"
    base = f"https://{bucket}.s3.us-west-2.amazonaws.com/reservation-artifacts/"
    reservations = [
        {"date": day, "time": time, "court": "6", "booking_id": f"{day}-{hour}",
         "confirmation_invoice_screenshot_url": f"{base}{day}-{hour}.jpg"}
        for day in ("2026-11-21", "2026-11-22", "2026-11-28")
        for hour, time in enumerate(("8:00 AM", "9:00 AM", "10:00 AM"))
    ]
    reservations.append({**reservations[0], "time": "11:00 AM"})
    monkeypatch.setattr(routes, "load_state", lambda: {"my_reservations": reservations})
    monkeypatch.setattr(routes, "STATE_BUCKET", bucket)
    monkeypatch.setattr(state_mod, "STATE_BUCKET", bucket)
    downloaded = []

    class FakeS3:
        def get_object(self, Bucket, Key):
            assert Bucket == bucket
            downloaded.append(Key)
            return {"Body": io.BytesIO(_tiny_jpeg(1280, 900))}

    monkeypatch.setattr(routes.boto3, "client", lambda *a, **k: FakeS3())
    result = routes.handle_booking_screenshots_pdf({"queryStringParameters": {
        "dates": "2026-11-22,2026-11-21,2026-11-21",
    }})
    assert result["statusCode"] == 200
    assert result["headers"]["Content-Type"] == "application/pdf"
    assert result["headers"]["Content-Disposition"].endswith('pickleball-bookings-2026-11-21_2026-11-22.pdf"')
    assert b"/Count 6" in base64.b64decode(result["body"])
    assert downloaded == [
        f"reservation-artifacts/{day}-{hour}.jpg"
        for day in ("2026-11-21", "2026-11-22") for hour in range(3)
    ]


@pytest.mark.parametrize("params", [
    {}, {"date": "2026-02-30"}, {"dates": "2026-11-21,bad"},
    {"dates": "2026-11-21,"}, {"dates": "2026-11-21,2026-13-22"},
    {"dates": "2026-11-21,2026-11-22,2026-11-28"},
])
def test_receipts_download_rejects_invalid_dates_before_loading_state(monkeypatch, params):
    import routes

    monkeypatch.setattr(routes, "load_state", lambda: pytest.fail("Invalid dates must not load state"))
    assert routes.handle_booking_screenshots_pdf({"queryStringParameters": params})["statusCode"] == 400


def test_bookings_needing_screenshot_are_ordered_soonest_first():
    import booking_screenshots as bs
    from datetime import date

    state = {"my_reservations": [
        {"date": d, "time": "8:00 AM", "court": "4", "booking_id": b, "account_index": 1}
        for b, d in (("late", "2099-03-01"), ("soon", "2099-01-01"), ("mid", "2099-02-01"))
    ]}
    assert list(bs.bookings_needing_screenshot(state, today=date(2098, 12, 1))) == ["soon", "mid", "late"]


def test_screenshot_queue_failure_alert_repeats_hourly_not_every_tick(monkeypatch):
    from config import PT

    scheduler_mod, store, alerts = _screenshot_queue_env(monkeypatch, lambda *a, **k: False)
    due = scheduler_mod._queue_booking_screenshots_if_due
    for hour, minute in ((22, 0), (22, 15), (22, 30), (23, 0)):
        due(datetime(2026, 6, 8, hour, minute, tzinfo=PT))
    assert len(alerts) == 2


def test_screenshot_heartbeat_alerts_once_in_the_morning_when_no_recent_run(monkeypatch):
    from config import PT

    scheduler_mod, store, alerts = _screenshot_queue_env(monkeypatch, lambda *a, **k: True)
    check = scheduler_mod._alert_if_screenshot_job_stalled
    morning = datetime(2026, 6, 8, 8, 0, tzinfo=PT)

    assert check(morning) is False  # no run ever recorded yet
    store["last_screenshot_run"] = {"at": "2026-06-08T05:00:00+00:00"}  # last night's 10 PM run
    assert check(morning) is False
    store["last_screenshot_run"] = {"at": "2026-06-06T05:00:00+00:00"}
    assert check(datetime(2026, 6, 8, 12, 0, tzinfo=PT)) is False  # only the 8 AM tick checks
    assert check(morning) is True and len(alerts) == 1


def _day_after(n):
    from datetime import date, timedelta
    return (date.today() + timedelta(days=n)).isoformat()


def test_blocked_day_drops_auto_book_and_watch_entries_and_past_blocks():
    import state as state_mod
    from datetime import date, timedelta

    day, other = _day_after(30), _day_after(31)
    normalized = state_mod._normalize_state({
        "blocked_days": [day, "2000-01-01", 5],
        "auto_book_slots": [{"date": day, "time": "8:00 AM"}, {"date": other, "time": "8:00 AM"}],
        "watched_slots": [{"date": day, "time": "9:00 AM", "court": "6"}, {"date": other, "time": "9:00 AM", "court": "6"}],
    })
    assert normalized["blocked_days"] == [day]
    assert [s["date"] for s in normalized["auto_book_slots"]] == [other]
    assert [s["date"] for s in normalized["watched_slots"]] == [other]


def test_extra_lookahead_days_is_clamped():
    import state as state_mod

    assert state_mod._normalize_state({"extra_lookahead_days": 14})["extra_lookahead_days"] == 14
    assert state_mod._normalize_state({"extra_lookahead_days": 9999})["extra_lookahead_days"] == 56
    assert state_mod._normalize_state({"extra_lookahead_days": "x"})["extra_lookahead_days"] == 0


def test_blocked_day_and_extra_lookahead_routes_and_grid(monkeypatch):
    import json
    import routes as routes_mod
    import state as state_mod
    from config import LOOKAHEAD_DAYS

    store = state_mod._empty_state()
    store["auto_book_slots"] = [{"date": _day_after(3), "time": "8:00 AM"}]
    monkeypatch.setattr(routes_mod, "load_state", lambda: json.loads(json.dumps(store)))
    monkeypatch.setattr(routes_mod, "save_state", lambda s: store.update(state_mod._normalize_state(s)))
    ev = lambda body: {"body": json.dumps(body), "isBase64Encoded": False}

    assert routes_mod.handle_blocked_day(ev({"date": "nope", "blocked": True}))["statusCode"] == 400
    assert routes_mod.handle_blocked_day(ev({"date": _day_after(3), "blocked": True}))["statusCode"] == 200
    assert store["blocked_days"] == [_day_after(3)] and store["auto_book_slots"] == []
    assert routes_mod.handle_blocked_day(ev({"date": _day_after(3), "blocked": False}))["statusCode"] == 200
    assert store["blocked_days"] == []

    assert routes_mod.handle_extra_lookahead(ev({"extra_days": 5}))["statusCode"] == 400
    assert routes_mod.handle_extra_lookahead(ev({"extra_days": 7}))["statusCode"] == 200
    routes_mod.handle_blocked_day(ev({"date": _day_after(2), "blocked": True}))
    body = json.loads(routes_mod.handle_state({})["body"])
    assert len(body["grid"]) == LOOKAHEAD_DAYS + 7 and body["extra_lookahead_days"] == 7
    assert [d["blocked"] for d in body["grid"][:4]] == [False, False, True, False]


def test_weekend_prefill_skips_blocked_dates_and_leaves_them_unmarked():
    import state as state_mod

    day = _day_after(10)
    state = state_mod._empty_state()
    state["blocked_days"] = [day]
    state_mod._set_weekend_target_defaults(state, day, auto_book_times=["8:00 AM"], watch_times=["9:00 AM"])
    assert state["auto_book_slots"] == [] and state["watched_slots"] == []
    assert day not in state["weekend_target_prefilled_dates"]


def test_capture_booking_screenshot_route_validates_and_maps_errors(monkeypatch):
    import json
    import booking_screenshots as bs
    import routes as routes_mod

    ev = lambda body: {"body": json.dumps(body), "isBase64Encoded": False}
    assert routes_mod.handle_capture_booking_screenshot(ev({"booking_id": "../x"}))["statusCode"] == 400

    outcomes = {"ok": None, "missing": LookupError("Unknown booking missing"), "boom": RuntimeError("login timeout")}

    def fake(booking_id):
        if isinstance(outcomes[booking_id], Exception):
            raise outcomes[booking_id]
        return "https://x/y.jpg"

    monkeypatch.setattr(bs, "capture_one_booking_now", fake)
    assert routes_mod.handle_capture_booking_screenshot(ev({"booking_id": "ok"}))["statusCode"] == 200
    assert routes_mod.handle_capture_booking_screenshot(ev({"booking_id": "missing"}))["statusCode"] == 404
    failed = routes_mod.handle_capture_booking_screenshot(ev({"booking_id": "boom"}))
    assert failed["statusCode"] == 502 and "RuntimeError" in failed["body"] and "login timeout" not in failed["body"]


def test_capture_one_booking_now_stores_image_for_every_hour_of_the_booking(monkeypatch):
    import booking_screenshots as bs

    state = {"my_reservations": [
        {"date": "2099-01-02", "time": "9:00 AM", "court": "4", "booking_id": "bk", "account_index": 2},
        {"date": "2099-01-02", "time": "10:00 AM", "court": "4", "booking_id": "bk", "account_index": 2},
    ]}
    saved, uploads = [], []

    async def fake_capture(account, booking_id):
        return b"jpeg"

    monkeypatch.setattr(bs, "load_state", lambda: state)
    monkeypatch.setattr(bs, "save_state", lambda s: saved.append(True))
    monkeypatch.setattr(bs, "_configured_rec_accounts", lambda: [{"index": 2, "email": "a@x", "password": "p"}])
    monkeypatch.setattr(bs, "capture_booking_screenshot", fake_capture)
    monkeypatch.setattr(bs, "upload_booking_screenshot", lambda b, d, img: uploads.append((b, d)) or "https://x/bk.jpg")

    assert bs.capture_one_booking_now("bk") == "https://x/bk.jpg"
    assert uploads == [("bk", "2099-01-02")] and saved
    assert all(r["confirmation_invoice_screenshot_url"] == "https://x/bk.jpg" for r in state["my_reservations"])
    import pytest
    with pytest.raises(LookupError):
        bs.capture_one_booking_now("nope")


def test_canceled_slots_are_kept_until_the_day_passes_or_the_slot_is_reserved_again():
    import state as state_mod

    keep, rebooked = _day_after(1), _day_after(2)
    normalized = state_mod._normalize_state({
        "canceled_slots": [
            {"date": keep, "time": "10:00 AM", "court": "4"},
            {"date": keep, "time": "10:00 AM", "court": "4"},
            {"date": "2000-01-01", "time": "10:00 AM", "court": "4"},
            {"date": rebooked, "time": "9:00 AM", "court": "6"},
            {"date": keep, "time": "bad", "court": "6"},
        ],
        "my_reservations": [{"date": rebooked, "time": "9:00 AM", "court": "6"}],
    })
    assert [(c["date"], c["time"], c["court"]) for c in normalized["canceled_slots"]] == [(keep, "10:00 AM", "4")]


def test_cancel_route_records_the_slot_and_the_grid_marks_it_canceled(monkeypatch):
    import json
    import routes as routes_mod
    import state as state_mod

    day = _day_after(1)
    store = state_mod._empty_state()
    store["my_reservations"] = [{"date": day, "time": "10:00 AM", "court": "4", "booking_id": "bk", "account_index": 1}]
    monkeypatch.setattr(routes_mod, "load_state", lambda: json.loads(json.dumps(store)))
    monkeypatch.setattr(routes_mod, "save_state", lambda s: store.update(state_mod._normalize_state(s)))
    syncs = []

    def fake_sync(s):
        syncs.append(1)
        if len(syncs) > 1:  # the post-cancel sync no longer sees the booking
            s["my_reservations"] = []

    monkeypatch.setattr(routes_mod, "sync_rec_my_reservations", fake_sync)
    monkeypatch.setattr(routes_mod, "_configured_rec_accounts", lambda: [{"index": 1}])
    monkeypatch.setattr(routes_mod, "_get_cached_jwt", lambda s, i: "jwt")
    monkeypatch.setattr(routes_mod, "cancel_booking_api", lambda jwt, bid, log: (True, {}))
    monkeypatch.setattr(routes_mod, "enqueue_calendar_event_delete", lambda r: None)
    monkeypatch.setattr(routes_mod, "presign_reservation_artifacts", lambda r: r)
    monkeypatch.setattr(routes_mod, "_load_telegram_usage", lambda: [])

    body = {"date": day, "time": "10:00 AM", "court": "4", "account_index": 1, "booking_id": "bk"}
    assert routes_mod.handle_cancel_reservation({"body": json.dumps(body), "isBase64Encoded": False})["statusCode"] == 200
    assert [(c["date"], c["time"], c["court"]) for c in store["canceled_slots"]] == [(day, "10:00 AM", "4")]
    grid = json.loads(routes_mod.handle_state({})["body"])["grid"]
    slot = next(s for d in grid if d["date"] == day for s in d["slots"] if s["time"] == "10:00 AM" and s["court"] == "4")
    assert slot["canceled"] is True


def test_report_summary_drops_raw_transactions_and_keeps_errors():
    import booking_agent as booking_agent_mod

    attempt = {
        "result": "failed",
        "transaction": {"reservation": {
            "request": {"body": "x" * 10_000},
            "response": {"status": 409, "body": {"message": "The site is already reserved at this time"}},
        }},
    }
    entry = {
        "ts": "2026-12-12T16:00:05.000Z", "phase": "burst", "result": "failed",
        "booking_attempts": [attempt] * 6,
        "targets": [{"date": "2026-12-26", "times": ["8:00 AM"]}],
    }
    old = dict(entry, ts="2026-12-05T16:00:05.000Z")

    rows = booking_agent_mod._summarize_probe_log([old] + [entry] * 30, date(2026, 12, 12))

    assert [(r["slot"], r["attempts"]) for r in rows] == [("2026-12-26 8:00 AM", 180)]
    assert rows[0]["errors"] == ["reservation 409: The site is already reserved at this time"]
    assert len(json.dumps(rows)) < 1000


def test_weekend_report_skips_model_when_nothing_targeted_tried_or_booked(monkeypatch):
    import booking_agent as booking_agent_mod
    from config import PT

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 12, 8, 20, 0, tzinfo=PT)

    monkeypatch.setattr(booking_agent_mod, "datetime", FixedDateTime)
    monkeypatch.setattr(booking_agent_mod, "load_state", lambda: {})
    monkeypatch.setattr(
        booking_agent_mod.anthropic,
        "Anthropic",
        lambda: (_ for _ in ()).throw(AssertionError("model should not run")),
    )

    assert booking_agent_mod.run_agent("report") is True


@pytest.mark.parametrize("hour, expected", [(7, []), (8, ["report"]), (9, [])])
def test_report_rule_runs_only_in_its_pacific_hour(monkeypatch, hour, expected):
    import booking_agent as booking_agent_mod
    import monitor as monitor_mod
    from config import PT

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 12, hour, 20, 0, tzinfo=PT)

    phases = []
    monkeypatch.setattr(monitor_mod, "datetime", FixedDateTime, raising=False)
    monkeypatch.setattr(booking_agent_mod, "run_agent", phases.append)

    monitor_mod._handle_event({"_booking_agent": True, "phase": "report", "pt_hour": 8}, None)

    assert phases == expected


def test_report_summary_keeps_unwrapped_and_unconfirmed_payment_failures():
    import booking_agent as booking_agent_mod

    entry = {
        "ts": "2026-12-12T16:00:05.000Z", "phase": "burst", "result": "failed",
        "booking_attempts": [{"transaction": {
            "stripe_confirm": {"status": 402, "body": {"error": {"message": "Your card was declined."}}},
            "verification": {"confirmed": False, "payment_status": "pending"},
        }}],
        "targets": [{"date": "2026-12-26", "times": ["8:00 AM"]}],
    }

    row = booking_agent_mod._summarize_probe_log([entry], date(2026, 12, 12))[0]

    assert row["errors"] == [
        "stripe_confirm 402: Your card was declined.",
        "payment not confirmed (status pending)",
    ]
    assert row["first_ts"] == "08:00:05 PT"


@pytest.mark.parametrize("message, prefix", [
    ("Nothing booked.", "ℹ️ "),
    ("Saw open but not booked: 8:00 AM", "⚠️ "),
    ("Auto-booked pickleball slot(s)", "✅ "),
])
def test_telegram_prefix_does_not_mark_unbooked_as_success(monkeypatch, message, prefix):
    import notify as notify_mod

    sent = []
    monkeypatch.setattr(notify_mod, "TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setattr(notify_mod, "TELEGRAM_CHAT_ID", "chat")
    monkeypatch.setattr(notify_mod, "urlopen", lambda req, **kwargs: sent.append(json.loads(req.data)) or io.BytesIO(b'{"ok": true}'))
    monkeypatch.setattr(notify_mod, "_append_notification_to_history", lambda *args: None)

    notify_mod.send_telegram(message)

    assert sent[0]["text"].startswith(prefix)
