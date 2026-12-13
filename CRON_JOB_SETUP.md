# One cron job per Acast show

The repository now provisions a separate cron-job.org entry automatically for each verified Acast show. Do not create these jobs manually.

## One-time setup

Add these as **Actions secrets** in the GitHub repository:

Repository: https://github.com/johnkarii474-lgtm/automated-podcast/settings/secrets/actions

1. `CRONJOB_API_KEY`
   - Open cron-job.org and sign in.
   - Open **Settings** and create/copy an API key.
   - Add it to GitHub as the secret `CRONJOB_API_KEY`.

2. `GITHUB_DISPATCH_TOKEN`
   - In GitHub, create a **fine-grained personal access token**.
   - Set resource owner to `johnkarii474-lgtm`.
   - Restrict repository access to **only** `automated-podcast`.
   - Grant **Actions: Read and write** permission.
   - Generate the token and add it to GitHub as the secret `GITHUB_DISPATCH_TOKEN`.

Never put either value in a repository file, commit, workflow YAML, or chat message. The workflow passes the GitHub token to cron-job.org as a private request header for each publisher-specific dispatch.

## What happens automatically

1. The shared GitHub onboarding workflow checks every 30 minutes and can create at most one new Acast show per Africa/Nairobi calendar day.
2. Once Acast returns a verified show URL, the same onboarding run asks cron-job.org to create a job named for that publisher.
3. The job calls the GitHub publisher-specific workflow every 30 minutes, using the publisher's own slug.
4. The publisher workflow checks the permission flag and the official public RSS/Atom feed, then publishes at most one new eligible item.
5. If the official feed is temporarily unavailable, that run exits without uploading an episode. The next 30-minute run retries.
6. The registry records the cron provider, job ID, timezone, cadence, and status. The manager reconciles a previously created job if its ID was not saved due to an interrupted run.

## Test and verification

The onboarding workflow runs the offline cron payload self-test on every push. Live provisioning requires both secrets above and at least one verified Acast show URL.

Check `publisher_permissions.json` for:
- `acast_show_url`: verified Acast show URL.
- `cron_job_id`: Cron-job.org job ID.
- `cron_job_status`: should be `ACTIVE`.
- `cron_job_timezone`: `Africa/Nairobi`.
- `cron_job_interval_minutes`: `30`.

Cron jobs are provisioned only for shows that have been verified in Acast. Creating the cron job does not itself prove an episode was uploaded; confirm the publisher workflow's Acast publication status separately.
