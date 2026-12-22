"""Real Appearance Mini on a CUDA host with an isolated database and known footage."""
import json
import os
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import pytest


@pytest.fixture
def live():
    required = ("APPEARANCE_MINI_E2E_URL", "APPEARANCE_MINI_E2E_MP4",
                "APPEARANCE_MINI_E2E_DESCRIPTION", "APPEARANCE_MINI_E2E_CLASS",
                "APPEARANCE_MINI_E2E_AT")
    values = [os.environ.get(name) for name in required]
    if not all(values):
        pytest.skip("Provide a CUDA-backed Mini browser URL and labeled MP4 fixture using APPEARANCE_MINI_E2E_*.")
    url, file, description, label, media_seconds = values
    assert Path(file).is_file()
    assert float(media_seconds) > 0
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        try:
            page = browser.new_page()
            page.set_default_timeout(int(os.environ.get("APPEARANCE_MINI_E2E_ACTION_TIMEOUT_MS", "180000")))
            yield page, url.rstrip("/"), file, description, label, float(media_seconds)
        finally:
            browser.close()


def _capture_response(page, endpoint, action):
    with page.expect_response(lambda result: urlsplit(result.url).path == f"/api/appearance-mini{endpoint}") as event:
        action()
    assert event.value.ok, event.value.text()
    return event.value.json()


def _stage(page, file, camera, start):
    page.get_by_label("MP4 file").set_input_files(file)
    page.get_by_label("Camera", exact=True).fill(camera)
    page.get_by_label("Recorded start").fill(start)
    page.get_by_label("Recording time zone").fill("UTC")
    return _capture_response(page, "/uploads", lambda: page.get_by_role("button", name="Stage recording").click())


def test_A14_indexed_cuda_footage_text_photo_map_and_playback(live, tmp_path):
    page, url, file, description, label, at = live
    camera = f"fixture-{uuid4().hex[:8]}"
    page.goto(f"{url}/appearance-mini")
    recording = _stage(page, file, camera, "2026-05-02T09:00")
    staging_form = page.locator("form").filter(has=page.get_by_role("heading", name="Add recording"))
    run = _capture_response(page, "/ingestion/runs", lambda: staging_form.get_by_role("button", name="Start ingestion").click())
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        library = page.request.get(f"{url}/api/appearance-mini/ingestion").json()
        imported = next((row for row in library["runs"] if row["run_id"] == run["run_id"]), None)
        if imported and imported["state"] in {"completed", "failed", "interrupted", "stopped"}:
            break
        time.sleep(0.5)
    else:
        pytest.fail("Appearance ingestion did not finish within 10 minutes.")
    assert imported["state"] == "completed", imported["error"]
    assert imported["ready"] > 0

    page.get_by_role("button", name="Indexed search").click()
    page.get_by_role("combobox", name="Recording").select_option(recording["id"])
    page.get_by_label("Appearance description").first.fill(description)
    text = _capture_response(page, "/search", lambda: page.get_by_role("button", name="Search", exact=True).click())
    matches = [(rank, hit) for rank, hit in enumerate(text["hits"], start=1)
               if hit["object_class"] == label and abs(hit["media_seconds"] - at) <= 3]
    assert matches, f"Expected {label} near media second {at}. Returned {text['hits']}"
    rank, hit = matches[0]
    page.get_by_role("button", name=f"Inspect {label} match {rank}").click()
    assert page.get_by_label("Source recording preview").is_visible()
    playback = page.request.get(f"{url}/api/appearance-mini/clips/{hit['id']}/recording")
    assert playback.ok and "x-media-start" in playback.headers
    assert float(playback.headers["x-media-start"]) == pytest.approx(hit["media_start"])
    result = page.request.get(f"{url}/api/appearance-mini/clips/{hit['id']}/tracks/{hit['track_key']}/crop")
    assert result.ok and result.body()
    photo = tmp_path / "known-crop.jpg"
    photo.write_bytes(result.body())

    page.get_by_role("button", name="Match a photo").click()
    page.get_by_label("Appearance image").set_input_files(photo)
    page.get_by_alt_text("Appearance reference").wait_for()
    results = _capture_response(page, "/search", lambda: page.get_by_role("button", name="Search", exact=True).click())
    photo_matches = [
        (position, item) for position, item in enumerate(results["hits"], start=1)
        if (item["run_id"], item["track_key"]) == (hit["run_id"], hit["track_key"])
    ]
    assert photo_matches, "The reference crop did not retrieve its source track."
    photo_rank, matched = photo_matches[0]
    assert matched["score"] > 0.99
    page.get_by_role("button", name=f"Inspect {label} match {photo_rank}").click()
    assert page.get_by_label("Source recording preview").is_visible()
    photo_playback = page.request.get(f"{url}/api/appearance-mini/clips/{matched['id']}/recording")
    assert photo_playback.ok and "x-media-start" in photo_playback.headers
    assert float(photo_playback.headers["x-media-start"]) == pytest.approx(matched["media_start"])
    saved_url = page.url
    assert "ai=" in saved_url
    page.reload()
    page.get_by_alt_text("Appearance reference").wait_for()
    page.get_by_role("button", name="Timeline", exact=True).click()
    page.get_by_label("Match timeline").wait_for()
    page.get_by_role("button", name="Vector map", exact=True).click()
    page.locator('button[aria-label^="Inspect"][aria-label*="point"]').first.click()
    page.get_by_role("button", name="Seek in results").click()
    page.get_by_role("button", name="Results", exact=True, pressed=True).wait_for()
    page.get_by_label("Source recording preview").wait_for()
    print(json.dumps({"checkpoint": "cc24074f717b612951c2dead130904ab9b65a81e",
                      "model_fixture": Path(file).name, "description": description,
                      "expected": label, "text_rank": rank, "text_score": hit["score"],
                      "text_playback_offset": float(playback.headers["x-media-start"]),
                      "photo_rank": photo_rank, "photo_score": matched["score"],
                      "photo_playback_offset": float(photo_playback.headers["x-media-start"])}))
