from __future__ import annotations

import asyncio
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import boto3
from playwright.async_api import TimeoutError as PwTimeout, async_playwright

from browser import _browser_args, _user_agent
from config import STATE_BUCKET
from notify import send_telegram
from rec_api import _configured_rec_accounts, sync_rec_my_reservations
from state import (
    RESERVATION_ARTIFACT_PREFIX, RESERVATION_CONFIRMATION_IMAGE_FIELDS, _utc_now_iso, load_state, save_state,
)

BOOKING_URL = "https://www.rec.us/app/bookings/{booking_id}"


def bookings_needing_screenshot(state: dict, today: date | None = None, redo: bool = False) -> dict[str, dict]:
    """Upcoming bookings (one entry per booking_id) that have no confirmation image on any of their hours."""
    today_str = (today or datetime.now(ZoneInfo("America/Los_Angeles")).date()).isoformat()
    by_booking: dict[str, dict] = {}
    for slot in state.get("my_reservations") or []:
        booking_id = slot.get("booking_id")
        if not booking_id or slot.get("date", "") < today_str or slot.get("account_index") is None:
            continue
        entry = by_booking.setdefault(booking_id, {
            "date": slot["date"], "account_index": slot["account_index"], "has_image": False,
        })
        entry["date"] = min(entry["date"], slot["date"])
        if any(slot.get(f) for f in RESERVATION_CONFIRMATION_IMAGE_FIELDS):
            entry["has_image"] = True
    # Soonest first, so a few persistently failing bookings cannot starve the urgent ones of the time budget.
    wanted = sorted((b for b, e in by_booking.items() if redo or not e["has_image"]), key=lambda b: by_booking[b]["date"])
    return {b: by_booking[b] for b in wanted}


async def _dismiss_cookie_banner(page) -> None:
    deny = page.get_by_role("button", name="Deny Non-Essential")
    if await deny.count():
        await deny.click(timeout=3_000)
        await page.wait_for_timeout(1_500)


async def _log_page_state(page, booking_id: str) -> None:
    try:
        text = (await page.inner_text("body", timeout=3_000))[:300].replace("\n", " | ")
        print(f"Screenshot page state for {booking_id}: url={page.url} text={text!r}")
    except Exception as exc:
        print(f"Screenshot page state for {booking_id} unavailable: {type(exc).__name__}")


async def capture_booking_screenshot(account: dict, booking_id: str) -> bytes:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, args=_browser_args())
        try:
            context = await browser.new_context(viewport={"width": 1280, "height": 900}, user_agent=_user_agent())
            page = await context.new_page()
            try:
                await page.goto(BOOKING_URL.format(booking_id=booking_id), wait_until="domcontentloaded", timeout=60_000)
                await _dismiss_cookie_banner(page)
                email_input = page.locator("input[name=email]")
                try:
                    # rec.us redirects logged-out visitors and opens the login modal by itself, which hides the header button.
                    await email_input.wait_for(timeout=10_000)
                except PwTimeout:
                    await page.get_by_role("button", name="Log in").first.click(timeout=30_000)
                await email_input.fill(str(account["email"]))
                continue_button = page.get_by_role("button", name="Continue with email")
                if await continue_button.count():
                    await continue_button.click(timeout=10_000)
                await page.locator("input[name=password]").fill(str(account["password"]))
                await page.locator("input[name=password]").press("Enter")
                await page.get_by_text("Billing summary").wait_for(timeout=30_000)
                try:
                    await page.wait_for_load_state("networkidle", timeout=5_000)
                except PwTimeout:
                    pass
                if await page.get_by_role("tab").count() >= 2:
                    await page.get_by_role("tab").nth(1).click(timeout=10_000)
                    await page.get_by_text("Reservation schedule").wait_for(timeout=10_000)
                await page.wait_for_timeout(2_000)
                await _dismiss_cookie_banner(page)
            except Exception:
                await _log_page_state(page, booking_id)
                raise
            return await page.screenshot(type="jpeg", quality=85)
        finally:
            await browser.close()


def upload_booking_screenshot(booking_id: str, first_date: str, image: bytes) -> str:
    key = f"{RESERVATION_ARTIFACT_PREFIX}{first_date}-{booking_id}-invoice.jpg"
    boto3.client("s3", region_name="us-west-2").put_object(
        Bucket=STATE_BUCKET, Key=key, Body=image, ContentType="image/jpeg",
    )
    return f"https://{STATE_BUCKET}.s3.us-west-2.amazonaws.com/{key}"


def attach_screenshot(state: dict, booking_id: str, url: str) -> int:
    attached = 0
    for slot in state.get("my_reservations") or []:
        if slot.get("booking_id") == booking_id:
            slot["confirmation_invoice_screenshot_url"] = url
            attached += 1
    return attached


async def backfill_screenshots(
    account_index: int | None = None, redo: bool = False, limit: int | None = None,
    failed: list[str] | None = None, deadline: float | None = None,
) -> dict[str, str]:
    accounts = {int(a["index"]): a for a in _configured_rec_accounts()}
    done: dict[str, str] = {}
    for booking_id, info in bookings_needing_screenshot(load_state(), redo=redo).items():
        if limit is not None and len(done) >= limit:
            break
        if account_index is not None and info["account_index"] != account_index:
            continue
        if deadline is not None and time.monotonic() > deadline:
            break
        account = accounts.get(int(info["account_index"]))
        if not account:
            if failed is not None:
                failed.append(booking_id)
            continue
        try:
            image = await capture_booking_screenshot(account, booking_id)
            url = upload_booking_screenshot(booking_id, info["date"], image)
        except Exception as exc:
            print(f"Booking screenshot failed for {booking_id}: {exc}")
            if failed is not None:
                failed.append(booking_id)
            continue
        state = load_state()
        attach_screenshot(state, booking_id, url)
        save_state(state)
        done[booking_id] = url
    return done


def capture_one_booking_now(booking_id: str) -> str:
    """Capture and store one booking's receipt immediately (the Receipts popup button); returns the stored URL."""
    state = load_state()
    rows = [s for s in state.get("my_reservations") or [] if s.get("booking_id") == booking_id]
    if not rows or rows[0].get("account_index") is None:
        raise LookupError(f"Unknown booking {booking_id}")
    accounts = {int(a["index"]): a for a in _configured_rec_accounts()}
    account = accounts.get(int(rows[0]["account_index"]))
    if not account:
        raise LookupError(f"No credentials configured for account {rows[0]['account_index']}")
    image = asyncio.run(capture_booking_screenshot(account, booking_id))
    url = upload_booking_screenshot(booking_id, min(r["date"] for r in rows), image)
    state = load_state()
    attach_screenshot(state, booking_id, url)
    save_state(state)
    return url


# Worst case per booking is ~150s of Playwright timeouts; starting new work only before this budget
# keeps the run under the 900s Lambda timeout.
_START_BUDGET_SECONDS = 600


# Receipts only matter close to the day, so earlier failures retry nightly without alerting.
_ALERT_WITHIN_DAYS = 3


def _record_run(needed: int, captured: int, failed: int) -> None:
    state = load_state()
    state["last_screenshot_run"] = {
        "at": _utc_now_iso(), "needed": needed, "captured": captured, "failed": failed,
    }
    save_state(state)


def run_booking_screenshots_work(limit: int = 6) -> None:
    state = load_state()
    sync_rec_my_reservations(state)
    save_state(state)
    needed = bookings_needing_screenshot(state)
    if not needed:
        print("Booking screenshots: nothing to capture.")
        _record_run(0, 0, 0)
        return
    failed: list[str] = []
    done = asyncio.run(backfill_screenshots(
        limit=limit, failed=failed, deadline=time.monotonic() + _START_BUDGET_SECONDS,
    ))
    print(f"Booking screenshots: captured {len(done)}, failed {len(failed)}.")
    _record_run(len(needed), len(done), len(failed))
    cutoff = (datetime.now(ZoneInfo("America/Los_Angeles")).date() + timedelta(days=_ALERT_WITHIN_DAYS)).isoformat()
    urgent = [b for b in failed if needed[b]["date"] <= cutoff]
    if urgent:
        try:
            send_telegram(
                f"Booking screenshots: captured {len(done)}, failed {len(failed)}. "
                f"Needed within {_ALERT_WITHIN_DAYS} days: {', '.join(urgent)}. See CloudWatch logs for the cause."
            )
        except Exception as exc:
            print(f"Booking screenshots alert failed: {exc}")


if __name__ == "__main__":
    import sys

    args = [a for a in sys.argv[1:] if a != "--redo"]
    only = int(args[0]) if args else None
    for booking_id, url in asyncio.run(backfill_screenshots(only, redo="--redo" in sys.argv)).items():
        print(booking_id, url)
