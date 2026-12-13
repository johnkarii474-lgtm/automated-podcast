"""Read-only inspection of Acast's required new-show fields; never submits the form."""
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
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            context = browser.new_context(storage_state=str(state_path))
            page = context.new_page()
            page.goto("https://open.acast.com/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(5000)
            print("ACCOUNT_PAGE:", page.title(), page.url)
            anchors = page.locator('a[href*="/shows/"]')
            existing = []
            for i in range(min(anchors.count(), 300)):
                a = anchors.nth(i)
                try:
                    existing.append({
                        "title": (a.inner_text() or "").strip(),
                        "href": a.get_attribute("href") or ""
                    })
                except Exception:
                    continue
            print("EXISTING_SHOW_COUNT:", len(existing))
            for item in existing:
                print("EXISTING_SHOW:", item["title"], item["href"])
            new_show = page.get_by_text("New show", exact=True)
            if not new_show.count():
                new_show = page.get_by_role("button", name="New show")
            if not new_show.count():
                raise RuntimeError("New show control was not found. Page text: " + page.locator("body").inner_text()[:1500])
            new_show.first.click()
            page.wait_for_timeout(1500)
            create_option = page.get_by_text("I want to create a new show", exact=False)
            if create_option.count():
                create_option.first.click()
            else:
                option = page.get_by_role("button", name="I want to create a new show")
                if not option.count():
                    raise RuntimeError("Create new show option was not found: " + page.locator("body").inner_text()[:1500])
                option.first.click()
            page.wait_for_timeout(3000)
            info = page.evaluate("""() => {
              const visible = el => {
                const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
              };
              const clean = v => (v || '').replace(/\\s+/g, ' ').trim().slice(0, 400);
              const fields = [...document.querySelectorAll('input,textarea,select,[role=combobox],[contenteditable=true]')]
                .filter(visible).map(el => {
                  let p = el;
                  const ancestors = [];
                  for (let i = 0; p && i < 4; i++, p = p.parentElement) {
                    ancestors.push({
                      tag: p.tagName.toLowerCase(),
                      role: clean(p.getAttribute('role')),
                      text: clean(p.innerText || p.textContent),
                      ariaLabel: clean(p.getAttribute('aria-label')),
                      html: (p.outerHTML || '').slice(0, 1000)
                    });
                  }
                  return {
                    tag: el.tagName.toLowerCase(),
                    type: clean(el.getAttribute('type')),
                    name: clean(el.getAttribute('name')),
                    placeholder: clean(el.getAttribute('placeholder')),
                    aria: clean(el.getAttribute('aria-label')),
                    label: clean(el.labels ? [...el.labels].map(x => x.innerText).join(' ') : ''),
                    role: clean(el.getAttribute('role')),
                    ancestors
                  };
                });
              const buttons = [...document.querySelectorAll('button,[role=button]')]
                .filter(visible).map(el => clean(el.innerText || el.getAttribute('aria-label'))).filter(Boolean);
              return {title: document.title, url: location.href,
                text: clean(document.body.innerText).slice(0, 3500), fields, buttons};
            }""")
            print("CREATE_FORM_INSPECTION:", json.dumps(info, ensure_ascii=False))
            page.locator("#title").fill("Agent Form Validation Only")
            page.locator('input[data-testid="alias-input"]').fill("agent-form-validation-only")
            page.locator('.ql-editor[contenteditable="true"]').fill("Read-only validation of the Acast show form. This form will not be submitted.")
            category = page.locator(".ant-tree-select input[role='combobox']")
            category.fill("News")
            page.wait_for_timeout(700)
            category_options = page.locator('[role="option"]:visible').all_inner_texts()
            print("CATEGORY_OPTIONS_JOINED:", " || ".join(str(x).strip() for x in category_options))
            print("CATEGORY_SELECTOR_BEFORE_CHOICE:", category.input_value())
            news_option = page.get_by_text("News", exact=True)
            if news_option.count():
                news_option.last.click()
            page.wait_for_timeout(350)
            print("CATEGORY_SELECTOR_AFTER_CHOICE:", category.input_value())
            language = page.locator("#lang")
            language.locator("xpath=../..").click()
            page.wait_for_timeout(350)
            language.fill("English")
            page.wait_for_timeout(700)
            print("LANGUAGE_INPUT_VALUE:", language.input_value())
            english_text = page.get_by_text("English", exact=True)
            print("ENGLISH_TEXT_COUNT:", english_text.count())
            for idx in range(min(english_text.count(), 5)):
                item = english_text.nth(idx)
                print("ENGLISH_TEXT_ITEM:", idx, "visible=", item.is_visible(), "html=", item.evaluate("(el) => el.outerHTML"), "parent=", item.evaluate("(el) => el.parentElement ? el.parentElement.outerHTML.slice(0,900) : ''"))
            if english_text.count() and english_text.last.is_visible():
                english_text.last.click()
            page.wait_for_timeout(500)
            print("LANGUAGE_SELECTOR_AFTER_CLICK:", language.locator("xpath=../..").inner_text())
            print("LANGUAGE_INPUT_VALUE_AFTER_CLICK:", language.input_value())
            print("REQUIRED_FIELDS_INSPECTION_COMPLETE")
            option_html = page.locator('[role="option"]').evaluate_all("(els) => els.map(el => ({text:el.innerText, html:el.outerHTML.slice(0,700), rect:(() => {const r=el.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height}})(), display:getComputedStyle(el).display, visibility:getComputedStyle(el).visibility}))")
            print("ALL_OPTION_DOM:", json.dumps(option_html, ensure_ascii=False))
            print("LANG_SELECTOR_HTML:", language.locator("xpath=../..").evaluate("(el) => el.outerHTML.slice(0,2400)"))
            print("LANGUAGE_SELECTED_TEXT:", language.locator("xpath=../..").inner_text())
            page.wait_for_timeout(1000)
            create = page.locator("button").filter(has_text=__import__("re").compile("Create my new show", __import__("re").I)).last
            print("FORM_CREATE_BUTTON_COUNT:", create.count())
            if create.count():
                print("FORM_CREATE_BUTTON_VISIBLE:", create.is_visible())
                print("FORM_CREATE_BUTTON_ENABLED:", create.is_enabled())
            print("FORM_AFTER_REQUIRED_FIELDS:", page.locator("body").inner_text()[-1800:])
            context.close()
        finally:
            browser.close()
    state_path.unlink(missing_ok=True)

if __name__ == "__main__":
    main()
