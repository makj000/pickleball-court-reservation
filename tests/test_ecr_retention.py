from datetime import datetime

import pytest

from scripts import ecr_retention as ecr


NOW = datetime(2027, 1, 1, tzinfo=ecr.PT)


def image(name, stamp):
    return {"imageDigest": name, "imagePushedAt": stamp}


def test_latest_three_and_previous_quarters_use_pacific_push_time():
    images = [
        image("old", "2026-03-31T20:00:00Z"),
        image("q2", "2026-07-01T06:59:59Z"),
        image("early", "2026-07-01T07:00:00Z"),
        image("q3", "2026-09-30T20:00:00Z"),
        image("q4", "2027-01-01T07:59:59Z"),
        image("a", "2027-01-01T08:01:00Z"),
        image("b", "2027-01-01T08:02:00Z"),
        image("c", "2027-01-01T08:03:00Z"),
    ]
    rows = ecr.plan(images, {}, "b", NOW.replace(hour=1))
    assert [d for d, _, reason in rows if reason] == ["c", "b", "a", "q4", "q3", "q2"]
    assert [reason for _, _, reason in rows[3:] if reason] == ["2026 Q4", "2026 Q3", "2026 Q2"]


def test_overlap_and_missing_quarters_do_not_fill_from_older_images():
    images = [image(str(day), f"2026-12-{day:02d}T12:00:00Z") for day in range(1, 6)]
    images.append(image("old", "2025-12-01T12:00:00Z"))
    rows = ecr.plan(images, {}, "old", NOW)
    assert [d for d, _, reason in rows if reason] == ["5", "4", "3", "old"]


def test_index_members_are_protected_without_using_release_slots():
    names = ["other", "a", "b", "index", "nested", "child"]
    images = [image(name, f"2026-12-0{i}T12:00:00Z") for i, name in enumerate(names, 1)]
    rows = ecr.plan(images, {"index": ["nested"], "nested": ["child"]}, "b", NOW)
    assert {d for d, _, reason in rows if reason} == set(names[1:])


@pytest.mark.parametrize("live, children", [("absent", {}), ("a", {"a": ["missing"]})])
def test_incomplete_inventory_stops_preview(live, children):
    with pytest.raises(ValueError, match="Missing"):
        ecr.plan([image("a", "2026-12-01T12:00:00Z")], children, live, NOW)


def test_wrong_account_aborts_before_listing_images(monkeypatch):
    def wrong_account(*args):
        assert args == ("sts", "get-caller-identity")
        return {"Account": "other"}

    monkeypatch.setattr(ecr, "aws", wrong_account)
    with pytest.raises(ValueError, match="account"):
        ecr.inventory()
