from pathlib import Path
from urllib.parse import urlparse
import sys

from playwright.sync_api import sync_playwright

CREATOR_HOME = "https://open.acast.com/"
OUTPUT_NAME = "ACAST_STORAGE_STATE.json"


def main():
    output_dir = Path.home() / "Desktop"
    if not output_dir.exists():
        output_dir = Path.home()
    output_path = output_dir / OUTPUT_NAME

    print("\nAcast one-time session setup")
    print("----------------------------")
    print("A real Chromium browser will open at Acast's creator dashboard.")
    print("1. Sign in and complete any CAPTCHA or verification yourself.")
    print("2. In that same browser, open your show and its Episodes page.")
    print("3. Return here and press Enter only after the Episodes page loads.")
    print("Your password and session data are never printed.\n")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        page = context.new_page()
        try:
            page.goto(CREATOR_HOME, wait_until="domcontentloaded", timeout=60000)
            input(
                "After signing in and opening your show's Episodes page in the browser, "
                "press Enter here..."
            )

            current = urlparse(page.url)
            host = (current.hostname or "").lower()
            if not (host == "acast.com" or host.endswith(".acast.com")):
                raise RuntimeError(
                    "The current page is not on an Acast domain. Current address: " + page.url
                )
            if host == "login.acast.com" or "login" in (current.path or "").lower():
                raise RuntimeError(
                    "The browser is still on Acast's login page. Finish signing in and open "
                    "your show's Episodes page, then try again."
                )

            body = page.locator("body").inner_text(timeout=10000).lower()
            error_markers = (
                "oops!, something went wrong",
                "something went wrong",
                "invalid captcha value",
                "please try again",
            )
            if any(marker in body for marker in error_markers):
                raise RuntimeError(
                    "Acast is displaying an error page, so no session file was saved. "
                    "Try opening https://open.acast.com/ in your normal browser first. "
                    "If that also fails, contact Acast support."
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
