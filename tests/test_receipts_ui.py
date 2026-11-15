from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright


def test_weekend_receipts_preview_download_and_button_colors(tmp_path):
    html = (Path(__file__).resolve().parents[1] / "ui" / "index.html").read_text()
    days = []
    for day, label in (
        ("2026-11-21", "Sat, Nov 21"), ("2026-11-22", "Sun, Nov 22"),
        ("2026-11-23", "Mon, Nov 23"),
        ("2026-11-28", "Sat, Nov 28"), ("2026-11-29", "Sun, Nov 29"),
    ):
        days.append({"date": day, "label": label, "slots": [
            {"time": time, "court": "6", "mine": True, "reservation_accounts": [{
                "booking_id": f"{day}-{hour}", "label": "Test account",
                "confirmation_invoice_screenshot_url": "data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' width='640' height='160'><text x='20' y='40'>Test receipt</text></svg>",
            }]}
            for hour, time in enumerate(("8:00 AM", "9:00 AM", "10:00 AM"))
        ]})
    days[0]["slots"].append({**days[0]["slots"][0], "time": "11:00 AM"})
    requests = []

    def handle_request(route):
        url = urlparse(route.request.url)
        if url.path == "/":
            route.fulfill(content_type="text/html", body=html)
        elif url.path == "/config.js":
            route.fulfill(content_type="application/javascript", body="")
        elif url.path == "/booking-screenshots":
            requests.append(parse_qs(url.query))
            assert route.request.headers["authorization"] == "Basic test-token"
            route.fulfill(content_type="application/pdf", body=b"%PDF-1.4\n%%EOF")
        else:
            route.abort()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1200, "height": 900})
        page.route("http://pickleball.test/**", handle_request)
        page.goto("http://pickleball.test/")
        page.evaluate("""days => {
            document.getElementById('auth-modal').classList.remove('show');
            writeAuthToken('test-token');
            appState = { grid: days, slot_times: ['8:00 AM', '9:00 AM', '10:00 AM'], court_nums: ['6', '4', '5'] };
            renderGrid();
        }""", days)

        weekend = page.get_by_role("button", name="Weekend receipts", exact=True)
        daily = page.get_by_role("button", name="Receipts", exact=True)
        assert weekend.count() == 2
        assert daily.count() == 5
        style = weekend.first.evaluate("b => ({ color: getComputedStyle(b).color, background: getComputedStyle(b).backgroundColor })")
        assert style == {"color": "rgb(37, 99, 235)", "background": "rgb(255, 255, 255)"}
        assert daily.first.evaluate("b => getComputedStyle(b).color") == style["color"]
        receipt_image = daily.first.screenshot()
        page.locator(".weekend-row-band").evaluate_all("bands => bands.forEach(b => b.style.visibility = 'hidden')")
        assert daily.first.screenshot() == receipt_image
        page.locator(".weekend-row-band").evaluate_all("bands => bands.forEach(b => b.style.visibility = '')")
        sat_box, sun_box, weekend_box = daily.nth(0).bounding_box(), daily.nth(1).bounding_box(), weekend.first.bounding_box()
        assert sat_box["y"] < weekend_box["y"] + weekend_box["height"] / 2 < sun_box["y"] + sun_box["height"]
        assert weekend_box["height"] > sat_box["height"]
        page.screenshot(path=str(tmp_path / "weekend-receipts-buttons.png"))

        weekend.first.click()
        assert page.locator("#day-shots-body img").count() == 6
        assert "Sat, Nov 21" in page.locator("#day-shots-title").inner_text()
        assert "Sun, Nov 22" in page.locator("#day-shots-title").inner_text()
        captions = page.locator(".day-shots-caption").all_text_contents()
        assert all("Sat, Nov 21" in caption for caption in captions[:3])
        assert all("Sun, Nov 22" in caption for caption in captions[3:])
        with page.expect_download() as download:
            page.get_by_role("button", name="Download all (PDF)").click()
        assert download.value.suggested_filename == "pickleball-bookings-2026-11-21_2026-11-22.pdf"
        assert requests[-1] == {"dates": ["2026-11-21,2026-11-22"]}
        page.keyboard.press("Escape")
        assert not page.locator("#day-shots-modal").is_visible()

        daily.first.click()
        assert page.locator("#day-shots-body img").count() == 3
        with page.expect_download() as download:
            page.get_by_role("button", name="Download all (PDF)").click()
        assert download.value.suggested_filename == "pickleball-bookings-2026-11-21.pdf"
        assert requests[-1] == {"date": ["2026-11-21"]}
        page.get_by_role("button", name="Close", exact=True).click()

        page.set_viewport_size({"width": 390, "height": 844})
        weekend.nth(1).click()
        assert page.locator("#day-shots-body img").count() == 6
        assert "Nov 28" in page.locator("#day-shots-title").inner_text()
        assert "Nov 29" in page.locator("#day-shots-title").inner_text()
        page.screenshot(path=str(tmp_path / "weekend-receipts-mobile.png"))
        browser.close()
