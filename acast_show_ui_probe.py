"""Read-only audit of the actual Acast session, show registry, and access records."""
import json
import os
import re
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright

CONFIRMED_ACCOUNT_EMAIL = "briankuriah237@gmail.com"
SHOW_ID = "6b1e36b7418afd86e02f03ac"
NETWORK_ID = "68d25b71325b3a0ac83f88c4"


def mask_email(email):
    local, _, domain = str(email).partition("@")
    if not domain:
        return "[not-email]"
    return (local[:1] + "***@" + domain) if local else "***@" + domain


def walk(obj, path="$"):
    if isinstance(obj, dict):
        yield path, obj
        for key, value in obj.items():
            yield from walk(value, path + "." + str(key))
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            yield from walk(value, path + f"[{index}]")


def summarize_endpoint(label, status, obj):
    matches = []
    roles = []
    names = []
    ids_match = False
    for path, node in walk(obj):
        if not isinstance(node, dict):
            continue
        for key, value in node.items():
            k = str(key).lower()
            if k in ("email", "useremail", "user_email") and isinstance(value, str) and "@" in value:
                matches.append({
                    "confirmed_account_match": value.lower() == CONFIRMED_ACCOUNT_EMAIL,
                    "masked_email": mask_email(value)
                })
            if k in ("role", "roles", "access", "permissions", "permission", "level", "userrole", "user_role"):
                if isinstance(value, (str, int, bool)):
                    roles.append(str(value)[:120])
                elif isinstance(value, list):
                    roles.extend(str(x)[:120] for x in value[:12] if isinstance(x, (str, int, bool)))
                elif isinstance(value, dict):
                    roles.extend(str(x)[:120] for x in value.values() if isinstance(x, (str, int, bool)))
            if k in ("name", "title", "showname", "networkname") and isinstance(value, str):
                if value.strip():
                    names.append(value.strip()[:160])
            if k in ("id", "showid", "show_id", "networkid", "network_id") and str(value) in (SHOW_ID, NETWORK_ID):
                ids_match = True
    safe = {
        "label": label,
        "http_status": status,
        "top_level_type": type(obj).__name__,
        "top_level_keys": list(obj.keys())[:60] if isinstance(obj, dict) else [],
        "matches_to_confirmed_account": matches[:20],
        "role_or_access_values": list(dict.fromkeys(roles))[:40],
        "names": list(dict.fromkeys(names))[:30],
        "contains_expected_show_or_network_id": ids_match,
    }
    print("ACAST_API_AUDIT:", json.dumps(safe, ensure_ascii=False))


def main():
    state = os.getenv("ACAST_STORAGE_STATE", "").strip()
    if not state:
        raise RuntimeError("Missing ACAST_STORAGE_STATE; cannot inspect Acast session.")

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
                page.goto(
                    f"https://open.acast.com/networks/{NETWORK_ID}/shows/{SHOW_ID}",
                    wait_until="domcontentloaded",
                    timeout=60000,
                )
                page.wait_for_timeout(5000)

                endpoints = [
                    ("current_user", "/api/me"),
                    ("current_acast_user", "/api/me/acast-user"),
                    ("customer", "/api/customer"),
                    ("network_list", "/api/networks"),
                    ("show_list", "/api/shows"),
                    ("expected_network", f"/api/networks/{NETWORK_ID}"),
                    ("expected_network_access", f"/api/networks/{NETWORK_ID}/access"),
                    ("expected_show", f"/api/shows/{SHOW_ID}"),
                    ("expected_show_access", f"/api/shows/{SHOW_ID}/access"),
                ]
                for label, path in endpoints:
                    try:
                        response = context.request.get("https://open.acast.com" + path, timeout=30000)
                        try:
                            payload = response.json()
                        except Exception:
                            payload = {"non_json_response": True}
                        summarize_endpoint(label, response.status, payload)
                    except Exception as exc:
                        print("ACAST_API_AUDIT_ERROR:", label, type(exc).__name__)

                page.goto("https://user-management.acast.com", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(4000)
                user_management = page.evaluate("""() => ({
                  url: location.href,
                  title: document.title,
                  body: (document.body?.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 4000),
                  links: [...document.querySelectorAll('a[href]')].slice(0, 60).map(a => ({
                    text: (a.innerText || a.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 120),
                    url: a.href.split('?')[0]
                  }))
                })""")
                print("ACAST_USER_MANAGEMENT_VIEW:", json.dumps(user_management, ensure_ascii=False)[:7000])
                print("CONFIRMED_ACCOUNT_EMAIL_WAS_NOT_EMITTED:", mask_email(CONFIRMED_ACCOUNT_EMAIL))
                print("ACAST_SESSION_AND_ACCESS_AUDIT_COMPLETE")
                context.close()
            finally:
                browser.close()
    finally:
        state_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
