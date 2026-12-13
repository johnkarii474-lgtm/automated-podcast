"""Read-only inspection of the existing Acast show's settings structure."""
import json
import os
import re
from pathlib import Path
from playwright.sync_api import sync_playwright


def main():
    state = os.getenv("ACAST_STORAGE_STATE", "").strip()
    registry = json.loads(Path("publisher_permissions.json").read_text(encoding="utf-8"))
    row = next((x for x in registry.get("publishers", [])
                if x.get("publisher") == "The New York Times"), None)
    target = str((row or {}).get("acast_show_url", "")).strip().rstrip("/")
    if not state or not target:
        raise RuntimeError("Acast session or verified New York Times show URL is missing.")

    tmp = Path("output/acast-show-probe")
    tmp.mkdir(parents=True, exist_ok=True)
    state_path = tmp / "storage_state.json"
    state_path.write_text(state, encoding="utf-8")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                context = browser.new_context(storage_state=str(state_path))
                page = context.new_page()
                page.goto(target + "/settings", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(5000)

                data = page.evaluate("""() => {
                  const clean = el => (el?.innerText || el?.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 500);
                  const chain = el => {
                    const out = [];
                    for (let n = el, i = 0; n && i < 6; n = n.parentElement, i++) {
                      out.push({
                        tag: n.tagName.toLowerCase(),
                        id: n.id || '',
                        cls: typeof n.className === 'string' ? n.className.slice(0, 160) : '',
                        text: clean(n),
                        form: !!n.closest('form')
                      });
                    }
                    return out;
                  };
                  const title = document.querySelector('#general_title');
                  const summary = document.querySelector('[contenteditable="true"]');
                  const buttons = [...document.querySelectorAll('button')].filter(el => {
                    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                    return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
                  }).map((el, index) => ({
                    index,
                    text: clean(el),
                    disabled: !!el.disabled,
                    cls: typeof el.className === 'string' ? el.className.slice(0, 160) : '',
                    ancestry: chain(el)
                  }));
                  const fields = [title, summary].filter(Boolean).map(el => ({
                    tag: el.tagName.toLowerCase(),
                    id: el.id || '',
                    value: el.value || clean(el),
                    ancestry: chain(el)
                  }));
                  return {
                    url: location.href,
                    pageHeading: clean(document.querySelector('h1')),
                    fields,
                    buttons: buttons.filter(b => b.text.toLowerCase() === 'save' || b.text),
                    toasts: [...document.querySelectorAll('[role="alert"],[role="status"],.ant-message,.ant-notification')]
                      .map(clean).filter(Boolean).slice(0, 20)
                  };
                }""")
                print("ACAST_SETTINGS_STRUCTURE:", json.dumps(data, ensure_ascii=False)[:15000])
                print("ACAST_SETTINGS_READONLY_PROBE_COMPLETE")
                context.close()
            finally:
                browser.close()
    finally:
        state_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
