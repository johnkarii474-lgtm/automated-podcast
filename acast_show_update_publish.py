#!/usr/bin/env python3
"""Rename the existing approved NYT show and publish one newest official audio episode."""
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

from playwright.sync_api import sync_playwright

import publisher_acast_agent as agent

ROOT = Path(__file__).resolve().parent
REGISTRY = ROOT / "publisher_permissions.json"
SHOW_URL_EXPECTED = "https://open.acast.com/networks/68d25b71325b3a0ac83f88c4/shows/6b1e36b7418afd86e02f03ac"
OLD_TITLE = "Independent The New York Times Audio Briefing"
NEW_TITLE = "The New York Times"
NEW_SUMMARY = "Audio from The New York Times."
OFFICIAL_AUDIO_FEED = "https://feeds.simplecast.com/Sl5CSM3S"
PUBLISHER = "The New York Times"


def load_registry():
    data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    rows = data.get("publishers", [])
    if not isinstance(rows, list):
        raise RuntimeError("publisher_permissions.json has no valid publishers list.")
    row = next((r for r in rows if r.get("publisher") == PUBLISHER), None)
    if not row:
        raise RuntimeError("The New York Times registry record is missing.")
    if str(row.get("acast_show_url", "")).rstrip("/") != SHOW_URL_EXPECTED:
        raise RuntimeError("The saved Acast URL does not match the existing verified show; refusing to create or edit another show.")
    if row.get("upload_approved_by_user") is not True or row.get("us_based_confirmed") is not True:
        raise RuntimeError("The New York Times publisher record is not marked user-approved.")
    return data, row


def verify_audio_feed():
    ok, entries = agent.is_feed(OFFICIAL_AUDIO_FEED)
    if not ok or not entries:
        raise RuntimeError("The New York Times podcast feed could not be read as an RSS/Atom feed with direct media enclosures.")
    newest = max(entries, key=lambda item: agent.parse_date(item.get("published_raw", "")))
    media_url = str(newest.get("url", "")).strip()
    if not media_url or agent.host(media_url) in ("nytimes.com", "www.nytimes.com"):
        raise RuntimeError("The newest feed item did not resolve to a direct media enclosure; no episode will be uploaded.")

    # A one-byte range request validates that the enclosure is reachable without
    # downloading the complete episode before the publisher's duplicate check.
    request = Request(
        media_url,
        headers={"User-Agent": agent.USER_AGENT, "Range": "bytes=0-0"},
    )
    with urlopen(request, timeout=30) as response:
        content_type = str(response.headers.get("Content-Type", "")).split(";", 1)[0].lower()
        response.read(1)
    if not (content_type.startswith("audio/") or content_type in ("application/octet-stream", "binary/octet-stream")):
        raise RuntimeError("The latest feed enclosure did not respond with an audio media content type.")

    print("OFFICIAL_AUDIO_FEED_VERIFIED:", OFFICIAL_AUDIO_FEED)
    print("FEED_ITEMS_WITH_MEDIA:", len(entries))
    print("NEWEST_EPISODE_TITLE:", newest.get("title", ""))
    print("NEWEST_MEDIA_CONTENT_TYPE:", content_type)


def rename_existing_show(row):
    state = os.getenv("ACAST_STORAGE_STATE", "").strip()
    if not state:
        raise RuntimeError("Missing ACAST_STORAGE_STATE; cannot access the confirmed Acast account.")

    show_url = row["acast_show_url"].rstrip("/")
    settings_url = show_url + "/settings"
    work_dir = ROOT / "output" / "acast-show-update"
    work_dir.mkdir(parents=True, exist_ok=True)
    state_path = work_dir / "storage_state.json"
    state_path.write_text(state, encoding="utf-8")

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                context = browser.new_context(storage_state=str(state_path))
                page = context.new_page()
                response_log = []
                page.on("response", lambda response: response_log.append({
                    "status": response.status,
                    "method": response.request.method,
                    "path": re.sub(r"\\?.*$", "", response.url.split("#", 1)[0])[:220]
                }) if re.search(r"show|setting|api", response.url, re.I) else None)
                page.goto(settings_url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(4500)

                title = page.locator("#general_title")
                summary = page.locator("[contenteditable='true']")
                if not title.count() or not summary.count():
                    raise RuntimeError("Acast show settings did not expose the expected title and summary fields.")
                current_title = title.first.input_value().strip()
                if current_title not in (OLD_TITLE, NEW_TITLE):
                    raise RuntimeError("The existing show title changed unexpectedly; refusing to overwrite it.")

                if current_title != NEW_TITLE:
                    title.first.fill(NEW_TITLE)
                current_summary = " ".join(summary.first.inner_text().split())
                if current_summary != NEW_SUMMARY:
                    summary.first.fill(NEW_SUMMARY)

                title.first.press("Tab")
                summary.first.press("Tab")
                save = page.locator("button.ant-btn-primary:visible").filter(has_text=re.compile(r"^Save$", re.I))
                if not save.count():
                    labels = page.locator("button:visible").evaluate_all(
                        "els => els.map(b => (b.innerText || b.getAttribute('aria-label') || '').trim())"
                    )
                    raise RuntimeError("Acast primary Save control not found. Visible labels: " + json.dumps(labels[:60]))
                save.last.scroll_into_view_if_needed()
                save.last.click(timeout=15000)
                page.wait_for_timeout(7000)
                print("ACAST_SAVE_NETWORK_RESPONSES:", json.dumps(response_log[-30:], ensure_ascii=False)[:6000])
                print("ACAST_SAVE_STATUS_TEXT:", " ".join(page.locator("body").inner_text().split())[-700:])
                page.reload(wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(5000)

                verified_title = page.locator("#general_title")
                verified_summary = page.locator("[contenteditable='true']")
                if not verified_title.count() or verified_title.first.input_value().strip() != NEW_TITLE:
                    raise RuntimeError("Acast did not retain the exact requested show title after saving.")
                if not verified_summary.count() or " ".join(verified_summary.first.inner_text().split()) != NEW_SUMMARY:
                    raise RuntimeError("Acast did not retain the revised show summary after saving.")

                print("ACAST_EXISTING_SHOW_RENAMED:", NEW_TITLE)
                print("ACAST_SUMMARY_VERIFIED:", NEW_SUMMARY)
                print("ACAST_SHOW_URL:", show_url)
                context.close()
            finally:
                browser.close()
    finally:
        state_path.unlink(missing_ok=True)


def main():
    if os.getenv("ACAST_DRY_RUN", "false").strip().lower() in ("1", "true", "yes"):
        raise RuntimeError("This is the explicitly approved live one-time publish workflow; ACAST_DRY_RUN must be false.")

    data, row = load_registry()
    verify_audio_feed()
    rename_existing_show(row)

    row["acast_title"] = NEW_TITLE
    row["acast_summary"] = NEW_SUMMARY
    row["official_feed_url"] = OFFICIAL_AUDIO_FEED
    row["onboarding_status"] = "SHOW_CREATED_ACTIVE_30_MIN_SCHEDULE"
    row["last_show_settings_verified_at"] = datetime.now(timezone.utc).isoformat()
    agent.write_registry(data)

    print("PUBLISHING_ONE_NEWEST_UNSEEN_OFFICIAL_AUDIO_EPISODE")
    agent.publish_one(row, registry_data=data)

    confirmation = ROOT / "output" / "acast" / "acast_published.json"
    if not confirmation.is_file():
        raise RuntimeError("Acast did not create its publication confirmation file; check whether the newest official episode was already in history or Acast rejected the upload.")
    result = json.loads(confirmation.read_text(encoding="utf-8"))
    if result.get("status") != "published":
        raise RuntimeError("Acast did not confirm a Published episode.")
    print("NYT_FIRST_EPISODE_CONFIRMED_PUBLISHED:", result.get("title", ""))
    print("NYT_SHOW_UPDATE_AND_PUBLISH_COMPLETE")


if __name__ == "__main__":
    main()
