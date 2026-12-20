#!/usr/bin/env python3
"""Create and reconcile one cron-job.org 30-minute trigger per verified Acast show.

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
    global _LAST_API_REQUEST_AT
    elapsed = time.monotonic() - _LAST_API_REQUEST_AT
    if elapsed < 0.25:
        time.sleep(0.25 - elapsed)  # Stay below the API's five-requests/second limit.
    _LAST_API_REQUEST_AT = time.monotonic()
    body = None if payload is None else json.dumps(payload).encode("utf-8")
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
        raise RuntimeError(f"cron-job.org API returned HTTP {exc.code}: {detail}") from exc


def first_free_offset(rows):
    used = {
        int(row["cron_job_minute_offset"])
        for row in rows
        if str(row.get("cron_job_minute_offset", "")).isdigit()
        and 0 <= int(row["cron_job_minute_offset"]) < 30
        and row.get("cron_job_id")
    }
    for value in range(30):
        if value not in used:
            return value
    # More than 30 shows can share a minute slot; every job still runs at :MM and :MM+30.
    return len(used) % 30


def build_job(row, dispatch_token, minute_offset):
    slug = publisher_slug(row)
    publisher = clean(row.get("publisher")) or slug
    body = {
        "ref": "main",
        "inputs": {
            "publisher_slug": slug,
        },
    }
    minute_values = [minute_offset, minute_offset + 30]
    return {
        "job": {
            "title": f"Acast 30m - {publisher} [{slug}]",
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
                "hours": [-1],
                "mdays": [-1],
                "minutes": minute_values,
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
    data, rows = read_registry()
    pending = [
        row for row in rows
        if publish_ready(row)
        and row.get("acast_show_url")
        and not row.get("cron_job_id")
    ]
    to_suspend = [
        row for row in rows
        if row.get("cron_job_id")
        and not publish_ready(row)
        and row.get("cron_job_status") != "SUSPENDED_WAITING_FOR_BRANDING_VERIFICATION"
    ]
    to_resume = [
        row for row in rows
        if row.get("cron_job_id")
        and publish_ready(row)
    ]
    if not pending and not to_suspend and not to_resume:
        print("CRONJOB_SYNC: no verified publisher schedules need changes.")
        return

    api_key = os.getenv("CRONJOB_API_KEY", "").strip()
    dispatch_token = os.getenv("ACTIONS_DISPATCH_TOKEN", "").strip()
    if not api_key:
        for row in pending:
            row["cron_job_status"] = "WAITING_FOR_REQUIRED_GITHUB_SECRETS"
            row["cron_job_missing_secrets"] = ["CRONJOB_API_KEY"]
        write_registry(data)
        print("CRONJOB_SYNC: CRONJOB_API_KEY is missing; no cron schedule changes were made.")
        return

    # Pause already-created triggers for shows that have not passed branding
    # verification. The publishing script also enforces this gate independently.
    for row in to_suspend:
        job_id = int(row["cron_job_id"])
        api_request("PATCH", f"/jobs/{job_id}", api_key, {"job": {"enabled": False}})
        verified = api_request("GET", f"/jobs/{job_id}", api_key)
        details = verified.get("jobDetails", verified)
        if isinstance(details, list):
            details = details[0] if details else {}
        if not isinstance(details, dict) or details.get("enabled") is not False:
            raise RuntimeError(f"cron-job.org did not confirm suspension of unverified publisher job {job_id}.")
        row["cron_job_status"] = "SUSPENDED_WAITING_FOR_BRANDING_VERIFICATION"
        row["cron_job_suspended_at"] = datetime.now(timezone.utc).isoformat()
        print(f"CRONJOB_SUSPENDED_UNVERIFIED: {row.get('publisher')} job_id={job_id}")

    # Restore an existing publisher-specific trigger once branding is verified.
    for row in to_resume:
        job_id = int(row["cron_job_id"])
        current = api_request("GET", f"/jobs/{job_id}", api_key)
        details = current.get("jobDetails", current)
        if isinstance(details, list):
            details = details[0] if details else {}
        if not isinstance(details, dict) or int(details.get("jobId", 0) or 0) != job_id:
            raise RuntimeError(f"cron-job.org could not verify existing publisher job {job_id}.")
        if details.get("enabled") is not True:
            api_request("PATCH", f"/jobs/{job_id}", api_key, {"job": {"enabled": True}})
            verified = api_request("GET", f"/jobs/{job_id}", api_key)
            details = verified.get("jobDetails", verified)
            if isinstance(details, list):
                details = details[0] if details else {}
        if not isinstance(details, dict) or details.get("enabled") is not True:
            raise RuntimeError(f"cron-job.org did not confirm reactivation of verified publisher job {job_id}.")
        was_suspended = row.get("cron_job_status") == "SUSPENDED_WAITING_FOR_BRANDING_VERIFICATION"
        row["cron_job_status"] = "ACTIVE"
        if was_suspended or row.get("cron_job_suspended_at"):
            row["cron_job_reactivated_at"] = datetime.now(timezone.utc).isoformat()
        row.pop("cron_job_suspended_at", None)
        print(f"CRONJOB_VERIFIED_ACTIVE: {row.get('publisher')} job_id={job_id}")

    if to_suspend or to_resume:
        write_registry(data)

    if pending and not dispatch_token:
        for row in pending:
            row["cron_job_status"] = "WAITING_FOR_REQUIRED_GITHUB_SECRETS"
            row["cron_job_missing_secrets"] = ["ACTIONS_DISPATCH_TOKEN"]
        write_registry(data)
        print("CRONJOB_SYNC: ACTIONS_DISPATCH_TOKEN is missing; no new cron jobs were created.")
        return

    if not pending:
        print("CRONJOB_SYNC: verified existing cron schedules reconciled.")
        return

    # One GET lets us recover safely if a previous run created a job but failed
    # before committing its ID to the publisher registry.
    existing_response = api_request("GET", "/jobs", api_key)
    existing_jobs = existing_response.get("jobs", [])
    some_failed = existing_response.get("someFailed", False)
    if some_failed:
        raise RuntimeError("cron-job.org reported an incomplete job listing; refusing to risk duplicate jobs.")

    for row in pending:
        slug = publisher_slug(row)
        title = f"Acast 30m - {clean(row.get('publisher')) or slug} [{slug}]"
        match = next((item for item in existing_jobs if item.get("title") == title), None)
        minute_offset = first_free_offset(rows)
        if match and match.get("jobId"):
            job_id = int(match["jobId"])
            old_schedule = match.get("schedule", {}) or {}
            old_minutes = old_schedule.get("minutes", [])
            if old_minutes and isinstance(old_minutes[0], int) and 0 <= old_minutes[0] < 30:
                minute_offset = int(old_minutes[0])
            print(f"CRONJOB_RECOVERED: {row.get('publisher')} job_id={job_id}")
        else:
            payload = build_job(row, dispatch_token, minute_offset)
            result = api_request("PUT", "/jobs", api_key, payload)
            job_id = result.get("jobId")
            if not job_id:
                raise RuntimeError(f"cron-job.org did not return a jobId for {row.get('publisher')}.")
            time.sleep(12.1)  # API limit: at most five creations per minute.
            print(f"CRONJOB_CREATED: {row.get('publisher')} job_id={job_id}")

        # Reconcile existing jobs too: rotate the GitHub token/header and ensure
        # the request method, publisher slug, URL, and 30-minute schedule match.
        desired_job = build_job(row, dispatch_token, minute_offset)["job"]
        api_request("PATCH", f"/jobs/{job_id}", api_key, {"job": desired_job})

        # Verify the job exists, is enabled, and has the exact intended cadence.
        verified = api_request("GET", f"/jobs/{job_id}", api_key)
        details = verified.get("jobDetails", verified)
        if isinstance(details, list):
            details = details[0] if details else {}
        if not isinstance(details, dict) or int(details.get("jobId", 0) or 0) != int(job_id):
            raise RuntimeError(f"cron-job.org could not verify job {job_id}; registry was not marked active.")
        if details.get("enabled") is not True:
            raise RuntimeError(f"cron-job.org job {job_id} exists but is not enabled.")
        actual_schedule = details.get("schedule", {}) or {}
        actual_minutes = actual_schedule.get("minutes", [])
        if (
            details.get("url") != WORKFLOW_DISPATCH_URL
            or details.get("requestMethod") != 1
            or actual_schedule.get("timezone") != TIMEZONE
            or actual_minutes != [minute_offset, minute_offset + 30]
        ):
            raise RuntimeError(f"cron-job.org job {job_id} did not retain the expected endpoint and 30-minute schedule.")
        actual_data = details.get("extendedData", {}) or {}
        actual_body = json.loads(actual_data.get("body") or "{}")
        expected_body = {"ref": "main", "inputs": {"publisher_slug": slug}}
        if actual_body != expected_body:
            raise RuntimeError(f"cron-job.org job {job_id} did not retain the correct publisher slug.")
        actual_headers = actual_data.get("headers", {}) or {}
        if actual_headers.get("Authorization") != "Bearer " + dispatch_token:
            raise RuntimeError(f"cron-job.org job {job_id} did not retain the expected GitHub dispatch authorization.")

        row["cron_job_id"] = int(job_id)
        row["cron_job_provider"] = "cron-job.org"
        row["cron_job_title"] = title
        row["cron_job_minute_offset"] = int(minute_offset)
        row["cron_job_timezone"] = TIMEZONE
        row["cron_job_interval_minutes"] = 30
        row["cron_job_status"] = "ACTIVE"
        row["cron_job_created_at"] = datetime.now(timezone.utc).isoformat()
        row.pop("cron_job_missing_secrets", None)
        rows[:] = rows
        write_registry(data)

    print(f"CRONJOB_SYNC_COMPLETE: {len(pending)} publisher cron job(s) verified.")


def self_test():
    sample = {
        "publisher": "The New York Times",
        "domains": ["nytimes.com"],
    }
    payload = build_job(sample, "TEST_TOKEN_NOT_REAL", 7)["job"]
    expected_url = "https://api.github.com/repos/johnkarii474-lgtm/automated-podcast/actions/workflows/publisher-cron.yml/dispatches"
    body = json.loads(payload["extendedData"]["body"])
    checks = [
        payload["url"] == expected_url,
        payload["requestMethod"] == 1,
        payload["schedule"]["timezone"] == TIMEZONE,
        payload["schedule"]["minutes"] == [7, 37],
        payload["schedule"]["hours"] == [-1],
        body["ref"] == "main",
        body["inputs"]["publisher_slug"] == "the-new-york-times",
        "TEST_TOKEN_NOT_REAL" not in json.dumps(body),
    ]
    if not all(checks):
        raise SystemExit("CRONJOB_SELF_TEST_FAILED")
    print("CRONJOB_SELF_TEST_OK: publisher-specific POST, Nairobi timezone, and 30-minute cadence verified.")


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
