"""Read-only check of the authenticated Acast account and the created show."""
import json
import os
import re
from pathlib import Path
from playwright.sync_api import sync_playwright


def clean(value, limit=2400):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def main():
    state = os.getenv("ACAST_STORAGE_STATE", "").strip()
    registry = json.loads(Path("publisher_permissions.json").read_text(encoding="utf-8"))
    nytimes = next((row for row in registry.get("publishers", [])
                    if row.get("publisher") == "The New York Times"), None)
    target = str((nytimes or {}).get("acast_show_url", "")).strip()
    if not state or not target:
        raise RuntimeError("Acast session or verified New York Times show URL is missing.")

    temp = Path("output/acast-show-probe")
    temp.mkdir(parents=True, exist_ok=True)
    state_path = temp / "storage_state.json"
    state_path.write_text(state, encoding="utf-8")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                context = browser.new_context(storage_state=str(state_path))
                page = context.new_page()
                page.goto("https://open.acast.com/", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(5000)

                print("ACCOUNT_PAGE_TITLE:", clean(page.title(), 300))
                print("ACCOUNT_LANDING_URL:", page.url)
                print("ACCOUNT_HEADER_TEXT:", clean(page.locator("body").inner_text(), 900))

                anchors = page.locator('a[href*="/shows/"]')
                existing = []
                for i in range(min(anchors.count(), 300)):
                    a = anchors.nth(i)
                    try:
                        existing.append({
                            "title": clean(a.inner_text(), 180),
                            "href": clean(a.get_attribute("href"), 400)
                        })
                    except Exception:
                        continue
                print("ACCOUNT_SHOW_LINK_COUNT:", len(existing))
                print("ACCOUNT_SHOW_LINKS:", json.dumps(existing, ensure_ascii=False))

                response = page.goto(target, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(4000)
                print("TARGET_HTTP_STATUS:", response.status if response else None)
                print("TARGET_FINAL_URL:", page.url)
                print("TARGET_PAGE_TITLE:", clean(page.title(), 300))
                print("TARGET_PAGE_TEXT:", clean(page.locator("body").inner_text(), 2400))
                print("TARGET_ACCESS_CHECK_COMPLETE")
                context.close()
            finally:
                browser.close()
    finally:
        state_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
