# U.S. Publisher Discovery and Acast Show Autopilot

## Supplied publisher roster and permission

The user supplied 112 U.S. publishers and explicitly confirmed that permission is available for all publishers in that list. This confirmation is recorded as a per-publisher boolean only. No permission letters, contracts, confidential references, email threads, or permission terms are stored in GitHub.

The roster has 12 ranked publishers in the active show-creation queue and 100 in `review_later`. The 100 review-later publishers are not yet scheduled for show creation. Their permission confirmation is retained, so if they are later moved into the active queue they do not need a second approval step.

## Show creation cadence

- Maximum **one new Acast show per Africa/Nairobi calendar day**.
- The daily limit is stored in `publisher_permissions.json` and survives workflow runs.
- The active priority roster is processed in rank order.
- Each show is titled `Independent <Publisher> Audio Briefing`, uses generic independent artwork, and must not imply affiliation or endorsement.
- A show is considered created only after Acast returns a verified show URL.

## Publishing schedule

- A single GitHub Actions onboarding workflow checks every 30 minutes. It is responsible only for show onboarding, official-feed discovery, and cron-job provisioning; it does not publish episodes itself.
- Maximum **one new Acast show per Africa/Nairobi calendar day**.
- Once a verified Acast show URL exists, `cron_job_manager.py` creates and verifies a separate cron-job.org entry for that publisher.
- Every per-show cron entry dispatches `.github/workflows/publisher-cron.yml` with that publisher's slug. It runs every 30 minutes in `Africa/Nairobi`, staggered by minute offset when needed.
- No per-show cron job is created until the Acast show URL is verified. Existing matching jobs are reconciled rather than duplicated.
- A publisher is eligible to post when its show is verified, its permission flag is true, and a readable official public RSS/Atom feed is available.
- Each per-show run publishes at most one newest eligible, previously unposted feed item. Duplicate history is stored separately under `publisher_data/<publisher-slug>/history.json`.
- If an official feed cannot be found or read, its per-show run exits normally without uploading anything and retries at its next scheduled check. No inaccessible pages are scraped and no third-party mirrors are substituted.
- Provisioning requires two GitHub Actions repository secrets: `CRONJOB_API_KEY` (cron-job.org API bearer key) and `GITHUB_DISPATCH_TOKEN` (fine-grained GitHub token restricted to this repository with Actions: read/write). Secret values are never stored in source files or printed in logs. See `CRON_JOB_SETUP.md`.

## Discovery

The daily discovery agent searches U.S. Google Trends and recent U.S. Google News coverage across sports, business, finance, technology, entertainment, health, science, politics, education, climate, real estate, transportation, food, culture, travel and local news. It checks Apple's public podcast catalogue and publisher homepages to estimate podcast presence.

The `LOW` label is a discovery heuristic, not proof that no podcast exists on Spotify, YouTube or another platform. The manually prioritised user-supplied roster takes precedence over the discovery shortlist.

## Safety and access

The workflow uses public publisher feeds and the user's existing Acast session secret. It does not bypass paywalls, DRM, logins, CAPTCHAs or other access controls. If Acast requires an interactive login or verification challenge, the workflow stops rather than attempting to bypass it.

## Schedule reference

- Discovery: daily at 06:00 Africa/Nairobi.
- Acast onboarding and eligible publishing: every 30 minutes.
- Maximum empty-show creation: one per Nairobi calendar day.
- Audio encoding timeout: 30 minutes.
