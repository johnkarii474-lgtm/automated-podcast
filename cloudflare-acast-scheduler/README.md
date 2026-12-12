# Acast external scheduler

This Cloudflare Worker starts the existing ABC, CBS, and Fox Acast GitHub Actions workflows from an external scheduler. It does not contain Acast credentials and does not publish media itself.

## Schedule (Africa/Nairobi)

| Minute marks | Publisher | Interval |
|---|---|---|
| `:05` and `:35` | ABC News | Every 30 minutes |
| `:15` and `:45` | CBS News | Every 30 minutes |
| `:25` and `:55` | Fox News | Every 30 minutes |

Cloudflare Cron Triggers use UTC. Kenya is UTC+3, so the minute marks are unchanged.

The worker uses one Cloudflare Cron Trigger: `5,15,25,35,45,55 * * * *`. Each scheduled event dispatches exactly one publisher workflow.

## Required GitHub token

Create a **fine-grained personal access token** for the `johnkarii474-lgtm` resource owner:

1. Open GitHub Settings → Developer settings → Personal access tokens → Fine-grained tokens.
2. Select **Only select repositories** and choose `automated-podcast`.
3. Under Repository permissions, set **Actions: Read and write**. No Contents, Administration, or other permissions are needed for workflow dispatch.
4. Generate the token. Keep it private; do not paste it into chat, commit it, or put it in a source file.

The token is used only by Cloudflare to call the GitHub workflow-dispatch API. Set an expiry that you can renew before it expires.

## Deploy with Wrangler

From this directory, with Node.js installed:

```bash
npx wrangler@latest login
npx wrangler@latest deploy
npx wrangler@latest secret put GITHUB_TOKEN
```

When prompted by `secret put`, paste the fine-grained GitHub token. Cloudflare stores it as an encrypted Worker secret; it is not written to this repository. Run the secret command immediately after the first deploy so the Worker has its credential before its first scheduled tick.

## Verify

1. Open the Worker URL printed by Wrangler and append `/health`. It should return `{"status":"ok", ...}`.
2. In Cloudflare, open Workers & Pages → `acast-podcast-scheduler` → Settings → Triggers and confirm the Cron Trigger is listed.
3. In the same Worker, open Logs / Observability and look for `scheduler_tick` followed by `publisher_dispatched` at the scheduled minute marks.
4. In GitHub Actions, each publisher run should show event `workflow_dispatch`. The run must then complete successfully and the Acast step must confirm `Published`.

The repository's existing GitHub schedules are left enabled as a backup. Each publisher has its own concurrency group and its own source-video history, preventing the external trigger from intentionally posting duplicate source videos.

## Operational notes

- A check occurs every 30 minutes for each show. A new episode is published only when a new source video exists.
- If the GitHub token expires or loses Actions write permission, Cloudflare logs will show the HTTP error. Renew the token and update the `GITHUB_TOKEN` Worker secret.
- The health endpoint never returns secrets and does not expose a manual trigger endpoint.
