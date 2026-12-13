"""Inspect Acast's new-show form without creating or changing a show."""
import json
import os
from pathlib import Path
from playwright.sync_api import sync_playwright

def main():
    state = os.getenv("ACAST_STORAGE_STATE", "").strip()
    if not state:
        raise RuntimeError("ACAST_STORAGE_STATE is not configured.")
    temp = Path("output/acast-show-probe")
    temp.mkdir(parents=True, exist_ok=True)
    state_path = temp / "storage_state.json"
    state_path.write_text(state, encoding="utf-8")
    browser = None
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(storage_state=str(state_path))
            page = context.new_page()
            page.goto("https://open.acast.com/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(7000)
            print("START_PAGE:", page.title(), page.url)
            print("START_TEXT:", page.locator("body").inner_text()[:3500])

            new_show = page.get_by_text("New show", exact=True)
            if not new_show.count():
                new_show = page.get_by_role("button", name="New show")
            if not new_show.count():
                print("NEW_SHOW_CONTROL_NOT_FOUND")
                return
            new_show.first.click()
            page.wait_for_timeout(2000)
            print("AFTER_NEW_SHOW:", page.title(), page.url)
            print("CHOOSER_TEXT:", page.locator("body").inner_text()[:2500])

            create_option = page.get_by_text("I want to create a new show", exact=False)
            if create_option.count():
                create_option.first.click()
                page.wait_for_timeout(3500)
            else:
                # Some account layouts present the create option as a button.
                option = page.get_by_role("button", name="I want to create a new show")
                if option.count():
                    option.first.click()
                    page.wait_for_timeout(3500)

            info = page.evaluate("""() => {
              const visible = el => {
                const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
              };
              const clean = v => (v || '').replace(/\\s+/g, ' ').trim().slice(0, 240);
              const fields = [...document.querySelectorAll('input,textarea,select,[role=combobox],[contenteditable=true]')]
                .filter(visible).map(el => ({
                  tag: el.tagName.toLowerCase(),
                  type: clean(el.getAttribute('type')),
                  name: clean(el.getAttribute('name')),
                  placeholder: clean(el.getAttribute('placeholder')),
                  aria: clean(el.getAttribute('aria-label')),
                  label: clean(el.labels ? [...el.labels].map(x => x.innerText).join(' ') : ''),
                  role: clean(el.getAttribute('role')),
                  valuePresent: !!(el.value || el.innerText)
                }));
              const buttons = [...document.querySelectorAll('button,[role=button]')]
                .filter(visible).map(el => clean(el.innerText || el.getAttribute('aria-label'))).filter(Boolean);
              return {title: document.title, url: location.href,
                text: clean(document.body.innerText).slice(0, 5000), fields, buttons};
            }""")
            print("CREATE_FORM_INSPECTION:", json.dumps(info, ensure_ascii=False))
            context.close()
    finally:
        state_path.unlink(missing_ok=True)
        if browser:
            browser.close()

if __name__ == "__main__":
    main()
