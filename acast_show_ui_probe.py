"""Read-only inspection of Acast login identity, workspace navigation, and show access."""
import json
import os
import re
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright


def mask(value):
    value = str(value or "")
    match = re.search(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\\.[A-Z]{2,}", value, re.I)
    if not match:
        return ""
    email = match.group(0)
    local, _, domain = email.partition("@")
    return (local[:1] + "***@" + domain) if local else "***@" + domain


def clean(value, limit=5000):
    return re.sub(r"\\s+", " ", str(value or "")).strip()[:limit]


def snapshot(page, label):
    data = page.evaluate("""() => {
      const clean = el => (el?.innerText || el?.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 300);
      const visible = el => {
        const r = el.getBoundingClientRect(), s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
      };
      return {
        url: location.href,
        title: document.title,
        body: (document.body?.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 5000),
        links: [...document.querySelectorAll('a[href]')].filter(visible).slice(0, 150).map(a => ({
          text: clean(a),
          href: a.href
        })),
        buttons: [...document.querySelectorAll('button,[role="button"]')].filter(visible).slice(0, 100).map((b, i) => ({
          index: i,
          text: clean(b),
          aria: b.getAttribute('aria-label') || '',
          title: b.getAttribute('title') || '',
          cls: typeof b.className === 'string' ? b.className.slice(0, 120) : ''
        })),
        matchingProfileElements: [...document.querySelectorAll('body *')].filter(visible).filter(el =>
          /account|profile|workspace|organization|network|sign out|log out|briankahihu|johnkarii|@/i.test(clean(el))
        ).slice(0, 40).map(clean)
      };
    }""")
    safe_links = []
    for item in data.get("links", []):
        href = item.get("href", "")
        parsed = urlparse(href)
        safe_links.append({
            "text": item.get("text", ""),
            "url": parsed.scheme + "://" + parsed.netloc + parsed.path if parsed.scheme else href
        })
    data["links"] = safe_links
    data["masked_email_hints"] = list(dict.fromkeys(mask(x) for x in data.get("matchingProfileElements", []) if mask(x)))
    data["matchingProfileElements"] = [
        re.sub(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\\.[A-Z]{2,}", lambda m: mask(m.group(0)), x, flags=re.I)
        for x in data.get("matchingProfileElements", [])
    ]
    print(label + ":", json.dumps(data, ensure_ascii=False)[:14000])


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
                network_events = []
                page.on("response", lambda response: network_events.append({
                    "status": response.status,
                    "method": response.request.method,
                    "host": urlparse(response.url).netloc,
                    "path": urlparse(response.url).path[:220]
                }) if len(network_events) < 250 else None)

                page.goto("https://open.acast.com/networks", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(6000)
                snapshot(page, "ACAST_NETWORKS_LANDING")

                # Inspect the global account/workspace menu; these clicks only open menus.
                for selector in [
                    'button[aria-label*="menu" i]',
                    'button:has-text("Open menu")',
                    'button:has-text("B")'
                ]:
                    try:
                        loc = page.locator(selector)
                        if loc.count() and loc.first.is_visible():
                            loc.first.click(timeout=5000)
                            page.wait_for_timeout(1000)
                            snapshot(page, "AFTER_GLOBAL_MENU_" + str(selector)[:40])
                    except Exception:
                        continue

                # Open the account avatar/menu if a single-letter profile button exists.
                try:
                    avatar = page.locator("button").filter(has_text=re.compile(r"^B$")).first
                    if avatar.count() and avatar.is_visible():
                        avatar.click(timeout=5000)
                        page.wait_for_timeout(1200)
                        snapshot(page, "AFTER_PROFILE_AVATAR_MENU")
                except Exception:
                    pass

                # Open the exact existing show's dashboard and inspect its available navigation.
                page.goto(target, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(5000)
                snapshot(page, "EXISTING_NYT_SHOW_PAGE")

                # Inspect authenticated browser storage metadata without emitting token values.
                storage_meta = page.evaluate("""() => ({
                  localStorageKeys: Object.keys(localStorage),
                  sessionStorageKeys: Object.keys(sessionStorage),
                  title: document.title
                })""")
                cookie_meta = [
                    {"name": c.get("name", ""), "domain": c.get("domain", "")}
                    for c in context.cookies()
                    if "acast" in c.get("domain", "").lower()
                ]
                print("ACAST_STORAGE_METADATA:", json.dumps(storage_meta, ensure_ascii=False))
                print("ACAST_COOKIE_NAMES_ONLY:", json.dumps(cookie_meta, ensure_ascii=False))
                print("ACAST_NETWORK_ENDPOINTS:", json.dumps(network_events[-80:], ensure_ascii=False)[:11000])
                print("ACAST_ACCOUNT_ACCESS_AUDIT_COMPLETE")
                context.close()
            finally:
                browser.close()
    finally:
        state_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
