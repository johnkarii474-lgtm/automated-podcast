#!/usr/bin/env python3
"""Create and reconcile one cron-job.org twice-daily trigger per verified Acast show.

This file is watched by the onboarding workflow for cron provisioning.

Secrets are read only from the runner environment:
  CRONJOB_API_KEY        cron-job.org API bearer key
  ACTIONS_DISPATCH_TOKEN fine-grained GitHub token with Actions: write on this repo

The GitHub token is sent to cron-job.org as a private request header so each
cron entry can dispatch only the publisher-specific workflow. Never log tokens.
"""
import argparse
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REGISTRY = ROOT / "publisher_permissions.json"
API_ROOT = "https://api.cron-job.org"
GITHUB_OWNER = "johnkarii474-lgtm"
GITHUB_REPO = "automated-podcast"
WORKFLOW_DISPATCH_URL = (
    f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
    "/actions/workflows/publisher-cron.yml/dispatches"
)
TIMEZONE = "Africa/Nairobi"
_LAST_API_REQUEST_AT = 0.0
API_MIN_INTERVAL_SECONDS = 12.1  # cron-job.org is safest at no more than five API requests per minute.


def clean(value):
    return " ".join(str(value or "").split())


def slugify(value):
    import re
    return re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")[:60] or "publisher"


def publisher_slug(row):
    domains = row.get("domains", [])
    if isinstance(domains, str):
        domains = [domains]
    return slugify(row.get("slug") or row.get("publisher") or (domains or ["publisher"])[0])


def permitted(row):
    return (
        row.get("upload_approved_by_user") is True
        and row.get("us_based_confirmed") is True
        and row.get("enabled", True) is True
    )


def publish_ready(row):
    # A schedule is active only after publisher name and official artwork
    # have been saved and verified in the Acast show.
    return permitted(row) and row.get("branding_version") == 1


def read_registry():
    if not REGISTRY.exists():
        raise RuntimeError("publisher_permissions.json is missing.")
    data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    if not isinstance(data.get("publishers"), list):
        raise ValueError("publisher_permissions.json must contain a publishers array.")
    return data, data["publishers"]


def write_registry(data):
    REGISTRY.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def api_request(method, path, api_key, payload=None):
    """Call cron-job.org with conservative pacing and bounded rate-limit retries."""
    global _LAST_API_REQUEST_AT
    body = None if payload is None else json.dumps(payload).encode("utf-8")

    for attempt in range(7):
        elapsed = time.monotonic() - _LAST_API_REQUEST_AT
        if elapsed < API_MIN_INTERVAL_SECONDS:
            time.sleep(API_MIN_INTERVAL_SECONDS - elapsed)
        _LAST_API_REQUEST_AT = time.monotonic()

        request = urllib.request.Request(
            API_ROOT + path,
            data=body,
            method=method,
            headers={
                "Authorization": "Bearer " + api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                return json.loads(raw.decode("utf-8")) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            # Do not include request headers or API keys in errors.
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:500]
            except Exception:
                pass

            if exc.code in (429, 500, 502, 503, 504) and attempt < 6:
                retry_after = exc.headers.get("Retry-After", "") if exc.headers else ""
                try:
                    delay = max(1.0, min(90.0, float(retry_after)))
                except (TypeError, ValueError):
                    delay = min(60.0, 3.0 * (2 ** attempt))
                print(f"CRONJOB_API_RETRY: HTTP {exc.code}; waiting {delay:.1f}s before retry.")
                time.sleep(delay)
                continue

            raise RuntimeError(f"cron-job.org API returned HTTP {exc.code}: {detail}") from exc

    raise RuntimeError("cron-job.org API request exhausted its retry budget.")


def first_free_offset(rows):
    used = {
        int(row["cron_job_minute_offset"])
        for row in rows
        if str(row.get("cron_job_minute_offset", "")).isdigit()
        and 0 <= int(row["cron_job_minute_offset"]) < 60
        and row.get("cron_job_id")
    }
    for value in range(60):
        if value not in used:
            return value
    # More than 60 publishers can share a minute slot; each still runs at 00:MM and 12:MM.
    return len(used) % 60

def build_job(row, dispatch_token, minute_offset):
    slug = publisher_slug(row)
    publisher = clean(row.get("publisher")) or slug
    body = {
        "ref": "main",
        "inputs": {
            "publisher_slug": slug,
        },
    }
    return {
        "job": {
            "title": f"Acast 12h - {publisher} [{slug}]",
            "enabled": True,
            "saveResponses": False,
            "url": WORKFLOW_DISPATCH_URL,
            "requestMethod": 1,
            "requestTimeout": 300,
            "redirectSuccess": False,
            "type": 0,
            "extendedData": {
                "headers": {
                    "Accept": "application/vnd.github+json",
                    "Authorization": "Bearer " + dispatch_token,
                    "Content-Type": "application/json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                "body": json.dumps(body, separators=(",", ":")),
            },
            "schedule": {
                "timezone": TIMEZONE,
                "expiresAt": 0,
                "hours": [0, 12],
                "mdays": [-1],
                "minutes": [minute_offset],
                "months": [-1],
                "wdays": [-1],
            },
        }
    }

def job_details_id(result):
    value = result.get("jobDetails", result)
    if isinstance(value, list):
        value = value[0] if value else {}
    return value.get("jobId") if isinstance(value, dict) else None


def sync():
    """Reconcile publisher cron jobs to twice daily, preserving the artwork safety gate."""
    data, rows = read_registry()
    api_key = os.getenv("CRONJOB_API_KEY", "").strip()
    dispatch_token = os.getenv("ACTIONS_DISPATCH_TOKEN", "").strip()

    existing_rows = [
        row for row in rows
        if row.get("cron_job_id") and row.get("acast_show_url")
    ]
    pending_rows = [
        row for row in rows
        if publish_ready(row)
        and row.get("acast_show_url")
        and row.get("official_feed_url")
        and not row.get("cron_job_id")
    ]

    if not existing_rows and not pending_rows:
        print("CRONJOB_SYNC_12H: no publisher cron jobs are registered.")
        return
    if not api_key:
        raise RuntimeError("CRONJOB_API_KEY is missing; refusing to report unverified cron-job changes.")
    if not dispatch_token:
        raise RuntimeError("ACTIONS_DISPATCH_TOKEN is missing; refusing to reconfigure publisher dispatch headers.")

    configured = 0
    for row in existing_rows:
        job_id = int(row["cron_job_id"])
        slug = publisher_slug(row)
        publisher = clean(row.get("publisher")) or slug
        minute_offset = row.get("cron_job_minute_offset")
        if not isinstance(minute_offset, int) or not 0 <= minute_offset < 60:
            minute_offset = first_free_offset(rows)
            row["cron_job_minute_offset"] = minute_offset

        current = api_request("GET", f"/jobs/{job_id}", api_key)
        details = current.get("jobDetails", current)
        if isinstance(details, list):
            details = details[0] if details else {}
        if not isinstance(details, dict) or int(details.get("jobId", 0) or 0) != job_id:
            raise RuntimeError(f"cron-job.org could not verify existing publisher job {job_id}.")

        # Never turn an unverified show back on. The one-off manual test uses a
        # separate workflow and does not rely on or change these cron triggers.
        # Enable the timer for each approved show with a verified public feed and
        # Acast URL. The scheduled publisher still enforces publish_ready(), so
        # no episode can upload until official artwork is verified in Acast.
        should_enable = bool(
            publish_ready(row)
            and clean(row.get("official_feed_url"))
            and clean(row.get("acast_show_url"))
        )
        desired_job = build_job(row, dispatch_token, minute_offset)["job"]
        desired_job["enabled"] = should_enable
        expected_body = {"ref": "main", "inputs": {"publisher_slug": slug}}

        def matches_desired(actual):
            if not isinstance(actual, dict):
                return False
            schedule = actual.get("schedule", {}) or {}
            actual_data = actual.get("extendedData", {}) or {}
            try:
                actual_body = json.loads(actual_data.get("body") or "{}")
            except (TypeError, ValueError):
                return False
            actual_headers = actual_data.get("headers", {}) or {}
            return (
                actual.get("title") == desired_job["title"]
                and actual.get("url") == WORKFLOW_DISPATCH_URL
                and actual.get("requestMethod") == 1
                and schedule.get("timezone") == TIMEZONE
                and schedule.get("hours") == [0, 12]
                and schedule.get("minutes") == [minute_offset]
                and actual.get("enabled") is should_enable
                and actual_body == expected_body
                and actual_headers.get("Authorization") == "Bearer " + dispatch_token
            )

        # Avoid a PATCH plus a second GET on every scheduled reconciliation when
        # the cron job already matches. This keeps the 30-minute reconciler below
        # cron-job.org's API rate limit and prevents a long retry backlog.
        if matches_desired(details):
            actual = details
            print(f"CRONJOB_ALREADY_IN_SYNC: {publisher} job_id={job_id}")
        else:
            api_request("PATCH", f"/jobs/{job_id}", api_key, {"job": desired_job})
            verified = api_request("GET", f"/jobs/{job_id}", api_key)
            actual = verified.get("jobDetails", verified)
            if isinstance(actual, list):
                actual = actual[0] if actual else {}
            if not isinstance(actual, dict) or int(actual.get("jobId", 0) or 0) != job_id:
                raise RuntimeError(f"cron-job.org could not verify reconfigured publisher job {job_id}.")

        actual_schedule = actual.get("schedule", {}) or {}
        expected_minutes = [minute_offset]
        if (
            actual.get("title") != desired_job["title"]
            or actual.get("url") != WORKFLOW_DISPATCH_URL
            or actual.get("requestMethod") != 1
            or actual_schedule.get("timezone") != TIMEZONE
            or actual_schedule.get("hours") != [0, 12]
            or actual_schedule.get("minutes") != expected_minutes
            or actual.get("enabled") is not should_enable
        ):
            raise RuntimeError(
                f"cron-job.org job {job_id} did not retain the exact 12-hour schedule and enable state."
            )

        actual_data = actual.get("extendedData", {}) or {}
        actual_body = json.loads(actual_data.get("body") or "{}")
        actual_headers = actual_data.get("headers", {}) or {}
        if actual_body != expected_body:
            raise RuntimeError(f"cron-job.org job {job_id} has the wrong publisher dispatch slug.")
        if actual_headers.get("Authorization") != "Bearer " + dispatch_token:
            raise RuntimeError(f"cron-job.org job {job_id} has the wrong GitHub dispatch authorization.")

        row["cron_job_provider"] = "cron-job.org"
        row["cron_job_title"] = desired_job["title"]
        row["cron_job_minute_offset"] = minute_offset
        row["cron_job_timezone"] = TIMEZONE
        row["cron_job_interval_minutes"] = 720
        if should_enable:
            row["cron_job_status"] = "ACTIVE"
            row["scheduled_publish_gate_status"] = (
                "ACTIVE" if publish_ready(row) else "WAITING_FOR_OFFICIAL_ARTWORK"
            )
            row.pop("cron_job_suspended_at", None)
        else:
            row["cron_job_status"] = "SUSPENDED_USER_HAS_NO_ACCESS" if not permitted(row) else "SUSPENDED_MISSING_SHOW_OR_FEED"
            row["scheduled_publish_gate_status"] = "BLOCKED"
            row.setdefault("cron_job_suspended_at", datetime.now(timezone.utc).isoformat())
        configured += 1
        print(
            f"CRONJOB_12H_VERIFIED: {publisher} job_id={job_id} "
            f"enabled={should_enable} hours=00,12 minute={minute_offset:02d} Nairobi"
        )

    # Provision a missing cron job only when its show is approved, branded,
    # and has a verified official feed. Unverified shows stay disabled.
    for row in pending_rows:
        slug = publisher_slug(row)
        publisher = clean(row.get("publisher")) or slug
        minute_offset = first_free_offset(rows)
        payload = build_job(row, dispatch_token, minute_offset)
        result = api_request("PUT", "/jobs", api_key, payload)
        job_id = job_details_id(result)
        if not job_id:
            raise RuntimeError(f"cron-job.org did not return a jobId for {publisher}.")
        time.sleep(12.1)  # Keep below the API limit of five creations per minute.
        desired_job = payload["job"]
        verified = api_request("GET", f"/jobs/{job_id}", api_key)
        actual = verified.get("jobDetails", verified)
        if isinstance(actual, list):
            actual = actual[0] if actual else {}
        actual_schedule = actual.get("schedule", {}) if isinstance(actual, dict) else {}
        if (
            not isinstance(actual, dict)
            or int(actual.get("jobId", 0) or 0) != int(job_id)
            or actual.get("enabled") is not True
            or actual_schedule.get("timezone") != TIMEZONE
            or actual_schedule.get("hours") != [0, 12]
            or actual_schedule.get("minutes") != [minute_offset]
        ):
            raise RuntimeError(f"cron-job.org did not verify new 12-hour publisher job {job_id}.")
        row["cron_job_id"] = int(job_id)
        row["cron_job_provider"] = "cron-job.org"
        row["cron_job_title"] = desired_job["title"]
        row["cron_job_minute_offset"] = minute_offset
        row["cron_job_timezone"] = TIMEZONE
        row["cron_job_interval_minutes"] = 720
        row["cron_job_status"] = "ACTIVE"
        row["cron_job_created_at"] = datetime.now(timezone.utc).isoformat()
        row.pop("cron_job_missing_secrets", None)
        configured += 1
        print(
            f"CRONJOB_12H_CREATED_AND_VERIFIED: {publisher} job_id={job_id} "
            f"hours=00,12 minute={minute_offset:02d} Nairobi"
        )

    data.setdefault("publishing_policy", {})["posting_interval_minutes"] = 720
    write_registry(data)
    print(f"CRONJOB_SYNC_12H_COMPLETE: {configured} publisher cron job(s) verified.")

def self_test():
    sample = {
        "publisher": "The New York Times",
        "domains": ["nytimes.com"],
    }
    payload = build_job(sample, "TEST_TOKEN_NOT_REAL", 7)["job"]
    expected_url = (
        "https://api.github.com/repos/johnkarii474-lgtm/automated-podcast"
        "/actions/workflows/publisher-cron.yml/dispatches"
    )
    body = json.loads(payload["extendedData"]["body"])
    checks = [
        payload["url"] == expected_url,
        payload["requestMethod"] == 1,
        payload["schedule"]["timezone"] == TIMEZONE,
        payload["schedule"]["hours"] == [0, 12],
        payload["schedule"]["minutes"] == [7],
        body["ref"] == "main",
        body["inputs"]["publisher_slug"] == "the-new-york-times",
        "TEST_TOKEN_NOT_REAL" not in json.dumps(body),
    ]
    if not all(checks):
        raise SystemExit("CRONJOB_SELF_TEST_FAILED")
    print("CRONJOB_SELF_TEST_OK: publisher-specific POST, Nairobi timezone, and twice-daily cadence verified.")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("sync", "self-test"), nargs="?", default="sync")
    args = parser.parse_args()
    if args.command == "self-test":
        self_test()
    else:
        sync()


if __name__ == "__main__":
    main()
