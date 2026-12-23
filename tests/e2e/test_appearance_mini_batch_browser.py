"""Browser check for staging and queueing several recordings together."""
import os
from urllib.parse import urlsplit

import pytest


def test_multiple_mp4_selection_preserves_order_and_can_retry_failed_upload():
    url = os.environ.get("APPEARANCE_MINI_BATCH_E2E_URL")
    if not url:
        pytest.skip("Run the Mini web app and set APPEARANCE_MINI_BATCH_E2E_URL.")
    playwright = pytest.importorskip("playwright.sync_api")

    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        try:
            page = browser.new_page()
            page.set_default_timeout(15000)
            names = ["first.mp4", "second.mp4", "third.mp4"]
            attempts = []
            batches = []
            library = {"recordings": [], "runs": []}
            expected_times = {"first.mp4": b"2026-05-02T09:00", "third.mp4": b"2026-05-02T09:01"}

            def api(route):
                path = urlsplit(route.request.url).path
                if path.endswith("/capabilities"):
                    route.fulfill(json={"attributes": False})
                elif path.endswith("/ingestion"):
                    route.fulfill(json=library)
                elif path.endswith("/uploads"):
                    body = route.request.post_data_buffer
                    name = next(item for item in names if item.encode() in body)
                    attempts.append(name)
                    if name in expected_times:
                        assert expected_times[name] in body
                    if name == "second.mp4" and attempts.count(name) == 1:
                        route.fulfill(status=400, json={"detail": "Could not read this MP4."})
                        return
                    row = {"id": name, "name": name, "camera_key": "Camera 1",
                           "duration_seconds": 10, "recorded_start": None}
                    library["recordings"].append(row)
                    route.fulfill(status=201, json=row)
                elif path.endswith("/ingestion/runs"):
                    ids = [item["upload_id"] for item in route.request.post_data_json["inputs"]]
                    batches.append(ids)
                    rows = [{"run_id": item, "recording_id": item, "state": "queued",
                             "decoded_seconds": 0, "ready": 0, "pending": 0, "failed": 0} for item in ids]
                    library["runs"].extend(rows)
                    route.fulfill(status=202, json=rows[0] if len(rows) == 1 else {"runs": rows})
                else:
                    route.fulfill(status=404)

            page.route("**/api/appearance-mini/**", api)
            page.goto(url.rstrip("/") + "/appearance-mini?view=ingestion")
            page.get_by_label("MP4 files").set_input_files([
                {"name": name, "mimeType": "video/mp4", "buffer": b"browser-test"} for name in names
            ])
            page.get_by_label("Recorded start for first.mp4", exact=True).fill("2026-05-02T09:00")
            page.get_by_label("Recorded start for third.mp4", exact=True).fill("2026-05-02T09:01")
            page.get_by_label("Recording time zone").fill("UTC")
            page.get_by_role("button", name="Stage recordings", exact=True).click()
            page.get_by_text("2 of 3 selected files ready to ingest.").wait_for()
            assert attempts == names
            errors = page.get_by_role("list", name="Selected recordings").get_by_role("alert")
            assert errors.inner_text() == "Could not read this MP4."

            page.get_by_role("button", name="Start ingestion (2)", exact=True).click()
            page.get_by_role("heading", name="Recording library").locator("..").get_by_text(
                "queued", exact=True
            ).last.wait_for()
            assert batches == [["first.mp4", "third.mp4"]]

            page.get_by_role("button", name="Retry failed uploads", exact=True).click()
            page.get_by_text("1 of 1 selected files ready to ingest.").wait_for()
            assert attempts == names + ["second.mp4"]
            page.locator("form").get_by_role("button", name="Start ingestion", exact=True).click()
            page.get_by_role("list", name="Selected recordings").wait_for(state="detached")
            assert batches == [["first.mp4", "third.mp4"], ["second.mp4"]]
        finally:
            browser.close()
