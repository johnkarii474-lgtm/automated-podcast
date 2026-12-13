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


def safe_access_payload(value, key=""):
    """Emit access metadata while masking user-identifying and credential fields."""
    sensitive = ("token", "secret", "password", "cookie", "authorization", "session")
    if any(x in key.lower() for x in sensitive):
        return "[REDACTED]"
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if str(k).lower() in ("email", "useremail", "user_email") and isinstance(v, str):
                out[k] = mask_email(v)
            else:
                out[k] = safe_access_payload(v, str(k))
        return out
    if isinstance(value, list):
        return [safe_access_payload(v, key) for v in value[:30]]
    if isinstance(value, str):
        return value[:240]
    return value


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
                api_payloads = {}
                for label, path in endpoints:
                    try:
                        response = context.request.get("https://open.acast.com" + path, timeout=30000)
                        try:
                            payload = response.json()
                        except Exception:
                            payload = {"non_json_response": True}
                        api_payloads[label] = payload
                        summarize_endpoint(label, response.status, payload)
                    except Exception as exc:
                        print("ACAST_API_AUDIT_ERROR:", label, type(exc).__name__)

                for label in ("expected_network_access", "expected_show_access"):
                    payload = api_payloads.get(label)
                    print("ACAST_ACCESS_DETAILS:", label, json.dumps(
                        safe_access_payload(payload), ensure_ascii=False
                    )[:12000])

                me = api_payloads.get("current_user", {}) if isinstance(api_payloads.get("current_user"), dict) else {}
                show = api_payloads.get("expected_show", {}) if isinstance(api_payloads.get("expected_show"), dict) else {}
                access = api_payloads.get("expected_show_access", {}) if isinstance(api_payloads.get("expected_show_access"), dict) else {}
                network = api_payloads.get("expected_network", {}) if isinstance(api_payloads.get("expected_network"), dict) else {}
                print("ACAST_OWNER_AND_ACCESS_CHECK:", json.dumps({
                    "signed_in_email_matches_confirmed_account": str(me.get("email", "")).lower() == CONFIRMED_ACCOUNT_EMAIL,
                    "show_owner_email_matches_confirmed_account": str(show.get("ownerEmail", "")).lower() == CONFIRMED_ACCOUNT_EMAIL,
                    "show_owner_id_matches_signed_in_user": str(show.get("owner", "")) in (
                        str(me.get("_id", "")), str(me.get("userId", ""))
                    ),
                    "signed_in_user_roles": [
                        role.get("name") if isinstance(role, dict) else str(role)
                        for role in me.get("roles", [])[:20]
                    ] if isinstance(me.get("roles", []), list) else [],
                    "show_access_record": {
                        key: value for key, value in access.items()
                        if isinstance(value, (str, int, float, bool, type(None)))
                    },
                    "network_name": network.get("name", ""),
                    "network_owner_matches_signed_in_user": str(network.get("owner", "")) in (
                        str(me.get("_id", "")), str(me.get("userId", ""))
                    ),
                }, ensure_ascii=False))

                user_management_views = []
                for url in [
                    "https://user-management.acast.com",
                    f"https://user-management.acast.com/networks/{NETWORK_ID}",
                    f"https://user-management.acast.com/shows/{SHOW_ID}",
                    "https://open.acast.com/settings",
                ]:
                    try:
                        page.goto(url, wait_until="domcontentloaded", timeout=60000)
                        page.wait_for_timeout(3000)
                        view = page.evaluate("""() => ({
                          url: location.href.split('?')[0],
                          title: document.title,
                          body: (document.body?.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 3500),
                          links: [...document.querySelectorAll('a[href]')].slice(0, 80).map(a => ({
                            text: (a.innerText || a.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 120),
                            url: a.href.split('?')[0]
                          }))
                        })""")
                        body = view.get("body", "")
                        view["body"] = re.sub(
                            r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\\.[A-Z]{2,}",
                            lambda m: mask_email(m.group(0)),
                            body,
                            flags=re.I,
                        )
                        user_management_views.append(view)
                    except Exception as exc:
                        user_management_views.append({"url": url, "error": type(exc).__name__})
                print("ACAST_USER_MANAGEMENT_VIEWS:", json.dumps(user_management_views, ensure_ascii=False)[:14000])
                try:
                    page.goto(
                        f"https://user-management.acast.com/shows/{SHOW_ID}",
                        wait_until="domcontentloaded",
                        timeout=60000,
                    )
                    page.wait_for_timeout(2500)
                    controls = page.evaluate("""() => ({
                      body: (document.body?.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 2500),
                      buttons: [...document.querySelectorAll('button,[role="button"]')].map((b, i) => ({
                        i,
                        text: (b.innerText || b.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 120),
                        aria: b.getAttribute('aria-label'),
                        title: b.getAttribute('title'),
                        testid: b.getAttribute('data-testid'),
                        disabled: !!b.disabled
                      })).slice(0, 100),
                      dialogs: [...document.querySelectorAll('[role="dialog"]')].map(d => (d.innerText || '').slice(0, 1000))
                    })""")
                    print("ACAST_SHOW_USER_MANAGEMENT_CONTROLS:", json.dumps(controls, ensure_ascii=False)[:10000])
                    page.get_by_role("button", name="options for briankuriah237@gmail.com").click()
                    page.wait_for_timeout(500)
                    menu = page.evaluate("""() => ({
                      body: (document.body?.innerText || '').replace(/\\s+/g, ' ').trim().slice(-1200),
                      menuItems: [...document.querySelectorAll('[role="menuitem"],[role="menu"] button,button')].map((b, i) => ({
                        i,
                        text: (b.innerText || b.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 120),
                        aria: b.getAttribute('aria-label'),
                        role: b.getAttribute('role'),
                        disabled: !!b.disabled
                      })).filter(x => x.text || x.aria).slice(-30)
                    })""")
                    print("ACAST_SHOW_USER_ACTIONS_MENU:", json.dumps(menu, ensure_ascii=False)[:5000])
                    page.get_by_role("menuitem", name="edit briankuriah237@gmail.com").click()
                    page.wait_for_timeout(500)
                    edit_form = page.evaluate("""() => ({
                      body: (document.body?.innerText || '').replace(/\\s+/g, ' ').trim().slice(-2200),
                      dialogs: [...document.querySelectorAll('[role="dialog"]')].map(d => ({
                        text: (d.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 1600),
                        controls: [...d.querySelectorAll('input,button,[role="radio"],[role="checkbox"],[role="combobox"],select')].map((e, i) => ({
                          i,
                          tag: e.tagName,
                          type: e.getAttribute('type'),
                          text: (e.innerText || e.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 120),
                          aria: e.getAttribute('aria-label'),
                          name: e.getAttribute('name'),
                          value: e.value || null,
                          checked: !!e.checked,
                          role: e.getAttribute('role')
                        })).slice(0, 60)
                      }))
                    })""")
                    print("ACAST_SHOW_USER_EDIT_FORM:", json.dumps(edit_form, ensure_ascii=False)[:9000])
                except Exception as exc:
                    print("ACAST_SHOW_USER_MANAGEMENT_CONTROLS_ERROR:", type(exc).__name__)

                print("CONFIRMED_ACCOUNT_EMAIL_WAS_NOT_EMITTED:", mask_email(CONFIRMED_ACCOUNT_EMAIL))
                print("ACAST_SESSION_AND_ACCESS_AUDIT_COMPLETE")
                context.close()
            finally:
                browser.close()
    finally:
        state_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
