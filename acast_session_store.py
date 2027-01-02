#!/usr/bin/env python3
"""Encrypt and persist Acast browser storage between ephemeral GitHub runners."""
import argparse, json, os
from pathlib import Path
from cryptography.fernet import Fernet, InvalidToken

ROOT = Path(__file__).resolve().parent
ENCRYPTED = ROOT / "secrets" / "acast_storage_state.enc"
PLAIN = ROOT / "output" / "acast" / "storage_state.json"
ROTATED = ROOT / "output" / "acast" / "rotated_storage_state.json"

def cipher():
    key = os.getenv("ACAST_SESSION_ENCRYPTION_KEY", "").strip()
    if not key:
        raise RuntimeError("Missing ACAST_SESSION_ENCRYPTION_KEY Actions secret.")
    try:
        return Fernet(key.encode("ascii"))
    except Exception as exc:
        raise RuntimeError("ACAST_SESSION_ENCRYPTION_KEY is not a valid Fernet key.") from exc

def restore():
    PLAIN.parent.mkdir(parents=True, exist_ok=True)
    # Once a verified session has been encrypted, it is newer than the
    # original bootstrap secret. Prefer that rolling session on every runner;
    # use ACAST_STORAGE_STATE only to bootstrap when no encrypted session exists.
    raw = os.getenv("ACAST_STORAGE_STATE", "").strip()
    if ENCRYPTED.exists():
        try:
            state = json.loads(cipher().decrypt(ENCRYPTED.read_bytes()).decode("utf-8"))
            source = "verified encrypted repository session"
        except InvalidToken as exc:
            if not raw:
                raise RuntimeError("Cannot decrypt saved Acast session; check the encryption key.") from exc
            try:
                state = json.loads(raw)
            except json.JSONDecodeError as json_exc:
                raise RuntimeError("Saved session could not be decrypted and ACAST_STORAGE_STATE is not valid JSON.") from json_exc
            source = "ACAST_STORAGE_STATE bootstrap secret (encrypted state could not be read)"
    elif raw:
        try:
            state = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError("ACAST_STORAGE_STATE is not valid JSON; refresh it from a normal Acast browser sign-in.") from exc
        source = "ACAST_STORAGE_STATE bootstrap secret"
    else:
        raise RuntimeError("No Acast browser session is available. Add ACAST_STORAGE_STATE once to bootstrap the encrypted session.")
    if not isinstance(state, dict) or not isinstance(state.get("cookies", []), list):
        raise RuntimeError("Acast storage state has an unexpected format.")
    PLAIN.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    print(f"ACAST_SESSION_RESTORED: {source}; no plaintext session is committed.")

def verify():
    """Read-only authentication check against an existing approved Acast show."""
    from playwright.sync_api import sync_playwright
    registry_path = ROOT / "publisher_permissions.json"
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    row = next(
        (item for item in registry.get("publishers", [])
         if item.get("upload_approved_by_user") is True
         and item.get("acast_show_url") and item.get("acast_title_verified") is True),
        None,
    )
    if not row:
        raise RuntimeError("No approved title-verified Acast show is available for a read-only session check.")
    show_url = str(row["acast_show_url"]).strip()
    expected_title = str(row.get("acast_title") or row.get("publisher") or "").strip()
    if not show_url.startswith("https://open.acast.com/"):
        raise RuntimeError("Saved show URL is not an Acast dashboard URL.")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(storage_state=str(PLAIN))
        page = context.new_page()
        page.goto(show_url, wait_until="domcontentloaded", timeout=60000)
        # Acast's SPA can redirect to login after DOMContentLoaded; let the
        # authentication bootstrap finish before checking or recovering login.
        page.wait_for_timeout(3500)
        from acast_auth import ensure_acast_authenticated
        ensure_acast_authenticated(page, show_url)
        page.wait_for_timeout(7000)
        current_host = (page.url.split("/")[2].lower() if "://" in page.url else "")
        body = page.locator("body").inner_text(timeout=10000)
        challenge = any(marker in body.lower() for marker in (
            "i'm not a robot", "im not a robot", "captcha",
            "verify you are human", "unusual traffic", "two-factor authentication",
        ))
        login_redirect = current_host == "login.acast.com" or "login.acast.com" in page.url
        dashboard_evidence = (
            expected_title.lower() in body.lower()
            or any(marker in body.lower() for marker in ("new episode", "publish settings", "episodes"))
        )
        if login_redirect or challenge or current_host != "open.acast.com" or not dashboard_evidence:
            print(
                "ACAST_SESSION_CHECK_FAILED: "
                f"host={current_host or 'unknown'} "
                f"login_redirect={login_redirect} "
                f"challenge={challenge} "
                f"dashboard_evidence={dashboard_evidence}"
            )
            raise RuntimeError(
                "Acast session could not be verified on the approved show page. "
                "The run did not publish anything or overwrite the saved session. "
                "A normal manual sign-in may be required if Acast has expired the session."
            )
        ROTATED.parent.mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(ROTATED))
        print("ACAST_SESSION_VERIFIED: approved Acast show dashboard opened successfully; no episode was created or changed.")
    seal()


def seal():
    if not ROTATED.is_file():
        print("ACAST_SESSION_NOT_ROTATED: no authenticated state captured; keeping prior session.")
        return
    state = json.loads(ROTATED.read_text(encoding="utf-8"))
    if not isinstance(state, dict) or not isinstance(state.get("cookies", []), list):
        raise RuntimeError("Refusing to encrypt invalid Acast storage state.")
    # Keep the verified state in the runner-local file as well. The publisher
    # process runs in a later step and must use the newly authenticated cookies,
    # not the expired state that was originally restored at job start.
    PLAIN.parent.mkdir(parents=True, exist_ok=True)
    PLAIN.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    ENCRYPTED.parent.mkdir(parents=True, exist_ok=True)
    token = cipher().encrypt(json.dumps(state, ensure_ascii=False).encode("utf-8"))
    temp = ENCRYPTED.with_suffix(".enc.tmp")
    temp.write_bytes(token)
    temp.replace(ENCRYPTED)
    print("ACAST_SESSION_ENCRYPTED: refreshed authenticated state ready for this run and the next runner.")

if __name__ == "__main__":
    import sys
    if len(sys.argv) != 2 or sys.argv[1] not in {"restore", "seal", "verify"}:
        raise SystemExit("Usage: python acast_session_store.py restore|verify|seal")
    restore() if sys.argv[1] == "restore" else verify() if sys.argv[1] == "verify" else seal()
