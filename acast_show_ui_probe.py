"""Read-only inspection of the existing Acast show settings controls."""
import json
import os
import re
from pathlib import Path
from playwright.sync_api import sync_playwright


def clean(value, limit=1200):
    return re.sub(r"\\s+", " ", str(value or "")).strip()[:limit]


def main():
    state = os.getenv("ACAST_STORAGE_STATE", "").strip()
    registry = json.loads(Path("publisher_permissions.json").read_text(encoding="utf-8"))
    row = next((x for x in registry.get("publishers", [])
                if x.get("publisher") == "The New York Times"), None)
    target = str((row or {}).get("acast_show_url", "")).strip().rstrip("/")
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
                page.goto(target + "/settings", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(5000)

                title = page.locator("#general_title")
                summary = page.locator("[contenteditable='true']")
                print("SETTINGS_URL:", page.url)
                print("CURRENT_TITLE:", clean(title.input_value()) if title.count() else "TITLE_FIELD_NOT_FOUND")
                print("SUMMARY_EDITOR_COUNT:", summary.count())
                if summary.count():
                    summary_text = clean(summary.first.inner_text())
                    print("SUMMARY_LENGTH:", len(summary_text))
                    print("SUMMARY_HAS_INDEPENDENT_WORDING:",
                          bool(re.search(r"independent|not affiliated|not endorsed", summary_text, re.I)))

                buttons = page.locator("button:visible").evaluate_all(
                    """els => els.map((b, i) => ({
                        index: i,
                        text: (b.innerText || b.getAttribute('aria-label') || '').trim().replace(/\\s+/g, ' ').slice(0, 160),
                        type: b.getAttribute('type') || '',
                        disabled: !!b.disabled,
                        ariaDisabled: b.getAttribute('aria-disabled') || ''
                    }))"""
                )
                forms = page.locator("form").evaluate_all(
                    """els => els.map((f, i) => ({
                        index: i,
                        action: f.getAttribute('action') || '',
                        method: f.getAttribute('method') || '',
                        submitButtons: Array.from(f.querySelectorAll('button[type=submit],input[type=submit]'))
                          .map(b => (b.innerText || b.value || b.getAttribute('aria-label') || '').trim())
                    }))"""
                )
                print("SETTINGS_VISIBLE_BUTTONS:", json.dumps(buttons, ensure_ascii=False)[:6000])
                print("SETTINGS_FORMS:", json.dumps(forms, ensure_ascii=False)[:3000])
                print("SETTINGS_INSPECTION_COMPLETE")
                context.close()
            finally:
                browser.close()
    finally:
        state_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
