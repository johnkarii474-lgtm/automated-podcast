"""Safe Acast login recovery for GitHub Actions Playwright sessions.

Uses account credentials stored in GitHub Actions secrets. It does not bypass
CAPTCHA, MFA, email confirmation, or other account verification challenges.
"""
import os
import re
from urllib.parse import urlparse


LOGIN_HOST = "login.acast.com"
DASHBOARD_HOST = "open.acast.com"
CHALLENGE_RE = re.compile(
    r"captcha|i['’]?m not a robot|not a robot|verify you are human|"
    r"unusual traffic|two[- ]factor|multi[- ]factor|authentication code|"
    r"verification code|one[- ]time code|check your email|authenticator|"
    r"security code",
    re.I,
)
LOGIN_ERROR_RE = re.compile(
    r"incorrect password|invalid password|wrong password|"
    r"email or password.*incorrect|unable to sign in|account not found",
    re.I,
)
SUBMIT_NAME_RE = re.compile(r"^(continue|next|log ?in|sign ?in|submit)$", re.I)


def _host(page):
    return (urlparse(page.url or "").hostname or "").lower()


def _visible_first(page, selectors):
    for selector in selectors:
        locator = page.locator(selector).first
        try:
            if locator.count() and locator.is_visible():
                return locator
        except Exception:
            continue
    return None


def _body_text(page):
    try:
        return page.locator("body").inner_text(timeout=5000)
    except Exception:
        try:
            return page.locator("body").evaluate("(el) => el.innerText || el.textContent || ''")
        except Exception:
            return ""


def _raise_for_challenge(page):
    body = _body_text(page)
    if CHALLENGE_RE.search(body):
        raise RuntimeError(
            "ACAST_LOGIN_CHALLENGE: Acast requires CAPTCHA, MFA, email, or security verification. "
            "The automation stopped without attempting to bypass it."
        )
    if LOGIN_ERROR_RE.search(body):
        raise RuntimeError(
            "ACAST_LOGIN_REJECTED: Acast did not accept the saved account credentials. "
            "No episode was created or published."
        )


def _submit_login_form(page, fallback):
    submit = _visible_first(page, [
        'button[type="submit"]',
        'input[type="submit"]',
        'button:has-text("Continue")',
        'button:has-text("Next")',
        'button:has-text("Log in")',
        'button:has-text("Login")',
        'button:has-text("Sign in")',
    ])
    if submit is None:
        try:
            buttons = page.get_by_role("button", name=SUBMIT_NAME_RE)
            if buttons.count():
                candidate = buttons.last
                if candidate.is_visible():
                    submit = candidate
        except Exception:
            submit = None

    if submit is not None:
        submit.click(timeout=15000)
    elif fallback is not None:
        fallback.press("Enter", timeout=10000)
    else:
        raise RuntimeError(
            "ACAST_LOGIN_FORM_UNRECOGNIZED: could not identify a safe login submit control."
        )


def ensure_acast_authenticated(page, destination_url=None):
    """Sign in only after an Acast login redirect, then return to destination_url."""
    if _host(page) != LOGIN_HOST:
        return False

    email = os.getenv("ACAST_EMAIL", "").strip()
    password = os.getenv("ACAST_PASSWORD", "")
    if not email or not password:
        raise RuntimeError(
            "ACAST_SESSION_EXPIRED: Acast requires login and ACAST_EMAIL/ACAST_PASSWORD "
            "are not both available to this workflow."
        )

    for _ in range(3):
        if _host(page) != LOGIN_HOST:
            break

        _raise_for_challenge(page)

        email_field = _visible_first(page, [
            'input[type="email"]',
            'input[autocomplete="username"]',
            'input[name*="email" i]',
            'input[id*="email" i]',
        ])
        password_field = _visible_first(page, [
            'input[type="password"]',
            'input[autocomplete="current-password"]',
            'input[name*="password" i]',
        ])

        if email_field is not None:
            email_field.fill(email, timeout=10000)
        if password_field is not None:
            password_field.fill(password, timeout=10000)

        if email_field is None and password_field is None:
            raise RuntimeError(
                "ACAST_LOGIN_FORM_UNRECOGNIZED: Acast login page did not expose "
                "a recognisable email or password field."
            )

        _submit_login_form(page, password_field or email_field)
        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        page.wait_for_timeout(1800)

    if _host(page) == LOGIN_HOST:
        _raise_for_challenge(page)
        raise RuntimeError(
            "ACAST_LOGIN_FAILED: password login did not return to the Acast dashboard. "
            "The account may require an additional sign-in step."
        )

    if _host(page) != DASHBOARD_HOST:
        raise RuntimeError(
            "ACAST_LOGIN_REDIRECT_UNEXPECTED: Acast login did not return to open.acast.com."
        )

    if destination_url and (page.url or "").split("#", 1)[0] != destination_url.split("#", 1)[0]:
        page.goto(destination_url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)
        if _host(page) == LOGIN_HOST:
            raise RuntimeError(
                "ACAST_LOGIN_NOT_PERSISTED: Acast redirected to login again after authentication."
            )
        if _host(page) != DASHBOARD_HOST:
            raise RuntimeError(
                "ACAST_LOGIN_DESTINATION_FAILED: authenticated Acast dashboard could not be reopened."
            )

    print("ACAST_PASSWORD_LOGIN_SUCCESS: expired session recovered using Actions credentials.")
    return True
