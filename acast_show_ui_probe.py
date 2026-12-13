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

                landing_text = clean(page.locator("body").inner_text(), 1500)
                print("ACCOUNT_AUTHENTICATED:", not bool(re.search(r"sign in|log in|enter your email", landing_text, re.I)))
                print("ACCOUNT_LANDING_URL:", page.url)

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
                target_path = re.sub(r"/+$", "", target).lower()
                matched_links = [item for item in existing if target_path in str(item.get("href", "")).lower()]
                print("ACCOUNT_SHOW_LINK_COUNT:", len(existing))
                print("TARGET_SHOW_LISTED_IN_ACCOUNT:", bool(matched_links))

                response = page.goto(target, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(4000)
                print("TARGET_HTTP_STATUS:", response.status if response else None)
                print("TARGET_FINAL_URL:", page.url)
                body = clean(page.locator("body").inner_text(), 2400)
                print("TARGET_SHOW_REDIRECTED_TO_LOGIN:", bool(re.search(r"sign in|log in|enter your email", body, re.I)))
                print("TARGET_SHOW_NOT_FOUND:", bool(re.search(r"not found|doesn't exist|no access|permission denied", body, re.I)))
                print("TARGET_SHOW_TEXT_MATCH:", "The New York Times" in body)

                # Read-only inspection of the show's settings form.
                settings_link = page.get_by_text("Settings", exact=True).last
                if settings_link.count() and settings_link.is_visible():
                    settings_link.click()
                    page.wait_for_timeout(2500)
                    print("SETTINGS_PAGE_URL:", page.url)
                    controls = page.locator("input, textarea, [contenteditable='true'], [role='textbox']").evaluate_all(
                        """els => els.filter(el => {
                            const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                            return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
                        }).map(el => ({
                            tag: el.tagName.toLowerCase(),
                            type: el.getAttribute('type') || '',
                            id: el.id || '',
                            name: el.getAttribute('name') || '',
                            placeholder: el.getAttribute('placeholder') || el.getAttribute('data-placeholder') || '',
                            aria: el.getAttribute('aria-label') || '',
                            value: el.value || el.innerText || '',
                            label: (el.labels ? [...el.labels].map(x => x.innerText).join(' ') : '')
                        }))"""
                    )
                    print("SETTINGS_FORM_FIELDS:", json.dumps(controls, ensure_ascii=False)[:6000])
                    print("SETTINGS_PAGE_HEADING:", clean(page.locator("h1,h2").all_inner_texts().__str__(), 500))
                else:
                    print("SETTINGS_LINK_NOT_FOUND")
                print("TARGET_ACCESS_CHECK_COMPLETE")
                context.close()
            finally:
                browser.close()
    finally:
        state_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
