#!/usr/bin/env python3
"""One-time Acast title correction and deletion of two explicitly unapproved shows.

Only the eight fixed, approved show IDs are eligible for title correction.
Only the two fixed, unapproved show IDs are eligible for deletion.
Artwork is intentionally left untouched for the user to upload manually.
"""
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
PERMISSIONS_PATH = ROOT / "publisher_permissions.json"
OUTLET_REGISTRY_PATH = ROOT / "auto_outlet_registry.json"
NETWORK_ID = "68d25b71325b3a0ac83f88c4"

APPROVED_SHOWS = {
    "6b1e36b7418afd86e02f03ac": "The New York Times",
    "6b1fb173d787b212458d4a6f": "Politico",
    "6b20e4bde1c91cc53fbc50b7": "CNBC",
    "6b21fc7e63b718193619832a": "The Washington Post",
    "6b230bda979b58e62c3203ea": "USA Today",
    "6b2508dffc957d9d5e1c8653": "The Athletic",
    "6b25ca8218da88b9f5403d66": "Forbes",
    "6b270962baf5fbc0563f0acc": "Vox",
}

UNAPPROVED_SHOWS = {
    "6b20359b12f14f6e2fedfcab": {
        "publisher": "Boundless Immigration",
        "slug": "boundless-com",
        "url": f"https://open.acast.com/networks/{NETWORK_ID}/shows/6b20359b12f14f6e2fedfcab",
    },
    "6b24f82e0651d777dbaeda66": {
        "publisher": "NewsBreak: Local News & Alerts",
        "slug": "newsbreak-com",
        "url": f"https://open.acast.com/networks/{NETWORK_ID}/shows/6b24f82e0651d777dbaeda66",
    },
}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def storage_state_file():
    state = os.getenv("ACAST_STORAGE_STATE", "").strip()
    if not state:
        raise RuntimeError("ACAST_STORAGE_STATE is missing from GitHub Secrets.")
    try:
        json.loads(state)
    except json.JSONDecodeError as exc:
        raise RuntimeError("ACAST_STORAGE_STATE is not valid JSON browser storage.") from exc
    path = ROOT / ".acast_cleanup_storage_state.json"
    path.write_text(state, encoding="utf-8")
    return path


def open_show_settings(context, show_url, expected_show_id):
    if not re.fullmatch(r"[0-9a-f]{24}", expected_show_id):
        raise RuntimeError("Refusing an Acast show ID outside the fixed cleanup manifest.")
    expected_url = f"https://open.acast.com/networks/{NETWORK_ID}/shows/{expected_show_id}"
    if show_url.rstrip("/") != expected_url:
        raise RuntimeError(f"Show URL does not match the approved fixed show ID: {show_url}")
    page = context.new_page()
    page.goto(expected_url + "/settings", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3500)
    if "login.acast.com" in page.url or re.search(r"log in|sign in", page.title(), re.I):
        raise RuntimeError("Acast session is not authenticated. Refresh ACAST_STORAGE_STATE with a normal login.")
    if expected_show_id not in page.url:
        raise RuntimeError(f"Acast did not open the expected show settings. Current URL: {page.url}")
    return page


def update_approved_titles(context, data):
    rows = data.get("publishers", [])
    by_show_id = {}
    for row in rows:
        url = str(row.get("acast_show_url", "")).rstrip("/")
        match = re.search(r"/shows/([0-9a-f]{24})$", url)
        if match:
            by_show_id[match.group(1)] = row

    missing = [show_id for show_id in APPROVED_SHOWS if show_id not in by_show_id]
    if missing:
        raise RuntimeError("Approved show records are missing from publisher_permissions.json: " + ", ".join(missing))

    for show_id, expected_title in APPROVED_SHOWS.items():
        row = by_show_id[show_id]
        if row.get("acast_title_verified") is True and row.get("title_update_status") == "verified":
            print(f"ACAST_TITLE_VERIFICATION_ALREADY_SAVED: {expected_title}")
            continue
        if row.get("publisher") != expected_title:
            raise RuntimeError(
                f"Refusing to edit show {show_id}: registry publisher is {row.get('publisher')!r}, "
                f"expected {expected_title!r}."
            )

        page = open_show_settings(context, row["acast_show_url"], show_id)
        try:
            title_field = page.locator("#general_title")
            title_field.wait_for(state="visible", timeout=15000)
            current_title = title_field.input_value().strip()
            print(f"ACAST_TITLE_CHECK: {expected_title} | current_title={current_title!r}")

            if current_title != expected_title:
                title_field.fill(expected_title)
                save = page.locator("button.ant-btn-primary:visible").filter(
                    has_text=re.compile(r"^Save$", re.I)
                ).last
                if not save.count():
                    raise RuntimeError(f"Acast did not expose its primary Save control for {expected_title!r}.")
                save.wait_for(state="visible", timeout=10000)
                if not save.is_enabled():
                    page.wait_for_function(
                        """() => {
                          const buttons = Array.from(document.querySelectorAll('button.ant-btn-primary'));
                          const save = [...buttons].reverse().find(
                            b => /^save$/i.test((b.innerText || b.textContent || '').trim())
                          );
                          return !!save && !save.disabled && save.getAttribute('aria-disabled') !== 'true';
                        }""",
                        timeout=12000,
                    )
                if not save.is_enabled():
                    raise RuntimeError(
                        f"Acast Save stayed disabled after changing {expected_title!r} from {current_title!r}."
                    )
                save.scroll_into_view_if_needed()
                save.click(timeout=15000)
                page.wait_for_timeout(2500)
                page.reload(wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(1500)
                title_field = page.locator("#general_title")
                saved_title = title_field.input_value().strip()
                if saved_title != expected_title:
                    raise RuntimeError(
                        f"Acast did not save the requested title. Expected {expected_title!r}, got {saved_title!r}."
                    )
                print(f"ACAST_TITLE_UPDATED: {expected_title} | {row['acast_show_url']}")
            else:
                # Acast disables Save when there is no change. Verify the stored value
                # without clicking the disabled button or changing artwork.
                page.reload(wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(1200)
                saved_title = page.locator("#general_title").input_value().strip()
                if saved_title != expected_title:
                    raise RuntimeError(
                        f"Title changed while verifying. Expected {expected_title!r}, got {saved_title!r}."
                    )
                print(f"ACAST_TITLE_ALREADY_CORRECT: {expected_title} | {row['acast_show_url']}")

            stamp = datetime.now(timezone.utc).isoformat()
            row["acast_title"] = expected_title
            row["acast_title_verified"] = True
            row["acast_title_verified_at"] = stamp
            row["title_update_status"] = "verified"
            # Artwork is intentionally left for the user. Keep publishing disabled
            # until their image has been uploaded and separately verified.
            row["branding_version"] = 0
            row["branding_repair_status"] = "waiting_for_user_artwork"
            row.pop("branding_repair_error", None)
            write_json(PERMISSIONS_PATH, data)
        finally:
            page.close()


def delete_one_unapproved_show(context, show_id, target):
    page = open_show_settings(context, target["url"], show_id)
    try:
        title_field = page.locator("#general_title")
        title_field.wait_for(state="visible", timeout=15000)
        visible_title = title_field.input_value().strip()
        print(f"ACAST_DELETE_TARGET_CHECK: {target['publisher']} | show_id={show_id} | current_title={visible_title!r}")
        headers = page.locator(".ant-collapse-header").filter(
            has_text=re.compile(r"^\s*delete show\s*$", re.I)
        )
        if not headers.count():
            raise RuntimeError(f"Acast Delete show accordion header was not found for {target['publisher']}.")
        header = headers.last
        header.scroll_into_view_if_needed()
        expanded_before = header.get_attribute("aria-expanded")
        print(f"ACAST_DELETE_ACCORDION_STATE: {target['publisher']} | before={expanded_before}")
        if expanded_before != "true":
            header.click(timeout=15000)
            page.wait_for_timeout(1000)
        expanded_after = header.get_attribute("aria-expanded")
        if expanded_after != "true":
            raise RuntimeError(
                f"Acast Delete show accordion did not expand for {target['publisher']}; "
                f"aria-expanded={expanded_after!r}."
            )
        item = header.locator("xpath=..")
        expanded_details = item.evaluate("""el => ({
          text: (el.innerText || '').trim(),
          html: el.innerHTML.slice(0, 16000),
          controls: Array.from(el.querySelectorAll('button,a,[role="button"],input'))
            .map(x => ({
              tag: x.tagName, role: x.getAttribute('role'), type: x.getAttribute('type'),
              text: (x.innerText || x.value || x.textContent || '').trim(),
              aria: x.getAttribute('aria-label'), disabled: !!x.disabled,
              className: String(x.className || ''), outerHTML: x.outerHTML.slice(0, 1600)
            }))
        })""")
        print("ACAST_DELETE_EXPANDED_SECTION:", target["publisher"], json.dumps(expanded_details, ensure_ascii=False)[:12000])
        raise RuntimeError("DIAGNOSTIC_ONLY: accordion inspected; no Delete action was taken.")
        page.wait_for_timeout(4500)
        page.goto(target["url"], wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)
        current_url = page.url
        body_text = page.locator("body").inner_text()[:5000]
        still_show_page = show_id in current_url and not re.search(
            r"show not found|podcast not found|does not exist|no longer available|has been deleted",
            body_text,
            re.I,
        )
        if still_show_page:
            raise RuntimeError(
                f"Acast still opens the show after the delete confirmation. URL={current_url}; "
                f"page text={body_text[:600]!r}"
            )
        print(f"ACAST_SHOW_DELETED_VERIFIED: {target['publisher']} | show_id={show_id}")
        return True
    finally:
        page.close()


def delete_unapproved_shows(context):
    registry = read_json(OUTLET_REGISTRY_PATH)
    rows = registry.get("publishers", [])
    by_id = {}
    for row in rows:
        match = re.search(r"/shows/([0-9a-f]{24})$", str(row.get("show_url", "")).rstrip("/"))
        if match:
            by_id[match.group(1)] = row

    deleted_ids = set()
    errors = []
    for show_id, target in UNAPPROVED_SHOWS.items():
        row = by_id.get(show_id)
        if not row:
            print(f"UNAPPROVED_SHOW_NOT_IN_REGISTRY: {target['publisher']} | show_id={show_id}")
            # Do not infer deletion from an absent local registry row. Verify the
            # exact Acast URL first; continue so cleanup remains idempotent.
        else:
            if row.get("publisher") != target["publisher"] or row.get("slug") != target["slug"]:
                errors.append(f"Registry identity mismatch for fixed deletion target {target['publisher']}.")
                continue
            if row.get("show_url", "").rstrip("/") != target["url"]:
                errors.append(f"Registry Acast URL mismatch for fixed deletion target {target['publisher']}.")
                continue

        try:
            delete_one_unapproved_show(context, show_id, target)
            deleted_ids.add(show_id)
        except Exception as exc:
            errors.append(f"{target['publisher']}: {type(exc).__name__}: {str(exc)[:700]}")
            print(f"ACAST_SHOW_DELETE_FAILED: {target['publisher']} | {type(exc).__name__}: {exc}")

    if deleted_ids:
        registry["publishers"] = [
            row for row in rows
            if not any(
                re.search(r"/shows/" + re.escape(show_id) + r"$", str(row.get("show_url", "")).rstrip("/"))
                for show_id in deleted_ids
            )
        ]
        write_json(OUTLET_REGISTRY_PATH, registry)
        print("UNAPPROVED_SHOW_REGISTRY_CLEANED:", ", ".join(sorted(deleted_ids)))

    if errors:
        raise RuntimeError("One or more Acast show deletions were not verified: " + " || ".join(errors))
    if len(deleted_ids) != len(UNAPPROVED_SHOWS):
        raise RuntimeError(
            "Not all two unapproved Acast show IDs were verified as deleted. "
            "Local registry was only pruned for the verified deletion(s)."
        )


def main():
    state_path = storage_state_file()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                context = browser.new_context(storage_state=str(state_path))
                try:
                    data = read_json(PERMISSIONS_PATH)
                    update_approved_titles(context, data)
                    delete_unapproved_shows(context)
                finally:
                    context.close()
            finally:
                # Close Chromium while Playwright's synchronous event loop is still open.
                browser.close()
    finally:
        state_path.unlink(missing_ok=True)
    print("ACAST_CLEANUP_COMPLETE: eight approved titles verified; two unapproved shows deleted; artwork left for user upload.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ACAST_CLEANUP_FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise
