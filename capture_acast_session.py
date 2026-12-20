#!/usr/bin/env python3
"""Capture a fresh Acast Playwright storage state after the user signs in locally.

Run this on the user's own Windows PC. The user completes Acast login/CAPTCHA
in the visible browser; this script does not automate or bypass verification.
"""
import json
from pathlib import Path
from playwright.sync_api import sync_playwright

OUTPUT = Path("acast_storage_state.json")

def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto("https://login.acast.com/login", wait_until="domcontentloaded", timeout=60000)
        print("\nAcast has opened in a visible browser.")
        print("Sign in normally and complete any verification yourself.")
        print("When you can see your Acast dashboard at open.acast.com, return here.")
        input("Press ENTER only after the dashboard is open: ")
        page.goto("https://open.acast.com/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)
        if "open.acast.com" not in page.url or "login.acast.com" in page.url:
            browser.close()
            raise SystemExit("Acast dashboard is not authenticated. No session file was saved.")
        text = page.locator("body").inner_text()
        if any(word in text.lower() for word in ("captcha", "not a robot", "verify you are human", "unusual traffic")):
            browser.close()
            raise SystemExit("Acast is still showing a verification challenge. Complete it manually first.")
        context.storage_state(path=str(OUTPUT))
        browser.close()
    print(f"Fresh Acast session saved locally to: {OUTPUT.resolve()}")
    print("Keep this file private. Do not upload it to GitHub as a normal file.")
    print("Use: gh secret set ACAST_STORAGE_STATE < acast_storage_state.json")

if __name__ == "__main__":
    main()
