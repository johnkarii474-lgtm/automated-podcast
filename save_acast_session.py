from pathlib import Path
from urllib.parse import urlparse
import sys

from playwright.sync_api import sync_playwright

CREATOR_HOME = "https://open.acast.com/"
OUTPUT_NAME = "ACAST_STORAGE_STATE.json"


def safe_page_label(page):
    parsed = urlparse(page.url)
    return f"{parsed.hostname or '(no host)'}{parsed.path or '/'}"


def inspect_candidate(page):
    parsed = urlparse(page.url)
    host = (parsed.hostname or "").lower()
    if not (host == "acast.com" or host.endswith(".acast.com")):
        return False, "not an Acast page"

    try:
        body = page.locator("body").inner_text(timeout=5000).lower()
    except Exception:
        body = ""

    error_markers = (
        "oops!, something went wrong",
        "invalid captcha value",
        "please try again",
        "something went wrong",
    )
    if any(marker in body for marker in error_markers):
        return False, "Acast is showing an error page"

    # Do not reject a session just because the URL still contains '/login'.
    # Some auth redirects keep that route briefly or use it after success.
    # Reject only when the actual login form is still visible.
    try:
        visible_password = page.locator('input[type="password"]:visible').count() > 0
        visible_email = page.locator(
            'input[type="email"]:visible, input[autocomplete="username"]:visible'
        ).count() > 0
        visible_login_button = page.get_by_role(
            "button", name="Log in", exact=False
        ).first.is_visible(timeout=1000)
    except Exception:
        visible_password = False
        visible_email = False
        visible_login_button = False

    if visible_password and (visible_email or visible_login_button):
        return False, "login form is still visible"

    return True, "Acast page; no visible login form or error"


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
    print("Return here and press Enter only after that page has loaded.")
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

                context.pages[0].wait_for_timeout(1500)
                accepted = None
                statuses = []
                for candidate in reversed(context.pages):
                    okay, reason = inspect_candidate(candidate)
                    statuses.append(f"  - {safe_page_label(candidate)}: {reason}")
                    if okay and accepted is None:
                        accepted = candidate

                if accepted is not None:
                    context.storage_state(path=str(output_path))
                    print("\nSUCCESS: Acast browser session saved.")
                    print("File: " + str(output_path))
                    print("\nNext: copy the COMPLETE contents of this file into the GitHub Actions")
                    print("repository secret named ACAST_STORAGE_STATE.")
                    print("Do NOT upload this file to the repository or send it in chat.")
                    print("Treat it like a password. Delete the local file after adding the secret.")
                    input("\nPress Enter to close the browser...")
                    return

                print("\nI could not confirm a signed-in Acast page. Current tabs:")
                print("\n".join(statuses) if statuses else "  (no open tabs)")
                print("\nThe browser remains open. Check that Acast has finished loading")
                print("and that you can see your show's Episodes page, then press Enter again.")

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
