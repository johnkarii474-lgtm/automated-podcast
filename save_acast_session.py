from pathlib import Path
from urllib.parse import urlparse
import sys

from playwright.sync_api import sync_playwright

CREATOR_HOME = "https://open.acast.com/"
EXPECTED_SHOW_PATH = "/networks/68d25b71325b3a0ac83f88c4/shows/6b0a52871318d7444cd66152/episodes"
OUTPUT_NAME = "ACAST_STORAGE_STATE.json"


def safe_page_label(page):
    parsed = urlparse(page.url)
    return f"{parsed.hostname or '(no host)'}{parsed.path or '/'}"


def inspect_candidate(page):
    parsed = urlparse(page.url)
    host = (parsed.hostname or "").lower()
    if not (host == "acast.com" or host.endswith(".acast.com")):
        return False, "not an Acast page"

    path = (parsed.path or "").lower()
    if host == "login.acast.com" or path.rstrip("/") == "/login":
        return False, "still on the login route"

    try:
        body = page.locator("body").inner_text(timeout=5000).lower()
    except Exception:
        body = ""

    errors = (
        "oops!, something went wrong",
        "invalid captcha value",
        "please try again",
        "something went wrong",
    )
    if any(marker in body for marker in errors):
        return False, "Acast error page"

    # The show episodes URL is the strongest confirmation that the user
    # reached the authenticated area. Other authenticated Acast pages are
    # also accepted because the session state is shared across the domain.
    return True, "Acast page"


def main():
    output_dir = Path.home() / "Desktop"
    if not output_dir.exists():
        output_dir = Path.home()
    output_path = output_dir / OUTPUT_NAME

    print("\nAcast one-time session setup")
    print("----------------------------")
    print("A real Chromium browser will open at Acast's creator dashboard.")
    print("Complete sign-in and CAPTCHA in THAT browser window.")
    print("Then open your show's Episodes page in the SAME window.")
    print("If Acast opens another tab, that is okay; leave it open.")
    print("Return here and press Enter only after the Episodes page is visible.")
    print("Your password and session data are never printed.\n")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        context = browser.new_context()
        first_page = context.new_page()
        try:
            first_page.goto(CREATOR_HOME, wait_until="domcontentloaded", timeout=60000)

            while True:
                input(
                    "\nWhen your show's Episodes page is visible in the Acast browser, "
                    "press Enter here..."
                )

                pages = context.pages
                accepted = None
                statuses = []
                for candidate in reversed(pages):
                    okay, reason = inspect_candidate(candidate)
                    statuses.append(f"  - {safe_page_label(candidate)}: {reason}")
                    if okay and accepted is None:
                        accepted = candidate

                if accepted is not None:
                    # Ensure the browser state is flushed before exporting.
                    accepted.wait_for_timeout(1500)
                    context.storage_state(path=str(output_path))
                    print("\nSUCCESS: Acast browser session saved.")
                    print("File: " + str(output_path))
                    print("\nNext: copy the COMPLETE contents of this file into the GitHub Actions")
                    print("repository secret named ACAST_STORAGE_STATE.")
                    print("Do NOT upload this file to the repository or send it in chat.")
                    print("Treat it like a password. Delete the local file after adding the secret.")
                    input("\nPress Enter to close the browser...")
                    return

                print("\nI could not find a signed-in Acast tab. Current tabs:")
                print("\n".join(statuses) if statuses else "  (no open tabs)")
                print("\nDo not press Enter yet. In the browser, complete sign-in and open")
                print("your show's Episodes page. Leave that page open, then try again.")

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
