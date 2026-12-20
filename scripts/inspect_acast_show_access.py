#!/usr/bin/env python3
"""Read-only inspection of the Vox Acast show dashboard and its access controls."""
import json
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "output" / "acast" / "storage_state.json"
OUT = ROOT / "output" / "acast" / "vox_access_audit.json"
SHOW_URL = "https://open.acast.com/networks/68d25b71325b3a0ac83f88c4/shows/6b270962baf5fbc0563f0acc"

def main():
    if not STATE.is_file():
        raise SystemExit("Saved Acast browser state is missing; no login was attempted.")

    result = {
        "show": "Vox",
        "requested_url": SHOW_URL,
        "status": "unknown",
        "final_url": "",
        "page_title": "",
        "access_text_matches": [],
        "relevant_controls": [],
        "relevant_links": [],
        "notes": [],
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(storage_state=str(STATE))
        page = context.new_page()
        try:
            page.goto(SHOW_URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(7000)
            result["final_url"] = page.url
            result["page_title"] = page.title()
            host = page.url.split("/")[2].lower() if "://" in page.url else ""
            body = page.locator("body").inner_text(timeout=15000)
            lower = body.lower()
            OUT.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(OUT.parent / "vox_show_dashboard.png"), full_page=True)
            result["dashboard_text_excerpt"] = body[:3000]
            result["settings_dom_nodes"] = page.locator("body").evaluate(
                "(body) => Array.from(body.querySelectorAll(\"*\")).filter(el => (el.innerText || \"\").trim() === \"Settings\").slice(0, 8).map(el => ({tag: el.tagName, role: el.getAttribute(\"role\"), ariaLabel: el.getAttribute(\"aria-label\"), href: el.getAttribute(\"href\"), className: String(el.className || \"\").slice(0, 180), parentTag: el.parentElement ? el.parentElement.tagName : null, parentText: el.parentElement ? (el.parentElement.innerText || \"\").trim().slice(0, 200) : null}))"
            )

            if host == "login.acast.com" or "login.acast.com" in page.url:
                result["status"] = "login_required"
                result["notes"].append("The saved account session was redirected to Acast login.")
            elif any(term in lower for term in (
                "i'm not a robot", "im not a robot", "captcha",
                "verify you are human", "unusual traffic",
            )):
                result["status"] = "security_challenge"
                result["notes"].append("Acast presented a security challenge; it was not bypassed.")
            elif any(term in lower for term in (
                "you don't have access", "you do not have access",
                "not authorized to access", "access denied", "permission denied",
            )):
                result["status"] = "show_access_denied"
            elif host == "open.acast.com" and any(term in lower for term in (
                "new episode", "episodes", "publish settings", "show settings",
            )):
                result["status"] = "dashboard_accessible"
            elif host == "open.acast.com":
                result["status"] = "acast_open_unconfirmed"
            else:
                result["status"] = "unexpected_page"

            keywords = (
                "access", "permission", "invite", "member", "team",
                "collaborator", "owner", "settings", "user management",
            )
            for line in body.splitlines():
                clean = " ".join(line.split())
                if clean and any(key in clean.lower() for key in keywords):
                    result["access_text_matches"].append(clean[:220])
            result["access_text_matches"] = result["access_text_matches"][:40]

            for element in page.locator("button, [role=button]").all():
                try:
                    label = " ".join((element.inner_text(timeout=1000) or "").split())
                    if label and any(key in label.lower() for key in keywords):
                        result["relevant_controls"].append(label[:120])
                except Exception:
                    pass
            result["relevant_controls"] = list(dict.fromkeys(result["relevant_controls"]))[:30]

            for element in page.locator("a[href]").all():
                try:
                    label = " ".join((element.inner_text(timeout=1000) or "").split())
                    href = element.get_attribute("href") or ""
                    combined = (label + " " + href).lower()
                    if any(key in combined for key in keywords):
                        result["relevant_links"].append({
                            "text": label[:120],
                            "href": href[:400],
                        })
                except Exception:
                    pass
            result["relevant_links"] = result["relevant_links"][:40]

            # Acast manages invitations in User Management. Inspect it read-only;
            # do not submit invitations or alter any roles in this audit.
            um_page = context.new_page()
            um = {
                "status": "unknown",
                "final_url": "",
                "page_title": "",
                "vox_lines": [],
                "role_and_invite_lines": [],
                "buttons": [],
                "links": [],
            }
            um_page.goto("https://user-management.acast.com", wait_until="domcontentloaded", timeout=60000)
            um_page.wait_for_timeout(7000)
            um["final_url"] = um_page.url
            um["page_title"] = um_page.title()
            um_host = um_page.url.split("/")[2].lower() if "://" in um_page.url else ""
            um_body = um_page.locator("body").inner_text(timeout=15000)
            um_lower = um_body.lower()
            um_page.screenshot(path=str(OUT.parent / "vox_user_management.png"), full_page=True)
            if um_host == "login.acast.com" or "login.acast.com" in um_page.url:
                um["status"] = "login_required"
            elif any(term in um_lower for term in ("captcha", "verify you are human", "unusual traffic")):
                um["status"] = "security_challenge"
            elif "user management" in um_lower or "invite user" in um_lower:
                um["status"] = "user_management_open"
            else:
                um["status"] = "opened_unconfirmed"
            for line in um_body.splitlines():
                clean_line = " ".join(line.split())
                if not clean_line:
                    continue
                if "vox" in clean_line.lower():
                    um["vox_lines"].append(clean_line[:220])
                if any(term in clean_line.lower() for term in ("owner", "admin", "invite user", "permission", "role")):
                    um["role_and_invite_lines"].append(clean_line[:220])
            um["vox_lines"] = um["vox_lines"][:20]
            um["role_and_invite_lines"] = um["role_and_invite_lines"][:30]
            for element in um_page.locator("button, [role=button]").all():
                try:
                    label = " ".join((element.inner_text(timeout=1000) or "").split())
                    if label and any(term in label.lower() for term in ("invite", "user", "manage", "edit")):
                        um["buttons"].append(label[:120])
                except Exception:
                    pass
            um["buttons"] = list(dict.fromkeys(um["buttons"]))[:20]
            for element in um_page.locator("a[href]").all():
                try:
                    label = " ".join((element.inner_text(timeout=1000) or "").split())
                    href = element.get_attribute("href") or ""
                    if any(term in (label + " " + href).lower() for term in ("vox", "user", "network", "show", "invite")):
                        um["links"].append({"text": label[:120], "href": href[:400]})
                except Exception:
                    pass
            um["links"] = um["links"][:30]
            result["user_management"] = um
            um_page.close()
        finally:
            context.close()
            browser.close()

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("VOX_ACCESS_AUDIT: " + json.dumps(result, ensure_ascii=False))

if __name__ == "__main__":
    main()
