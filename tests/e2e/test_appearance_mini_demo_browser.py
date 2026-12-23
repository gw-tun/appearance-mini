"""Browser test for the actual standalone demo mode on a CPU host."""
import json
import os
import time
from urllib.parse import urlsplit

import pytest


def response_for(page, endpoint, action):
    with page.expect_response(lambda response: urlsplit(response.url).path == "/api/appearance-mini" + endpoint) as event:
        action()
    assert event.value.ok, event.value.text()
    return event.value.json()


def play_preview(page, label):
    player = page.get_by_label(label)
    player.evaluate("video => { video.muted = true; return video.play(); }")
    page.wait_for_function(
        "label => { const v = document.querySelector('video[aria-label=' + JSON.stringify(label) + ']');"
        " return v && !v.error && v.currentTime > 0.1; }",
        arg=label, timeout=15000,
    )
    player.evaluate("video => video.pause()")


def test_demo_browser_text_photo_timeline_map_and_on_demand(tmp_path):
    url = os.environ.get("APPEARANCE_MINI_DEMO_E2E_URL")
    if not url:
        pytest.skip("Start the isolated demo and set APPEARANCE_MINI_DEMO_E2E_URL.")
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser = runner.chromium.launch()
        try:
            page = browser.new_page(accept_downloads=True)
            page.set_default_timeout(60000)
            page.goto(url.rstrip("/") + "/appearance-mini")
            page.get_by_text("Local demo · CPU", exact=True).wait_for()
            assert page.get_by_label("MP4 file").count() == 0
            load = page.get_by_role("button", name="Load demo footage")
            existing = page.get_by_role("button", name="Open indexed search")
            if load.is_visible():
                response_for(page, "/demo/load", load.click)
            else:
                assert existing.is_visible()
            playwright.expect(existing).to_be_enabled(timeout=600000)
            ingestion = page.request.get(url + "/api/appearance-mini/ingestion").json()
            assert len(ingestion["recordings"]) == len(ingestion["runs"]) == 1
            assert ingestion["runs"][0]["ready"] == 4 and ingestion["runs"][0]["state"] == "completed"
            again = page.request.post(url + "/api/appearance-mini/demo/load")
            assert again.ok and again.json()["run"]["run_id"] == ingestion["runs"][0]["run_id"]
            existing.click()
            page.get_by_role("button", name="Use sample query").click()
            playwright.expect(page.get_by_label("Appearance description").first).to_have_value("a large white rabbit")
            text = response_for(page, "/search", lambda: page.get_by_role("button", name="Search", exact=True).click())
            hit = text["hits"][0]
            assert hit["object_class"] == "rabbit" and hit["media_seconds"] == pytest.approx(10.5)
            card = page.locator(f"#indexed-clip-{hit['id']}")
            opener = card.get_by_role("button", name="Inspect rabbit match 1")
            playwright.expect(card.get_by_role("heading")).to_contain_text("#1")
            playwright.expect(card.get_by_text(f"Similarity {hit['score']:.4f}", exact=True)).to_be_visible()
            opener.click()
            playwright.expect(card.get_by_label("Source recording preview")).to_be_visible()
            playwright.expect(card.get_by_text("Source offset 0:10")).to_be_visible()
            text_video = page.request.get(url + f"/api/appearance-mini/clips/{hit['id']}/recording")
            assert text_video.ok and float(text_video.headers["x-media-start"]) == pytest.approx(10.0), text_video.status
            play_preview(page, "Source recording preview")

            with page.expect_download() as event:
                page.get_by_role("link", name="Download crop for photo search").click()
            reference = tmp_path / "rabbit.jpg"
            event.value.save_as(reference)
            assert reference.stat().st_size > 0
            card.get_by_role("button", name="Close preview").click()
            playwright.expect(opener).to_be_focused()
            playwright.expect(card.get_by_label("Source recording preview")).to_have_count(0)
            page.get_by_role("button", name="Match a photo").click()
            page.get_by_label("Appearance image").set_input_files(reference)
            page.get_by_alt_text("Appearance reference").wait_for()
            photo = response_for(page, "/search", lambda: page.get_by_role("button", name="Search", exact=True).click())["hits"][0]
            assert (photo["run_id"], photo["track_key"]) == (hit["run_id"], hit["track_key"])
            assert photo["score"] > 0.99
            page.get_by_role("button", name="Inspect rabbit match 1").click()
            page.get_by_label("Source recording preview").wait_for()
            photo_video = page.request.get(url + f"/api/appearance-mini/clips/{photo['id']}/recording")
            assert photo_video.ok and float(photo_video.headers["x-media-start"]) == pytest.approx(10.0), photo_video.status
            play_preview(page, "Source recording preview")
            page.get_by_role("button", name="Timeline", exact=True).click()
            page.get_by_label("Match timeline").wait_for()
            page.get_by_role("button", name="Vector map", exact=True).click()
            point = page.locator('button[aria-label^="Inspect"][aria-label*="point"]').first
            with page.expect_response(lambda response: "/search/seek/" in response.url) as event:
                point.click()
                page.get_by_role("button", name="Seek in results").click()
            assert event.value.ok
            page.get_by_role("button", name="Results", pressed=True, exact=True).wait_for()
            sought = page.locator(f"#indexed-clip-{event.value.json()['id']}")
            playwright.expect(sought).to_be_focused()
            playwright.expect(sought.get_by_label("Source recording preview")).to_be_visible()

            page.get_by_role("button", name="On-demand search").click()
            page.get_by_role("button", name="Use sample interval and query").click()
            job = response_for(page, "/search/jobs", lambda: page.get_by_role("button", name="Start search").click())
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                job = page.request.get(url + f"/api/appearance-mini/search/jobs/{job['id']}").json()
                if job["state"] in {"completed", "failed", "interrupted", "stopped"}:
                    break
                time.sleep(0.5)
            assert job["state"] == "completed", job.get("error")
            daisy = job["results"][0]
            assert daisy["object_class"] == "daisies"
            page.get_by_role("button", name="daisies", exact=False).click()
            page.get_by_label("Observation footage").wait_for()
            video = page.request.get(url + f"/api/appearance-mini/search/jobs/{job['id']}/observations/{daisy['id']}/video")
            assert video.ok and float(video.headers["x-media-start"]) == pytest.approx(13.5), video.status
            play_preview(page, "Observation footage")
            print(json.dumps({
                "mode": "bundled labeled demo, real CPU SigLIP 2",
                "text_rank": 1, "text_score": hit["score"], "text_offset": float(text_video.headers["x-media-start"]),
                "photo_rank": 1, "photo_score": photo["score"], "photo_offset": float(photo_video.headers["x-media-start"]),
                "on_demand_rank": 1, "on_demand_score": daisy["score"], "on_demand_offset": float(video.headers["x-media-start"]),
            }))
        finally:
            browser.close()
