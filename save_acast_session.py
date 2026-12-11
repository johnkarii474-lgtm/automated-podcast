from pathlib import Path
from urllib.parse import urlparse
import sys

from playwright.sync_api import sync_playwright

LOGIN_URL = "https://login.acast.com/login"
SHOW_URL = "https://open.acast.com/networks/68d25b71325b3a0ac83f88c4/shows/6b0a52871318d7444cd66152/episodes"
OUTPUT_NAME = "ACAST_STORAGE_STATE.json"


def main():
    output_dir = Path.home() / "Desktop"
    if not output_dir.exists():
        output_dir = Path.home()
    output_path = output_dir / OUTPUT_NAME

    print("\nAcast one-time session setup")
    print("----------------------------")
    print("A real Chromium browser will open.")
    print("1. Sign in to Acast in that browser.")
    print("2. Complete any CAPTCHA or verification yourself.")
    print("3. Wait until sign-in has finished, then return here.")
    print("Your password and session data are never printed.\n")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()
        try:
            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=60000)
            input("When you have successfully signed in to Acast, press Enter here...")
            page.goto(SHOW_URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(5000)

            current = urlparse(page.url)
            if current.hostname not in ("open.acast.com", "app.acast.com", "acast.com") and not (current.hostname or "").endswith(".acast.com"):
                raise RuntimeError(
                    "Acast did not open the show dashboard. The browser is still at: "
                    + page.url
                    + "\nFinish sign-in in the browser, then run this helper again."
                )
            if current.hostname == "login.acast.com" or "login" in (current.path or "").lower():
                raise RuntimeError(
                    "Acast still shows the login page. Complete sign-in and CAPTCHA, then try again."
                )

            context.storage_state(path=str(output_path))
            print("\nSUCCESS: Acast session saved.")
            print("File: " + str(output_path))
            print("\nNext: copy the COMPLETE contents of this file into the GitHub Actions")
            print("repository secret named ACAST_STORAGE_STATE.")
            print("Do NOT upload this file to the repository or send it in chat.")
            print("Treat it like a password. Delete the local file after adding the secret.")
            input("\nPress Enter to close the browser...")
        finally:
            context.close()
            browser.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("\nSETUP DID NOT FINISH: " + str(exc))
        input("Press Enter to close...")
        sys.exit(1)
