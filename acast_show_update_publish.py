#!/usr/bin/env python3
"""Rename the existing approved NYT show and publish one newest official audio episode."""
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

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
    if row.get("acast_show_url", "").rstrip("/") != SHOW_URL_EXPECTED:
        raise RuntimeError("The saved Acast URL does not match the existing verified show; refusing to create or edit another show.")
    if row.get("upload_approved_by_user") is not True or row.get("us_based_confirmed") is not True:
        raise RuntimeError("The New York Times publisher record is not marked user-approved.")
    return data, row


def verify_audio_feed():
    raw = agent.fetch(OFFICIAL_AUDIO_FEED, timeout=30)
    entries = agent.parse_feed_document(raw, OFFICIAL_AUDIO_FEED)
    if not entries:
        raise RuntimeError("The New York Times audio feed did not contain usable RSS/Atom entries.")

    import xml.etree.ElementTree as ET
    root = ET.fromstring(raw)
    audio_ids = set()
    for entry in [n for n in root.iter() if n.tag.rsplit("}", 1)[-1].lower() in ("item", "entry")]:
        for node in entry.iter():
            name = node.tag.rsplit("}", 1)[-1].lower()
            mime = str(node.attrib.get("type", "")).lower()
            media_url = str(node.attrib.get("url", ""))
            if (name in ("enclosure", "content", "player") and media_url and
                    (mime.startswith(("audio/", "video/")) or
                     re.search(r"\\.(mp3|m4a|aac|wav|ogg|mp4|m4v|mov|webm|m3u8)(?:[?#]|$)", media_url, re.I))):
                audio_ids.add(media_url)

    if not audio_ids:
        raise RuntimeError("The selected official RSS feed did not expose any audio/video enclosures. No episode will be uploaded.")

    if not any(item.get("url") in audio_ids for item in entries):
        raise RuntimeError("The feed's downloadable media enclosures could not be matched to its parsed episode items.")

    print("OFFICIAL_AUDIO_FEED_VERIFIED:", OFFICIAL_AUDIO_FEED)
    print("FEED_ITEMS_PARSED:", len(entries))
    print("MEDIA_ENCLOSURES_FOUND:", len(audio_ids))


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

                save = page.get_by_role("button", name=re.compile(r"^Save$", re.I))
                if not save.count():
                    raise RuntimeError("Acast settings Save button was not found.")
                save.last.click()
                page.wait_for_timeout(2500)

                page.reload(wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(3500)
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
        raise RuntimeError("Acast did not create its publication confirmation file.")
    result = json.loads(confirmation.read_text(encoding="utf-8"))
    if result.get("status") != "published":
        raise RuntimeError("Acast did not confirm a Published episode.")
    print("NYT_FIRST_EPISODE_CONFIRMED_PUBLISHED:", result.get("title", ""))
    print("NYT_SHOW_UPDATE_AND_PUBLISH_COMPLETE")


if __name__ == "__main__":
    main()
